"""Black-box Realtime client: talks like a person, listens like a speaker.

Works against any OpenAI Realtime-compatible WebSocket endpoint. Every session:

* a Mic task streams 20 ms PCM frames in real time for the whole session
  (speech when a clip is queued, silence otherwise) - like an open microphone;
* a recorder timestamps every server event;
* a simulated speaker plays the agent's audio in real time, so we know how much
  of a reply the caller actually heard at any instant.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import numpy as np

from .audio import SAMPLE_RATE, Composed

CHUNK_MS = 20
FRAME_BYTES = SAMPLE_RATE * 2 * CHUNK_MS // 1000
AUDIO_DELTA_TYPES = ("response.output_audio.delta", "response.audio.delta")
TRANSCRIPT_DELTA_TYPES = ("response.output_audio_transcript.delta", "response.audio_transcript.delta")
TRANSCRIPT_DONE_TYPES = ("response.output_audio_transcript.done", "response.audio_transcript.done")


@dataclass
class ClientConfig:
    url: str = "ws://127.0.0.1:8765/v1/realtime"
    api_key: Optional[str] = None
    instructions: str = ""
    turn_detection_overrides: dict = field(default_factory=dict)
    input_transcription_model: Optional[str] = None  # needed for OpenAI-hosted endpoints
    connect_timeout_s: float = 30.0
    capacity_wait_s: float = 300.0
    response_timeout_s: float = 150.0
    settle_s: float = 2.5


def build_session_update(cfg: ClientConfig) -> dict[str, Any]:
    turn_detection = {"type": "server_vad", "interrupt_response": True, **cfg.turn_detection_overrides}
    audio_in: dict[str, Any] = {"format": {"type": "audio/pcm", "rate": SAMPLE_RATE}, "turn_detection": turn_detection}
    if cfg.input_transcription_model:
        audio_in["transcription"] = {"model": cfg.input_transcription_model}
    session: dict[str, Any] = {
        "type": "realtime",
        "audio": {"input": audio_in, "output": {"format": {"type": "audio/pcm", "rate": SAMPLE_RATE}}},
    }
    if cfg.instructions:
        session["instructions"] = cfg.instructions
    return {"type": "session.update", "session": session}


class Recorder:
    """Timestamped log of everything the server said, with simple waiting."""

    def __init__(self) -> None:
        self.t0 = time.monotonic()
        self.events: list[dict[str, Any]] = []
        self.audio: list[dict[str, Any]] = []  # {t, ms, response_id, item_id, content_index}
        self._changed = asyncio.Event()
        self.closed = False  # set when the server hangs up

    def now(self) -> float:
        return (time.monotonic() - self.t0) * 1000.0

    def add(self, event: dict[str, Any]) -> None:
        t = self.now()
        kind = event.get("type", "")
        slim: dict[str, Any] = {"t": round(t, 1), "type": kind}
        for key in ("item_id", "response_id", "content_index", "transcript", "delta", "audio_start_ms", "audio_end_ms"):
            if key in event and not (key == "delta" and kind in AUDIO_DELTA_TYPES):
                slim[key] = event[key]
        if kind in AUDIO_DELTA_TYPES and event.get("delta"):
            ms = len(base64.b64decode(event["delta"])) / 2 / SAMPLE_RATE * 1000.0
            self.audio.append(
                {"t": t, "ms": ms, "response_id": event.get("response_id"), "item_id": event.get("item_id"),
                 "content_index": event.get("content_index", 0)}
            )
            slim["ms"] = round(ms, 1)
        if kind == "response.done":
            resp = event.get("response", {}) or {}
            slim["response_id"] = resp.get("id")
            slim["status"] = resp.get("status")
            slim["status_details"] = resp.get("status_details")
            meta = resp.get("metadata") or {}
            latency = meta.get("speech_to_speech.turn_latency")
            if latency:
                try:
                    slim["server_latency"] = json.loads(latency)
                except (TypeError, ValueError):
                    slim["server_latency"] = latency
        if kind == "response.created":
            slim["response_id"] = (event.get("response") or {}).get("id")
        if kind == "conversation.item.retrieved":
            slim["item"] = event.get("item")
        if kind == "error":
            slim["error"] = event.get("error")
        self.events.append(slim)
        self._changed.set()

    async def wait_for(self, predicate: Callable[[], Any], timeout_s: float) -> Any:
        deadline = time.monotonic() + timeout_s
        while True:
            result = predicate()
            if result or self.closed:
                return result or None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=min(remaining, 0.05))
            except asyncio.TimeoutError:
                pass

    def of(self, *types: str, after: float = -1.0) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] in types and e["t"] > after]

    def played_ms(self, item_id: str, at_ms: float) -> float:
        """How much of an item's audio a real-time speaker had played by ``at_ms``."""
        played, cursor = 0.0, 0.0
        for chunk in self.audio:
            if chunk["item_id"] != item_id:
                continue
            start = max(chunk["t"], cursor)
            if at_ms > start:
                played += min(at_ms - start, chunk["ms"])
            cursor = start + chunk["ms"]
        return played

    def received_ms(self, item_id: str) -> float:
        return sum(c["ms"] for c in self.audio if c["item_id"] == item_id)


class Mic:
    """An always-open microphone: real-time 20 ms frames, speech when queued."""

    def __init__(self, ws: Any, recorder: Recorder) -> None:
        self.ws = ws
        self.rec = recorder
        self._queue: deque[tuple[bytes, asyncio.Future]] = deque()
        self._task: Optional[asyncio.Task] = None
        self._stop = False

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop = True
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def play(self, pcm: np.ndarray) -> asyncio.Future:
        """Queue a clip. The future resolves to (start_ms, end_ms) when fully sent."""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._queue.append((pcm.astype(np.int16).tobytes(), fut))
        return fut

    async def _run(self) -> None:
        silence = b"\x00" * FRAME_BYTES
        begin = time.monotonic()
        frames = 0
        current: Optional[tuple[bytes, asyncio.Future]] = None
        offset = 0
        started_at = 0.0
        while not self._stop:
            if current is None and self._queue:
                current, offset = self._queue.popleft(), 0
                started_at = self.rec.now()
            if current is not None:
                data, fut = current
                frame = data[offset : offset + FRAME_BYTES]
                frame += b"\x00" * (FRAME_BYTES - len(frame))
                offset += FRAME_BYTES
            else:
                frame = silence
            payload = json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(frame).decode()})
            await self.ws.send(payload)
            if current is not None and offset >= len(current[0]):
                if not current[1].done():
                    current[1].set_result((started_at, self.rec.now()))
                current = None
            frames += 1
            await asyncio.sleep(max(0.0, begin + frames * CHUNK_MS / 1000.0 - time.monotonic()))


@asynccontextmanager
async def realtime_session(cfg: ClientConfig):
    """Connect, wait for capacity, apply the session config, run the recorder + mic."""
    import websockets

    headers = [("Authorization", f"Bearer {cfg.api_key}")] if cfg.api_key else None
    deadline = time.monotonic() + cfg.capacity_wait_s
    while True:
        ws = await websockets.connect(cfg.url, max_size=2**24, max_queue=4096, additional_headers=headers,
                                      open_timeout=cfg.connect_timeout_s)
        first = json.loads(await asyncio.wait_for(ws.recv(), timeout=cfg.connect_timeout_s))
        if first.get("type") == "session.created":
            break
        await ws.close()
        err = (first.get("error") or {})
        if err.get("type") != "session_limit_reached" or time.monotonic() > deadline:
            raise RuntimeError(f"session rejected: {err.get('message') or first.get('type')}")
        await asyncio.sleep(1.0)  # previous session still draining

    try:
        await ws.send(json.dumps(build_session_update(cfg)))
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=cfg.connect_timeout_s))
            if msg.get("type") == "session.updated":
                break
            if msg.get("type") == "error":
                raise RuntimeError(f"session.update rejected: {msg.get('error')}")

        rec = Recorder()

        async def receive() -> None:
            try:
                async for raw in ws:
                    rec.add(json.loads(raw))
            finally:
                rec.closed = True  # wake every waiter: nothing more is coming
                rec._changed.set()

        receiver = asyncio.create_task(receive())
        mic = Mic(ws, rec)
        mic.start()
        try:
            yield ws, rec, mic
        finally:
            await mic.stop()
            receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
    finally:
        await ws.close()


def _open_responses(rec: Recorder) -> int:
    created = {e.get("response_id") for e in rec.of("response.created")}
    done = {e.get("response_id") for e in rec.of("response.done")}
    return len(created - done)


async def settle(rec: Recorder, after_ms: float, cfg: ClientConfig) -> bool:
    """Wait until a response finished after ``after_ms`` and the line went quiet."""

    def settled() -> bool:
        finished = [e for e in rec.of("response.done", after=after_ms)]
        if not finished or _open_responses(rec):
            return False
        # Every committed user turn must have been answered (slow CPUs can take
        # seconds between a commit and the next response). A commit can be
        # released after its own response finished, so match on when that
        # turn's speech started, not on when its transcript arrived.
        started = {e.get("item_id"): e["t"] for e in reversed(rec.of("input_audio_buffer.speech_started"))}
        done_times = [e["t"] for e in rec.of("response.done")]
        for commit in rec.of("conversation.item.input_audio_transcription.completed"):
            turn_start = started.get(commit.get("item_id"), commit["t"])
            if not any(t > turn_start for t in done_times):
                return False
        last_event = rec.events[-1]["t"] if rec.events else 0.0
        return rec.now() - last_event >= cfg.settle_s * 1000.0

    return bool(await rec.wait_for(settled, cfg.response_timeout_s))


async def run_scripted(cfg: ClientConfig, utterance: Composed) -> dict[str, Any]:
    """Speak one composed utterance and record what the agent does."""
    trace: dict[str, Any] = {"markers": {}, "error": None}
    async with realtime_session(cfg) as (_ws, rec, mic):
        await asyncio.sleep(0.5)  # let the mic establish a silent baseline
        start_ms, _ = await mic.play(utterance.pcm)
        spans = [(start_ms + a, start_ms + b) for a, b in utterance.speech_spans_ms]
        speech_end = spans[-1][1]
        trace["markers"] = {"speech_spans": spans, "speech_end": speech_end}
        if not await settle(rec, speech_end, cfg):
            trace["error"] = "connection_closed" if rec.closed else "no_settled_response"
        trace["events"], trace["audio"] = rec.events, rec.audio
    return trace


async def run_barge_in(cfg: ClientConfig, question: Composed, interruption: Composed, after_played_ms: float) -> dict:
    """Ask for a long answer, talk over it, then check what history says was heard."""
    trace: dict[str, Any] = {"markers": {}, "error": None}
    async with realtime_session(cfg) as (ws, rec, mic):
        await asyncio.sleep(0.5)
        start_ms, _ = await mic.play(question.pcm)
        speech_end = start_ms + question.speech_end_ms
        trace["markers"]["speech_end"] = speech_end

        first_audio = await rec.wait_for(lambda: next(iter(rec.audio), None), cfg.response_timeout_s)
        if not first_audio:
            trace["error"] = "no_agent_audio"
            trace["events"], trace["audio"] = rec.events, rec.audio
            return trace
        item_id, response_id = first_audio["item_id"], first_audio["response_id"]
        content_index = first_audio.get("content_index", 0) or 0
        trace["markers"].update({"item_id": item_id, "response_id": response_id})

        def reply_done() -> bool:
            return any(e.get("response_id") == response_id for e in rec.of("response.done"))

        reached = await rec.wait_for(
            lambda: rec.played_ms(item_id, rec.now()) >= after_played_ms or reply_done(), cfg.response_timeout_s
        )
        if not reached or reply_done():
            trace["error"] = "reply_ended_before_interrupt"
            trace["events"], trace["audio"] = rec.events, rec.audio
            return trace

        onset_ms, _ = await mic.play(interruption.pcm)
        interrupt_end = onset_ms + interruption.speech_end_ms
        trace["markers"].update({"interrupt_onset": onset_ms, "interrupt_end": interrupt_end})

        detected = await rec.wait_for(
            lambda: next(iter(rec.of("input_audio_buffer.speech_started", after=onset_ms)), None), 10.0
        )
        cut_at = detected["t"] if detected else rec.now()
        played_at_cut = rec.played_ms(item_id, cut_at)  # the speaker is flushed here
        trace["markers"].update({"detected_at": detected["t"] if detected else None, "played_at_cut_ms": played_at_cut})

        await rec.wait_for(reply_done, 20.0)
        # Tell the server how much was really heard, then read back its history.
        await ws.send(json.dumps({"type": "conversation.item.truncate", "item_id": item_id,
                                  "content_index": content_index, "audio_end_ms": int(played_at_cut)}))
        await asyncio.sleep(0.3)
        await ws.send(json.dumps({"type": "conversation.item.retrieve", "item_id": item_id}))
        retrieved = await rec.wait_for(
            lambda: next((e for e in rec.of("conversation.item.retrieved")
                          if (e.get("item") or {}).get("id") == item_id), None), 10.0
        )
        trace["retrieved_item"] = retrieved.get("item") if retrieved else None

        if not await settle(rec, interrupt_end, cfg):
            trace["error"] = "connection_closed" if rec.closed else "no_followup_response"
        trace["events"], trace["audio"] = rec.events, rec.audio
    return trace
