#!/usr/bin/env python3
"""Gather contextual research for processed earthquake events."""
from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timedelta, timezone
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

import requests
from bs4 import BeautifulSoup

from db import (
    DATA_DIR,
    DEFAULT_DB_PATH,
    get_connection,
    get_events_by_status,
)

logger = logging.getLogger("earthquake.research")
RESEARCH_ROOT = DATA_DIR / "research"
USGS_EVENT_DETAIL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/detail/{event_id}.geojson"
USGS_QUERY = "https://earthquake.usgs.gov/fdsnws/event/1/query"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="Path to SQLite DB")
    parser.add_argument("--event-id", help="Process a single event ID")
    parser.add_argument("--status", default="done", help="Event status to target (default: done)")
    parser.add_argument("--limit", type=int, default=5, help="Max events to process when --event-id not set")
    parser.add_argument("--recent-days", type=int, default=365, help="Window for comparable events (days)")
    parser.add_argument("--recent-radius", type=float, default=1.5, help="Radius (deg) for comparable events")
    parser.add_argument("--recent-limit", type=int, default=20, help="Max comparable events to store")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args()


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def load_events(conn, args: argparse.Namespace) -> List[Dict[str, Any]]:
    if args.event_id:
        cur = conn.execute("SELECT * FROM events WHERE event_id = ?", (args.event_id,))
        row = cur.fetchone()
        return [dict(row)] if row else []
    rows = get_events_by_status(conn, args.status, limit=args.limit)
    return [dict(row) for row in rows]


def fetch_event_detail(event_id: str) -> Optional[Dict[str, Any]]:
    url = USGS_EVENT_DETAIL.format(event_id=event_id)
    try:
        resp = requests.get(url, timeout=20)
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        logger.warning("USGS detail fetch failed for %s: %s", event_id, exc)
        return None


def extract_tectonic_summary(detail: Dict[str, Any]) -> Optional[str]:
    products = detail.get("properties", {}).get("products", {})
    summaries = products.get("tectonic-summary")
    if not summaries:
        return None
    contents = summaries[0].get("contents", {})
    html_url = contents.get("tectonic-summary.html", {}).get("url")
    if not html_url:
        return None
    try:
        resp = requests.get(html_url, timeout=20)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        return soup.get_text("\n", strip=True)
    except Exception as exc:
        logger.debug("Failed to download tectonic summary for %s: %s", detail.get("id"), exc)
        return None


def infer_nearest_city(place: Optional[str]) -> Optional[Dict[str, Any]]:
    if not place:
        return None
    match = re.match(r"(?P<distance>\\d+(?:\\.\\d+)?)\\s*km\\s+[A-Za-z]+\\s+of\\s+(?P<name>.+)", place)
    if match:
        try:
            distance = float(match.group("distance"))
        except ValueError:
            distance = None
        name = match.group("name").strip()
    else:
        distance = None
        name = place
    return {"name": name, "distance_km": distance, "population": None}


def haversine_km(lat1: Optional[float], lon1: Optional[float], lat2: Optional[float], lon2: Optional[float]) -> Optional[float]:
    if None in (lat1, lon1, lat2, lon2):
        return None
    lat1, lon1, lat2, lon2 = map(radians, (lat1, lon1, lat2, lon2))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    c = 2 * asin(min(1, sqrt(a)))
    return 6371.0 * c


def fetch_recent_activity(lat: float, lon: float, args: argparse.Namespace) -> List[Dict[str, Any]]:
    params = {
        "format": "geojson",
        "orderby": "time",
        "latitude": lat,
        "longitude": lon,
        "maxradius": args.recent_radius,
        "starttime": (datetime.now(timezone.utc) - timedelta(days=args.recent_days)).strftime("%Y-%m-%dT%H:%M:%S"),
        "endtime": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        "limit": args.recent_limit,
    }
    try:
        resp = requests.get(USGS_QUERY, params=params, timeout=20)
        resp.raise_for_status()
        features = resp.json().get("features", [])
    except Exception as exc:
        logger.debug("Recent activity query failed: %s", exc)
        return []
    out: List[Dict[str, Any]] = []
    lat_origin, lon_origin = lat, lon
    for feature in features:
        props = feature.get("properties", {})
        geom = feature.get("geometry", {})
        coords = geom.get("coordinates", [None, None, None])
        out.append(
            {
                "event_id": feature.get("id"),
                "time_utc": datetime.fromtimestamp(props.get("time", 0) / 1000, tz=timezone.utc).isoformat(),
                "magnitude": props.get("mag"),
                "place": props.get("place"),
                "latitude": coords[1],
                "longitude": coords[0],
                "distance_km": haversine_km(lat_origin, lon_origin, coords[1], coords[0]),
            }
        )
    return out


def build_context(event: Dict[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    detail = fetch_event_detail(event["event_id"])
    tectonic_summary = extract_tectonic_summary(detail) if detail else None
    nearest_city = infer_nearest_city(event.get("place"))
    recent_activity = fetch_recent_activity(event["latitude"], event["longitude"], args)
    props = detail.get("properties", {}) if detail else {}
    shaking = {
        "estimated_max_mmi": props.get("mmi"),
        "alert": props.get("alert"),
        "tsunami": props.get("tsunami"),
        "felt_reports": props.get("felt"),
    }
    references = [event.get("url")] if event.get("url") else []
    if props.get("url") and props.get("url") not in references:
        references.append(props["url"])
    if tectonic_summary:
        references.append("USGS tectonic summary")
    context = {
        "event_id": event["event_id"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "nearest_city": nearest_city,
        "recent_activity": recent_activity,
        "recent_window_days": args.recent_days,
        "shaking": shaking,
        "tectonic_summary": tectonic_summary,
        "references": references,
        "properties": {
            "detail": props.get("detail"),
            "products": list((props.get("products") or {}).keys()) if props else [],
        },
    }
    return context


def save_context(event_id: str, context: Dict[str, Any]) -> Path:
    out_dir = RESEARCH_ROOT / event_id
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "research_context.json"
    path.write_text(json.dumps(context, indent=2))
    return path


def run(args: argparse.Namespace) -> None:
    RESEARCH_ROOT.mkdir(parents=True, exist_ok=True)
    with get_connection(args.db_path) as conn:
        events = load_events(conn, args)
        if not events:
            logger.info("No events found for research step")
            return
        for event in events:
            logger.info("Building research context for %s", event["event_id"])
            context = build_context(event, args)
            path = save_context(event["event_id"], context)
            logger.info("Saved research context to %s", path)


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)
    run(args)


if __name__ == "__main__":
    main()
