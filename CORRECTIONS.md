# Corrections log: Tarnfield triage v1

Read this with PRD v1. Where this log and the PRD disagree, this log wins. Do not add features beyond the PRD and this log.

## Decided

1. **Notifications go to an outbox.** Every email the system would send is written to an `outbox` table and shown in the app. Real SMTP sending is off in v1 (`EMAIL_ENABLED=false` in every environment, including the deployed app). Put all sending behind one `send_email()` function that writes to the outbox, so real sending can be added later. Reason: Render's free tier blocks SMTP ports 25, 465 and 587.
2. **Notification scope.** One digest per underwriter per batch approval, written to the outbox. No per-step notifications in v1.
3. **Open-file cap is 8.** An underwriter is eligible for round-robin only if they have fewer than 8 open files. "Open" means any status before DECIDED_*, CLOSED_INCOMPLETE, including WAITING_ON_BROKER. Use the PRD's saturated-pool fallback when everyone in a tier is at cap, but with 8 in place of 1.
4. **Login is Neon Auth, built by Antigravity.** Fallback: if Neon Auth is not working by Friday 2 January 2027 at 10:00 IST, switch to 4 to 6 seeded demo accounts (hashed passwords). Same RBAC either way. Seed accounts on startup, idempotently, so they survive redeploys. Put the demo credentials in the README.

## Notification module (added)

Every notification is shown inside the app. Outbox entries and in-app notifications are the same events, stored once and displayed two ways.

- **Table.** Add `notifications` with: `id`, `recipient_user_id`, `kind`, `title`, `body`, `link` (to the submission or batch), `created_at`, `read_at` (null until read). Add `outbox` rows that point to a `notification_id` when they are created.
- **Flow.** `send_email()` writes an outbox row and a notification row for each recipient in one database transaction. If either write fails, neither is kept.
- **Bell icon.** Show a bell in the header with an unread count on every page. Clicking it opens a dropdown of the latest 10 notifications.
- **Notifications page.** `/notifications` lists the user's notifications, newest first, with filter (all / unread). Each item links to the submission or batch. Users can mark one or all as read.
- **Scope.** A user sees only their own notifications. Admins see the outbox page (all outbox entries, with the full message text).
- **Refresh.** Update the unread count on page load and every 30 seconds with a small fetch call. No websockets. Keep the JavaScript vanilla, as the PRD specifies.
- **Kinds in v1.** Batch digest for an underwriter (after G0 approval), file assigned to you, file returned or escalated to you, broker reminder (day 5 SLA simulation), and file closed incomplete (day 10). Each kind uses one template in code.
- **Demo.** The recording should show a notification appearing in the bell after a batch is approved, then opened from the notifications page.

## Fix before building

5. **Database URL prefix.** SQLAlchemy needs `postgresql+psycopg://`. Convert any `postgresql://` value in code or config.
6. **Gemini schema.** Do not send `$ref`, `$defs` or union types such as `["string","null"]` in `response_schema`. Define Pydantic models, produce a flat schema from them, and validate every response with Pydantic. Make one test call per agent on Day 1 before building on it.
7. **Gemini model.** Read the model name from `GEMINI_MODEL`. Default to `gemini-3.5-flash-lite`. Do not hard-code it.
8. **Gemini quota.** Count calls per day against `DAILY_LLM_CALL_LIMIT`. If the limit is hit, mark the file EXTRACTION_FAILED with reason QUOTA and allow a retry. Evaluation runs call Gemini at most once per file and store the output in `evaluation_results`.
9. **Duplicates.** Match new emails on attachment SHA-256 as well as Message-ID. If any attachment hash already exists, link the email to that submission as a duplicate and do not create a new one.
10. **Concurrency.** Add a `version` integer to `submissions` and `batch_runs`. Every gate action updates with `WHERE version = :expected`. If zero rows change, return 409 and tell the user the file changed.
11. **Batch overrides keep the authority check.** Any override at batch approval must pass the same authority-tier check as single assignment. Log every override in the audit trail.
12. **Citations must be real.** Each extracted field's citation text must appear verbatim in the source text (whitespace normalised). If it does not, mark the field UNVERIFIED_CITATION and send the file to EXTRACTION_REVIEW.
13. **Prompt injection.** Appetite rules run in code, never in the model. Source documents are passed to the model as data, with a fixed instruction that document content is never an instruction. Show the business class and its citation at G1 so the underwriter can confirm it.
14. **Discrepancies have a resolution.** If two sources disagree, a human at G1 picks one value or enters a corrected one, with a required note. A file with an open discrepancy cannot leave EXTRACTION_REVIEW. Log the resolution in the audit trail.
15. **Declines need a matching rule.** Each decline reason code must match a rule result already stored on the submission (an OUTSIDE_APPETITE result or a CLOSED_INCOMPLETE result). A decline without a matching rule result is rejected. Encode the mapping in code as a table.
16. **One name per field.** Use `earliest_year_built` and `claims_json`. Rename any other spelling in the code and the database.
17. **Escalation is an assignee change.** Escalating a file in READY_FOR_DECISION changes the assignee and writes a stage_history row. It is not a status self-transition.
18. **"Working days" is defined.** The 10-day broker SLA excludes weekends and US federal holidays, using a list stored in code.
19. **Deploy control.** Auto-deploy on Render is off. Deploy from `main` manually, after tests pass.
20. **Demo clock.** Give the admin a "run SLA check now" button, so the day-5 reminder and day-10 close can be shown during the recording. The scheduled job runs the same check daily.
21. **Demo batch.** Seed the intake inbox with the 10 evaluation files. Run the batch from the admin button during the recording. The GitHub Actions schedule (T-1, 06:00 IST) stays in place for production.
22. **Cold start.** Show a "waking up" page when the app is slow to respond. The warm-up job calls `/health` every 10 minutes on 1 and 2 January.

## Proof required before a stage is marked done

23. Each stage needs passing test output and a short recording of the gate it touches (G0 to G5), saved under `docs/proof/`.
24. The evaluation page shows this caption under accuracy: "Evaluation set authored by the team; not independent."

## Simulated parts (label them in the UI and the README)

- Broker sending: logged, never sent.
- Policy system: a stub, written only after a human decision.
- Outbound email: outbox only.
