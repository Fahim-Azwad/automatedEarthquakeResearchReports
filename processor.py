#!/usr/bin/env python3
"""Waveform processor that enriches earthquake events with ObsPy artifacts."""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from obspy import Stream, UTCDateTime
from obspy.clients.fdsn import Client
from obspy.geodetics import gps2dist_azimuth, kilometers2degrees

from db import (
    DATA_DIR,
    DEFAULT_DB_PATH,
    get_connection,
    get_events_by_status,
    update_event_status,
)

logger = logging.getLogger("earthquake.processor")

WAVEFORM_ROOT = DATA_DIR / "waveforms"
DEFAULT_PROVIDER = os.getenv("FDSN_PROVIDER", "IRIS")


# ---------------------------------------------------------------------------
# CLI + Logging
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="Path to SQLite DB")
    parser.add_argument("--event-id", help="Process a single event ID")
    parser.add_argument("--status", default="new", help="Only process events with this status (default: new)")
    parser.add_argument("--limit", type=int, default=3, help="Max number of events to process (when --event-id not set)")
    parser.add_argument("--radius-deg", type=float, default=1.5, help="Max station search radius in degrees")
    parser.add_argument("--max-stations", type=int, default=2, help="Number of stations per event")
    parser.add_argument("--min-stations", type=int, default=1, help="Minimum successful stations required to mark event done")
    parser.add_argument("--channel", default="BH?", help="Channel mask (e.g., BH?, HHZ)")
    parser.add_argument("--location", default="*", help="FDSN location code")
    parser.add_argument("--pre-seconds", type=int, default=120, help="Seconds before origin to include in waveform window")
    parser.add_argument("--post-seconds", type=int, default=1200, help="Seconds after origin to include")
    parser.add_argument("--output-dir", default=str(WAVEFORM_ROOT), help="Root directory for waveform assets")
    parser.add_argument("--fdsn-provider", default=DEFAULT_PROVIDER, help="FDSN data source (IRIS, USGS, etc.)")
    parser.add_argument("--pending", action="store_true", help="Process events with status='new' (legacy flag)")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args()


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


# ---------------------------------------------------------------------------
# Station and waveform helpers
# ---------------------------------------------------------------------------

def get_client(provider: str) -> Client:
    logger.debug("Initializing FDSN client for provider=%s", provider)
    return Client(provider)


def find_candidate_stations(
    client: Client,
    latitude: float,
    longitude: float,
    radius_deg: float,
    channel: str,
    max_results: int,
) -> List[Dict[str, Any]]:
    inventory = client.get_stations(
        latitude=latitude,
        longitude=longitude,
        maxradius=radius_deg,
        channel=channel,
        level="station",
    )
    stations: List[Dict[str, Any]] = []
    for network in inventory:
        for station in network:
            dist_m, azimuth, back_azimuth = gps2dist_azimuth(
                latitude,
                longitude,
                station.latitude,
                station.longitude,
            )
            stations.append(
                {
                    "network": network.code,
                    "station": station.code,
                    "latitude": float(station.latitude),
                    "longitude": float(station.longitude),
                    "elevation_m": float(station.elevation or 0.0),
                    "distance_km": dist_m / 1000.0,
                    "distance_deg": kilometers2degrees(dist_m / 1000.0),
                    "azimuth": azimuth,
                    "back_azimuth": back_azimuth,
                }
            )
    stations.sort(key=lambda s: s["distance_km"])
    return stations[:max_results]


def ensure_event_dir(root: Path, event_id: str) -> Path:
    event_dir = root / event_id
    event_dir.mkdir(parents=True, exist_ok=True)
    return event_dir


def save_station_metadata(station_dir: Path, data: Dict[str, Any]) -> None:
    (station_dir / "station.json").write_text(json.dumps(data, indent=2))


def save_event_metadata(event_dir: Path, row: Dict[str, Any]) -> None:
    payload = {
        "event_id": row["event_id"],
        "time_utc": row["time_utc"],
        "latitude": row["latitude"],
        "longitude": row["longitude"],
        "depth_km": row["depth_km"],
        "magnitude": row["magnitude"],
        "mag_type": row["mag_type"],
        "place": row["place"],
        "url": row["url"],
    }
    (event_dir / "event.json").write_text(json.dumps(payload, indent=2))
    if row.get("raw_json"):
        (event_dir / "usgs_raw.json").write_text(row["raw_json"])


def download_station_waveforms(
    client: Client,
    event: Dict[str, Any],
    station: Dict[str, Any],
    args: argparse.Namespace,
    station_dir: Path,
) -> Dict[str, Any]:
    t0 = UTCDateTime(event["time_utc"])
    network = station["network"]
    sta = station["station"]

    stream = client.get_waveforms(
        network,
        sta,
        args.location,
        args.channel,
        t0 - args.pre_seconds,
        t0 + args.post_seconds,
    )
    if len(stream) == 0:
        raise RuntimeError("No waveform data returned")
    stream.merge(fill_value="interpolate")
    stream.detrend("demean")

    station_dir.mkdir(parents=True, exist_ok=True)
    mseed_path = station_dir / "waveforms.mseed"
    stream.write(str(mseed_path), format="MSEED")

    # Station metadata (response)
    stationxml_path = None
    try:
        inv = client.get_stations(
            network=network,
            station=sta,
            location=args.location,
            channel=args.channel,
            level="response",
        )
        stationxml_path = station_dir / "station.xml"
        inv.write(str(stationxml_path), format="STATIONXML")
    except Exception as exc:  # pragma: no cover - not critical
        logger.debug("Station metadata fetch failed for %s.%s: %s", network, sta, exc)

    quickplot_path = None
    try:
        quickplot_path = station_dir / "quickplot.png"
        stream.plot(outfile=str(quickplot_path))
    except Exception as exc:  # pragma: no cover - plotting can fail in headless envs
        logger.debug("Plot generation failed for %s.%s: %s", network, sta, exc)
        quickplot_path = None

    metrics = compute_stream_metrics(stream)
    (station_dir / "metrics.json").write_text(json.dumps(metrics, indent=2))

    save_station_metadata(
        station_dir,
        {
            **station,
            "channel": args.channel,
            "location": args.location,
            "pre_seconds": args.pre_seconds,
            "post_seconds": args.post_seconds,
        },
    )

    return {
        "network": network,
        "station": sta,
        "distance_km": station["distance_km"],
        "distance_deg": station["distance_deg"],
        "waveforms_mseed": str(mseed_path),
        "station_xml": str(stationxml_path) if stationxml_path else None,
        "quickplot_png": str(quickplot_path) if quickplot_path else None,
        "metrics": metrics,
        "files": list_files(station_dir),
    }


def compute_stream_metrics(stream: Stream) -> Dict[str, Any]:
    traces: List[Dict[str, Any]] = []
    overall_pga = 0.0
    overall_pgv = 0.0
    dominant_freqs: List[float] = []

    for trace in stream:
        stats = trace.stats
        data = trace.data.astype(float)
        if data.size == 0:
            continue
        sample_rate = float(stats.sampling_rate)
        pga = float(np.max(np.abs(data)))
        velocity = np.cumsum(data) / sample_rate
        pgv = float(np.max(np.abs(velocity)))
        dom_freq = dominant_frequency_hz(data, sample_rate)

        overall_pga = max(overall_pga, pga)
        overall_pgv = max(overall_pgv, pgv)
        if dom_freq:
            dominant_freqs.append(dom_freq)

        trace_id = getattr(
            stats,
            "id",
            ".".join(
                str(getattr(stats, key, "")) or "?"
                for key in ("network", "station", "location", "channel")
            ),
        )
        traces.append(
            {
                "id": trace_id,
                "starttime": str(stats.starttime),
                "endtime": str(stats.endtime),
                "sampling_rate": sample_rate,
                "npts": int(stats.npts),
                "pga": pga,
                "pgv": pgv,
                "dominant_frequency_hz": dom_freq,
            }
        )

    dom_avg = float(np.mean(dominant_freqs)) if dominant_freqs else None
    return {
        "trace_count": len(traces),
        "pga_max": overall_pga,
        "pgv_max": overall_pgv,
        "dominant_frequency_avg": dom_avg,
        "traces": traces,
    }


def dominant_frequency_hz(data: np.ndarray, sample_rate: float) -> Optional[float]:
    if data.size < 4:
        return None
    window = np.hanning(data.size)
    spectrum = np.fft.rfft(data * window)
    freqs = np.fft.rfftfreq(data.size, d=1.0 / sample_rate)
    magnitude = np.abs(spectrum)
    if magnitude.size < 2:
        return None
    idx = int(np.argmax(magnitude[1:])) + 1
    return float(freqs[idx]) if idx < freqs.size else None


def list_files(path: Path) -> List[Dict[str, Any]]:
    manifests = []
    for file in sorted(path.glob("*")):
        if file.is_file():
            manifests.append({"name": file.name, "bytes": file.stat().st_size})
    return manifests


# ---------------------------------------------------------------------------
# Event processing
# ---------------------------------------------------------------------------

def load_events(conn, args: argparse.Namespace) -> List[Dict[str, Any]]:
    if args.event_id:
        cur = conn.execute("SELECT * FROM events WHERE event_id = ?", (args.event_id,))
        row = cur.fetchone()
        return [dict(row)] if row else []
    if args.pending or args.status:
        rows = get_events_by_status(conn, args.status, limit=args.limit)
        return [dict(row) for row in rows]
    return []


def process_event(
    client: Client,
    event: Dict[str, Any],
    args: argparse.Namespace,
    root: Path,
) -> Tuple[bool, Dict[str, Any]]:
    event_id = event["event_id"]
    logger.info("Processing event %s (M%.1f @ %s)", event_id, event.get("magnitude"), event.get("place"))
    event_dir = ensure_event_dir(root, event_id)
    save_event_metadata(event_dir, event)

    stations = find_candidate_stations(
        client,
        float(event["latitude"]),
        float(event["longitude"]),
        args.radius_deg,
        args.channel,
        max_results=max(1, args.max_stations * 2),
    )
    if not stations:
        raise RuntimeError("No stations available within configured radius")

    successes: List[Dict[str, Any]] = []
    errors: List[str] = []

    for station in stations:
        if len(successes) >= args.max_stations:
            break
        station_dir = event_dir / f"{station['network']}_{station['station']}"
        try:
            result = download_station_waveforms(client, event, station, args, station_dir)
            successes.append(result)
        except Exception as exc:
            logger.warning(
                "Station %s.%s failed for event %s: %s",
                station["network"],
                station["station"],
                event_id,
                exc,
            )
            errors.append(f"{station['network']}.{station['station']}: {exc}")

    summary = {
        "event_id": event_id,
        "event_dir": str(event_dir),
        "stations_requested": len(stations),
        "stations_processed": len(successes),
        "stations_failed": len(errors),
        "station_results": successes,
        "errors": errors,
    }
    (event_dir / "summary.json").write_text(json.dumps(summary, indent=2))

    ok = len(successes) >= args.min_stations
    return ok, summary


def run(args: argparse.Namespace) -> None:
    root = Path(args.output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    with get_connection(args.db_path) as conn:
        events = load_events(conn, args)
        if not events:
            logger.info("No events to process")
            return
        client = get_client(args.fdsn_provider)
        for event in events:
            event_id = event["event_id"]
            try:
                update_event_status(conn, event_id, "processing")
                conn.commit()
                ok, summary = process_event(client, event, args, root)
                new_status = "done" if ok else "error"
                update_event_status(conn, event_id, new_status)
                conn.commit()
                logger.info(
                    "Event %s complete | status=%s stations=%d", event_id, new_status, summary["stations_processed"]
                )
            except Exception as exc:
                logger.exception("Event %s failed: %s", event_id, exc)
                update_event_status(conn, event_id, "error")
                conn.commit()


# ---------------------------------------------------------------------------


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)
    if not args.event_id:
        args.pending = True
        if not args.status:
            args.status = "new"
    run(args)


if __name__ == "__main__":
    main()
