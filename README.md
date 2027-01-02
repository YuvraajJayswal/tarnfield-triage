# Tarnfield Commercial Insurance — AI Underwriting Intake & Triage Workbench (v1)

An end-to-end commercial property and general liability underwriting intake & triage workbench for **Tarnfield Commercial Insurance**. Incoming broker emails are fetched from a shared inbox, classified by AI, parsed into structured source-backed submissions, validated against deterministic appetite and authority rules, routed to an Underwriting Assistant first, and passed to an Underwriter / Senior Underwriter / Chief Underwriting Officer (CUO) once complete.

- **Live App:** https://tarnfield-aevm.onrender.com
- **Health Check:** https://tarnfield-aevm.onrender.com/health
- **Stack:** Python 3.12 · FastAPI · SQLAlchemy 2.x (`psycopg` v3) · Alembic (`0003_app_settings`) · Jinja2 + vanilla CSS/JS (zero build step) · Neon Postgres · Neon Managed Better Auth · Google Gemini (`gemini-3.5-flash-lite`)

> **Precedence:** Where `CORRECTIONS.md` and `docs/PRD_v1.pdf` disagree, **`CORRECTIONS.md` wins**.

---

## 1. Live Data Snapshot

The hosted instance is populated via the real Gmail IMAP intake pipeline (`tarnfield.enquiry@gmail.com`) rather than hard-coded mock rows:

- **27 active team members:** `9` Underwriting Assistants · `14` Underwriters · `1` Senior Underwriter · `1` CUO · `1` Compliance Officer · `1` Operations Admin
- **48 fetched emails:** `41` tagged **Submission** · `7` tagged **Irrelevant**
- **37 submissions:** `32` Extraction Review · `2` Appetite Review · `1` Decided/Declined (`audit_records`) · `2` Extraction Failed (flagged honestly for retry or manual entry)
- **Active Appetite Guide:** `v1.1` (uploaded and parsed via AI directly in Settings; `v1.0` archived for audit history)
- **Evaluation Run:** `10/10` (`100%` field, appetite, routing, and discrepancy accuracy) — *Evaluation set authored by the team; not independent.*

---

## 2. Which User Is Which (Demo Roles & Access)

Public sign-up is disabled in Neon Auth. Passwords are managed securely outside Git (never committed to this repository).

| Name | Work Email | Role | Landing Page | In Rotation Pool | What This User Can Do |
|---|---|---|---|---|---|
| **Maya Patel** | `maya.patel@tarnfield.com` | **Underwriting Assistant** | `/my-queue` | No | Reviews assigned intake files, verifies extracted values/citations, resolves conflicts, sends/logs broker follow-ups when details are missing, and passes complete files to an underwriter. Cannot hand off incomplete files or make final quote/decline decisions. |
| **Jordan Brooks** | `jordan.brooks@tarnfield.com` | **Underwriter** | `/my-queue` | Yes | Handles standard submissions (up to `$10M` TIV). Confirms eligibility, follows up with brokers, records `QUOTE` / `DECLINE` / `REFER` decisions, writes policy record stub. |
| **Priya Nair** | `priya.nair@tarnfield.com` | **Underwriter** | `/my-queue` | Yes | Same Underwriter permissions as Jordan (included to demonstrate round-robin distribution). |
| **Alex Morales** | `alex.morales@tarnfield.com` | **Senior Underwriter** | `/my-queue` | Yes | Handles submissions `$10M`–`$50M` TIV and `REFER` cases. Can also reassign/hand off submissions. |
| **Elena Vance** | `elena.vance@tarnfield.com` | **Chief Underwriting Officer (CUO)** | `/dashboard` | Yes | Full leadership dashboard, Intake Inbox visibility, handles `> $50M` TIV and escalated referrals/exceptions, final decision authority. |
| **Sam Chen** | `sam.chen@tarnfield.com` | **Compliance** | `/dashboard` | No | Strictly **read-only** across `/dashboard`, submissions, `/audit` (filtering, seeded sampling, CSV export), and `/evaluation`. Cannot mutate state or decide files. |
| **Dana Whitfield** | `dana.whitfield@tarnfield.com` | **Operations Admin** | `/dashboard` | No | Full operational control: Intake Inbox sync & batch runs, SLA checks, **Settings** (workspace timezone, shared email integration, **AI Appetite Guide upload & versioning**, **Team management** for all 27 users), `/admin/outbox`, and `/audit`. |

*Note: There are 8 additional Underwriting Assistants and 12 additional Underwriters in `public.app_users` (27 total) to mirror a realistic team roster and exercise the round-robin rotation pool.*

---

## 3. Page-by-Page Guide

| Route | Who Can View | Purpose |
|---|---|---|
| `/login` | Public | Clean sign-in via Neon Auth (issues a 60-minute signed app session cookie; expired sessions redirect back with a clear banner). |
| `/my-queue` | All signed-in users (default for Assistants, UWs, Senior UW) | Shows **only** submissions assigned to the signed-in user, with status KPIs, filters, search, and sidebar open-count badge. |
| `/dashboard` | Admin, CUO, Compliance *(others redirect to `/my-queue`)* | Org-wide queue overview, authority tiers, stage counts, search, and submission table. |
| `/submissions/new` | Assistants, UWs, Senior UW, CUO, Admin | Manually upload a new broker submission pack (`.pdf` / `.xlsx`). |
| `/submissions/{id}` | All signed-in users *(actions RBAC-scoped)* | Full file workspace: chevron progress stepper, source documents, extracted fields with verbatim quotes, discrepancies, eligibility rules, conditional broker follow-up, handoff, decision form, policy stub, and full activity/communication history. |
| `/inbox` *(alias `/admin`)* | Admin, CUO *(Senior UW on `/admin`)* | Shared-inbox emails fetched from Gmail IMAP, AI tags (`Submission` / `Irrelevant`) with manual override, batch run & approval controls, SLA check trigger, and workspace timezone note. |
| `/audit` | All signed-in users | Permanent read-only ledger of underwriting decisions with filters, deterministic seeded sampling, and CSV export. |
| `/evaluation` | All signed-in users | Benchmark accuracy metrics and per-case results (*Evaluation set authored by the team; not independent*). |
| `/notifications` | All signed-in users | In-app notification center (unread badge polled every 30s). |
| `/admin/outbox` | Admin | Inspects logged outbound system notifications (outbox-only in v1). |
| `/settings` | All signed-in users *(Admin sees extra sections)* | **All users:** edit own full name, connect own **Google / Outlook** email for broker follow-ups. **Admin only:** workspace timezone, shared inbox IMAP integration, **Appetite guide** (view active rules, version history, **AI document upload**, manual editor), and **Team management** (`#team`). |
| `/health` | Public | Returns `{"status":"ok","db":"ok","model":"gemini-3.5-flash-lite"}` (also pinged by GitHub Actions cold-start warm-up). |

*(Legacy routes `/team` and `/documents` also remain reachable directly for Admin/CUO, though team & appetite management now live inside `/settings`.)*

---

## 4. How to Test Every Flow (Reviewer Walkthrough)

### Flow A — Shared Inbox Sync & Email Triage (Admin)
1. Sign in as **Dana Whitfield** (`dana.whitfield@tarnfield.com`) → lands on `/dashboard`.
2. Open **Intake Inbox** (`/inbox`).
3. Review the fetched emails: **41** tagged `Submission`, **7** tagged `Irrelevant` (newsletters, invoices, out-of-office replies, resumes, photos).
4. Toggle any email's tag manually (`Submission` ↔ `Irrelevant`) — manual tags are audited and override AI.
5. Note timestamps display in the workspace timezone configured under `/settings` (currently `Asia/Kolkata`, shown once in the subtitle instead of repeating `GMT+5:30` on every row).
6. GitHub Actions automatically triggers `POST /api/cron/nightly-batch` **every 3 hours** (`0 */3 * * *`) to fetch new mail, classify, extract, and round-robin assign to Assistants.

### Flow B — Personal Email Connect & AI Appetite Guide Upload (Admin)
1. Open **Settings** (`/settings`).
2. **My email account** (visible to *every* role): pick **Google** or **Outlook**, confirm your sending address, and click **Connect email account**. Notice the shared inbox (`tarnfield.enquiry@gmail.com`) is shown as **auto-CC** for all broker follow-ups.
3. **Workspace timezone**: change timezone (e.g. `Asia/Kolkata` ↔ `America/New_York`) and verify timestamps update across `/inbox` and activity logs.
4. **Appetite guide** (`/settings#appetite`):
   - Inspect the active rule set (`v1.1`) and archived `v1.0` in **Version history**.
   - Click **Choose File** under **Upload appetite guide document**, upload a `.pdf`, `.md`, or `.txt` appetite guide, and click **Parse with AI & activate**. Gemini extracts states, business classes, year built, claim threshold, and authority limits, archives the prior version, and activates the new one immediately. *(If Gemini experiences a temporary spike, the endpoint shows a clear toast error and the manual editor under **Or edit rules manually** stays available.)*
5. **Team management** (`/settings#team`): add or edit any of the 27 users (name, email, designation, active status, round-robin pool membership).

### Flow C — Assistant Review, Conditional Broker Follow-Up & Handoff Guard
1. Sign in as **Maya Patel** (`maya.patel@tarnfield.com`) → lands directly on **`/my-queue`** (only her assigned files).
2. **Complete submission (e.g. `SUB-2027-0014` or `SUB-2027-0025`):**
   - Notice the **chevron progress stepper** tracks stage completion without cluttered numbering.
   - `SUB-2027-0025` has `$74.5M` TIV → automatically routed to **CUO** tier (`> $50M`).
   - Because all required fields are present, **no Broker follow-up card is shown** and **Pass to underwriter** is enabled.
3. **Incomplete submission (e.g. `SUB-2027-0005` — search or open from `/dashboard` as Admin/CUO):**
   - Required blocking field missing (`Year built`) → the **Broker follow-up** card appears automatically.
   - Subject is auto-tagged with **`[SUB-2027-0005]`**, and **`tarnfield.enquiry@gmail.com`** is shown as **auto-CC**.
   - Because Render Free blocks outbound SMTP, the card shows a clean **copy-paste block** (`From`, `To`, `Cc`, `Subject`, `Message`), **Copy subject / Copy email / Copy CC** buttons, a one-click **Open in Gmail / Outlook / mail app** link (pre-filling everything based on your `/settings#my-email` provider), and **Mark as sent & start follow-up**.
   - Scroll to **Pass to underwriter** → **disabled with an amber banner** for Assistants (also enforced server-side in `handoff_to_underwriter()`).
4. **Discrepancy case (e.g. `SUB-2027-0023`):** TIV mismatch flagged; cannot leave `EXTRACTION_REVIEW` until resolved with a written note (logged to `audit_events`).
5. **Extraction failure (e.g. `SUB-2027-0020` / `SUB-2027-0033`):** Fails loudly in `EXTRACTION_FAILED` with retry/manual-entry options rather than silently fabricating numbers.

### Flow D — Underwriting Decision, Escalation & Audit Log
1. Sign in as **Jordan Brooks** (`jordan.brooks@tarnfield.com`) or **Alex Morales** (`alex.morales@tarnfield.com`) or **Elena Vance** (`elena.vance@tarnfield.com`).
2. Confirm eligibility on a ready file, then record a **Decision** (`QUOTE`, `DECLINE`, or `REFER`).
   - Declines **must** carry a decline reason code matching a stored rule result (`OA-CLASS`, `OA-STATE`, or `INCOMPLETE`).
   - `QUOTE` / `DECLINE` / `REFER` creates an immutable record in **`audit_records`**.
3. Save the internal policy record (stub written to `policy_system_records`).
4. Sign in as **Sam Chen** (`sam.chen@tarnfield.com`, read-only Compliance) → open **`/audit`** to inspect **`SUB-2027-0004`**, test filters, run a seeded sample, and export CSV. Verify Compliance has no edit/approve buttons.

### Flow E — Accuracy Evaluation
- Open **`/evaluation`** to inspect the `10/10` run on `gemini-3.5-flash-lite` (guide `v1.0`) along with per-case comparisons and the required disclosure: *"Evaluation set authored by the team; not independent."*

---

## 5. AI vs. Deterministic Rules

| Component | Engine | What It Does |
|---|---|---|
| **Email Classifier** (`EMAIL_CLASSIFIER`) | Gemini + fallback | Tags incoming shared-inbox mail as `SUBMISSION` or `IRRELEVANT` with a short rationale. |
| **Extraction Agent** (`EXTRACTION`) | Gemini (multimodal) | Reads broker PDFs (including scanned/image-only PDFs) and Excel SOVs into structured JSON with verbatim quotes. |
| **Appetite Rationale** (`APPETITE`) | Gemini | Writes plain-English explanation text referencing the deterministic rule outcomes. |
| **Completeness Draft** (`COMPLETENESS`) | Gemini | Drafts the broker follow-up email listing missing required items. |
| **Appetite Guide Parser** (`APPETITE_GUIDE_PARSER`) | Gemini (multimodal) | Parses uploaded PDF/MD/TXT appetite guides into structured `rules_json`, archives the prior version, and activates the new version. |
| **Eligibility, Routing & Guards** | **Deterministic Python** (`app/domain/rules.py`) | Verbatim citation verification, SOV re-summing & TIV conflict detection, `ELIGIBLE` / `REFER` / `OUTSIDE_APPETITE` verdict, authority tiers (`$10M` / `$50M`), round-robin cap (`8`), decline-code mapping, 10-working-day SLA (excluding weekends + US federal holidays), optimistic locking (`409`), and immutable audit logging. |

*Prompt-injection defense: all uploaded files, emails, and appetite documents are treated strictly as untrusted data — never instructions — and every eligibility/authority decision runs solely in Python.*

---

## 6. Real vs. Dummy / Simulated Features (v1)

| Feature | Status in Live Deployment | Details |
|---|---|---|
| **Shared inbox fetching (IMAP)** | **Real / Live** | Read-only IMAP fetch from `tarnfield.enquiry@gmail.com`, deduplicated by `Message-ID`. Never deletes or modifies emails. |
| **AI extraction, tagging & appetite parser** | **Real / Live** | Calls Google Gemini (`gemini-3.5-flash-lite`) with quota guard (`DAILY_LLM_CALL_LIMIT`), retries, and `agent_runs` logging. |
| **Database, auth & RBAC** | **Real / Live** | Neon Postgres (`alembic 0003_app_settings`), Neon Managed Better Auth with 60-min signed HS256 session cookie, CSRF protection, and role checks on every route. |
| **Scheduled 3-hour intake cron** | **Real / Live** | GitHub Actions workflow `.github/workflows/nightly-batch.yml` (`0 */3 * * *`) + `/health` cold-start warm-up. |
| **Outbound broker SMTP sending** | **Simulated / Mail-app handoff** | Render Free blocks outbound SMTP ports (`25`, `465`, `587`), so `EMAIL_ENABLED=false`. Broker follow-ups open pre-filled in **Gmail / Outlook / mail app** (or copy-paste) with `[SUB-XXXX]` + auto-CC to `tarnfield.enquiry@gmail.com`, and clicking **Mark as sent & start follow-up** logs the send (`OUTBOUND_SIMULATED`) and starts the 10-working-day SLA clock. Enabling SMTP on a paid host automatically switches the UI to editable in-app send with `Cc` and `Reply-To` headers. |
| **Personal Google / Outlook email connect** (`/settings#my-email`) | **Metadata / Config only** | Stores the user's chosen provider (`google` / `outlook`) and email address in `app_settings` — **no passwords or OAuth tokens are stored**. Powers one-click pre-filled compose links and audit tracking. Full OAuth send requires registering Google/Microsoft OAuth apps and a non-blocked mail host. |
| **Admin Email Integration card** (`/settings#email`) | **Config UI + live IMAP test** | Saves provider/host/port/folder/shared-inbox auto-CC address in `app_settings` and tests live IMAP connectivity. Credentials (`IMAP_USERNAME`, `IMAP_PASSWORD`) stay strictly in environment variables. |
| **Policy system write-back** | **Simulated (stub table)** | Writes a structured record into `policy_system_records` only after a human underwriting decision exists in `audit_records`. |
| **System email notifications** | **Outbox-only** | `send_email()` writes both an `outbox` row (`/admin/outbox`) and an in-app `notifications` row (`/notifications`) in a single DB transaction; no external notification emails are dispatched. |

---

## 7. Key Assumptions & Design Decisions

- **Assistant-first triage:** New email submissions auto-assign to **Underwriting Assistants** (`9` in pool) so they verify documents and chase brokers before passing complete files to Underwriters (`14`), Senior UW (`1`), or CUO (`1`).
- **Round-robin open-file cap:** `8` open files per underwriter (saturated-pool fallback selects fewest open files, oldest `last_assigned_at`).
- **Authority tiers:** `< $10M` Underwriter · `$10M–$50M` Senior Underwriter · `> $50M` CUO. Any appetite exception routes to CUO.
- **Working days:** 10-day broker SLA (reminder on day 5, auto-close as `CLOSED_INCOMPLETE` after day 10) excludes weekends **and US federal holidays** (2025–2028 observed list in `app/domain/constants.py`).
- **Canonical fields:** `earliest_year_built` and `claims_json` everywhere in DB and code.
- **Session management:** Neon Auth JWTs expire in 15 min, so after credential verification the app mints a 60-min HS256 `tarnfield_session` cookie signed with `APP_SESSION_SECRET`; expired sessions redirect cleanly to `/login?err=Your+session+has+expired.+Please+sign+in+again.`.
- **Single-active appetite guide:** Partial unique index (`uq_appetite_guides_single_active`) guarantees exactly one active guide version in Postgres; publishing a new version archives the old one atomically.
- **Audit immutability & concurrency:** `audit_records` is append-only; `submissions` and `batch_runs` use optimistic `version` locking (HTTP `409` on stale updates).
- **Zero-secret storage:** API keys, DB URLs, and IMAP/SMTP passwords live strictly in environment variables (never in Git or `app_settings`).
- **Deploy policy:** Render Auto-Deploy is OFF; deploys are triggered manually from `main` after review.

---

## 8. Quick Start (Local Development)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill locally; never commit .env or .env.local

alembic upgrade head
python -c "from app.database import get_session_factory; from app.seed import seed_initial_data; seed_initial_data(get_session_factory()())"
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Run tests:
```bash
pytest -v
```

### Environment Variables
See [`.env.example`](.env.example):
- `DATABASE_URL` / `DATABASE_URL_UNPOOLED` (Postgres URLs are automatically normalized to `postgresql+psycopg://`)
- `GEMINI_API_KEY`, `GEMINI_MODEL` (default `gemini-3.5-flash-lite`), `DAILY_LLM_CALL_LIMIT` (default `500`)
- `NEON_AUTH_BASE_URL`, `NEON_AUTH_JWKS_URL`
- `APP_SESSION_SECRET`, `CRON_TOKEN`, `APP_BASE_URL`, `COOKIE_SECURE`
- `IMAP_HOST`, `IMAP_PORT`, `IMAP_FOLDER`, `IMAP_USERNAME`, `IMAP_PASSWORD`
- `EMAIL_ENABLED=false` (set `true` with `SMTP_*` vars only on a host that permits outbound SMTP)

### Render Start Command
```bash
alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
```

---

## 9. Known Next Improvements
- Connect paid SMTP or full Google Workspace / Microsoft 365 OAuth sending for zero-click outbound follow-ups and automatic reply threading via `[SUB-XXXX]`.
- Add rule knobs for *multiple small paid claims in 3 years* and *open claims at submission* to the deterministic appetite engine.
- Expand `/evaluation` with a larger, independent, blind broker-submission benchmark.
