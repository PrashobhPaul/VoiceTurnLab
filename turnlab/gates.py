"""Turn the raw event traces into gate verdicts. Pure functions - unit tested."""

from __future__ import annotations

import re
from typing import Any, Optional

PASS, WARN, FAIL, INFO, ERROR = "PASS", "WARN", "FAIL", "INFO", "ERROR"
TRANSCRIPT_DONE = ("conversation.item.input_audio_transcription.completed",)
RESPONSE_DONE = ("response.done",)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", (text or "").lower())).strip()


def _contains_any(text: str, words: list[str]) -> bool:
    hay = f" {_norm(text)} "
    return any(f" {_norm(w)} " in hay for w in words)


def _events(trace: dict, *types: str) -> list[dict]:
    return [e for e in trace.get("events", []) if e["type"] in types]


def _commits(trace: dict) -> list[dict]:
    return [e for e in _events(trace, *TRANSCRIPT_DONE) if (e.get("transcript") or "").strip()]


def _first_audio_after(trace: dict, t: float) -> Optional[dict]:
    return next((a for a in trace.get("audio", []) if a["t"] >= t), None)


def _server_latency(trace: dict) -> Optional[dict]:
    for e in reversed(_events(trace, *RESPONSE_DONE)):
        if e.get("status") == "completed" and isinstance(e.get("server_latency"), dict):
            return e["server_latency"]
    return None


def _answer_transcript(trace: dict, response_id: Optional[str] = None) -> str:
    """Assistant transcript of the last completed response (or a given one)."""
    done = [e for e in _events(trace, *RESPONSE_DONE) if e.get("status") == "completed"]
    target = response_id or (done[-1].get("response_id") if done else None)
    pieces = [e.get("transcript", "") for e in _events(trace, "response.output_audio_transcript.done",
                                                       "response.audio_transcript.done")
              if e.get("response_id") == target]
    if pieces:
        return " ".join(pieces)
    return "".join(e.get("delta", "") for e in _events(trace, "response.output_audio_transcript.delta",
                                                       "response.audio_transcript.delta")
                   if e.get("response_id") == target)


def _server_errors(trace: dict) -> list[str]:
    out = []
    for e in _events(trace, "error"):
        msg = str((e.get("error") or {}).get("message") or "error").strip().splitlines()[0][:160]
        out.append(f"Server error: {msg}")
    return out


def _verdict(gate: str, scenario: str, status: str, metrics: dict, notes: list[str], trace: Optional[dict] = None):
    notes = notes + (_server_errors(trace) if trace else [])
    return {"gate": gate, "scenario": scenario, "status": status, "metrics": metrics, "notes": notes}


def evaluate_turn_hold(trace: dict, scenario: dict, budgets: dict, enforce_latency: bool) -> dict[str, Any]:
    """Gates 1 and 2: did the agent wait for the caller to actually finish?"""
    gate, sid = scenario["gate"], scenario["run_id"]
    if trace.get("error") and not trace.get("events"):
        return _verdict(gate, sid, ERROR, {}, [trace["error"]], trace)

    markers = trace["markers"]
    spans = markers["speech_spans"]
    speech_end = markers["speech_end"]
    first_speech_end = spans[0][1]
    notes: list[str] = []

    first_audio = _first_audio_after(trace, first_speech_end)
    cut_in = first_audio is not None and first_audio["t"] < speech_end
    commits = _commits(trace)
    committed_turns = len(commits)
    heard_by_agent = " ".join(c.get("transcript", "") for c in commits)
    final_turn = commits[-1].get("transcript", "") if commits else ""
    answer_audio = _first_audio_after(trace, speech_end)
    ttfa = round(answer_audio["t"] - speech_end) if answer_audio else None

    metrics = {
        "pause_ms": scenario.get("pause_ms"),
        "agent_spoke_early": cut_in,
        "cut_in_lead_ms": round(speech_end - first_audio["t"]) if cut_in else 0,
        "committed_user_turns": committed_turns,
        "responses": len(_events(trace, *RESPONSE_DONE)),
        "first_audio_after_speech_end_ms": ttfa,
        "agent_heard": heard_by_agent,
        "final_user_turn": final_turn,
        "server_latency": _server_latency(trace),
    }

    expect = scenario.get("expect", {})
    words = expect.get("transcript_any", [])
    # Agent audio arriving while the caller is speaking again (after the pause).
    talk_over_ms = sum(a["ms"] for a in trace.get("audio", [])
                       for (s, e) in spans[1:] if s + 300 <= a["t"] <= e)
    metrics["talk_over_ms"] = round(talk_over_ms)
    reopen_window = scenario.get("reopen_window_ms", 800)
    pause = scenario.get("pause_ms") or 0
    split = committed_turns > 1
    cancelled = any(e.get("status") == "cancelled" for e in _events(trace, *RESPONSE_DONE))
    long_pause_correction = gate == "self_correction" and pause > reopen_window

    if committed_turns == 0 or (answer_audio is None and first_audio is None):
        status, outcome = ERROR, "no answer"
        notes.append(trace.get("error") or "No committed user turn or no agent audio.")
    elif long_pause_correction:
        # A complete sentence, then a long pause: treating the correction as a
        # new turn is fair. What matters is yielding the floor and using it.
        if talk_over_ms > budgets.get("stale_audio_ms", 10**9):
            status, outcome = FAIL, "kept talking through the correction"
            notes.append(f"{round(talk_over_ms)} ms of agent audio arrived while the caller was correcting.")
        elif not split:
            status, outcome = PASS, "merged the correction into one turn"
            notes.append("No answer had started when the caller resumed, so the turn was still reopenable.")
        elif cancelled:
            status, outcome = PASS, "answered in the pause, then yielded"
        else:
            status, outcome = PASS, "treated the correction as a new turn"
    elif cut_in:
        status, outcome = FAIL, "talked over the caller"
        notes.append(f"Agent audio started {metrics['cut_in_lead_ms']} ms before the caller finished.")
    elif split:
        status = FAIL
        outcome = "did not reopen the turn" if gate == "self_correction" else "closed the turn mid-sentence"
        notes.append("The pause was committed as an end of turn. On this hardware the reply was too slow to be "
                     "heard early; on a fast stack this is an audible interruption.")
    elif answer_audio is None:
        status, outcome = ERROR, "no answer"
        notes.append(trace.get("error") or "No agent audio after the caller finished.")
    else:
        status = PASS
        outcome = "merged the correction into one turn" if gate == "self_correction" else "waited for the full sentence"
    if status == PASS and words and not _contains_any(final_turn, words):
        status = WARN
        notes.append(f"Turn held, but the final transcript misses {words} (STT accuracy, not turn-taking).")
    if ttfa is not None and ttfa > budgets.get("first_audio_ms", 10**9):
        notes.append(f"First audio {ttfa} ms > budget {budgets['first_audio_ms']} ms.")
        if enforce_latency and status == PASS:
            status = FAIL
    metrics["outcome"] = outcome
    return _verdict(gate, sid, status, metrics, notes, trace)


def evaluate_barge_in(trace: dict, scenario: dict, budgets: dict, enforce_latency: bool) -> dict[str, Any]:
    """Gate 3: stop talking fast, and only remember what the caller actually heard."""
    gate, sid = scenario["gate"], scenario["run_id"]
    m = trace.get("markers", {})
    if trace.get("error") in ("no_agent_audio", "reply_ended_before_interrupt") or "interrupt_onset" not in m:
        return _verdict(gate, sid, ERROR, {}, [trace.get("error") or "interrupt never sent"], trace)

    onset, item_id, response_id = m["interrupt_onset"], m["item_id"], m["response_id"]
    detected = m.get("detected_at")
    done = next((e for e in _events(trace, *RESPONSE_DONE) if e.get("response_id") == response_id), None)
    reason = ((done or {}).get("status_details") or {}).get("reason")
    stale_ms = sum(a["ms"] for a in trace.get("audio", [])
                   if a["item_id"] == item_id and detected is not None and a["t"] > detected)
    full = _answer_transcript(trace, response_id) if done else ""
    item = trace.get("retrieved_item") or {}
    heard = " ".join(c.get("transcript") or c.get("text") or "" for c in item.get("content", []) or [])
    received_ms = sum(a["ms"] for a in trace.get("audio", []) if a["item_id"] == item_id)
    played_ms = m.get("played_at_cut_ms") or 0.0

    followup = [e for e in _events(trace, *RESPONSE_DONE)
                if e.get("response_id") != response_id and e.get("status") == "completed" and e["t"] > onset]
    followup_text = _answer_transcript(trace, followup[-1]["response_id"]) if followup else ""

    metrics = {
        "detect_ms": round(detected - onset) if detected is not None else None,
        "cancel_ms": round(done["t"] - onset) if done else None,
        "reply_status": (done or {}).get("status"),
        "cancel_reason": reason,
        "stale_audio_after_detect_ms": round(stale_ms),
        "played_at_cut_ms": round(played_ms),
        "audio_generated_ms": round(received_ms),
        "history_status": item.get("status"),
        "history_chars": len(heard),
        "generated_chars": len(full),
        "history_text": heard,
        "followup": followup_text,
    }
    notes: list[str] = []
    problems: list[str] = []

    if (done or {}).get("status") != "cancelled":
        problems.append(f"Reply was not cancelled (status={metrics['reply_status']}).")
    if detected is None:
        problems.append("Server never reported the caller's speech while the agent talked.")
    elif metrics["detect_ms"] > budgets.get("barge_in_detect_ms", 10**9):
        (problems if enforce_latency else notes).append(
            f"Noticed the interruption after {metrics['detect_ms']} ms (budget {budgets['barge_in_detect_ms']} ms).")
    if stale_ms > budgets.get("stale_audio_ms", 10**9):
        problems.append(f"{round(stale_ms)} ms of agent audio kept arriving after it noticed - talking over the caller.")

    if not item:
        notes.append("Endpoint did not answer conversation.item.retrieve; history check skipped.")
    else:
        if _norm(heard) and not _norm(full).startswith(_norm(heard)[: max(1, len(_norm(heard)) - 2)]):
            notes.append("History text is not a prefix of the generated reply (check manually).")
        unheard = received_ms - played_ms
        if unheard > 1000 and len(heard) >= len(full) > 0:
            problems.append("History keeps the whole reply although the caller heard only part of it.")
        if item.get("status") not in ("incomplete", None):
            notes.append(f"History item status is {item.get('status')!r}; expected 'incomplete'.")

    if not followup:
        problems.append("No answer to the interrupting question.")
    elif scenario.get("expect", {}).get("followup_any") and not _contains_any(
            followup_text, scenario["expect"]["followup_any"]):
        notes.append("Follow-up answer did not contain the expected words (LLM quality, not turn-taking).")

    status = FAIL if problems else PASS
    return _verdict(gate, sid, status, metrics, problems + notes, trace)


def evaluate_responsiveness(trace: dict, scenario: dict, budgets: dict, enforce_latency: bool) -> dict[str, Any]:
    """Gate 4: a clean, complete question - how long until the agent speaks?"""
    gate, sid = scenario["gate"], scenario["run_id"]
    if trace.get("error") and not trace.get("audio"):
        return _verdict(gate, sid, ERROR, {}, [trace["error"]], trace)
    speech_end = trace["markers"]["speech_end"]
    first = _first_audio_after(trace, speech_end)
    ttfa = round(first["t"] - speech_end) if first else None
    answer = _answer_transcript(trace)
    metrics = {
        "first_audio_after_speech_end_ms": ttfa,
        "answer": answer,
        "committed_user_turns": len(_commits(trace)),
        "server_latency": _server_latency(trace),
    }
    notes: list[str] = []
    if ttfa is None:
        return _verdict(gate, sid, ERROR, metrics, ["No agent audio."], trace)
    status = PASS
    budget = budgets.get("first_audio_ms", 10**9)
    if ttfa > budget:
        notes.append(f"First audio {ttfa} ms > budget {budget} ms.")
        status = FAIL if enforce_latency else INFO
    words = scenario.get("expect", {}).get("answer_any")
    if words and not _contains_any(answer, words):
        notes.append(f"Answer misses {words} (LLM quality, not turn-taking).")
    return _verdict(gate, sid, status, metrics, notes, trace)


EVALUATORS = {
    "hesitation_hold": evaluate_turn_hold,
    "self_correction": evaluate_turn_hold,
    "barge_in": evaluate_barge_in,
    "responsiveness": evaluate_responsiveness,
}
