#!/usr/bin/env python3
"""Post-process generated Markdown reports into HTML + PDF artifacts."""
from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Dict, Optional

from markdown import markdown  # fallback if report_generator import fails

try:  # Prefer shared renderer from report_generator for consistent styling
    from report_generator import build_html
except Exception:  # pragma: no cover - fallback if import fails
    build_html = None  # type: ignore

try:
    from weasyprint import HTML  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    HTML = None  # type: ignore

BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "reports"
LOGGER = logging.getLogger("earthquake.report_builder")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-id", required=True, help="USGS event ID (report directory name)")
    parser.add_argument("--reports-dir", default=str(REPORTS_DIR), help="Root folder containing generated reports")
    parser.add_argument("--markdown", help="Path to markdown file (defaults to reports/<event-id>/report.md)")
    parser.add_argument("--html", help="Override HTML output path")
    parser.add_argument("--pdf", help="Override PDF output path")
    parser.add_argument("--skip-pdf", action="store_true", help="Skip PDF generation even if WeasyPrint is installed")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return parser.parse_args()


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def resolve_paths(args: argparse.Namespace) -> Dict[str, Path]:
    reports_root = Path(args.reports_dir).expanduser().resolve()
    event_dir = reports_root / args.event_id
    md_path = Path(args.markdown).expanduser().resolve() if args.markdown else event_dir / "report.md"
    if not md_path.exists():
        raise FileNotFoundError(f"Markdown report not found at {md_path}")
    html_path = Path(args.html).expanduser().resolve() if args.html else event_dir / "report.html"
    pdf_path = Path(args.pdf).expanduser().resolve() if args.pdf else event_dir / "report.pdf"
    event_dir.mkdir(parents=True, exist_ok=True)
    return {"event_dir": event_dir, "markdown": md_path, "html": html_path, "pdf": pdf_path}


def render_html(markdown_text: str) -> str:
    if callable(build_html):
        return build_html(markdown_text)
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


def write_html(html_text: str, path: Path) -> None:
    path.write_text(html_text)
    LOGGER.info("HTML written to %s", path)


def write_pdf(html_text: str, pdf_path: Path, base_dir: Path) -> Optional[Path]:
    if HTML is None:
        LOGGER.warning("WeasyPrint not installed; skipping PDF generation")
        return None
    HTML(string=html_text, base_url=str(base_dir)).write_pdf(str(pdf_path))
    LOGGER.info("PDF written to %s", pdf_path)
    return pdf_path


def main() -> None:
    args = parse_args()
    setup_logging(args.verbose)
    paths = resolve_paths(args)
    markdown_text = paths["markdown"].read_text()
    html_text = render_html(markdown_text)
    write_html(html_text, paths["html"])
    if not args.skip_pdf:
        write_pdf(html_text, paths["pdf"], paths["event_dir"])
    LOGGER.info("Report builder complete for %s", args.event_id)


if __name__ == "__main__":
    main()
