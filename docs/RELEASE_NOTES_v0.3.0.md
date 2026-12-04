# v0.3.0 — Provable Governance: Gate Approvers, Tamper-Evident Audit & Live Evidence

**English** · [ภาษาไทย](RELEASE_NOTES_v0.3.0-th.md)

Atlas is a standalone HTTP control plane (Python standard library only) that coordinates many
`thclaws --serve` workers. It owns routing, workflow state, jobs,
sessions, policy, audit, approvals, usage metering, and outbound delivery; thClaws remains the
worker runtime.

This is the first release since `v0.2.0` (2026-07-21). It makes Atlas's governance claims
provable: every claim has an id, a level and a check; the audit log is tamper-evident; a human
gate can name its approvers; a marked worker is reached only through such a gate; restart
recovery is tighter; and a proof harness has recorded its first live evidence. flow-designer is
now the one product GUI. Unlike v0.2.0, this release is **not purely additive** — read the
upgrade notes first.

## Upgrade notes and behaviour changes

- **Two owner-approved exceptions to the additive `/api/*` rule** (G1, ADR 0003). Both use the
  existing `{"error":"unauthorized"}` body:
  - **N1 — failed `Authorization` on the loopback bypass (200 → 401).** With
    `ATLAS_LOOPBACK_NO_AUTH=true`, a request that sends an `Authorization` header is now
    authenticated. A valid bearer keeps its own account and role; any failed header — empty,
    stale, malformed, non-Bearer or duplicate — gets HTTP 401 instead of running as the `local`
    admin. Requests without the header still use `local`.
  - **D2 — uncomparable credentials (500 → 401).** In every bypass mode, a credential that
    cannot be compared — a bearer such as a non-ASCII token, or the selected event-stream query
    token — gets HTTP 401 instead of a 500. Other auth responses with the bypass off are
    unchanged.
- **Trigger-fire requester** (ADR 0004 decision 12, amends ADR 0003): a run started through
  `POST /api/workflow-triggers/{trigger_id}/fire` now has the firing account as its requester, so
  `exclude_requester: true` excludes whoever fired it. Scheduled and internal event fires keep
  `system:trigger`.
- **Workflow status is execution policy**, enforced at every start path by one guard
  (`ensure_workflow_runnable`): `draft` allows explicit test runs only, `active` allows test and
  production, `disabled` blocks every run. `POST /api/workflow-runs` accepts `execution_mode`
  (`test` | `production`); omitted means `production`, so a legacy caller fails closed against a
  draft. A refusal is `409 {"error": "workflow_not_runnable", "reason": …, "status": …}` and
  creates no run; a trigger fire records it as a `failed` trigger event. `status` is validated
  against `draft` / `active` / `disabled`, and changes are audited
  (`workflow_definition.status_change`).
- **Uploads to finished runs:** `POST /api/workflow-runs/{run_id}/files` now returns `409`
  instead of `201` for a run that is `succeeded`, `failed` or `cancelled`. Every non-terminal run
  state still accepts uploads.
- **The embedded dashboard is now a minimal ops console;** full workflow authoring lives in
  flow-designer.
- **Missing completion webhooks are sent at first start:** runs whose completion delivery was
  lost under the old reconciliation receive it when the upgraded Atlas first starts.
- **Migrations run automatically on start:** 015 (`workflow.interface` v1 columns, nullable, so
  older definitions and runs keep their behaviour), 016 (backfills older workflows to `active`, keeping
  explicit `disabled`, audited as `workflow_definition.status_backfill`, so no existing workflow
  stops running), 017 (`approvals.overdue_level`, `deliveries.payload`), 018 (audit hash chain,
  backfilled over existing rows), 019 (gate approvers) and 020 (`workers.gate_required`). Take a
  backup first (`scripts/backup.sh`).
- **New environment variables:** `ATLAS_APPROVAL_WEBHOOK_URL` and `ATLAS_APPROVAL_OVERDUE_HOURS`,
  the defaults for the approval-reminder policy fields.

**Full changelog:** https://github.com/kaebmoo/atlas-control-plane/compare/v0.2.0...v0.3.0

---

## Highlights

- **Governance you can prove** — a guarantee matrix gives every governance claim an id
  (`GM-01`…`GM-28`), a level and the check that proves it; a proof harness shows the enforced
  rows end to end, and its first live run passed 14 of 14 scenarios.
- **Tamper-evident audit log** — hash-chained audit rows, a verify endpoint and CLI, a signed
  audit export with offline verify, and audited run pause / resume / cancel.
- **Gate approvers and the `approver` role** — a human gate can name who may decide it, exclude
  the requester, and require a reasoned admin override; every decision carries a receipt, and a
  gate with nobody eligible raises an alert.
- **Gate-required workers** — an admin can mark a worker so Atlas reaches it only behind a
  qualifying human gate; every other path is refused and audited, and a dispatched visit is not
  re-sent under the same approval.
- **Restart recovery and atomic checkpoints** — a paused run with in-flight work needs explicit
  recovery after a restart, a node's outcome commits in one transaction, and lost completion
  webhooks are recovered.
- **One GUI, reminders that reach people, and a demo** — flow-designer is the product GUI
  (approver inbox, approver and gate-required editing); approval SLA reminders reach people
  through the `notify/` sidecar; `scripts/demo_stack.py` starts the real Atlas with a run parked
  at its gate.

---

## Governance proof

- **Guarantee matrix (E1)** — `docs/specs/guarantee-matrix.md` gives every governance claim an
  id, one level (`enforced-atlas`, `enforced-worker`, `declared`, `not-guaranteed`), its
  mechanism, the hermetic check that proves it and its limits. `scripts/check_guarantees.py`
  validates the citations and runs a hand-written role × route permission matrix, including
  approval decisions denied to `viewer` / `auditor`, against a real hermetic server.
- **Tamper-evident audit log (G2)** — every audit row is hash-chained (`prev_hash` / `row_hash`,
  SHA-256, unkeyed) inside the writer's own transaction. New `GET /api/audit/verify`
  (admin/auditor), `python3 -m atlas.admin audit-verify`, and a signed audit export with offline
  verify (`python3 -m atlas.usage audit-export` / `audit-verify`); `GET /api/audit` rows gain
  `prev_hash` and `row_hash`.
- **Run control is audited** — pause, resume, cancel and
  `POST /api/workflows/{id}/test-approval-webhook` write an audit row with the acting identity
  (`workflow_run.paused` / `.resumed` / `.cancelled`, `workflow.approval_webhook_tested`); a cancel
  records the approvals it cancelled, and pause and resume are atomic check-and-set transitions.
- **Gate approvers (G1, [ADR 0003](adr/0003-human-gate-approvers.md))** — a `human_gate` can
  carry `approvers` (`users`, `roles`, `exclude_requester`). The eligible accounts are stored with
  each approval when the gate opens, and only they, with current decision permission, can
  approve, reject or choose. An admin outside the set needs `override: true` and a mandatory
  `reason`; the excluded requester and the ID-less `local` / `legacy` identities cannot decide.
  Every refusal is audited. Gates without `approvers` keep their behaviour.
- **The `approver` role and receipts** — new role `approver`: read access plus approval
  decisions, nothing else. Every Approval returns `decided_by`, `decided_by_username` and
  `decided_via` (`eligible` | `admin_override` | `legacy`); triggers return `created_by` and
  `created_by_username`, and new trigger-started runs return a `trigger` receipt.
  `GET /api/approvals?eligible=me` lists what the caller can decide.
- **Unstaffed gates and typed validation** — a gate that opens with nobody eligible stays pending
  and sends one signed `approval_unstaffed` alert (contract v1), which `notify/` turns into a
  human notification. Saves, activation, validation, pack import and AI draft/repair return a
  typed `400 invalid_gate_approvers` (`node_key`, `reason`).
- **Gate-required workers (G4, [ADR 0004](adr/0004-gate-required-workers.md))** — an admin marks
  a worker with `POST /api/workers/{worker_id}/gate-required` (audited). Atlas then pushes files
  and dispatches jobs to it only for a node whose immediate predecessors are human gates with
  `approvers` and `exclude_requester: true` (or one `all` join fed only by such gates), checked
  against the run's snapshot before file push, at submit and before the outbound request.
  Ad-hoc jobs, route previews, handoffs and the AI builder get `403 worker_gate_required`;
  definitions, packs and AI drafts with an unguarded pin get `400 workflow_worker_gate_required`.
  A visit that already reached the worker is not re-sent under the same approval
  (`worker_gate_required_recovery_replay`). Every refusal is audited, every Worker response
  includes `gate_required`, and unmarked workers behave as before.
- **Restart recovery and atomic checkpoints (B1)** — a run paused while a worker or manager node
  was in flight moves to `recovery_required` on restart, and a plain
  `POST /api/workflow-runs/{run_id}/resume` returns the existing 400 asking for
  `retry_interrupted`; clean pauses and held runs resume as before. A node's terminal outcome,
  events and edges and the run's queue and counters commit in one transaction. A completion
  webhook lost in a crash is re-created on the next start even when the run has other delivery
  rows. Cancelling a `recovery_required` run also cancels its interrupted nodes' running jobs, and
  shutdown waits for startup outbound reconciliation.
- **Governance proof harness and live evidence (E2)** — `poc/governance_proof/` runs one scenario
  per matrix row that can be shown end to end over the Atlas API, from gates across a restart to
  G1/G4 refusals and the worker-enforced tool allow-list (GM-26); rows that need fault injection
  or local inspection are marked `E2 hermetic-only:`. `--mock` is a MOCK-labelled self-test;
  `--live` targets an operator's Atlas and two agent-builder workers and writes a redacted
  evidence pair under `docs/evidence/` (ids, states, codes, tool names and hashes only), with
  read-only jobs pinned to the model in the package's `agentspec.json`. First live evidence:
  [`docs/evidence/2026-12-02-atlas-2187a6b-thclaws-0.146.0.md`](evidence/2026-12-02-atlas-2187a6b-thclaws-0.146.0.md)
  (+ `.json`), 14/14 pass. New check `scripts/check_governance_proof.py`.

## One GUI and a one-command demo

- **One-command demo stack (U3)** — `python3 scripts/demo_stack.py` starts the real Atlas on a
  temporary database and a loopback port with a scripted mock worker, imports the bundled packs,
  creates a demo user for each role and leaves one "Citizen complaint handling" run parked at its
  human gate. It prints the URL and the generated passwords. Authentication stays on, `ATLAS_*`
  variables and `.env` are ignored, and Ctrl+C waits for in-flight requests and work before
  removing the temporary data. The parked run's gate gets `approvers`
  `{"roles": ["approver"], "exclude_requester": true}` on the stack's own copy of the workflow
  (the bundled pack is unchanged), so `demo-operator`, who started the run, gets
  `403 approval_not_eligible` and `demo-approver` decides. New check
  `scripts/check_demo_stack.py`, which also runs from a `git archive` export; the flow-designer
  runbook `docs/runbooks/demo-stack.md` points the GUI at the stack.
- **Approver inbox (U1, flow-designer)** — an `/approvals` inbox (`eligible=me`), decision
  receipts on run detail, a "No eligible approver" notice for unstaffed gates and, for admins, an
  explicit override with a reason. Approver decisions are no longer API-only.
- **G1 + G4 in flow-designer (U2)** — the gate inspector edits `approvers`; Fleet shows
  `gate_required` and lets an admin set it; gate-required refusals get their own messages,
  anchored to the node in the editor, instead of reading as role problems; run detail explains
  gate-required failures; firing a trigger states that the firer becomes the requester.
- **atlas-control-web retirement record (U0)** — flow-designer
  `docs/ATLAS_CONTROL_WEB_RETIREMENT.md` compares every capability of the retired console with
  flow-designer and files the gaps as flow-designer follow-ups.

U0, U1 and U2 live in the flow-designer repository and change no Atlas code.

## Reminders, notifications, AI Draft and the ops console

- **Approval SLA reminders** — a pending approval ages in the scheduler tick and emits a signed
  `approval_overdue` webhook once per configured threshold (`policy.approval_webhook_url` /
  `policy.approval_overdue_hours`); the position in the hours list is the escalation level.
- **Webhook test** — `POST /api/workflows/{id}/test-approval-webhook` sends one synthetic reminder
  to the URL the sweep would really use, without writing a delivery row, so a wrong receiver
  shows up at once.
- **`approval_overdue` contract v1** — the webhook body is a declared contract: fields are
  additive-only, and a breaking change ships as a new event name (`approval_overdue.v2`). It is
  declared in API reference §14 (EN/TH), `input-adapter-contract.md` §7.1 and `openapi.yaml`
  (`webhooks:` + `ApprovalOverdueEvent`, bumped to 1.4.0); `scripts/check_docs.py` fails if a
  declaration vanishes.
- **`notify/` — the Atlas Notify sidecar** — a deployable receiver for `approval_overdue`:
  raw-byte HMAC verification, durable SQLite dedup (a restart mid-retry does not re-notify), SMTP
  and Telegram channels fanning out per target, and routing from a JSON config (`node_key` ×
  `level`, walk-down + fallback). Secrets live only in the environment, and the email subject is
  guarded against header injection. `notify/check_notify.py` joins the gate.
- **Reference receiver** — `poc/approval_reminder_receiver.py`, a runnable stdlib receiver that
  shows the half Atlas does not build: turning a delivery into a message to a person.
- **AI Draft** — the builder context gained a per-type trigger contract, a `dsl_boundary` block
  and vocabulary constants locked to the validator. A model reply wrapped in a Markdown fence is
  parsed instead of costing a paid retry, and non-object `triggers` items are dropped with a
  warning instead of failing the whole draft.
- **Ops console** — in-console approval handling, a self-hosted documentation page, and a
  Deliveries view (admin/operator/auditor) of approval reminders and run-completion webhooks with
  status filter chips, a nav badge counting `failed` rows and a per-row Retry for operators and
  admins. Copy, mobile behaviour, accessibility, error states, confirmation flows and audit depth
  were improved.

## Workflows, files and packs

- **Held runs** — `POST /api/workflow-runs` accepts `"hold": true` to create a born-paused run, so
  input files can be attached race-free before an explicit resume starts it.
- **`document_brief` pack** — a bundled file-in/file-out demo (held run → upload handoff →
  analyst writes `executive_brief.md` → human review); a packs check validates and imports every
  bundled pack on a bare database.
- **`collect_required`** — a worker/manager node that declares `collect_files` can fail the node
  when collection produced no artifact; the job itself still succeeds.
- **`warnings` array** — workflow create, update, validate and read responses, and pack import,
  report accepted-but-inert fields (today `collect_files` on a non-worker/manager node); such
  graphs still save, and the ops console shows the warning on run detail.
- **`GET /api/artifacts`** — a windowed global artifact listing with truthful totals and an
  opt-in metadata-only view with strict selectors.
- **`workflow.interface` v1** — an additive input/output contract for workflow definitions,
  direct runs, trigger fires, run snapshots and solution packs, documented in ADR 0002.

## thClaws integration

- **Quiet worker streams** — a worker stream silent for one `ATLAS_REQUEST_TIMEOUT` now fails with
  a clear "worker stream idle for N s" error instead of `OSError: cannot read from timed out
  object`; bounded body reads get the same fix. thClaws sends a keepalive every 15 s, so the
  default 30 s is unaffected; keep `ATLAS_REQUEST_TIMEOUT` above 15 s.

## Fixes

- **Time parked at a human gate no longer counts against `policy.max_minutes`** — an approval
  answered later than `max_minutes` used to be recorded `approved` and then the run failed.
- **`SIGTERM` runs the same shutdown as Ctrl+C**, so `systemctl stop` now shuts Atlas down
  gracefully instead of terminating it outright.
- **A node's job is linked to its runtime node before dispatch**, so a fast worker can no longer
  leave its collected files detached from the run.
- **File collection outcomes reach the run timeline** as `files.collected` or
  `files.collection_failed`, with the node key and counts only.
- **`push_files` intents survive the human-gate decision path and a restart**, so a gate may sit
  between a collector and the worker that receives its files.
- **A direct `run_workflow` bypass around workflow-interface validation is closed**, with wider
  edge-case coverage; finite-number validation uses `math.isfinite`.

## Documentation

- **Status and positioning docs (S1)** — `docs/status-en.md` / `docs/status-th.md`: what Atlas is
  (a process control plane; the workflow is the unit of control), what is shipped with each
  capability cited to its `GM-xx`, what is not guaranteed, components and repositories
  (flow-designer is the product GUI, the embedded console is the minimal ops fallback,
  atlas-control-web retired 2026-11-30), and a dated layer comparison. `scripts/check_docs.py`
  enforces EN/TH parity and that every matrix row is cited.
- **ADRs 0003 to 0005** — `docs/adr/0003-human-gate-approvers.md` and
  `docs/adr/0004-gate-required-workers.md` (accepted 2026-12-01, implemented as G1 and G4) and
  `docs/adr/0005-sso-oidc.md` (`Proposed`; G3 parked).
- **Threat model** — `docs/specs/threat-model.md` records the audit-chain limit (G2), restart
  recovery (B1) and the gate-required accepted risk that an approval does not freeze run inputs.
- **Plans** — `docs/plans/governance-proof-plan.md`, the plan this release follows, and
  `docs/plans/atlas-notify-plan.md`, with its deliberately deferred items (LINE, calendars,
  routing UI).

---

## Not in this release / known limits

- **SSO/OIDC (G3) is parked** — local Atlas users, sessions and API tokens stay; ADR 0005 remains
  `Proposed`.
- **No ad-hoc test job in the GUI** — stage U5 was cut by the owner on 2026-12-02; ad-hoc job
  composition stays out of scope in flow-designer.
- **No gate expiry (GM-19)** — gates wait indefinitely; escalation levels send reminders only and
  never expire, approve, reject or reassign a gate.
- **Off-box audit anchoring comes later** — Atlas ships the head and a signed export now. A
  consistent rewrite of the whole chain, or of a tail no recorded head covers, is detectable only
  against a head recorded earlier outside the database.
- **An approval does not freeze run inputs** — artifacts and files can still change after a
  guarding release (accepted risk, ADR 0004 decision 13).
- **Restricted gates are a production guarantee** — with `ATLAS_LOOPBACK_NO_AUTH` on, a headerless
  `local` admin can create an account and use it to override a restricted gate (audited).
- **Live evidence scope** — the first live run was a single-machine loopback setup, not a
  production host (no TLS, firewall or cross-host network); in GM-26 the model made no tool call,
  so it shows no shell use but not a shell denial.
- **Not guaranteed** — per-tool approval inside a job (GM-16), surviving a host failure (GM-20),
  organisation SSO (GM-21), and the unqualified signing, model-key and tool-list claims (GM-09,
  GM-14, GM-15; narrower rows are enforced): see the [guarantee matrix](specs/guarantee-matrix.md).
- **Carried over** — the CDR schema, provisioning target, BYOK save-key endpoint and HA remain
  open external confirmations.

## Verification

The release gate is `./scripts/gate.sh` (hermetic, offline) plus `./scripts/lint.sh` (pinned
ruff, bandit and mypy); both were green from a clean tree at the wrap on 2026-12-03 and again at
the release commit on 2026-12-04. New hermetic
checks in this release: `check_guarantees.py`, `check_audit_chain.py`, `check_gate_approvers.py`,
`check_gate_required.py`, `check_governance_proof.py` and `check_demo_stack.py`, each
mutation-tested, plus `check_workflow_status.py` and `notify/check_notify.py`.
