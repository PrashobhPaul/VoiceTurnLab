# VoiceTurnLab report — github-actions-cpu

**When:** 2026-12-01 21:00 UTC  
**Endpoint:** `ws://127.0.0.1:8765/v1/realtime`  
**Stack:** STT faster-whisper · LLM Qwen/Qwen2.5-0.5B-Instruct (CPU) · TTS Kokoro-82M · Silero VAD + Smart Turn v3.2 · speech-to-speech main@4343cdd · GitHub-hosted runner, 4 vCPU  
**Latency budgets enforced:** no (reported only)

**Result:** ✅ 9 PASS · ℹ️ 2 INFO

## Gate 1 · A pause isn't a full stop

| Pause | Result | What the agent did | Turns committed | First audio after caller finished |
|---|---|---|---|---|
| 300 ms | ✅ PASS | waited for the full sentence | 1 | 12,769 ms |
| 600 ms | ✅ PASS | waited for the full sentence | 1 | 12,793 ms |
| 900 ms | ✅ PASS | waited for the full sentence | 1 | 11,001 ms |
| 1,200 ms | ✅ PASS | waited for the full sentence | 1 | 11,701 ms |

- **hesitation@300ms**: First audio 12769 ms > budget 1200 ms.
  - agent heard: “I'd like to move my dentist appointment to Thursday afternoon, please”
- **hesitation@600ms**: First audio 12793 ms > budget 1200 ms.
  - agent heard: “I'd like to move my dentist appointment too. Thursday afternoon, please.”
- **hesitation@900ms**: First audio 11001 ms > budget 1200 ms.
  - agent heard: “I'd like to move my dentist appointment too. Thursday afternoon please.”
- **hesitation@1200ms**: First audio 11701 ms > budget 1200 ms.
  - agent heard: “I'd like to move my dentist appointment too. Thursday afternoon please.”

## Gate 2 · Self-correction

| Pause | Result | What the agent did | Turns committed | First audio after caller finished |
|---|---|---|---|---|
| 250 ms | ✅ PASS | merged the correction into one turn | 1 | 11,290 ms |
| 500 ms | ✅ PASS | merged the correction into one turn | 1 | 9,621 ms |
| 800 ms | ✅ PASS | merged the correction into one turn | 1 | 9,140 ms |
| 1,500 ms | ✅ PASS | merged the correction into one turn | 1 | 8,830 ms |

- **self-correction@250ms**: First audio 11290 ms > budget 1200 ms.
  - agent heard: “Book a table for two at seven. Actually, make it four people.”
- **self-correction@500ms**: First audio 9621 ms > budget 1200 ms.
  - agent heard: “Book a table for two at seven. Actually make it four people.”
- **self-correction@800ms**: First audio 9140 ms > budget 1200 ms.
  - agent heard: “Book a table for two at seven. Actually make it four people.”
- **self-correction@1500ms**: No answer had started when the caller resumed, so the turn was still reopenable. First audio 8830 ms > budget 1200 ms.
  - agent heard: “Book a table for two at seven. Actually make it four people.”

## Gate 3 · Barge-in and heard-only history

**✅ PASS**

| Check | Value |
|---|---|
| Noticed the interruption after | 424 ms |
| Reply cancelled after | 424 ms (cancelled, turn_detected) |
| Agent audio after it noticed | 0 ms |
| Audio heard / generated | 2,946 ms / 13,949 ms |
| History kept (chars) | 53 of 476 generated (status `incomplete`) |
| Follow-up answer | Two plus two equals four. |

History now says the agent said: “Once upon a time, there was a lighthouse keeper named”


## Gate 4 · Clean question latency

| Run | Result | First audio (client) | Server breakdown | Answer |
|---|---|---|---|---|
| clean-question#1 | ℹ️ INFO | 7,711 ms | vad 97 · hold 0 · stt 1472 · llm→tts 3769 · tts 2278 · e2e 7705 ms | Paris is the capital of France. |
| clean-question#2 | ℹ️ INFO | 7,520 ms | vad 97 · hold 0 · stt 1453 · llm→tts 3798 · tts 2094 · e2e 7515 ms | Paris is the capital of France. |

- **clean-question#1**: First audio 7711 ms > budget 1200 ms.
- **clean-question#2**: First audio 7520 ms > budget 1200 ms.

---
Latency on CPU runners is reported, not judged: the turn-taking gates are the point. Client timings are measured from the moment the caller's last word ended.
