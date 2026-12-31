# Tarnfield Commercial Insurance — AI Underwriting Intake & Triage Workbench (v1)

Internal take-home underwriting intake & triage workbench for **Tarnfield Commercial Insurance** (fictional US commercial property & GL insurer). Built with **Python 3.12, FastAPI, SQLAlchemy 2.x + psycopg (v3), Alembic, Jinja2 + vanilla JS (zero build step), Neon Postgres, Neon Auth, and Google Gemini (`GEMINI_MODEL`, default `gemini-3.5-flash-lite`)**.

> **Precedence:** Where `CORRECTIONS.md` and `docs/PRD_v1.pdf` disagree, **`CORRECTIONS.md` wins**.

## Simulated Parts in v1
- **Broker sending:** Logged in `broker_communications` (`OUTBOUND_SIMULATED` / `REMINDER_SIMULATED`), never emailed externally.
- **Policy system:** Stub table (`policy_system_records`), written only after a human G4 decision exists in `audit_records` and Gate G5 is approved.
- **Outbound email:** Outbox-only (`EMAIL_ENABLED=false` in every environment; Render Free blocks SMTP ports 25, 465, 587). Every call to `send_email()` writes both an `outbox` row and an in-app `notifications` row in one DB transaction.

## Quick Start (Local)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # fill in env vars locally; never commit .env or .env.local

alembic upgrade head
python -m app.seed 2>/dev/null || python -c "from app.database import get_session_factory; from app.seed import seed_initial_data; seed_initial_data(get_session_factory()())"
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Generate the 10 fictional evaluation cases (`eval_set/` + `manifest.json`) and run the evaluation once per file:
```bash
python scripts/generate_eval_set.py
python scripts/run_eval.py
```

Run tests:
```bash
pytest -v
```

## Environment Variables (Never Commit Secrets)
See [`.env.example`](.env.example):
- `DATABASE_URL` / `DATABASE_URL_UNPOOLED` — any `postgresql://` or `postgres://` prefix is automatically converted to `postgresql+psycopg://` in code.
- `GEMINI_API_KEY`, `GEMINI_MODEL` (default `gemini-3.5-flash-lite`), `DAILY_LLM_CALL_LIMIT` (default `500`).
- `NEON_AUTH_BASE_URL`, `NEON_AUTH_JWKS_URL`.
- `APP_SESSION_SECRET`, `CRON_TOKEN`, `APP_BASE_URL`, `COOKIE_SECURE`.
- `EMAIL_ENABLED=false` (kept false in v1).

## Key Architecture & Assumptions / Defaults
- **Approval Gates (G0–G5):** All 6 explicit gates enforced sequentially and recorded in `gate_approvals`; optimistic concurrency `version` column on `submissions` and `batch_runs` returns HTTP `409` on stale updates.
- **Round-Robin Open-File Cap:** `8` (`< 8` open files eligible; saturated-pool fallback picks fewest open files, oldest `last_assigned_at`).
- **Batch G0 Overrides:** Enforce the exact same authority-tier check as single assignment and log every override in `audit_events`.
- **Prompt Injection & Appetite Engine:** Appetite rules (`v1.0`) run strictly in Python (`app/domain/rules.py`). Source documents are treated strictly as untrusted data. Business class + citation are shown at G1 for confirmation.
- **Citations & Discrepancies:** Verbatim citation check (whitespace-normalised); non-matches marked `UNVERIFIED_CITATION`. Open discrepancies block leaving `EXTRACTION_REVIEW`; resolutions require a note and are logged to `audit_events`.
- **Decline Rule Mapping:** Each decline reason code must match a stored `OUTSIDE_APPETITE` rule result or `CLOSED_INCOMPLETE` status (`DECLINE_REASON_REQUIRED_RULES`).
- **Canonical Field Names:** `earliest_year_built` and `claims_json` everywhere in DB and code.
- **Escalation:** Escalating from `READY_FOR_DECISION` changes the assignee, increments `escalation_level`, and writes a `stage_history` row (not a status self-transition).
- **Working Days:** 10-day broker SLA excludes weekends **and US federal holidays** (2025–2028 observed list in `app/domain/constants.py`).
- **Notifications:** Bell icon + unread count polled every 30s (vanilla JS, no websockets), `/notifications` (all/unread, mark one/all read), Admin `/admin/outbox` view.
- **Render Deploy:** Auto-deploy OFF on Render; deploy manually from `main` after tests pass.
- **Start Command (Render):** `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`
- **Cold Start:** "Waking up" overlay + `/waking` page + `.github/workflows/warmup.yml` pinging `/health` every 10 min on 1–2 Jan.

## Demo Roles & Authentication
Primary auth is **Neon Auth** (REST + JWKS EdDSA verification, 15-min cache). Seeded fictional accounts in `app_users`:
- `maya.assistant@tarnfield.example` (`ASSISTANT`)
- `jordan.uw@tarnfield.example` (`UNDERWRITER`, round-robin pool)
- `priya.uw@tarnfield.example` (`UNDERWRITER`, round-robin pool)
- `alex.senior@tarnfield.example` (`SENIOR_UNDERWRITER`, round-robin pool)
- `elena.cuo@tarnfield.example` (`CUO`, round-robin pool)
- `sam.compliance@tarnfield.example` (`COMPLIANCE`, read-only)
- `dana.admin@tarnfield.example` (`ADMIN`)

Passwords are managed in Neon Auth (never committed to Git).