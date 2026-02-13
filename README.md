# Earthquake Intelligence Automation

Sandbox project to monitor Bay Area seismicity via the USGS GeoJSON API, fetch ObsPy waveforms, enrich context, and generate Earthquake Insights–style reports.

## Structure
```
earthquake-intel/
├── README.md
├── requirements.txt
├── .env.example
├── schema.sql
├── db.py
├── watcher.py          # USGS polling + SQLite persistence + CLI
├── processor.py        # ObsPy waveform processor + metrics
├── research_pipeline.py# Context gathering (USGS detail, history)
├── report_generator.py # Earthquake Insights–style Markdown/HTML
├── templates/          # Markdown + CSS templates for reports
├── implementation_plan.md
├── earthquake_automation_plan.md
├── openclaw_strategy.md
├── simple_obspy_audit.md
├── data/               # sqlite db + waveform cache (gitignored)
├── reports/            # generated markdown/pdf outputs (gitignored)
└── .venv/              # isolated env
```

## Quickstart
```bash
cd ~/Desktop/OpenClaw/earthquake-intel
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # optional, but recommended
echo "DB_PATH=data/earthquakes.db" >> .env
```

### Watcher CLI
```
python watcher.py init-db                     # create the SQLite DB
python watcher.py poll-once                   # fetch latest events once
python watcher.py poll --interval 600         # continuous polling every 10 minutes
python watcher.py backfill --days 365         # historical load (chunks of 7 days)

# Common options
--db-path data/earthquakes.db                 # custom DB location
--min-magnitude 2.5                           # change magnitude threshold
--bbox 36.5 38.8 -123.4 -120.9                # default Bay Area bbox (override as needed)
--start 2026-02-01T00:00:00Z --end ...        # explicit time window
--verbose                                     # debug logging
```

Using `poll` will loop forever (useful for daemon/cron). `poll-once` is ideal for cron jobs or manual testing. The watcher automatically de-dupes using the SQLite database and keeps track of previously ingested events based on `MAX(time_utc)`.

### Waveform Processor CLI (Phase P2)
```
python processor.py --pending                 # process all NEW events
python processor.py --status error            # retry failed events
python processor.py --event-id <usgs_id>      # process single event
python processor.py --limit 3                 # cap number of events
python processor.py --max-stations 2          # limit stations per event

# Common options
--radius-deg 1.5                              # how far to search for stations
--channel BH?                                 # station channel mask
--pre-seconds 120 --post-seconds 1200         # waveform window relative to origin
--output-dir data/waveforms                   # override waveform cache path
--fdsn-provider IRIS                          # change FDSN source
```
The processor reads `status='new'` events from the database, marks them `processing`, and saves ObsPy artifacts + metrics per station under `data/waveforms/<event_id>/`. Successful runs flip the status to `done`; otherwise the event is marked `error` for follow-up.

### Research Pipeline CLI (Phase P3a)
```
python research_pipeline.py --status done --limit 10  # build research_context.json for processed events
python research_pipeline.py --event-id nc12345678      # single event
--recent-days 365 --recent-radius 2.0                  # comparable-event window
```
Outputs live under `data/research/<event_id>/research_context.json` and include tectonic summaries (when USGS publishes them), nearest-city lookups, and recent regional seismicity for contextual bullets.

### Report Generator CLI (Phase P3b)
```
python report_generator.py --event-id nc12345678
python report_generator.py --event-id nc12345678 --no-llm          # deterministic fallback copy
python report_generator.py --event-id nc12345678 --llm-provider anthropic
python report_generator.py --event-id nc12345678 --template report_template.md
```
This step blends DB metadata, waveform summaries, research context, and LLM (OpenAI by default) copy to produce Earthquake Insights–style Markdown + HTML in `reports/<event_id>/`. The template mirrors the Substack layout (headline, dek, key facts, waveform table, comparable events, analyst notes) so the final HTML can be dropped straight into the publishing surface.

### Report Builder CLI (Phase P4a)
```
python report_builder.py --event-id nc12345678
python report_builder.py --event-id nc12345678 --skip-pdf            # HTML only
python report_builder.py --event-id nc12345678 --reports-dir /tmp/foo
```
`report_builder.py` converts the Markdown output from `report_generator.py` into a styled HTML page and (if WeasyPrint is installed) a PDF suitable for sharing. The script reuses the same template styles to ensure visual parity between HTML previews, PDFs, and any downstream CMS import.

### Pipeline Orchestrator CLI (Phase P4b)
```
python run_pipeline.py                                 # poll → process → research → report newest events
python run_pipeline.py --backfill 30                   # backfill history before running the latest events
python run_pipeline.py --event-id nc12345678 --force-report --no-llm
python run_pipeline.py --skip-builder                  # skip PDF stage
```
`run_pipeline.py` stitches together watcher polling, waveform processing, research context, report generation, and report post-processing. Use it for one-shot demos or cron-style automation: it pulls fresh events (unless `--skip-poll`), processes waveforms, refreshes research, generates Markdown/HTML, and then calls `report_builder.py` for final artifacts.

### Local Preview (Static Site)
To view generated reports in a browser, serve the `reports/` folder locally:
```
cd ~/Desktop/OpenClaw/earthquake-intel/reports
python -m http.server 8000
```
Then open <http://localhost:8000/> and click into the desired `report.html`.

### Next Steps
1. Expand waveform coverage (additional stations/providers) so more events return quickplots + metrics.
2. Add PDF/WeasyPrint export + Telegram delivery stubs (Phase P4).
3. Harden the orchestration via `run_pipeline.py` for one-shot end-to-end runs + cron usage.

See `implementation_plan.md` for detailed phase breakdown.
