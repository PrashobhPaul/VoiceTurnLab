"""VoiceTurnLab CLI.

    python -m turnlab run --url ws://127.0.0.1:8765/v1/realtime
    python -m turnlab synth            # pre-generate caller audio only
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import os
import sys
from pathlib import Path

import yaml

from .audio import CallerVoice, compose
from .client import ClientConfig, run_barge_in, run_scripted
from .gates import ERROR, EVALUATORS, FAIL
from .report import write_reports

ROOT = Path(__file__).resolve().parent.parent


def expand(scenarios: list[dict]) -> list[dict]:
    """One run per pause value / repeat, with a readable run_id."""
    runs = []
    for sc in scenarios:
        pauses = sc.get("pauses_ms") or [None]
        for pause in pauses:
            for n in range(int(sc.get("repeat", 1))):
                run = copy.deepcopy(sc)
                run["pause_ms"] = pause
                run["segments"] = [
                    {"pause_ms": pause} if seg.get("pause") == "{pause}" else seg for seg in sc["segments"]
                ]
                suffix = f"@{pause}ms" if pause is not None else ""
                suffix += f"#{n + 1}" if int(sc.get("repeat", 1)) > 1 else ""
                run["run_id"] = f"{sc['id']}{suffix}"
                runs.append(run)
    return runs


async def run_all(args: argparse.Namespace, spec: dict) -> int:
    caller = spec.get("caller", {})
    voice = CallerVoice(ROOT / ".cache" / "caller", caller.get("voice", "am_michael"),
                        caller.get("lang_code", "a"), float(caller.get("speed", 1.0)))
    session = spec.get("session", {})
    cfg = ClientConfig(
        url=args.url,
        api_key=os.environ.get(args.api_key_env) if args.api_key_env else None,
        instructions=session.get("instructions", ""),
        turn_detection_overrides=session.get("turn_detection_overrides") or {},
        input_transcription_model=args.transcription_model,
        settle_s=args.settle_s,
        response_timeout_s=args.response_timeout_s,
    )
    budgets = spec.get("budgets", {})
    runs = [r for r in expand(spec["scenarios"]) if not args.only or any(r["run_id"].startswith(o) for o in args.only)]

    verdicts, traces = [], {}
    for i, run in enumerate(runs, 1):
        print(f"[{i}/{len(runs)}] {run['run_id']} …", flush=True)
        try:
            utterance = compose(run["segments"], voice, ROOT)
            if run["gate"] == "barge_in":
                interruption = compose(run["interrupt"]["segments"], voice, ROOT)
                trace = await run_barge_in(cfg, utterance, interruption, run["interrupt"].get("after_played_ms", 2500))
            else:
                trace = await run_scripted(cfg, utterance)
        except Exception as exc:  # noqa: BLE001 - one broken run must not hide the others
            trace = {"error": f"{type(exc).__name__}: {exc}", "events": [], "audio": [], "markers": {}}
        verdict = EVALUATORS[run["gate"]](trace, run, budgets, args.enforce_latency)
        print(f"    {verdict['status']}  {verdict['metrics'].get('outcome', '')}  {' '.join(verdict['notes'])[:160]}",
              flush=True)
        verdicts.append(verdict)
        traces[run["run_id"]] = trace
        await asyncio.sleep(args.gap_s)  # let the server release the session slot

    meta = {"label": args.label, "url": args.url, "stack": args.stack or os.environ.get("TURNLAB_STACK", ""),
            "enforce_latency": args.enforce_latency, "scenarios_file": str(args.scenarios)}
    md = write_reports(Path(args.out), verdicts, traces, meta)
    print(f"\nReport: {md}")
    bad = [v for v in verdicts if v["status"] in (FAIL, ERROR)]
    return 1 if (args.strict and bad) else 0


def synth(spec: dict) -> None:
    caller = spec.get("caller", {})
    voice = CallerVoice(ROOT / ".cache" / "caller", caller.get("voice", "am_michael"),
                        caller.get("lang_code", "a"), float(caller.get("speed", 1.0)))
    for run in expand(spec["scenarios"]):
        segs = run["segments"] + run.get("interrupt", {}).get("segments", [])
        clip = compose(segs, voice, ROOT)
        print(f"{run['run_id']}: {clip.duration_ms / 1000:.1f}s")


def main() -> None:
    parser = argparse.ArgumentParser(prog="turnlab", description="Turn-taking gates for Realtime voice agents")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run the scenarios against an endpoint")
    run.add_argument("--url", default="ws://127.0.0.1:8765/v1/realtime")
    run.add_argument("--scenarios", type=Path, default=ROOT / "scenarios.yaml")
    run.add_argument("--out", default=str(ROOT / "results" / "latest"))
    run.add_argument("--only", nargs="*", help="run ids (prefix match), e.g. hesitation barge-in")
    run.add_argument("--label", default="local")
    run.add_argument("--stack", default="", help="free-text description of the model stack under test")
    run.add_argument("--enforce-latency", action="store_true", help="latency over budget fails a gate")
    run.add_argument("--strict", action="store_true", help="exit 1 if any gate FAILs or ERRORs")
    run.add_argument("--api-key-env", default=None, help="env var holding a bearer key (hosted endpoints)")
    run.add_argument("--transcription-model", default=None, help="input transcription model (hosted endpoints)")
    run.add_argument("--settle-s", type=float, default=3.0)
    run.add_argument("--response-timeout-s", type=float, default=150.0)
    run.add_argument("--gap-s", type=float, default=2.0)

    sub.add_parser("synth", help="pre-generate the caller audio").add_argument(
        "--scenarios", type=Path, default=ROOT / "scenarios.yaml")

    args = parser.parse_args()
    spec = yaml.safe_load(Path(args.scenarios).read_text())
    if args.cmd == "synth":
        synth(spec)
        return
    sys.exit(asyncio.run(run_all(args, spec)))


if __name__ == "__main__":
    main()
