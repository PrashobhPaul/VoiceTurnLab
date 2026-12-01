"""Markdown + JSON reports."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ICON = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌", "INFO": "ℹ️", "ERROR": "💥"}
GATE_TITLE = {
    "hesitation_hold": "Gate 1 · A pause isn't a full stop",
    "self_correction": "Gate 2 · Self-correction",
    "barge_in": "Gate 3 · Barge-in and heard-only history",
    "responsiveness": "Gate 4 · Clean question latency",
}


def _ms(value: Any) -> str:
    return "–" if value is None else f"{value:,} ms" if isinstance(value, int) else f"{value} ms"


def _server_breakdown(lat: Any) -> str:
    if not isinstance(lat, dict):
        return "–"
    parts = []
    for key, label in (("vad_decision_s", "vad"), ("hold_s", "hold"), ("stt_s", "stt"),
                       ("llm_first_tts_s", "llm→tts"), ("tts_ttfa_s", "tts"), ("e2e_s", "e2e")):
        if lat.get(key) is not None:
            parts.append(f"{label} {lat[key] * 1000:.0f}")
    return " · ".join(parts) + " ms" if parts else "–"


def render_markdown(verdicts: list[dict], meta: dict) -> str:
    counts = {s: sum(v["status"] == s for v in verdicts) for s in ICON}
    lines = [
        f"# VoiceTurnLab report — {meta.get('label', 'run')}",
        "",
        f"**When:** {meta['finished_at']}  ",
        f"**Endpoint:** `{meta['url']}`  ",
        f"**Stack:** {meta.get('stack') or 'not specified'}  ",
        f"**Latency budgets enforced:** {'yes' if meta.get('enforce_latency') else 'no (reported only)'}",
        "",
        "**Result:** " + " · ".join(f"{ICON[s]} {n} {s}" for s, n in counts.items() if n),
        "",
    ]

    by_gate: dict[str, list[dict]] = {}
    for v in verdicts:
        by_gate.setdefault(v["gate"], []).append(v)

    for gate in ("hesitation_hold", "self_correction"):
        rows = by_gate.get(gate)
        if not rows:
            continue
        lines += [f"## {GATE_TITLE[gate]}", "",
                  "| Pause | Result | What the agent did | Turns committed | First audio after caller finished |",
                  "|---|---|---|---|---|"]
        for v in rows:
            m = v["metrics"]
            lines.append(f"| {_ms(m.get('pause_ms'))} | {ICON[v['status']]} {v['status']} | {m.get('outcome', '–')} "
                         f"| {m.get('committed_user_turns', '–')} | {_ms(m.get('first_audio_after_speech_end_ms'))} |")
        lines.append("")
        for v in rows:
            if v["notes"]:
                lines.append(f"- **{v['scenario']}**: " + " ".join(v["notes"]))
            heard = v["metrics"].get("agent_heard")
            if heard:
                lines.append(f"  - agent heard: “{heard}”")
        lines.append("")

    for v in by_gate.get("barge_in", []):
        m = v["metrics"]
        lines += [f"## {GATE_TITLE['barge_in']}", "",
                  f"**{ICON[v['status']]} {v['status']}**", "",
                  "| Check | Value |", "|---|---|",
                  f"| Noticed the interruption after | {_ms(m.get('detect_ms'))} |",
                  f"| Reply cancelled after | {_ms(m.get('cancel_ms'))} ({m.get('reply_status')}, {m.get('cancel_reason')}) |",
                  f"| Agent audio after it noticed | {_ms(m.get('stale_audio_after_detect_ms'))} |",
                  f"| Audio heard / generated | {_ms(m.get('played_at_cut_ms'))} / {_ms(m.get('audio_generated_ms'))} |",
                  f"| History kept (chars) | {m.get('history_chars', '–')} of {m.get('generated_chars', '–')} generated "
                  f"(status `{m.get('history_status')}`) |",
                  f"| Follow-up answer | {m.get('followup') or '–'} |", ""]
        if m.get("history_text"):
            lines.append(f"History now says the agent said: “{m['history_text']}”")
            lines.append("")
        lines += [f"- {n}" for n in v["notes"]] + [""]

    rows = by_gate.get("responsiveness", [])
    if rows:
        lines += [f"## {GATE_TITLE['responsiveness']}", "",
                  "| Run | Result | First audio (client) | Server breakdown | Answer |", "|---|---|---|---|---|"]
        for v in rows:
            m = v["metrics"]
            answer = (m.get("answer") or "–").replace("|", "/")
            lines.append(f"| {v['scenario']} | {ICON[v['status']]} {v['status']} "
                         f"| {_ms(m.get('first_audio_after_speech_end_ms'))} "
                         f"| {_server_breakdown(m.get('server_latency'))} | {answer[:120]} |")
        lines.append("")
        lines += [f"- **{v['scenario']}**: " + " ".join(v["notes"]) for v in rows if v["notes"]] + [""]

    lines += ["---", "Latency on CPU runners is reported, not judged: the turn-taking gates are the point. "
              "Client timings are measured from the moment the caller's last word ended."]
    return "\n".join(lines) + "\n"


def write_reports(out_dir: Path, verdicts: list[dict], traces: dict[str, dict], meta: dict) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {**meta, "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
    (out_dir / "report.json").write_text(json.dumps({"meta": meta, "verdicts": verdicts}, indent=2, default=str))
    (out_dir / "traces.json").write_text(json.dumps(traces, indent=1, default=str))
    md = out_dir / "report.md"
    md.write_text(render_markdown(verdicts, meta))
    return md
