# Earthquake Intelligence – Comprehensive Project Brief

_Last updated: 2026-02-13 by Ricky_

This single document summarizes every critical detail from the planning/audit files so another agent (or human) can inherit the project without rereading multiple markdowns.

---

## 1. Mission Overview (from `earthquake_automation_plan.md`)

### Objectives
- Upgrade the legacy `simple-obspy` prototype into a production-grade automation pipeline that continuously monitors Bay Area seismicity and publishes Earthquake Insights–style reports.
- Showcase end-to-end automation (data ingest → waveform analysis → contextual research → narrative report → distribution) as a flagship OpenClaw case study.

### Reference Assets
- **Existing code:** `/Users/smazwadulalam/Desktop/Berkeley/simple-obspy` (ObsPy MCP server + helpers).
- **Target editorial format:** <https://earthquakeinsights.substack.com/s/rapid-earthquake-analysis>
- **Primary data feed:** USGS GeoJSON API filtered to the Bay Area bounding box (historically 37.588–37.642°N, -122.412–-122.344°W, but plan suggests expanding to a broader Bay Area region).

### System Architecture
1. **Watcher Service:** Polls USGS API every ~5 minutes, deduplicates events, persists to SQLite/Postgres.
2. **Waveform Processor:** Triggered for events above threshold (default M ≥ 2.5). Uses ObsPy to fetch nearby station data, generate waveform PNGs, compute PGA/PGV/frequency metrics.
3. **Contextual Research Worker:** Scrapes USGS detail pages, Earthquake Insights posts, etc., to gather tectonic summaries, exposure, history.
4. **Report Generator:** Markdown template mirroring Earthquake Insights. Uses LLM for narrative polish and exports Markdown/HTML/PDF/Docs.
5. **Distribution Layer:** Saves artifacts under `/Desktop/OpenClaw/reports/<event-id>/` and notifies via Telegram/email.

### Implementation Phases (P0–P5)
| Phase | Scope | Key Tasks | Deliverables |
| --- | --- | --- | --- |
| P0 | Environment audit, document existing simple-obspy behavior. | README updates, working virtualenv. |
| P1 | USGS watcher + DB. | `watcher.py`, `schema.sql`, tests. |
| P2 | Waveform processor. | `processor.py`, waveform assets, metrics JSON. |
| P3 | Research + narrative (LLM). | `research_pipeline.py`, prompt templates, sample summaries. |
| P4 | Report builder & distribution. | `report_builder.py`, template, sample outputs. |
| P5 | Hardening/demo prep. | Ops checklist, demo dataset, Loom walkthrough. |

Immediate next steps back then: confirm business requirements with Weiqiang, run `simple-obspy` tests, scaffold new repo, start P0 tasks.

---

## 2. Detailed Implementation Specs (from `implementation_plan.md`)

### Phase P1 – Watcher + SQLite
- Replace JSON state with SQLite (`schema.sql`). Table columns: event meta (id, time, lat/lon, depth, magnitude, mag type, place, url), status enum (`new|processing|done|error`), timestamps, raw JSON.
- CLI commands: `init-db`, `poll-once`, `poll` (loop), `backfill --days N --chunk-days`. Accepts bounding box, magnitude thresholds, explicit start/end, etc.
- Logging via Python `logging`. Use `aiohttp` for async requests.
- `db.py` helper exposes `init_db`, `get_connection`, `upsert_event`, `get_events_by_status`, `update_event_status`, `get_latest_event_time`.

### Phase P2 – Waveform Processor
- `processor.py`: integrates ObsPy functions from `simple-obspy`. For each queued event: locate nearby stations, fetch waveforms, export MSEED/station.xml, quickplot PNG, metrics JSON (PGA/PGV/dominant freq), summary manifest.
- CLI options: status filter, event-id, station radius/limit, channel mask, pre/post window, output dir, provider.
- Workflow: mark event `processing`, attempt downloads, mark `done` if at least `min_stations` succeed, else `error`.

### Phase P3 – Research + Narrative
- `research_pipeline.py`: fetch USGS detail feed, tectonic summaries (HTML scraped via BeautifulSoup), nearest city inference, comparable events from USGS FDSN API (radius/time window). Output `data/research/<event-id>/research_context.json` with fields: `nearest_city`, `recent_activity`, `shaking` (MMI, alert, tsunami, felt), `references`, `tectonic_summary`.
- `report_generator.py`: loads DB event + waveform summary + research context, then builds narrative using OpenAI (default `gpt-4.1-mini`) or Anthropic; fallback text if API missing. Template stored under `templates/report_template.md`; outputs Markdown + HTML inside `reports/<event-id>/`.

### Phase P4 – Report Builder & Distribution
- `report_builder.py`: Markdown → styled HTML via shared template logic, optional PDF via WeasyPrint; saves `report.md`, `report.html`, `report.pdf`.
- `run_pipeline.py`: orchestrates watcher poll, waveform processor, research refresh, report generation, report builder. Accepts toggles for backfill, event-specific runs, skipping poll or builder, forcing LLM modes, etc.
- `requirements.txt` adds `jinja2`, `markdown`, `weasyprint`, `beautifulsoup4`, `anthropic`, `openai` (plus ObsPy stack + aiohttp + pandas + python-dotenv).

### Supporting Items
- `README.md` documents project structure, quickstart, CLI usage for watcher/processor/research/report/report-builder/run_pipeline.
- `.env.example` (mentioned in plan) should define `DB_PATH`, API keys, etc. (Check repo if created.)

### Verification Plan (from implementation_plan)
1. **Watcher tests:** pytest for schema creation, event insertion, dedup, CLI backfill.
2. **Processor tests:** mock FDSN calls, verify waveform download, metrics output.
3. **End-to-end smoke:** `python run_pipeline.py --poll-once --limit 1`; inspect `reports/` outputs.
4. **Manual checks:** inspect SQLite DB, waveform PNGs, HTML/PDF quality vs Earthquake Insights reference.

### Open Questions Raised
- Should the bounding box expand beyond the tiny San Bruno/Daly City region? (Plan suggests yes.)
- Is default M ≥ 2.5 acceptable? Need confirmation.
- Distribution targets (Notion, Google Doc, Telegram) need final decision.
- Are API keys (OpenAI/Anthropic) available and stable? (prompt caching now enabled.)

---

## 3. Strategic Context (from `openclaw_strategy.md`)

### “OpenClaw Pivot” Narrative
- Instead of applying for jobs, demonstrate value by automating the job’s output using OpenClaw.
- Phases: Master OpenClaw (10 days), automate lost/desired job tasks (days 11–20), run the automation (“ghost run”), pitch results directly to decision-makers/CEOs (day 30) with subject “I automated [Role] – Here is the work.”

### Weiqiang Email (embedded at bottom)
- Acknowledges prior ObsPy MCP demo, requests expansion to automated earthquake reporting.
- Provides two resource links: USGS map query + Earthquake Insights rapid analysis archive.
- Goals: monitoring, ObsPy data collection, “deep research,” high-quality EI-style reports.
- Wants to schedule a meeting Tuesday or Thursday afternoons next week (no date given but keep in mind).

---

## 4. README / Repo Structure Highlights

```
earthquake-intel/
├── README.md                       # updated quickstart + CLI docs
├── requirements.txt                # dependencies
├── schema.sql / db.py              # SQLite toolbox
├── watcher.py / processor.py
├── research_pipeline.py / report_generator.py
├── report_builder.py / run_pipeline.py
├── templates/                      # Markdown + CSS templates
├── data/                           # sqlite db + waveform cache (gitignored)
├── reports/                        # generated markdown/html/pdf (gitignored)
├── learningUsingExample/           # Earthquake Insights reference HTML/PDFs
├── *.md plans: automation_plan, implementation_plan, openclaw_strategy, simple_obspy_audit
```

### Quickstart / CLI Commands
- **Setup:** `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt && cp .env.example .env` (if .env example exists) then set `DB_PATH`.
- **Watcher:** `python watcher.py init-db`, `poll-once`, `poll --interval 600`, `backfill --days 365` (supports bbox/mag/time overrides).
- **Processor:** `python processor.py --pending`, `--status error`, `--event-id <id>`, `--limit 3`, `--max-stations 2`, etc.
- **Research:** `python research_pipeline.py --status done --limit 10` or per event.
- **Report generator:** `python report_generator.py --event-id <id> [--no-llm | --llm-provider anthropic]`.
- **Report builder:** `python report_builder.py --event-id <id> [--skip-pdf]`.
- **Pipeline:** `python run_pipeline.py [--backfill 30] [--event-id <id> --force-report --no-llm] [--skip-builder]`.
- **Local preview:** `cd reports && python -m http.server 8000` to browse HTML outputs.

---

## 5. Dependencies (from `requirements.txt`)
```
obspy==1.4.2
fastmcp==2.14.5
aiohttp==3.13.3
pandas==3.0.0
requests==2.32.5
python-dotenv==1.2.1
jinja2==3.1.4
markdown==3.6
weasyprint==62.3
beautifulsoup4==4.12.3
anthropic==0.39.0
openai==1.51.0
```
- Ensure system packages required by WeasyPrint (Cairo, Pango, etc.) are installed.
- `fastmcp` needed only if referencing the original MCP server; not critical for watcher pipeline but listed.

---

## 6. Legacy Repo Audit (from `simple_obspy_audit.md`)

### Environment Findings
- Repo: `/Users/smazwadulalam/Desktop/Berkeley/simple-obspy`.
- Missing `.venv`; requirements only `obspy`, `fastmcp`. Need to recreate venv and reinstall.
- `claude_desktop_config.json` expects interpreter at `.venv/bin/python` (missing).
- Existing `obspy_downloads/` directories empty (no waveform artifacts stored yet).

### Code Review
- `server.py` exposes 7 MCP tools (diagnostics, event finder, waveforms, distance calculations, etc.). Uses `_download_waveforms_impl` helper; logs via prints; lacks structured logging and tests.
- `auto_download_study` limited to global M≥7 search—needs tailoring for Bay Area.
- No automation, no queueing; purely manual tool invocation.

### Gaps vs New Goals
| Requirement | simple-obspy status | Gap |
| --- | --- | --- |
| Continuous USGS monitoring | ❌ manual queries only | Need watcher + persistence |
| Auto-triggered ObsPy waveform fetch per event | ⚠️ manual `auto_download_study` | Need queue integration, station selection |
| Deep research + narrative reports | ❌ | Need research worker + LLM generator |
| Report storage/distribution | ❌ | Need file outputs + push channels |
| Observability/logging/tests | ⚠️ minimal | Need structured logging, retries, tests |

### Recommended Actions (completed/ongoing)
1. Document environment setup instructions (venv + requirements) in README. ✅
2. Smoke test `server.py` after reinstall (pending).
3. Scaffold new project folder (`earthquake-intel`). ✅
4. Use audit log for ongoing status updates.

### Open Questions (from audit)
- Confirm event magnitude/radius thresholds with stakeholders.
- Determine storage/delivery preferences for reports (local vs cloud vs Notion).
- Availability of research tool credentials (Brave Search, SerpAPI, etc.).

---

## 7. Current Status Snapshot (as of 2026-02-13)
- Reinstalled assistant with prompt caching (OpenAI `cacheRetention="long"`; caching static files like SOUL/USER).
- `watcher.py`, `db.py`, `processor.py`, `research_pipeline.py`, `report_generator.py` implemented.
- `report_builder.py` and `run_pipeline.py` added; README updated accordingly.
- Earthquake Insights sample HTML/PDFs stored in `learningUsingExample/` for stylistic reference.
- Next tasks: run `run_pipeline.py` dry-run, compare report output to EI samples, refine template/prompt, ensure Telegram progress updates.

---

## 8. Handoff Notes for Future Agents
- **Env:** Use Python 3.11+ (matching local interpreter), `python3 -m venv .venv`, `pip install -r requirements.txt`.
- **DB path:** default `data/earthquakes.db`; override via `.env` or CLI flags.
- **API keys:** `.env` should define `OPENAI_API_KEY` (or `ANTHROPIC_API_KEY`). Prompt caching already configured in `~/.openclaw/openclaw.json`.
- **Templates:** adjust `templates/report_template.md` + CSS to mimic Earthquake Insights references in `learningUsingExample/`.
- **Distribution:** `run_pipeline.py` currently writes to local disk; integrate Telegram/Email when ready.
- **Meeting context:** Stakeholder Weiqiang expects progress and scheduled sync next Tue/Thu afternoon.
- **Testing:** add pytest coverage per implementation plan once code stabilizes.

---

_This brief should be updated whenever major tasks complete or new specs emerge so successors can rely on a single source._
