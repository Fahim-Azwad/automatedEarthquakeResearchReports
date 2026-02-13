#!/usr/bin/env python3
"""Generate Earthquake Insights–style reports from event + research data."""
from __future__ import annotations

import argparse
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown import markdown

from db import DEFAULT_DB_PATH, get_connection

try:  # optional dependencies
    from openai import OpenAI
except Exception:  # pragma: no cover - openai optional at import
    OpenAI = None  # type: ignore

try:
    import anthropic
except Exception:  # pragma: no cover
    anthropic = None  # type: ignore

logger = logging.getLogger("earthquake.report")
TEMPLATE_DIR = Path(__file__).parent / "templates"
REPORTS_DIR = Path(__file__).parent / "reports"
WAVEFORM_DIR = Path(__file__).parent / "data" / "waveforms"
RESEARCH_DIR = Path(__file__).parent / "data" / "research"
DEFAULT_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")


@dataclass
class Narrative:
    headline: str
    dek: str
    what_happened: str
    why_it_matters: str
    local_impacts: str
    regional_context: str
    analyst_notes: str

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Narrative":
        return cls(
            headline=data.get("headline", "Earthquake update"),
            dek=data.get("dek", "Automated situation report"),
            what_happened=data.get("what_happened", ""),
            why_it_matters=data.get("why_it_matters", ""),
            local_impacts=data.get("local_impacts", ""),
            regional_context=data.get("regional_context", ""),
            analyst_notes=data.get("analyst_notes", ""),
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="Path to SQLite DB")
    parser.add_argument("--event-id", required=True, help="Event ID to report on")
    parser.add_argument("--template", default="report_template.md", help="Template filename inside templates/")
    parser.add_argument("--llm-provider", choices=["openai", "anthropic", "none"], default=os.getenv("LLM_PROVIDER", "openai"))
    parser.add_argument("--openai-model", default=DEFAULT_MODEL, help="OpenAI model (if provider=openai)")
    parser.add_argument("--no-llm", action="store_true", help="Disable LLM generation and use deterministic text")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args()


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def load_event(conn, event_id: str) -> Dict[str, Any]:
    cur = conn.execute("SELECT * FROM events WHERE event_id = ?", (event_id,))
    row = cur.fetchone()
    if not row:
        raise SystemExit(f"Event {event_id} not found in DB")
    return dict(row)


def load_waveform_summary(event_id: str) -> Dict[str, Any]:
    event_dir = WAVEFORM_DIR / event_id
    summary_path = event_dir / "summary.json"
    if not summary_path.exists():
        return {
            "event_dir": str(event_dir),
            "stations_processed": 0,
            "stations_requested": 0,
            "station_results": [],
        }
    return json.loads(summary_path.read_text())


def load_research_context(event_id: str) -> Dict[str, Any]:
    context_path = RESEARCH_DIR / event_id / "research_context.json"
    if context_path.exists():
        return json.loads(context_path.read_text())
    return {
        "nearest_city": None,
        "recent_activity": [],
        "recent_window_days": None,
        "shaking": None,
        "references": [],
    }


def generate_narrative(
    event: Dict[str, Any],
    waveform: Dict[str, Any],
    research: Dict[str, Any],
    provider: str,
    model: str,
    disabled: bool,
) -> Narrative:
    if disabled or provider == "none":
        return Narrative.from_dict(generate_fallback_narrative(event, waveform, research))
    if provider == "openai":
        return Narrative.from_dict(call_openai(event, waveform, research, model))
    if provider == "anthropic":
        return Narrative.from_dict(call_anthropic(event, waveform, research))
    return Narrative.from_dict(generate_fallback_narrative(event, waveform, research))


def call_openai(event, waveform, research, model: str) -> Dict[str, Any]:
    if OpenAI is None:
        logger.warning("openai package not available; using fallback narrative")
        return generate_fallback_narrative(event, waveform, research)
    client = OpenAI()
    prompt = build_prompt(event, waveform, research)
    try:
        response = client.responses.create(
            model=model,
            input=[
                {"role": "system", "content": "You are Judith & Kyle writing for Earthquake Insights. Respond in JSON."},
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
        )
        content = response.output[0].content[0].text  # type: ignore[attr-defined]
        return json.loads(content)
    except Exception as exc:
        logger.warning("OpenAI generation failed: %s", exc)
        return generate_fallback_narrative(event, waveform, research)


def call_anthropic(event, waveform, research) -> Dict[str, Any]:
    if anthropic is None:
        logger.warning("anthropic package not available; using fallback")
        return generate_fallback_narrative(event, waveform, research)
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        logger.warning("ANTHROPIC_API_KEY missing; fallback narrative")
        return generate_fallback_narrative(event, waveform, research)
    client = anthropic.Anthropic(api_key=api_key)
    prompt = build_prompt(event, waveform, research)
    try:
        resp = client.messages.create(
            model=os.getenv("ANTHROPIC_MODEL", "claude-3-5-sonnet-20241022"),
            max_tokens=1200,
            system="You write concise Earthquake Insights rapid-analysis posts. Respond with JSON only.",
            messages=[{"role": "user", "content": prompt}],
        )
        text = resp.content[0].text  # type: ignore[attr-defined]
        return json.loads(text)
    except Exception as exc:
        logger.warning("Anthropic generation failed: %s", exc)
        return generate_fallback_narrative(event, waveform, research)


def build_prompt(event: Dict[str, Any], waveform: Dict[str, Any], research: Dict[str, Any]) -> str:
    payload = {
        "event": {
            "id": event["event_id"],
            "time": event["time_utc"],
            "magnitude": event.get("magnitude"),
            "depth_km": event.get("depth_km"),
            "place": event.get("place"),
        },
        "waveform": waveform,
        "research": research,
    }
    instructions = (
        "Return JSON with keys: headline, dek, what_happened, why_it_matters, "
        "local_impacts, regional_context, analyst_notes. Keep the tone identical to "
        "Earthquake Insights rapid reports."
    )
    return instructions + "\n\nDATA:\n" + json.dumps(payload, indent=2)


def generate_fallback_narrative(event: Dict[str, Any], waveform: Dict[str, Any], research: Dict[str, Any]) -> Dict[str, Any]:
    place = event.get("place", "the region")
    mag = event.get("magnitude")
    mag_display = f"{mag:.1f}" if isinstance(mag, (int, float)) else "?"
    headline = f"M{mag_display} earthquake near {place}" if mag else f"Earthquake near {place}"
    return {
        "headline": headline,
        "dek": "Automated situation report based on USGS + ObsPy data",
        "what_happened": f"A magnitude {mag_display} event occurred at {event.get('time_utc')} UTC near {place}.",
        "why_it_matters": "Monitoring sequences like this helps benchmark the Bay Area pipeline before a larger rupture.",
        "local_impacts": "Ground shaking reports are being collected; no major damage has been confirmed yet.",
        "regional_context": research.get("tectonic_summary") or "The event occurred within an active fault system.",
        "analyst_notes": "Auto-generated fallback narrative. Rerun with LLM enabled for richer prose.",
    }


def render_report(template_name: str, context: Dict[str, Any]) -> str:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(disabled_extensions=(".md",)),
    )
    template = env.get_template(template_name)
    return template.render(**context)


def write_outputs(event_id: str, markdown_text: str, html_text: str) -> Dict[str, Path]:
    out_dir = REPORTS_DIR / event_id
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "report.md"
    html_path = out_dir / "report.html"
    md_path.write_text(markdown_text)
    html_path.write_text(html_text)
    return {"markdown": md_path, "html": html_path}


def build_html(markdown_text: str) -> str:
    body = markdown(markdown_text, extensions=["extra", "toc"])
    styles = """
    <style>
    body { font-family: 'Libre Baskerville', Georgia, serif; max-width: 760px; margin: auto; padding: 40px; color: #222; }
    h1 { font-size: 2.4rem; margin-bottom: 0.5rem; }
    h2 { margin-top: 2rem; }
    table { width: 100%; border-collapse: collapse; margin-top: 1rem; }
    th, td { border: 1px solid #ddd; padding: 8px; }
    em { color: #666; }
    .meta { color: #666; margin-bottom: 1rem; }
    </style>
    """
    return f"<html><head><meta charset='utf-8'>{styles}</head><body>{body}</body></html>"


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)
    with get_connection(args.db_path) as conn:
        event = load_event(conn, args.event_id)
    waveform = load_waveform_summary(args.event_id)
    research = load_research_context(args.event_id)
    narrative = generate_narrative(
        event,
        waveform,
        research,
        provider=args.llm_provider,
        model=args.openai_model,
        disabled=args.no_llm,
    )

    context = {
        "headline": narrative.headline,
        "dek": narrative.dek,
        "event": event,
        "waveform": waveform,
        "research": research,
        "sections": {
            "what_happened": narrative.what_happened,
            "why_it_matters": narrative.why_it_matters,
            "local_impacts": narrative.local_impacts,
            "regional_context": narrative.regional_context,
            "analyst_notes": narrative.analyst_notes,
        },
        "published_time": event.get("time_utc"),
        "hero_image": find_quickplot(waveform),
        "quickplot_path": find_quickplot(waveform),
    }
    markdown_text = render_report(args.template, context)
    html_text = build_html(markdown_text)
    paths = write_outputs(args.event_id, markdown_text, html_text)
    logger.info("Report written to %s and %s", paths["markdown"], paths["html"])


def find_quickplot(waveform: Dict[str, Any]) -> Optional[str]:
    for station in waveform.get("station_results", []):
        if station.get("quickplot_png"):
            return station["quickplot_png"]
    event_dir = waveform.get("event_dir")
    if event_dir:
        quickplot = Path(event_dir) / "quickplot.png"
        if quickplot.exists():
            return str(quickplot)
    return None


if __name__ == "__main__":
    main()
