"""Caller audio: synthesize, load, trim and compose PCM16 mono at 24 kHz."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SAMPLE_RATE = 24_000  # OpenAI Realtime PCM schema rate; the HF server resamples to 16 kHz.


@dataclass
class Composed:
    """A caller utterance plus where each spoken segment sits inside it."""

    pcm: np.ndarray                                   # int16 mono @ SAMPLE_RATE
    speech_spans_ms: list[tuple[float, float]] = field(default_factory=list)

    @property
    def duration_ms(self) -> float:
        return len(self.pcm) * 1000.0 / SAMPLE_RATE

    @property
    def speech_end_ms(self) -> float:
        return self.speech_spans_ms[-1][1] if self.speech_spans_ms else 0.0


def trim_silence(audio: np.ndarray, threshold: float = 0.01, pad_ms: int = 30) -> np.ndarray:
    """Cut leading/trailing near-silence so pauses are exactly what the scenario says."""
    if audio.size == 0:
        return audio
    level = np.abs(audio.astype(np.float32) / 32768.0)
    window = max(1, SAMPLE_RATE // 100)  # 10 ms smoothing
    smooth = np.convolve(level, np.ones(window) / window, mode="same")
    voiced = np.flatnonzero(smooth > threshold)
    if voiced.size == 0:
        return audio
    pad = SAMPLE_RATE * pad_ms // 1000
    start = max(0, voiced[0] - pad)
    end = min(audio.size, voiced[-1] + pad)
    return audio[start:end]


def _to_int16(audio: np.ndarray) -> np.ndarray:
    if audio.dtype == np.int16:
        return audio
    audio = np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0)
    return (audio * 32767).astype(np.int16)


def _resample(audio: np.ndarray, src_rate: int) -> np.ndarray:
    if src_rate == SAMPLE_RATE:
        return audio
    import soxr

    out = soxr.resample(audio.astype(np.float32) / 32768.0, src_rate, SAMPLE_RATE)
    return _to_int16(out)


def load_recording(path: Path) -> np.ndarray:
    """Load a user recording (wav/flac directly; mp3/m4a/ogg/webm via ffmpeg)."""
    import soundfile as sf

    if path.suffix.lower() not in {".wav", ".flac"}:
        if not shutil.which("ffmpeg"):
            raise RuntimeError(f"ffmpeg is needed to read {path.name}")
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "converted.wav"
            subprocess.run(
                ["ffmpeg", "-loglevel", "error", "-y", "-i", str(path), "-ac", "1", "-ar", str(SAMPLE_RATE), str(wav)],
                check=True,
            )
            data, rate = sf.read(wav, dtype="int16")
    else:
        data, rate = sf.read(path, dtype="int16")
    if data.ndim > 1:
        data = data.mean(axis=1).astype(np.int16)
    return trim_silence(_resample(data, rate))


class CallerVoice:
    """Kokoro-backed synthetic caller with an on-disk cache keyed by text + voice."""

    def __init__(self, cache_dir: Path, voice: str = "am_michael", lang_code: str = "a", speed: float = 1.0):
        self.cache_dir = cache_dir
        self.voice = voice
        self.lang_code = lang_code
        self.speed = speed
        self._pipeline = None
        cache_dir.mkdir(parents=True, exist_ok=True)

    def _key(self, text: str) -> Path:
        digest = hashlib.sha1(f"{self.voice}|{self.lang_code}|{self.speed}|{text}".encode()).hexdigest()[:16]
        return self.cache_dir / f"{digest}.npy"

    def say(self, text: str) -> np.ndarray:
        cached = self._key(text)
        if cached.exists():
            return np.load(cached)
        if self._pipeline is None:
            from kokoro import KPipeline  # imported lazily: only needed for synthesis

            self._pipeline = KPipeline(lang_code=self.lang_code)
        parts = [np.asarray(audio) for _, _, audio in self._pipeline(text, voice=self.voice, speed=self.speed)]
        audio = trim_silence(_to_int16(np.concatenate(parts)))  # Kokoro outputs 24 kHz
        np.save(cached, audio)
        return audio


def compose(segments: list[dict], voice: CallerVoice, repo_root: Path) -> Composed:
    """Turn scenario segments into one PCM buffer, recording where speech sits."""
    chunks: list[np.ndarray] = []
    spans: list[tuple[float, float]] = []
    cursor = 0
    for seg in segments:
        if "pause_ms" in seg:
            audio = np.zeros(int(SAMPLE_RATE * float(seg["pause_ms"]) / 1000), dtype=np.int16)
        elif "say" in seg:
            audio = voice.say(seg["say"])
        elif "wav" in seg:
            audio = load_recording(repo_root / seg["wav"])
        else:
            raise ValueError(f"Unknown segment: {seg}")
        if "pause_ms" not in seg:
            spans.append((cursor * 1000.0 / SAMPLE_RATE, (cursor + audio.size) * 1000.0 / SAMPLE_RATE))
        chunks.append(audio)
        cursor += audio.size
    pcm = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)
    return Composed(pcm=pcm, speech_spans_ms=spans)
