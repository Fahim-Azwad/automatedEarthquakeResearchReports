#!/usr/bin/env python3
"""USGS watcher with SQLite persistence and CLI helpers."""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
from typing import Any, Dict, Iterable, List, Optional, Tuple

import aiohttp
from aiohttp import ClientResponseError
from dotenv import load_dotenv

from db import (
    DEFAULT_DB_PATH,
    get_connection,
    get_latest_event_time,
    init_db,
    upsert_event,
)

load_dotenv()

# Default bbox now covers the broader Bay Area (roughly Monterey Bay through Santa Rosa)
BBOX_DEFAULT = (36.5, 38.8, -123.4, -120.9)
USGS_SEARCH = "https://earthquake.usgs.gov/fdsnws/event/1/query"
POLL_SECONDS = 300
LOGGER_NAME = "earthquake.watcher"

logger = logging.getLogger(LOGGER_NAME)


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init-db", "poll", "poll-once", "backfill"], help="Action to run")
    parser.add_argument("--db-path", dest="db_path", default=str(DEFAULT_DB_PATH), help="Path to SQLite DB (default: data/earthquakes.db)")
    parser.add_argument("--min-magnitude", dest="min_magnitude", type=float, default=2.5, help="Minimum magnitude to ingest")
    parser.add_argument("--bbox", nargs=4, type=float, metavar=("MINLAT", "MAXLAT", "MINLON", "MAXLON"), default=BBOX_DEFAULT, help="Latitude/longitude bounds")
    parser.add_argument("--limit", type=int, default=200, help="Max events per query (<=200)")
    parser.add_argument("--lookback-days", type=int, default=7, help="Default lookback window when no DB data exists")
    parser.add_argument("--start", dest="start_time", help="Override ISO8601 start time (UTC)")
    parser.add_argument("--end", dest="end_time", help="Override ISO8601 end time (UTC)")
    parser.add_argument("--interval", type=int, default=POLL_SECONDS, help="Polling interval seconds for 'poll'")
    parser.add_argument("--days", type=int, default=30, help="Backfill window in days for 'backfill'")
    parser.add_argument("--chunk-days", type=int, default=7, help="Chunk size in days when backfilling")
    parser.add_argument("--throttle", type=float, default=1.0, help="Seconds to sleep between backfill chunks")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args()


def ensure_db(db_path: str) -> None:
    init_db(db_path)


def to_datetime(value: Optional[str]) -> Optional[dt.datetime]:
    if not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt_obj = dt.datetime.fromisoformat(value)
    if dt_obj.tzinfo is None:
        dt_obj = dt_obj.replace(tzinfo=dt.timezone.utc)
    return dt_obj.astimezone(dt.timezone.utc)


def fmt_param_time(dt_obj: dt.datetime) -> str:
    return dt_obj.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def build_params(
    bbox: Iterable[float],
    start: dt.datetime,
    end: dt.datetime,
    min_magnitude: float,
    limit: int,
) -> Dict[str, Any]:
    minlat, maxlat, minlon, maxlon = bbox
    return {
        "format": "geojson",
        "orderby": "time",
        "limit": min(limit, 200),
        "minmagnitude": min_magnitude,
        "starttime": fmt_param_time(start),
        "endtime": fmt_param_time(end),
        "minlatitude": minlat,
        "maxlatitude": maxlat,
        "minlongitude": minlon,
        "maxlongitude": maxlon,
    }


def normalize_event(feature: Dict[str, Any]) -> Dict[str, Any]:
    props = feature.get("properties", {})
    geometry = feature.get("geometry", {})
    coords = geometry.get("coordinates", [None, None, None])
    time_ms = props.get("time")
    if time_ms is None:
        raise ValueError("Missing event time")
    time_iso = dt.datetime.fromtimestamp(time_ms / 1000, tz=dt.timezone.utc).isoformat()
    return {
        "event_id": feature.get("id"),
        "time_utc": time_iso,
        "latitude": coords[1],
        "longitude": coords[0],
        "depth_km": coords[2],
        "magnitude": props.get("mag"),
        "mag_type": props.get("magType"),
        "place": props.get("place"),
        "url": props.get("url"),
        "status": "new",
        "raw_json": json.dumps(feature),
    }


async def fetch_events(params: Dict[str, Any]) -> List[Dict[str, Any]]:
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(USGS_SEARCH, params=params, timeout=30) as resp:
                resp.raise_for_status()
                data = await resp.json()
        except ClientResponseError as err:
            logger.error("USGS request failed: %s", err)
            raise
    return data.get("features", [])


def compute_window(
    conn,
    args: argparse.Namespace,
    now: Optional[dt.datetime] = None,
) -> Tuple[dt.datetime, dt.datetime]:
    now = now or dt.datetime.now(dt.timezone.utc)
    start = to_datetime(args.start_time)
    end = to_datetime(args.end_time) or now
    if not start:
        latest = get_latest_event_time(conn)
        if latest:
            start = to_datetime(latest) - dt.timedelta(minutes=1)
    if not start:
        start = now - dt.timedelta(days=args.lookback_days)
    if start >= end:
        raise ValueError("Start time must be before end time")
    return start, end


async def ingest_window(conn, args: argparse.Namespace, start: dt.datetime, end: dt.datetime) -> int:
    params = build_params(args.bbox, start, end, args.min_magnitude, args.limit)
    logger.debug("Querying USGS with params: %s", params)
    features = await fetch_events(params)
    if not features:
        logger.info("No events returned for %s to %s", start.isoformat(), end.isoformat())
        return 0
    inserted = 0
    updated = 0
    for feature in sorted(features, key=lambda f: f.get("properties", {}).get("time", 0)):
        event = normalize_event(feature)
        result = upsert_event(conn, event)
        if result == "inserted":
            inserted += 1
        else:
            updated += 1
    conn.commit()
    logger.info(
        "Ingested window %s → %s | inserted=%d updated=%d",
        start.isoformat(),
        end.isoformat(),
        inserted,
        updated,
    )
    return inserted


async def handle_poll_once(args: argparse.Namespace) -> None:
    with get_connection(args.db_path) as conn:
        start, end = compute_window(conn, args)
        await ingest_window(conn, args, start, end)


async def handle_poll(args: argparse.Namespace) -> None:
    logger.info("Starting poller loop (interval=%ss)", args.interval)
    while True:
        try:
            await handle_poll_once(args)
        except Exception as exc:  # pragma: no cover
            logger.exception("Poll iteration failed: %s", exc)
        await asyncio.sleep(args.interval)


async def handle_backfill(args: argparse.Namespace) -> None:
    total_inserted = 0
    now = dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(days=args.days)
    chunk = dt.timedelta(days=max(1, args.chunk_days))
    with get_connection(args.db_path) as conn:
        while start < now:
            window_end = min(start + chunk, now)
            inserted = await ingest_window(conn, args, start, window_end)
            total_inserted += inserted
            start = window_end
            if start < now:
                await asyncio.sleep(args.throttle)
    logger.info("Backfill complete. Total new events inserted: %d", total_inserted)


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)
    if args.command == "init-db":
        ensure_db(args.db_path)
        logger.info("Initialized database at %s", args.db_path)
        return
    if args.command == "poll":
        asyncio.run(handle_poll(args))
    elif args.command == "poll-once":
        asyncio.run(handle_poll_once(args))
    elif args.command == "backfill":
        asyncio.run(handle_backfill(args))
    else:  # pragma: no cover
        raise SystemExit(f"Unknown command {args.command}")


if __name__ == "__main__":
    main()
