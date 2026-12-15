# Syncora

A simplified aftermarket spare-parts planning platform (inventory, dealer retail and pricing) with an AI technical-support layer, built as a portfolio project.

> **Disclaimer:** Syncora is a fictional company. This project is inspired by the aftermarket service-parts domain and is **not affiliated with, endorsed by, or connected to any real company**. All names, parts, prices and data are invented.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
python scripts/setup_db.py      # builds db/syncora.db from data/seed
pytest                          # runs the key tests
```

## Project status

Built phase by phase. A full README with screenshots comes in the final phase.

- [x] Phase 1 - Data model and seed data
- [x] Phase 2 - Inventory planning (forecast, safety stock, multi-echelon suggested orders)  
  Run: `python -m syncora.inventory`
- [x] Phase 3 - Retail dealer view (reorders, stock-out risk, dead stock, nearby-dealer lookup)  
  Run: `python -m syncora.retail`
- [x] Phase 4 - Pricing (FX conversion, margin rules, competitor cap, ERP price export)  
  Run: `python -m syncora.pricing`
- [x] Phase 5 - Nightly jobs (SAP file import + validation, planning, pricing, ERP export) with job_runs, app_logs and error codes  
  Run: `python -m syncora.jobs`
- [x] Phase 6 - Failure scenarios (inject / reset six realistic incidents)  
  Run: `python scripts/scenario.py list | inject <1-6> | reset <1-6|all>`
- [x] Phase 7 - Support tickets (P1-P4, SLA clocks with pause, status flow, a customer ticket per scenario)  
  Run: `python -m syncora.tickets` or `python -m syncora.tickets TCK-1002`
- [x] Phase 8 - AI investigation: 4 agents (triage, investigator with read-only tools, RCA, resolver);
  a human approves, then plain Python applies the fix, re-runs the jobs and verifies - or writes an engineering bug report  
  Needs `OPENAI_API_KEY` in `.env` (copy `.env.example`). Run:
  `python scripts/investigate.py run TCK-1004`, then `approve <n> --by "Your Name"` or `reject <n> --by "Your Name" --reason "..."`
- [x] Phase 9 - Auto-documentation when a fix is approved: RCA report (`docs/rca/`), a runbook per kind of problem
  created or updated with each recurrence (`docs/runbooks/`), and a KB article so the next investigation finds it  
  Re-write the documents for an approved investigation: `python -m syncora.knowledge <investigation number>`
- [x] Phase 10 - Streamlit app: Dashboard, Inventory, Retail, Price, Logs and jobs, Break things,
  Tickets (live SLA clocks, AI investigation with every agent step, approve / reject) and Knowledge base  
  Run: `streamlit run app.py`
