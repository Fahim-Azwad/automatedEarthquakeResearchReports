#!/usr/bin/env python3
"""End-to-end orchestrator for the earthquake intelligence pipeline."""
from __future__ import annotations

import argparse
import logging
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Sequence

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
REPORTS_DIR = BASE_DIR / "reports"
DEFAULT_DB_PATH = DATA_DIR / "earthquakes.db"
LOGGER = logging.getLogger("earthquake.pipeline")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="SQLite database path")
    parser.add_argument("--event-id", help="Process a specific event only (skips watcher poll unless --force-poll)")
    parser.add_argument("--backfill", type=int, default=0, help="Backfill window (days) before polling")
    parser.add_argument("--skip-poll", action="store_true", help="Skip watcher poll step")
    parser.add_argument("--force-poll", action="store_true", help="Run poll even when --event-id is provided")
    parser.add_argument("--processor-limit", type=int, default=5, help="Max events to process per run")
    parser.add_argument("--processor-radius", type=float, default=1.5, help="Station search radius in degrees")
    parser.add_argument("--processor-max-stations", type=int, default=2, help="Stations per event")
    parser.add_argument("--research-limit", type=int, default=10, help="Max events to refresh research for")
    parser.add_argument("--report-limit", type=int, default=5, help="Max events to generate reports for")
    parser.add_argument("--llm-provider", choices=["openai", "anthropic", "none"], default="openai", help="Provider for narrative generation")
    parser.add_argument("--openai-model", default="gpt-4.1-mini", help="OpenAI model name (when provider=openai)")
    parser.add_argument("--no-llm", action="store_true", help="Disable LLM copy generation (fallback narrative)")
    parser.add_argument("--skip-builder", action="store_true", help="Skip PDF builder step")
    parser.add_argument("--force-report", action="store_true", help="Regenerate reports even if files exist")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args()


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def run_subprocess(cmd: Sequence[str]) -> None:
    LOGGER.debug("Running: %s", " ".join(cmd))
    subprocess.run(cmd, cwd=str(BASE_DIR), check=True)


def maybe_backfill(args: argparse.Namespace) -> None:
    if args.backfill <= 0:
        return
    LOGGER.info("Backfilling %s days of events", args.backfill)
    cmd = [sys.executable, "watcher.py", "backfill", "--days", str(args.backfill), "--db-path", args.db_path]
    run_subprocess(cmd)


def maybe_poll(args: argparse.Namespace) -> None:
    if args.skip_poll:
        LOGGER.info("Watcher poll step skipped via --skip-poll")
        return
    if args.event_id and not args.force_poll:
        LOGGER.info("Watcher poll skipped (event-specific run)")
        return
    LOGGER.info("Polling USGS feed once for new events")
    cmd = [sys.executable, "watcher.py", "poll-once", "--db-path", args.db_path]
    run_subprocess(cmd)


def run_processor(args: argparse.Namespace) -> None:
    LOGGER.info("Running waveform processor")
    cmd = [
        sys.executable,
        "processor.py",
        "--db-path",
        args.db_path,
        "--status",
        "new",
        "--limit",
        str(args.processor_limit),
        "--radius-deg",
        str(args.processor_radius),
        "--max-stations",
        str(args.processor_max_stations),
    ]
    run_subprocess(cmd)


def run_research(args: argparse.Namespace) -> None:
    LOGGER.info("Refreshing research context for completed events")
    cmd = [
        sys.executable,
        "research_pipeline.py",
        "--db-path",
        args.db_path,
        "--status",
        "done",
        "--limit",
        str(args.research_limit),
    ]
    run_subprocess(cmd)


def select_report_events(args: argparse.Namespace) -> List[str]:
    if args.event_id:
        return [args.event_id]
    with sqlite3.connect(args.db_path) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT event_id FROM events WHERE status = 'done' ORDER BY time_utc DESC LIMIT ?",
            (args.report_limit,),
        )
        candidates = [row["event_id"] for row in cur.fetchall()]
    events: List[str] = []
    for event_id in candidates:
        if args.force_report:
            events.append(event_id)
            continue
        report_md = REPORTS_DIR / event_id / "report.md"
        if not report_md.exists():
            events.append(event_id)
    return events


def run_report_generation(event_id: str, args: argparse.Namespace) -> None:
    LOGGER.info("Generating narrative + markdown for %s", event_id)
    cmd = [
        sys.executable,
        "report_generator.py",
        "--db-path",
        args.db_path,
        "--event-id",
        event_id,
        "--llm-provider",
        args.llm_provider,
        "--openai-model",
        args.openai_model,
    ]
    if args.no_llm:
        cmd.append("--no-llm")
    run_subprocess(cmd)


def run_report_builder(event_id: str) -> None:
    LOGGER.info("Rendering HTML/PDF for %s", event_id)
    cmd = [
        sys.executable,
        "report_builder.py",
        "--event-id",
        event_id,
    ]
    run_subprocess(cmd)


def pipeline(args: argparse.Namespace) -> None:
    maybe_backfill(args)
    maybe_poll(args)
    run_processor(args)
    run_research(args)

    events = select_report_events(args)
    if not events:
        LOGGER.info("No events require report generation")
        return

    for event_id in events:
        run_report_generation(event_id, args)
        if not args.skip_builder:
            run_report_builder(event_id)
    LOGGER.info("Pipeline complete for %d event(s)", len(events))


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    pipeline(args)


if __name__ == "__main__":
    main()
