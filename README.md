# VoiceTurnLab

**Turn-taking gates for open-source voice agents.**

VoiceTurnLab plays a caller into a voice agent the way a person actually speaks. The caller pauses mid-sentence, corrects itself and talks over the agent. VoiceTurnLab then checks whether the agent waits, yields, and remembers only what the caller actually heard.

It treats the agent as a black box and talks to it over the OpenAI Realtime WebSocket protocol. The bundled GitHub Actions workflow runs [Hugging Face speech-to-speech](https://github.com/huggingface/speech-to-speech) on a free CPU runner, with no GPU and no API keys.

> Most voice benchmarks score the answer. Callers judge the turn-taking.

---

## The gates

| Gate | What the caller does | Passing means |
|---|---|---|
| **1 · A pause isn't a full stop** | "I'd like to move my dentist appointment to … *(pause 300–1200 ms)* … Thursday afternoon, please." | The agent commits one turn and says nothing until the sentence is finished. |
| **2 · Self-correction** | "Book a table for two at seven. *(pause 250–1500 ms)* Actually, make it four people." | Short pauses are merged into one turn. After a long pause the agent may answer, but it must yield and must not talk through the correction. |
| **3 · Barge-in and heard-only history** | Interrupts a long story after about 2.5 s of playback: "Sorry, stop. What is two plus two?" | The reply is cancelled and no agent audio arrives after the agent notices. The history keeps only the words the caller heard, and the new question gets answered. |
| **4 · Clean question** | "What is the capital of France?" | Latency is reported: the client-measured time to first audio, plus the server's per-stage breakdown. |

How it measures:

- **An open microphone.** The caller's audio streams continuously in 20 ms frames at real-time pace: speech when a clip is queued, silence otherwise.
- **A simulated speaker.** The agent's audio is "played" in real time, so the harness knows exactly how much of a reply the caller had heard at the moment they interrupted. It sends that position to the server with `conversation.item.truncate`, then reads the history back with `conversation.item.retrieve`.
- **Commit decisions, not just audio.** Gates 1 and 2 also check how many user turns the agent *committed*. On a slow CPU a premature end-of-turn decision isn't audible yet, but it is still the error that becomes an interruption on fast hardware.

## Run it (from the phone)

1. **Actions** → **Turn-taking gates** → **Run workflow**.
2. Choose the STT backend (`faster-whisper` or `parakeet-tdt`) and the LLM, then run.
3. Read the result in any of three places:
   - the run's **Summary** page, which shows the full report;
   - **`results/LATEST.md`** in the repo, which also keeps a dated history in `results/history/`;
   - the **`turn-gates-<n>`** artifact, which holds the report, the raw event traces and the server log.

Every push to `main` that changes code or scenarios also runs the gates.

## Use your own voice

The default caller is a synthetic American-English voice (Kokoro). To test real speech, including your own accent:

1. Record each phrase on your phone.
2. Upload the files to `fixtures/` (**Add file → Upload files**).
3. In `scenarios.yaml`, replace a `say:` segment with `wav: fixtures/<file>`. `.m4a`, `.mp3`, `.ogg` and `.wav` all work.

```yaml
segments:
  - wav: fixtures/move-appointment-part1.m4a
  - pause: "{pause}"
  - wav: fixtures/move-appointment-part2.m4a
```

## Change what's tested

`scenarios.yaml` holds the phrases, the pause sweeps, the latency budgets and `turn_detection_overrides`. Use the overrides to A/B a setting, for example `{"silence_duration_ms": 900}`, against the server defaults.

## First CI run (2026-12-01, GitHub-hosted runner, 4 vCPU, CPU only)

All 9 gates passed; the 2 latency runs are reported, not judged ([report](results/LATEST.md)). This was a single run with a synthetic caller, so read it as observations, not a benchmark.

- **Smart Turn handled the hesitation.** At the pause after "I'd like to move my dentist appointment to…", it scored the turn *incomplete* (p = 0.33) in all four runs and held for up to 2 s instead of answering. After "…Thursday afternoon, please" it scored *complete* (p ≈ 0.98). Each decision took 35 to 80 ms on CPU.
- **The reopen window handled the self-correction.** "Book a table for two at seven." really is a complete sentence, and Smart Turn scored it that way (p ≈ 0.96). The 800 ms speculative-reopen grace is what let "Actually, make it four people" merge into the same turn.
- **Turn-taking depends on how fast the stack is.** A 1.5 s pause, which is longer than the reopen window, still merged, because the CPU stack had not started answering and an unanswered turn stays reopenable. A faster stack would already have been speaking. Speed changes behaviour, not just latency.
- **Barge-in was handled correctly.** The agent noticed the interruption 384 ms after the caller started, and no agent audio arrived after that. Its history was trimmed to the 53 characters the caller actually heard ("Once upon a time, there was a lighthouse keeper named"), out of 476 generated. The next answer ("Two plus two equals four.") was built on what was heard.
- **CPU latency is reported but not judged.** It took about 6 s from the end of speech to the first audio (STT 1.2 s, LLM to first TTS input 2.4 s, TTS first audio 1.5 s). The client's own measurement matched the server's `e2e` figure to within 5 ms.

## Point it at another endpoint

```bash
python -m turnlab run --url ws://HOST:8765/v1/realtime --label my-stack --stack "what is under test"
```

For hosted Realtime endpoints, `--api-key-env OPENAI_API_KEY --transcription-model <model>` adds the bearer key and input transcription. The protocol is standard, but these flags have **not yet been exercised** against a hosted endpoint.

## Limitations (honest list)

- The default caller is a synthetic voice, and its prosody is cleaner than real speech, which makes end-of-turn detection *easier* in some ways and *harder* in others. Use real recordings before drawing conclusions.
- CPU runner latency is not representative of a GPU deployment, and slow stacks also change turn-taking behaviour (see above).
- Each sweep value runs once, and these systems are non-deterministic. Use `repeat:` for anything you want to quote.
- The harness uses WebSocket only; WebRTC transport isn't covered.
- The heard-history check assumes the client stops playback when the server reports `speech_started`, which is how the packaged clients behave.
- speech-to-speech is pinned to `main@4343cdd` (2026-12-01), because PyPI 1.1.0 does not yet support `conversation.item.retrieve`.

## Layout

```
scenarios.yaml               phrases, pause sweeps, budgets
turnlab/audio.py             caller voice (Kokoro or your recordings), trimming, composition
turnlab/client.py            Realtime client: open mic, recorder, simulated speaker, barge-in flow
turnlab/gates.py             verdict logic (pure functions, unit-tested)
turnlab/report.py            Markdown + JSON reports
scripts/start_agent.sh       HF speech-to-speech on CPU
tests/test_gates.py          gate logic against hand-built traces
.github/workflows/turn-gates.yml
```

The models and the speech-to-speech package keep their own licences.
