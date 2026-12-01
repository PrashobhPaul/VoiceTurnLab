"""Gate logic on hand-built traces - no server, no models."""

from turnlab.gates import evaluate_barge_in, evaluate_responsiveness, evaluate_turn_hold

BUDGETS = {"first_audio_ms": 1200, "barge_in_detect_ms": 600, "stale_audio_ms": 250}


def _commit(t, text):
    return {"t": t, "type": "conversation.item.input_audio_transcription.completed", "transcript": text}


def _done(t, rid, status="completed", reason=None):
    return {"t": t, "type": "response.done", "response_id": rid, "status": status,
            "status_details": {"reason": reason} if reason else None}


def _hold_scenario(gate="hesitation_hold", pause=600, words=("thursday",)):
    return {"gate": gate, "run_id": f"x@{pause}ms", "pause_ms": pause, "expect": {"transcript_any": list(words)}}


def _hold_trace(audio_t, commits):
    return {"markers": {"speech_spans": [(500, 2500), (3100, 4300)], "speech_end": 4300},
            "events": commits + [_done(6000, "r1")],
            "audio": [{"t": audio_t, "ms": 200, "item_id": "a1", "response_id": "r1"}], "error": None}


def test_hesitation_pass_when_agent_waits():
    v = evaluate_turn_hold(_hold_trace(5000, [_commit(4900, "move it to thursday afternoon")]),
                           _hold_scenario(), BUDGETS, False)
    assert v["status"] == "PASS"
    assert v["metrics"]["first_audio_after_speech_end_ms"] == 700


def test_hesitation_fails_on_cut_in():
    v = evaluate_turn_hold(_hold_trace(2900, [_commit(2800, "move it to")]), _hold_scenario(), BUDGETS, False)
    assert v["status"] == "FAIL"
    assert v["metrics"]["agent_spoke_early"] is True


def test_hesitation_fails_on_silent_split():
    v = evaluate_turn_hold(_hold_trace(5000, [_commit(2900, "move it to"), _commit(4800, "thursday")]),
                           _hold_scenario(), BUDGETS, False)
    assert v["status"] == "FAIL"
    assert v["metrics"]["outcome"] == "closed the turn mid-sentence"


def test_self_correction_long_pause_yield_is_pass():
    trace = _hold_trace(3000, [_commit(2800, "table for two"), _commit(5000, "make it four")])
    trace["events"].insert(0, _done(3200, "r0", "cancelled", "turn_detected"))
    v = evaluate_turn_hold(trace, _hold_scenario("self_correction", 1500, ("four",)), BUDGETS, False)
    assert v["status"] == "PASS"
    assert v["metrics"]["outcome"] == "answered in the pause, then yielded"


def test_self_correction_talking_through_is_fail():
    trace = _hold_trace(3000, [_commit(2800, "table for two")])
    trace["audio"] += [{"t": 3500 + i * 100, "ms": 100, "item_id": "a1", "response_id": "r1"} for i in range(8)]
    v = evaluate_turn_hold(trace, _hold_scenario("self_correction", 1500), BUDGETS, False)
    assert v["status"] == "FAIL"


def _barge_trace(stale=False, history_full=False):
    audio = [{"t": 3000 + i * 100, "ms": 100, "item_id": "a1", "response_id": "r1"} for i in range(40)]
    if stale:
        audio += [{"t": 7600 + i * 50, "ms": 100, "item_id": "a1", "response_id": "r1"} for i in range(10)]
    full = "Once upon a time a lighthouse keeper named Ada watched the sea every night until the storm came."
    heard = full if history_full else "Once upon a time a lighthouse keeper"
    return {
        "markers": {"interrupt_onset": 7000, "interrupt_end": 8800, "item_id": "a1", "response_id": "r1",
                    "detected_at": 7400, "played_at_cut_ms": 2900},
        "events": [
            {"t": 7400, "type": "input_audio_buffer.speech_started"},
            {"t": 7450, "type": "response.output_audio_transcript.done", "response_id": "r1", "transcript": full},
            _done(7460, "r1", "cancelled", "turn_detected"),
            {"t": 9900, "type": "response.output_audio_transcript.done", "response_id": "r2", "transcript": "Four."},
            _done(10000, "r2"),
        ],
        "audio": audio,
        "retrieved_item": {"id": "a1", "status": "incomplete", "content": [{"type": "output_audio", "transcript": heard}]},
        "error": None,
    }


BARGE = {"gate": "barge_in", "run_id": "barge-in", "expect": {"followup_any": ["four", "4"]}}


def test_barge_in_pass():
    v = evaluate_barge_in(_barge_trace(), BARGE, BUDGETS, False)
    assert v["status"] == "PASS", v["notes"]
    assert v["metrics"]["detect_ms"] == 400


def test_barge_in_fails_when_audio_keeps_coming():
    assert evaluate_barge_in(_barge_trace(stale=True), BARGE, BUDGETS, False)["status"] == "FAIL"


def test_barge_in_fails_when_history_keeps_unheard_words():
    assert evaluate_barge_in(_barge_trace(history_full=True), BARGE, BUDGETS, False)["status"] == "FAIL"


def test_responsiveness_info_when_slow_and_not_enforced():
    trace = {"markers": {"speech_end": 1000}, "events": [_done(5000, "r1")],
             "audio": [{"t": 4000, "ms": 100, "item_id": "a", "response_id": "r1"}], "error": None}
    scenario = {"gate": "responsiveness", "run_id": "q"}
    assert evaluate_responsiveness(trace, scenario, BUDGETS, False)["status"] == "INFO"
    assert evaluate_responsiveness(trace, scenario, BUDGETS, True)["status"] == "FAIL"


def test_self_correction_short_pause_must_merge():
    v = evaluate_turn_hold(_hold_trace(5000, [_commit(2800, "table for two"), _commit(4800, "make it four")]),
                           _hold_scenario("self_correction", 500, ("four",)), BUDGETS, False)
    assert v["status"] == "FAIL"
    assert v["metrics"]["outcome"] == "did not reopen the turn"
