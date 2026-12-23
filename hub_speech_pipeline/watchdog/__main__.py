"""Run the hub: watch the inbox and transcribe chunks as they become ready.

    python -m hub_speech_pipeline.watchdog --model base --serial <adb serial> [--until-idle]

Outputs go to ``<outputs>/whisperx-<model>-<compute_type>/`` (per-session folders, state.json,
run summaries). The inbox is only read. The phone/PC clock offset is measured over adb at start
(and every ``--clock-refresh-min`` minutes while running) for the latency correction.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

_DATA = Path(r"D:\SLIIT\Research\03 - My Component\03 - Source Code and Implementation")
DEFAULT_INBOX = _DATA / "c1_inbox"
DEFAULT_OUTPUTS = _DATA / "c1_outputs"


class ClockUnavailable(RuntimeError):
    """The phone could not be reached over adb at start-up."""


class ClockTracker:
    """Latest phone - PC offset from adb; None when no phone is given.

    The first measurement must succeed (:class:`ClockUnavailable` otherwise). If adb drops later,
    the last offset stays in use, the failure is logged and counted, and the next refresh tries
    again: losing adb must never stop a live session.
    """

    def __init__(self, serial: str | None, refresh_s: float, log):
        self.serial, self.refresh_s, self.log = serial, refresh_s, log
        self.measurements: list[dict] = []
        self.failures: list[dict] = []
        self._last = 0.0
        if serial:
            self.measure()

    def measure(self) -> None:
        from hub_speech_pipeline.tools.verify_session import measure_clock

        try:
            m = measure_clock(self.serial, samples=30)
        except (OSError, RuntimeError, ValueError) as e:
            if not self.measurements:
                raise ClockUnavailable(f"cannot reach the phone {self.serial} over adb ({e}); "
                                       "check 'adb devices', or leave out --serial") from e
            self._last = time.monotonic()
            self.failures.append({"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                                  "error": str(e)})
            self.log(f"[clock] WARNING: measurement failed ({e}); keeping the last offset "
                     f"{self.measurements[-1]['offset_ms']:.2f} ms")
            return
        self.measurements.append(m)
        self._last = time.monotonic()
        self.log(f"[clock] phone - PC offset {m['offset_ms']:.2f} ms +/- {m['uncertainty_ms']:.2f} ms "
                 f"(tightest round trip {m['best_rtt_ms']:.1f} ms, {m['samples']} samples)")

    def __call__(self) -> dict | None:
        if not self.serial:
            return None
        if time.monotonic() - self._last > self.refresh_s:
            self.measure()
        return self.measurements[-1]


def build_post(args, engine, outputs: Path, log, monitor=None, hardware=None):
    """The structured-output processor (diarization + NER + C1->C2 record + delivery)."""
    from hub_speech_pipeline.delivery.handoff import Delivery
    from hub_speech_pipeline.ner.statistical import make_tagger
    from hub_speech_pipeline.structured.processor import SessionProcessor

    diarizer = None
    if not args.no_diarization:
        from hub_speech_pipeline.diarization.engine import PyannoteDiarizer

        diarizer = PyannoteDiarizer(threads=args.threads, device=args.torch_device)
        log(f"[diarization] {diarizer.info['diarization_model']} loaded on {args.torch_device} "
            f"in {diarizer.load_s:.1f} s")
    gliner_kw = {"model_dir": args.gliner_model, "device": args.torch_device}
    tagger = make_tagger(args.ner, **(gliner_kw if args.ner.startswith("gliner") else {}))
    limits = {k: v for k, v in (("min_speakers", args.min_speakers), ("max_speakers", args.max_speakers)) if v}
    return SessionProcessor(tagger, Delivery(outputs, args.c2_inbox, log=log), diarizer=diarizer,
                            load_audio=engine.load_audio, asr_info=engine.info, speaker_limits=limits, log=log,
                            monitor=monitor, hardware=hardware)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default="base", choices=["base", "small"])
    parser.add_argument("--compute-type", help="default: int8 on CPU, float16 on GPU")
    parser.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"],
                        help="auto: GPU when one is usable, else CPU; cuda: fail if there is no GPU")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--inbox", type=Path, default=DEFAULT_INBOX)
    parser.add_argument("--outputs", type=Path, default=DEFAULT_OUTPUTS)
    parser.add_argument("--serial", help="adb serial of the phone, for the clock offset")
    parser.add_argument("--clock-refresh-min", type=float, default=10)
    parser.add_argument("--interval-ms", type=float, default=200)
    parser.add_argument("--until-idle", action="store_true", help="exit once every session is complete")
    parser.add_argument("--exit-after-sessions", type=int, metavar="N",
                        help="live mode: exit after N sessions that were not complete at start have completed")
    parser.add_argument("--max-minutes", type=float, help="exit after this many minutes in any case")
    parser.add_argument("--session", action="append", help="only these session IDs")
    parser.add_argument("--structured", action="store_true",
                        help="after each session: diarize, NER, build the C1->C2 record and deliver it")
    parser.add_argument("--no-diarization", action="store_true", help="baseline: every word Speaker 1")
    parser.add_argument("--ner", default="rules", choices=["rules", "spacy", "gliner", "gliner+rules"])
    parser.add_argument("--gliner-model", type=Path, help="local GLiNER model folder (with --ner gliner)")
    parser.add_argument("--c2-inbox", type=Path, help="folder Component 2 reads transcripts from")
    parser.add_argument("--min-speakers", type=int)
    parser.add_argument("--max-speakers", type=int)
    args = parser.parse_args(argv)

    # Offline first, before anything imports whisperx / huggingface_hub / pyannote.
    from hub_speech_pipeline.common.offline import blocked_attempts, enforce_offline

    offline_env = enforce_offline()
    from hub_speech_pipeline.asr.engine import WhisperXEngine
    from hub_speech_pipeline.asr.models import ModelMissingError
    from hub_speech_pipeline.common.device import DeviceUnavailable, default_compute_type, resolve_device
    from hub_speech_pipeline.common.resources import ResourceMonitor, hardware_info
    from hub_speech_pipeline.watchdog.watchdog import Watchdog

    try:
        asr_device = resolve_device(args.device, "ctranslate2")
        args.torch_device = resolve_device(args.device, "torch")
    except DeviceUnavailable as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 4
    args.compute_type = args.compute_type or default_compute_type(asr_device)
    hardware = hardware_info()

    log = lambda message: print(f"{dt.datetime.now().strftime('%H:%M:%S.%f')[:-3]} {message}", flush=True)  # noqa: E731
    outputs = args.outputs / f"whisperx-{args.model}-{args.compute_type}"
    started = dt.datetime.now().astimezone()
    try:
        engine = WhisperXEngine(args.model, args.compute_type, "en", args.threads, args.batch_size, asr_device)
    except ModelMissingError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 3
    gpus = ", ".join(g["name"] for g in hardware["gpus"]) or "none"
    log(f"[hw] {hardware['cpu']} ({hardware['cpu_logical_cores']} threads), {hardware['ram_total_gb']} GB RAM, "
        f"GPU: {gpus}; ASR on {asr_device}, diarization/NER on {args.torch_device}")
    log(f"[asr] WhisperX {args.model} ({args.compute_type}, {asr_device}, {args.threads} threads) and the "
        f"English aligner loaded in {engine.load_s:.1f} s")
    try:
        clock = ClockTracker(args.serial, args.clock_refresh_min * 60, log)
    except ClockUnavailable as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 5
    monitor = ResourceMonitor().start()
    post = build_post(args, engine, outputs, log, monitor, hardware) if args.structured else None
    watchdog = Watchdog(args.inbox, outputs, engine, clock=clock, log=log,
                        sessions=set(args.session) if args.session else None, post=post, monitor=monitor)
    log(f"[watchdog] polling {args.inbox} every {args.interval_ms:.0f} ms -> {outputs}")
    already = watchdog.completed_sessions()
    deadline = time.monotonic() + args.max_minutes * 60 if args.max_minutes else None

    def stop() -> bool:
        if deadline is not None and time.monotonic() > deadline:
            log("[watchdog] --max-minutes reached")
            return True
        return (args.exit_after_sessions is not None
                and len(watchdog.completed_sessions() - already) >= args.exit_after_sessions)

    try:
        watchdog.run(args.interval_ms / 1000, until_idle=args.until_idle, stop=stop)
    except KeyboardInterrupt:
        log("[watchdog] stopped")
    monitor.stop()
    if args.serial:
        clock.measure()  # a closing measurement shows the drift over the run
    summary = {
        "started": started.isoformat(timespec="seconds"),
        "finished": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "model": engine.info,
        "model_load_s": round(engine.load_s, 2),
        "offline_env": offline_env,
        "network_attempts_blocked": blocked_attempts(),
        "hardware": hardware,
        "resources": {"run": monitor.summary()} | monitor.stage_summaries(),
        "clock_measurements": clock.measurements,
        "clock_failures": clock.failures,
        "chunks_processed": watchdog.processed_count,
        "incomplete_sessions": watchdog.incomplete_sessions(),
    }
    outputs.mkdir(parents=True, exist_ok=True)
    path = outputs / f"run_{started.strftime('%Y%m%dT%H%M%S')}.json"
    path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    log(f"[watchdog] {watchdog.processed_count} chunks processed; network attempts blocked: "
        f"{len(summary['network_attempts_blocked'])}; summary {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
