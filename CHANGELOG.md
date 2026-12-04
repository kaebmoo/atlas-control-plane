# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Governance proof evidence at v0.3.0**: the live run repeated against the tagged release
  (`docs/evidence/2026-12-04-atlas-af5cce5-thclaws-0.146.0.{md,json}`): 14/14 pass, single-machine
  loopback as before.

## [0.3.0] - 2026-12-04

[Release notes](docs/RELEASE_NOTES_v0.3.0.md)

### Fixed

- **Quiet worker streams**: a stream silent for one `ATLAS_REQUEST_TIMEOUT` used to fail with
  the confusing `OSError: cannot read from timed out object` because retrying after a socket
  timeout could never work. It now fails with a clear "worker stream idle for N s" error; the
  same fix applies to bounded body reads. thClaws sends a keepalive every 15 s, so the default
  30 s is unaffected; set `ATLAS_REQUEST_TIMEOUT` above 15 s.
- **Restart recovery of paused runs** (plan stage B1): a run paused while a worker or
  manager node was in flight no longer re-dispatches that node on a plain resume after an
  Atlas restart. Startup reconciliation moves it to `recovery_required`, and a plain
  `POST /api/workflow-runs/{run_id}/resume` returns the existing 400 asking for
  `retry_interrupted`. Clean pauses and held runs resume as before.
- **Atomic node checkpoint**: a node's terminal outcome, its events and edges, and the
  run's queue and counters are now committed in one transaction, so a crash can no longer
  leave a finished node at the head of the queue to be dispatched again.
- **Completion webhook reconciliation**: a completion delivery lost in a crash is now
  re-created on the next start even when the run already has other delivery rows (for
  example an approval reminder). On upgrade, runs affected by the old behavior receive
  their missing completion webhook at first start.
- Cancelling a run in `recovery_required` now also cancels the still-running jobs of its
  interrupted nodes. Shutdown stops and waits for startup outbound reconciliation.

### Added

- **One-command demo stack** (plan stage U3, Atlas half): `python3 scripts/demo_stack.py`
  starts the real Atlas on a temporary database and a loopback port, with a scripted mock
  worker. It imports the bundled packs, creates demo users for each role and leaves one
  "Citizen complaint handling" run parked at its human gate. It prints the URL and the
  generated passwords. Authentication stays on, and `ATLAS_*` variables and `.env` are
  ignored. Ctrl+C waits for in-flight requests and work, then removes the temporary data.
  New gate check: `scripts/check_demo_stack.py`. The flow-designer runbook that points the
  GUI at the stack follows in that repository. Stage U5 (an ad-hoc test job in
  flow-designer) was cut by the owner on 2026-12-02.
- **Demo stack follow-ups** (flow-designer requests after U3): the parked "Citizen complaint
  handling" run's gate now declares G1 `approvers` (`roles: ["approver"]`,
  `exclude_requester: true`). `demo-operator`, who started the run, gets
  `403 approval_not_eligible`, and `demo-approver` decides; the banner says so. The stack
  patches its own stored copy of the workflow, and the bundled pack is unchanged.
  `scripts/check_demo_stack.py` now also runs outside a git checkout, for example from a
  `git archive` export: its repository snapshot falls back to the file system (path, size,
  `mtime_ns`, with the same volatile caches filtered).
- **G1 + G4 in flow-designer** (plan stage U2, in the flow-designer repository): the gate
  inspector edits gate `approvers`; Fleet shows the `gate_required` flag and lets an admin set
  it; gate-required refusals (`403 worker_gate_required`, `400 workflow_worker_gate_required`)
  get their own messages, anchored to the node in the editor, instead of reading as role
  problems; run detail explains gate-required failures; firing a trigger states that the firer
  becomes the requester. No Atlas code change.
- **Governance proof harness** (plan stage E2): `poc/governance_proof/` runs one scenario per
  guarantee-matrix row that can be shown end to end over the Atlas API — gates across a restart,
  reject, caps, allow-lists, draft/disabled status, roles, audit attribution, the audit chain and
  signed exports, inbound provenance, forged-callback rejection, G1 approver eligibility, G4
  refusals, and the worker-enforced tool allow-list (GM-26). `--mock` is a MOCK-labelled
  self-test against an in-process Atlas; `--live` targets an operator's Atlas and two
  agent-builder workers and writes a redacted evidence pair under `docs/evidence/` (ids,
  states, codes, tool names and hashes only). Rows that need fault injection or local
  inspection are marked `E2 hermetic-only:` in the matrix. New gate check
  `scripts/check_governance_proof.py`. Read-only jobs carry the model pinned in the package's
  `agentspec.json` (the export's `node_template.model`), because a deployed package does not
  name its model and the worker would otherwise fall back to its own default. First live
  evidence: `docs/evidence/2026-12-02-atlas-2187a6b-thclaws-0.146.0.{md,json}` (14/14 pass on
  a single-machine loopback setup).
- **Gate-required workers** (plan stage G4, [ADR 0004](docs/adr/0004-gate-required-workers.md)):
  an admin can mark a worker registry entry with
  `POST /api/workers/{worker_id}/gate-required` (`{"gate_required": true|false}`, audited as
  `worker.gate_required_changed`). Atlas then pushes workflow files and dispatches jobs to that
  worker only for a workflow node whose immediate predecessors are human gates with `approvers`
  and `exclude_requester: true` (or one `all` join fed only by such gates), checked against the
  run's own snapshot before file push, at submit and again just before the outbound request.
  Ad-hoc jobs, route previews, handoffs and the AI workflow builder to a marked worker get
  `403 worker_gate_required`; definitions, packs and AI drafts with an unguarded pin get
  `400 workflow_worker_gate_required` with a stable `reason`. A visit that already reached the
  worker cannot be sent again under the same approval — after a restart or after a failure while
  the run was paused (`worker_gate_required_recovery_replay`). Every refusal is audited
  (`worker.gate_required_denied`); route-preview refusals are audited at most once per worker per
  60 seconds. Every Worker response now includes `gate_required` (boolean); worker deletion
  records the previous flag. Schema migration 020. Unmarked workers behave as before.
- **Behaviour change (owner decision, ADR 0004 decision 12, amends ADR 0003):** a run started
  through `POST /api/workflow-triggers/{trigger_id}/fire` now has the firing account as its
  requester, so `exclude_requester: true` excludes whoever fired it. Scheduled and internal
  event fires keep `system:trigger`.
- **Approver inbox in flow-designer** (plan stage U1, in the flow-designer repository): approvers
  get a `/approvals` inbox (`eligible=me`), decision receipts on run detail, a "No eligible
  approver" notice for unstaffed gates and, for admins, an explicit override with a reason.
  Approver decisions are no longer API-only. No Atlas code change.
- **atlas-control-web retirement record** (plan stage U0, in the flow-designer repository):
  flow-designer `docs/ATLAS_CONTROL_WEB_RETIREMENT.md` compares every capability of the
  retired console with flow-designer and files the gaps as flow-designer follow-ups. Docs only.
- **Gate approvers** (plan stage G1, [ADR 0003](docs/adr/0003-human-gate-approvers.md)): a
  `human_gate` can carry `approvers` (`users`, `roles`, `exclude_requester`). Atlas stores the
  eligible accounts with each approval when the gate opens, and only those accounts — with
  current decision permission — can approve, reject or choose. An admin outside the set can
  decide only with `override: true` and a mandatory `reason`; the excluded requester and the
  ID-less `local` / `legacy` identities cannot. Every refusal is audited. Gates without
  `approvers` keep their existing behaviour.
- New role **`approver`**: read access plus approval decisions, nothing else.
- Every Approval returns `decided_by`, `decided_by_username` and `decided_via`
  (`eligible` | `admin_override` | `legacy`). Triggers return `created_by` and
  `created_by_username`; new trigger-started runs return a `trigger` receipt.
- `GET /api/approvals?eligible=me` lists the approvals the caller can decide.
- A gate that opens with nobody eligible stays pending and sends one signed
  `approval_unstaffed` alert (contract v1) on the approval webhook; the `notify/` sidecar
  turns it into a human notification.
- Typed `400 invalid_gate_approvers` (`node_key`, `reason`) on workflow saves, activation,
  validation, pack import and AI draft/repair. Schema migration 019.
- **Behaviour change (owner-approved, ADR 0003 N1):** with `ATLAS_LOOPBACK_NO_AUTH=true`, a
  request that sends an `Authorization` header is now authenticated: a valid token keeps its
  own account and role, and a stale, malformed, non-Bearer or duplicate header gets
  `401 unauthorized` instead of running as the `local` admin. Requests without the header
  are unchanged.
- **Behaviour change (owner-approved, ADR 0003 D2):** a credential that cannot be compared
  (for example a non-ASCII bearer) gets `401 unauthorized` instead of a 500.

- **Three proposed ADRs** (plan stage ADR; `Status: Proposed`, no code):
  `docs/adr/0003-human-gate-approvers.md`, `docs/adr/0004-gate-required-workers.md`,
  `docs/adr/0005-sso-oidc.md`. Each traces the plan's defaults against the code and
  ends with numbered open questions for the owner. 0003 and 0004 were `Accepted` on
  2026-12-01 and implemented as G1 and G4; 0005 stays `Proposed` while G3 is parked.
- **Tamper-evident audit log** (plan stage G2): every audit row is hash-chained
  (`prev_hash` / `row_hash`, SHA-256, unkeyed) inside the writer's own transaction;
  migration 018 backfills existing rows. New `GET /api/audit/verify` (admin/auditor),
  `python3 -m atlas.admin audit-verify`, and a signed audit export with offline verify
  (`python3 -m atlas.usage audit-export` / `audit-verify`). Audit rows returned by
  `GET /api/audit` gain `prev_hash` and `row_hash` (additive). Limit: a consistent
  rewrite of the whole chain, or of a tail no recorded head covers, is only detectable
  by comparing with a head recorded earlier outside the database.
- **Run control and webhook tests are now audited**: `POST /api/workflow-runs/{id}/pause`,
  `/resume` and `/cancel` and `POST /api/workflows/{id}/test-approval-webhook` each write
  an audit row with the acting identity (`workflow_run.paused` / `.resumed` /
  `.cancelled`, `workflow.approval_webhook_tested`); a cancel records the approvals it
  cancelled. Pause and resume are now atomic check-and-set transitions.
- **Status and positioning docs** (`docs/status-en.md`, `docs/status-th.md`, plan stage
  S1): what Atlas is (a process control plane; the workflow is the unit of control),
  what is shipped — each capability cited to its guarantee-matrix id — what is not
  guaranteed, components and repositories (flow-designer is the product GUI, the
  embedded console is the minimal ops fallback, atlas-control-web retired 2026-11-30),
  and a dated layer comparison. `scripts/check_docs.py` now enforces EN/TH heading,
  section-number and guarantee-id parity for the pair, and that every matrix row is
  cited. Docs only.
- **Governance guarantee matrix** (`docs/specs/guarantee-matrix.md`, plan stage E1):
  every governance claim has an id (`GM-01`…`GM-28`), one level (`enforced-atlas`,
  `enforced-worker`, `declared`, `not-guaranteed`), its mechanism, the hermetic check
  that proves it and its limits. New gate check `scripts/check_guarantees.py` validates
  the matrix citations and runs a hand-written role × route permission matrix (including
  approval decisions denied to `viewer`/`auditor`) against a real hermetic server. No
  behavior change in `atlas/`.
- **Deliveries view in the embedded dashboard** (admin/operator/auditor): the
  outbound ledger — approval reminders and run-completion webhooks — with
  status filter chips, an attention nav badge counting `failed` (dead-lettered)
  rows, and a per-row Retry on failed deliveries (operator/admin; auditors
  read-only). `delivered`/`blocked` gained their own status-chip styling, and
  the new markers are gate-enforced in `scripts/check_dashboard_surfaces.py`.
- **`notify/` — the Atlas Notify sidecar**, a deployable receiver for
  `approval_overdue` deliveries: raw-byte HMAC verification, durable SQLite
  dedup (a restart mid-retry no longer re-notifies), SMTP + Telegram channels
  fanning out independently per target, and routing from a JSON config file
  (`node_key` × `level`, walk-down + fallback). Secrets live only in the
  environment — the sidecar refuses a config containing password/token keys —
  and the composed email subject is newline-collapsed at the header boundary
  (header-injection guard). One artifact for both managed and BYO operation;
  `notify/check_notify.py` joins the gate with 9 declared mutation targets.
- The `approval_overdue` webhook body is now a **declared contract v1**:
  additive-only fields, and a breaking change ships as a new event name
  (`approval_overdue.v2`), never as a mutation. Declared in the API reference
  §14 (EN/TH), `input-adapter-contract.md` §7.1, and machine-readably as a
  `webhooks:` section + `ApprovalOverdueEvent` schema in `openapi.yaml`
  (bumped to 1.4.0); `scripts/check_docs.py` now fails if any copy of the
  declaration vanishes, and pins EN/TH heading-level parity.
- `docs/plans/atlas-notify-plan.md` — the plan for promoting the POC receiver
  into a deployable `notify/` sidecar (SQLite dedup + SMTP + Telegram), with
  the deliberately deferred items (LINE, calendars, routing UI) recorded.
- Approval SLA reminders. A pending human approval ages in the scheduler tick and
  emits a signed `approval_overdue` webhook once per configured threshold
  (`policy.approval_webhook_url` / `policy.approval_overdue_hours`, defaulting to
  `ATLAS_APPROVAL_WEBHOOK_URL` / `ATLAS_APPROVAL_OVERDUE_HOURS`). The position in
  the hours list is the escalation level. Migration 017 adds
  `approvals.overdue_level` and `deliveries.payload`.
- `POST /api/workflows/{id}/test-approval-webhook` sends one synthetic reminder to
  the URL the sweep would really use, writing no delivery row, so a wrong receiver
  surfaces in a second rather than at the first real threshold days later.
- `poc/approval_reminder_receiver.py`, a runnable stdlib reference receiver —
  Atlas only POSTs, so the half that turns a delivery into a message to a person
  has to be built, and nothing said so.
- The AI builder context gained a per-type trigger contract, a `dsl_boundary`
  block, and exported vocabulary constants locked to the validator by a
  set-equality check.

### Fixed

- **Time parked at a human gate no longer counts against `policy.max_minutes`.**
  It was wall clock from `started_at`, so an approval answered later than
  `max_minutes` (default 30 minutes) was recorded `approved` and then the run
  failed — the node that approval authorized never dispatched, and the approver
  saw their decision accepted and discarded.
- `SIGTERM` now runs the same shutdown as Ctrl+C. It previously terminated the
  process outright, skipping every `finally`, which is the signal
  `systemctl stop` sends — so the deployed shutdown path was the ungraceful one.
- A model reply wrapped in a Markdown fence is parsed instead of costing a paid
  retry, and non-object items in a draft's `triggers` are dropped with a warning
  quoting each rather than failing the whole draft.

- Workflow status is now execution policy, enforced at every start path by one
  shared guard (`ensure_workflow_runnable`): `draft` allows explicit test runs
  only, `active` allows test and production, `disabled` blocks every run.
  `POST /api/workflow-runs` accepts `execution_mode` (`test` | `production`,
  omitted = `production` so legacy callers fail closed against drafts). A status
  refusal is `409` with the stable body
  `{"error": "workflow_not_runnable", "reason": …, "status": …}` and creates no
  run; trigger fire always uses production mode and records the refusal as a
  `failed` trigger event. `status` is validated against the closed vocabulary
  `draft`/`active`/`disabled` on create and update (create still defaults to
  `draft`), status changes are audited as `workflow_definition.status_change`
  with the old/new pair, and migration 016 backfills pre-enforcement rows to
  `active` (preserving explicit `disabled`, audited as
  `workflow_definition.status_backfill`) so no existing workflow stops running.
  Hermetic coverage: `scripts/check_workflow_status.py` in the gate.
- Added held runs: `POST /api/workflow-runs` accepts `"hold": true` to create a
  born-paused run so input files can be attached race-free before an explicit
  resume starts it (event `run_created_held`, audit `workflow.run_created_held`).
- Added the `document_brief` bundled solution pack — a file-in/file-out demo
  (held run → `upload_*` handoff → analyst writes `executive_brief.md` →
  human review), plus a packs check that validates and imports every bundled
  pack on a bare database.

- Added the node field `collect_required` (boolean, default `false`): a workflow
  worker/manager node that declares `collect_files` can now fail the NODE when
  the collection produced no artifact, instead of completing silently with no
  files. The job itself still succeeds — collection never changes a job outcome.
  Requires `collect_files`; the `document_brief` pack's analyst node uses it.
- Added a `warnings` array to the workflow create, update, and validate responses.
  It reports fields that are accepted but inert — currently `collect_files` on a
  node that is not a `worker`/`manager`, which older graphs may carry and which
  has no runtime effect. Such graphs still save, so no existing definition breaks.
  `POST /api/packs/import` returns the same array, named per workflow, so importing
  a bundle is not a quieter way to introduce the field. Workflow read responses
  carry it too (inside each definition), and the ops console shows it as a banner
  on the run detail so an operator sees why a declared setting had no effect.
- Added a windowed global artifact listing endpoint, `GET /api/artifacts`, with
  truthful totals and an opt-in metadata-only view with strict selectors.
- Added `workflow.interface` v1 as an additive input/output contract for
  workflow definitions, direct runs, trigger fires, run snapshots, and solution
  packs, with ADR 0002 documenting the contract.
- Added in-console approval handling and a self-hosted documentation page to the
  embedded ops console.

### Changed

- Slimmed the embedded dashboard into a minimal NT-styled ops console while
  clarifying that the full workflow-authoring frontend lives in `flow-designer`.
- Improved ops-console copy, mobile behavior, accessibility, error states,
  confirmation flows, and audit depth.
- Changed `POST /api/workflow-runs/{run_id}/files` to reject uploads onto a run
  that already finished (`succeeded`, `failed`, `cancelled`) with `409` instead
  of a silent `201`: such a file can never be pushed to a worker or read by a
  node, so it only became a stranded artifact that looked like a successful
  attachment. Every non-terminal run state still accepts uploads. The state is
  re-checked atomically with the artifact insert, so a run cancelled or finished
  while the body is still streaming in is also rejected.

### Fixed

- Fixed a workflow node's job being linked to its runtime node only after dispatch
  had already started: a fast worker could finish and be collected first, keying
  that node's files `files.<relpath>` with a null run id — detached from the run,
  unmatched by `push_files` globs, and read as "no artifacts" by
  `collect_required`. The link is now written before the job service dispatches.
- Fixed a workflow node's file collection failing invisibly at run level: the
  collection outcome is now mirrored onto the run timeline as `files.collected`
  (`count`/`requested`) or `files.collection_failed` (redacted `error`/
  `requested`) with the node key — counts only, never a file list. Standalone
  jobs are unchanged.
- Fixed `push_files` intents being dropped silently on edges taken by the
  human-gate decision path (and lost on restart mid-run): push intents now ride
  the run's persisted counters, so a gate may sit between a collector and the
  worker that receives its files.
- Closed a direct `run_workflow` bypass around workflow-interface validation and
  widened coverage for interface edge cases.
- Fixed finite-number validation to use `math.isfinite`.

## [0.2.0] - 2026-07-21

[Release notes](docs/RELEASE_NOTES_v0.2.0.md)

### Added

- Added per-instance identity and access control: users, admin/operator/viewer/
  auditor RBAC, per-user API tokens, dashboard login/logout, and authenticated
  audit actors.
- Added bounded dashboard sessions, login rate limiting, and HTTP/1.1
  keep-alive hardening for rejected requests with unread bodies.
- Added idempotent usage metering, token capture from workers, non-billable cost
  estimates, signed JSON/CSV usage exports, a dashboard Usage view, and
  run-count threshold alerts.
- Added Atlas Fleet as a separate instance registry and provisioning component,
  with health checks, usage pull, CDR export, and token sidecar handling.
- Added government solution packs, additive `/api/packs` endpoints, pack import/
  export, pack signing, and local registry readiness.
- Added BYOK key-injection tooling and managed-inference readiness documentation.
- Added Input Adapter ingress for source envelopes and provenance audit, plus
  signed outbound delivery with retry, dead-lettering, and delivery APIs.
- Added thClaws worker integration milestones: tested worker contract, structured
  event parsing, job timelines, async callback execution, advisory worker state,
  file collection, and file handoff through thClaws Job Artifacts and
  `POST /v1/inputs`.
- Added an NT design-system dashboard refresh, full API coverage in the
  dashboard, and a headless API/static-UI split with CORS configuration.
- Added workflow UX support: cursor-paged run events, optimistic workflow saves,
  workflow-level `default_reply`, and SSE keepalive frames.
- Added observability and compliance closeout items: metrics endpoint, audit
  export, artifact classification, and purge support.
- Added versioned migrations, production deployment tooling, backup/restore
  support, request logging options, static analysis, stress checks, parser fuzz,
  mypy, and release-gate documentation.
- Added the silo multi-tenancy ADR and guard that keeps `tenant_id` out of Atlas
  core.

### Changed

- Kept `/api/*` changes additive; existing endpoint paths and response shapes
  were not intentionally changed.
- Replaced earlier sync-tar file collection and handoff assumptions with the
  shipped thClaws Job Artifacts plus `POST /v1/inputs` path.
- Clarified the threat model, accepted residual risks, release baseline, and
  bug-hunt workflow.

### Removed

- Removed the legacy workspace sync/tar extraction path from the shipped
  collect/handoff workflow paths.

### Fixed

- Closed multiple adversarial bug-hunt findings across workflow state
  transitions, callback convergence, delivery attempts, file handoff, artifact
  validation, worker routing, session binding, trigger dedupe, migrations, and
  restart recovery.
- Fixed stored-XSS exposure, authenticated artifact download handling, unsafe
  query-token authentication outside SSE streams, stream termination handling,
  worker health ranking, workflow trigger enablement, stale workflow saves, and
  dashboard visibility issues.
- Hardened atomic durable writes, guarded SQL/urlopen usage, CSV/env injection
  handling, pack workspace ownership, backup completeness, provision rollback,
  and sidecar writes.

### Security

- Added authenticated encryption support for worker tokens when
  `ATLAS_SECRET_KEY` is set.
- Added HMAC signing for usage exports, pack bundles, worker callbacks, and
  outbound deliveries.
- Added URL, DNS-rebind, credential-leak, callback-token, and artifact-path
  guards across outbound delivery, async callbacks, file collection, and file
  handoff.

## [0.1.0] - 2026-06-29

### Added

- Added the initial Atlas control plane for coordinating `thclaws --serve`
  workers with SQLite persistence and no external runtime dependencies.
- Added worker registration, health/capability polling, workspace mapping,
  manual and automatic routing, conversations, job submission, streaming output,
  event replay, cancellation, and audit logging.
- Added the baseline workflow engine: definitions, runs, condition edges,
  guarded loops, fan-out, `all`/`any` joins, workflow APIs, approval gates,
  manager workers, templates, prompt rendering, validation, and observability.
- Added text/JSON artifacts, binary file artifacts, upload/download APIs, and
  workflow-builder draft/explain/repair/suggestion APIs.
- Added the embedded browser dashboard with sidebar navigation and views for
  workers, workspaces, jobs, workflows, runs, artifacts, audit, and setup.
- Added the first documentation set: README, documentation index, bilingual web
  guides, concepts reference, API reference, OpenAPI spec, workflow examples,
  visual workflow builder specification, architecture/planning docs, and license.

[Unreleased]: https://github.com/kaebmoo/atlas-control-plane/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/kaebmoo/atlas-control-plane/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/kaebmoo/atlas-control-plane/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/kaebmoo/atlas-control-plane/releases/tag/v0.1.0
