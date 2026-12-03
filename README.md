# Atlas Control Plane

Atlas is a standalone control plane for coordinating many `thclaws --serve`
workers. It ships a minimal browser ops console (fleet, live jobs, workflow-run
monitoring, audit, deliveries, usage, accounts). Ad-hoc job submission with
routing/handoff is API-only; workflow authoring, approvals, and triggers are
done through [flow-designer](https://github.com/kaebmoo/flow-designer), the full
operator frontend built on Atlas's API, or directly through the REST API.

It is intentionally separate from thClaws. Atlas does not patch, fork, or depend
on private thClaws internals. Each machine runs thClaws as a worker runtime, and
Atlas talks to the HTTP APIs thClaws already exposes today:

- `GET /healthz`
- `GET /v1/agent/info`
- `POST /agent/run`

The goal is to make one operator-facing surface that can route work to the right
machine, stream results live, preserve job/session history, and chain workers
together into practical multi-agent workflows.

## Current Status

See [Atlas status (English)](docs/status-en.md) and [Atlas status (Thai)](docs/status-th.md)
for shipped capabilities, guarantee limits, and the roles of the product GUI and embedded console.

Atlas currently supports:

- Per-instance users, admin/operator/viewer/auditor/approver RBAC, per-user API tokens,
  dashboard login/logout, and authenticated audit actors.
- Authenticated encryption for worker tokens when `ATLAS_SECRET_KEY` is set.
- Idempotent per-job and per-workflow-run usage metering, admin/auditor JSON/CSV
  usage export, and HMAC-signed files for air-gapped transfer.
- Approval SLA: a pending human approval ages in the scheduler tick and emits a
  signed `approval_overdue` webhook at each configured escalation threshold; time
  spent waiting at a gate does not count against `policy.max_minutes`.
- Multiple thClaws workers, one per machine or runtime.
- Workspace mapping per worker.
- Worker polling and capability snapshots.
- Manual routing by worker or workspace.
- Auto routing by conversation binding, worker status, workspace key, company,
  tags, role, and prompt hints.
- Job creation, status tracking, streaming output, event replay, and audit log.
- SQLite persistence with no external database requirement.
- A minimal embedded ops console for workers, workspaces, live job streams,
  workflow-run monitoring, audit, usage, and account setup.
- Best-effort cancellation at the Atlas layer.
- Single-step handoff: when job A succeeds, Atlas can automatically start job B
  on another worker and pass job A's result into job B's prompt.
- Workflow definitions, workflow runs, condition edges, guarded loops,
  fan-out, and `all`/`any` joins without worker jobs for join nodes.
- Text/JSON artifacts, manual artifact APIs, webhook and internal event triggers,
  trigger dedupe, and trigger event history.
- Workflow run lifecycle events, pause/resume/cancel controls, and runtime
  worker/time policy enforcement. Resume skips completed nodes.
- Human approval gates, approval audit events, and iteration-based approval
  policy enforcement without creating worker jobs for gates.
- Bounded manager nodes that propose next actions as strict JSON while Atlas
  validates edges, artifacts, routes, workspaces, and execution guards.
- Validated workflow-builder APIs for draft, explain, repair, and trigger
  suggestions.
- Four built-in workflow templates available from the API.
- Non-saving Explain/Repair drafts, trigger enable/disable, and validated
  worker suggestions via the API.
- Integer budget-unit enforcement, configurable failure continuation, human
  branch choices, and quorum joins.
- Bounded binary file artifacts with SHA-256 metadata and secure downloads.
- Explicit restart recovery that never retries an interrupted worker job
  without operator authorization.
- Input Adapter ingress: any source (LINE, email via n8n, a web form, or
  another system) POSTs one JSON envelope (business fields plus a reserved
  `_meta` object) to an existing trigger/run endpoint, and async execution
  (`execution: "callback"`) lets a worker deliver its terminal result later via
  a per-dispatch signed callback token instead of holding a stream open.
- Return Path: signed outbound webhook delivery (`X-Atlas-Signature`) of a
  completed workflow run's result to an allowlisted `callback_url`, with
  bounded automatic retry, manual redelivery, and a deliveries list/detail API.

This is enough to run simple real workflows such as:

```text
Reporter worker -> Anchor worker
Research worker -> Writer worker
Coder worker    -> Reviewer worker
```

The workflow implementation checklist is in
[docs/plans/workflow-engine-coding-plan.md](docs/plans/workflow-engine-coding-plan.md).

## User Documentation

- [Changelog](CHANGELOG.md)
- [Documentation Index](docs/README.md)
- [คู่มือใช้งานผ่านเว็บ (ภาษาไทย)](docs/guides/web-user-guide-th.md)
- [Web User Guide (English)](docs/guides/web-user-guide-en.md)
- [API Reference](docs/specs/api-reference-en.md) ·
  [ภาษาไทย](docs/specs/api-reference-th.md) · [OpenAPI](docs/specs/openapi.yaml)
- [Visual Workflow Builder Specification](docs/specs/workflow-visual-builder-spec-en.md) ·
  [ภาษาไทย](docs/specs/workflow-visual-builder-spec-th.md)
- [Workflow Examples](docs/workflow-examples.md)
- [Demo Script](docs/demo-script.md)
- [Workflow Engine Coding Plan](docs/plans/workflow-engine-coding-plan.md)

## Core Concepts

### Worker

A worker is one running thClaws server:

```text
Local thClaws       -> http://127.0.0.1:4317
Local thClaws 2     -> http://127.0.0.1:4318
Company Mac         -> http://100.x.y.z:4317
```

Workers have:

- `name`: human-friendly label.
- `base_url`: thClaws serve URL.
- `token`: thClaws `THCLAWS_API_TOKEN`.
- `role`: what this worker is good at, such as `reporter`, `anchor`, `coder`.
- `tags`: routing hints, such as `personal`, `news`, `finance`, `company-a`.

### Workspace

A workspace is a project directory on a specific worker.

The same `workspace_key` may exist on multiple workers:

```text
Worker A -> workspace_key: thclaws -> /Users/seal/Documents/GitHub/thClaws
Worker B -> workspace_key: thclaws -> /home/user/thClaws
```

The `workspace_dir` is resolved on the worker machine, not on the Atlas machine.

Workers do not strictly require workspaces. If Atlas runs a job against a worker
without a workspace, thClaws uses the directory where `thclaws --serve` was
started. In practice, each worker should have at least one default workspace so
routing stays explicit and debuggable.

### Job

A job is one execution request routed to one worker. Atlas stores:

- prompt
- selected worker and workspace
- state
- thClaws session id when available
- streamed text
- event log
- errors
- parent/child handoff relationship

### Conversation

A conversation lets Atlas continue against the same thClaws session. Existing
conversation bindings are preferred before broad auto routing.

### Handoff

A handoff is a one-step chain:

```text
Job A succeeds -> Atlas creates Job B
```

The child prompt can include:

- `{result}`: assistant output from the source job.
- `{source_prompt}`: original prompt of the source job.
- `{source_job_id}`: source job id.

Example:

```text
You are a news anchor.
Read this report as a clear broadcast script.

{result}
```

### Usage Event

Atlas records one idempotent usage event when a job finishes and one when a
workflow run finishes. Workflow-run count is the headline consumption unit;
job count, budget units, and wall-clock seconds remain raw measures for Fleet
and NT billing mediation. Model/token fields are visibility-only under BYOK.
Metering is a failure-isolated side effect and cannot change a job or workflow
outcome.

## Requirements

- Python 3.11+ recommended. The current local environment uses Python 3.14.
- thClaws built or installed on each worker machine.
- Network reachability from Atlas to each worker URL.
- `THCLAWS_API_TOKEN` configured on each thClaws worker.

No Python package installation is required. Atlas uses only the Python standard
library and browser-native HTML/CSS/JavaScript.

## Run Atlas

```bash
cd /Users/seal/Documents/GitHub/atlas-control-plane
python3 -m atlas --host 127.0.0.1 --port 8787
```

Or:

```bash
cd /Users/seal/Documents/GitHub/atlas-control-plane
./scripts/run.sh
```

Open:

```text
http://127.0.0.1:8787
```

SQLite state is stored at:

```text
./data/atlas.sqlite
```

`data/` is ignored by Git because it may contain local worker URLs, cached
capabilities, job output, and audit history.

For production, use `./scripts/run-prod.sh` (requires `ATLAS_SECRET_KEY`, keeps the
auth bypass off, enables request logging) behind a TLS reverse proxy — see
[docs/ops/deployment.md](docs/ops/deployment.md).

### One-command demo stack

```sh
python3 scripts/demo_stack.py            # default port 8787; --port 0 picks a free port
```

One command starts the real Atlas on a temporary database with a scripted mock
worker. It imports the bundled packs, creates demo users (`demo-admin`,
`demo-operator`, `demo-approver`, `demo-viewer`, `demo-auditor`) and leaves one
"Citizen complaint handling" run parked at its human gate.

- It binds to loopback only. Authentication stays on, and `ATLAS_*` environment
  variables and `.env` are ignored.
- Passwords are generated per run and printed to the terminal at startup. They
  are never written to disk.
- Ctrl+C waits briefly for in-flight work, then removes the temporary data. A
  second Ctrl+C force-quits and leaves the temporary directory behind.
- The parked run's gate shows separation of duties: it is restricted to the
  `approver` role and excludes the requester. `demo-operator` started the run and
  cannot approve it; sign in as `demo-approver` to decide. The stack sets this on
  its own copy of the workflow, and the bundled pack is unchanged.
- Only "Citizen complaint handling" runs end to end against the mock worker.
  "Document Brief" collects files and needs a real thClaws worker.

Use it for demos and GUI work, such as pointing flow-designer at it. It is not for
production.

## Start thClaws Workers

On each machine, start thClaws with a token and a unique port.

Worker 1:

```bash
cd /Users/seal/Documents/GitHub/thClaws

THCLAWS_API_TOKEN="dev-token-1" \
thclaws --serve --bind 127.0.0.1 --port 4317
```

Worker 2:

```bash
cd /Users/seal/Documents/GitHub/thClaws

THCLAWS_API_TOKEN="dev-token-2" \
thclaws --serve --bind 127.0.0.1 --port 4318
```

If `thclaws` is not installed in `PATH`, run from the thClaws repository:

```bash
cd /Users/seal/Documents/GitHub/thClaws

THCLAWS_API_TOKEN="dev-token-1" \
cargo run --features gui --bin thclaws -- \
  --serve --bind 127.0.0.1 --port 4317
```

Health check:

```bash
curl http://127.0.0.1:4317/healthz
```

Expected response:

```text
ok
```

Capability check:

```bash
curl -H "Authorization: Bearer dev-token-1" \
  http://127.0.0.1:4317/v1/agent/info
```

## Add Workers In The Dashboard

Open Atlas and go to the **Fleet** view in the left navigation:

1. Click **+ Add worker** in the Workers card header.
2. Fill:

```text
Name:     Local thClaws
Base URL: http://127.0.0.1:4317
Token:    dev-token-1
Role:     reporter
Tags:     local,news,reporter
```

3. Save.

Atlas automatically polls the worker after save. If the worker is reachable and
the token is correct, status becomes `online`.

Add another worker:

```text
Name:     Local thClaws 2
Base URL: http://127.0.0.1:4318
Token:    dev-token-2
Role:     anchor
Tags:     local,news,anchor
```

When editing an existing worker, leave the token blank to keep the stored token.

## Add Workspaces

In the **Fleet** view, click **+ Add workspace** in the Workspaces card header.

Example:

```text
Worker:    Local thClaws
Key:       thclaws
Directory: /Users/seal/Documents/GitHub/thClaws
Company:   Personal
Tags:      local,rust,agents
```

Then add the same key for another worker if needed:

```text
Worker:    Local thClaws 2
Key:       thclaws
Directory: /Users/seal/Documents/GitHub/thClaws
Company:   Personal
Tags:      local,anchor
```

The same workspace key can be reused across different workers. Atlas stores the
unique record as `(worker_id, workspace_key)`.

## Run A Simple Job

There is no ad-hoc job composer in the dashboard or in flow-designer today —
submitting a one-off prompt is done through the API (see **Submit A Handoff
Job** under [API Examples](#api-examples) below; omit `handoff` for a plain,
non-chained job). Watch it run in the dashboard's **Jobs** view or in
flow-designer.

If both `worker_id` and `workspace_id` are omitted, Atlas resolves a route by:

1. explicit workspace, if given
2. explicit worker, if given
3. existing conversation/session binding
4. scored candidates using worker status, workspace key, company, tags, role,
   and prompt hints

For testing, pass an explicit `workspace_id` to avoid ambiguity.

## Reporter To Anchor Handoff

This is the first supported workflow pattern. It is submitted through the API
today — there is no handoff UI in the dashboard or in flow-designer.

Example setup:

```text
Local thClaws    role=reporter
Local thClaws 2  role=anchor
```

Submit the reporter job with a `handoff` block targeting the anchor worker
(full example under **Submit A Handoff Job** in [API Examples](#api-examples)):

```json
{
  "prompt": "Find one concise technology news item and summarize the facts.",
  "worker_id": "wrk_reporter",
  "handoff": {
    "enabled": true,
    "worker_id": "wrk_anchor",
    "prompt": "You are a news anchor.\nTurn the reporter's notes into a broadcast-ready script.\nDo not add facts that are not in the source.\n\n{result}"
  }
}
```

When the reporter job succeeds, Atlas creates a child job on the anchor worker.
`GET /api/jobs/{id}` on the parent shows its handoff state (armed, started, or
error); the child job's record links back via `parent_job_id`.

## API Examples

### Add Worker

```bash
curl -sS -X POST http://127.0.0.1:8787/api/workers \
  -H 'content-type: application/json' \
  -d '{
    "name": "Local thClaws",
    "base_url": "http://127.0.0.1:4317",
    "token": "dev-token-1",
    "role": "reporter",
    "tags": "local,news,reporter"
  }'
```

### Poll Worker

```bash
curl -sS -X POST http://127.0.0.1:8787/api/workers/wrk_xxx/poll
```

### Add Workspace

```bash
curl -sS -X POST http://127.0.0.1:8787/api/workspaces \
  -H 'content-type: application/json' \
  -d '{
    "worker_id": "wrk_xxx",
    "workspace_key": "thclaws",
    "workspace_dir": "/Users/seal/Documents/GitHub/thClaws",
    "company": "Personal",
    "tags": "rust,agents"
  }'
```

### Submit A Handoff Job

```bash
curl -sS -X POST http://127.0.0.1:8787/api/jobs \
  -H 'content-type: application/json' \
  -d '{
    "prompt": "Find one concise technology news item.",
    "worker_id": "wrk_reporter",
    "handoff": {
      "enabled": true,
      "worker_id": "wrk_anchor",
      "prompt": "You are a news anchor. Read this as a broadcast script.\\n\\n{result}"
    }
  }'
```

### Stream Job Events

```bash
curl -N http://127.0.0.1:8787/api/jobs/job_xxx/events?after=0
```

### Create A Workflow

```bash
curl -sS -X POST http://127.0.0.1:8787/api/workflows \
  -H 'content-type: application/json' \
  -d '{
    "name": "Reporter to Anchor",
    "graph": {
      "start": "reporter",
      "nodes": [
        {
          "id": "reporter",
          "type": "worker",
          "worker_id": "wrk_reporter",
          "prompt": "Find facts about: {input.topic}",
          "outputs": ["notes"]
        },
        {
          "id": "anchor",
          "type": "worker",
          "worker_id": "wrk_anchor",
          "prompt": "Turn this into a script: {artifact.notes}",
          "outputs": ["script"]
        }
      ],
      "edges": [
        {"from": "reporter", "to": "anchor", "condition": {"type": "always"}}
      ]
    },
    "policy": {"max_jobs": 5}
  }'
```

### Run A Workflow

```bash
curl -sS -X POST http://127.0.0.1:8787/api/workflow-runs \
  -H 'content-type: application/json' \
  -d '{
    "workflow_definition_id": "wfd_xxx",
    "input": {"topic": "technology news"}
  }'
```

Artifacts are named workflow-run results. A worker node creates one when it
declares `outputs`; later nodes read it with `{artifact.KEY}`. They are distinct
from the raw job output shown in Jobs. See the
[artifact reference](docs/concepts-en.md#9-artifact-kinds) or
[คำอธิบายภาษาไทย](docs/concepts-th.md#9-ชนิด-artifact).

List artifacts for a run:

```bash
curl -sS http://127.0.0.1:8787/api/workflow-runs/wfr_xxx/artifacts
```

Create a manual JSON artifact:

```bash
curl -sS -X POST http://127.0.0.1:8787/api/artifacts \
  -H 'content-type: application/json' \
  -d '{"run_id":"wfr_xxx","key":"invoice","kind":"json","content":{"total":3}}'
```

### Approve Or Reject A Human Gate

Add a control-plane node to the workflow graph:

```json
{
  "id": "publish_approval",
  "type": "human_gate",
  "label": "Approve publication",
  "reason": "Review the final artifact before publishing"
}
```

When execution reaches the gate, Atlas creates no worker job. The run changes
to `waiting_for_human` and the dashboard shows `Approve` and `Reject` controls.
The same actions are available through the API:

```bash
curl -sS 'http://127.0.0.1:8787/api/approvals?state=pending'

curl -sS -X POST http://127.0.0.1:8787/api/approvals/apr_xxx/approve
curl -sS -X POST http://127.0.0.1:8787/api/approvals/apr_xxx/reject
```

Approval resumes the staged outgoing edges. Rejection fails the run. Repeated
decisions return an error and do not schedule downstream nodes again.

Choice gates declare `choices` and use `human_selected` edges. Decide them with
`POST /api/approvals/{id}/choose` and `{"choice":"publish"}`.

### Run A Manager Node

A `manager` node uses a normal worker job but must return only the
`manager_decision_v1` JSON contract:

```json
{
  "stop": false,
  "reason": "Research is ready for writing.",
  "next": [
    {
      "node": "writer",
      "input_artifacts": ["research"],
      "instructions": "Write a concise draft."
    }
  ]
}
```

Manager outgoing edges use `manager_selected`, with `target` equal to the edge
destination. Atlas rejects the whole proposal before downstream scheduling if
any target, edge, artifact, worker/workspace route, or execution guard is
invalid. Accepted and rejected decisions are visible in run events and audit
(`GET /api/workflow-runs/{id}/events`, `GET /api/audit`); neither the embedded
dashboard nor flow-designer currently has a dedicated manager-decision panel.

### Draft A Workflow

Configure a worker with role or tag `workflow_builder`, then:

```bash
curl -sS -X POST http://127.0.0.1:8787/api/workflows/draft \
  -H 'content-type: application/json' \
  -d '{"plain_language_prompt":"Build a reporter -> fact checker -> anchor workflow"}'
```

### Create And Fire A Trigger

```bash
curl -sS -X POST http://127.0.0.1:8787/api/workflow-triggers \
  -H 'content-type: application/json' \
  -d '{
    "workflow_definition_id": "wfd_xxx",
    "name": "Manual publish",
    "type": "manual"
  }'
```

```bash
curl -sS -X POST http://127.0.0.1:8787/api/workflow-triggers/wtr_xxx/fire \
  -H 'content-type: application/json' \
  -d '{"payload":{"topic":"technology news"},"dedupe_key":"manual-001"}'
```

Interval schedules use `{"interval_minutes": 15}`. Daily local schedules use
`{"daily_time": "09:30"}`.

Trigger types are `manual`, `schedule`, `webhook`,
`workflow_run_completed`, `artifact_created`, and `worker_status_changed`.
Webhook callers use the same `/fire` endpoint with a stable `dedupe_key`.
Internal event triggers are fired by Atlas and cannot be fired manually.

## API Surface

- `GET /healthz` (unauthenticated liveness probe)
- `GET /api/health`
- `GET /api/workers`
- `POST /api/workers`
- `POST /api/workers/poll`
- `GET /api/workers/{id}`
- `POST /api/workers/{id}/poll`
- `POST /api/workers/{id}/sync-mode`
- `DELETE /api/workers/{id}`
- `GET /api/workspaces`
- `POST /api/workspaces`
- `GET /api/workspaces/{id}`
- `DELETE /api/workspaces/{id}`
- `GET /api/conversations`
- `POST /api/conversations`
- `POST /api/routes/resolve`
- `GET /api/jobs`
- `POST /api/jobs`
- `GET /api/jobs/{id}`
- `GET /api/jobs/{id}/events`
- `POST /api/jobs/{id}/cancel`
- `GET /api/jobs/{id}/artifacts`
- `POST /api/worker-callbacks/{id}` (worker-only terminal delivery for `execution: "callback"` jobs)
- `GET /api/workflows`
- `POST /api/workflows`
- `POST /api/workflows/draft`
- `POST /api/workflows/suggest-workers`
- `GET /api/workflows/{id}`
- `PUT /api/workflows/{id}`
- `DELETE /api/workflows/{id}`
- `POST /api/workflows/{id}/validate`
- `POST /api/workflows/{id}/explain`
- `POST /api/workflows/{id}/repair`
- `POST /api/workflows/{id}/suggest-triggers`
- `POST /api/workflows/{id}/test-approval-webhook` (one synthetic `approval_overdue` reminder to the resolved webhook, instead of waiting days for a real one)
- `GET /api/workflow-templates`
- `GET /api/packs`
- `POST /api/packs/import`
- `GET /api/packs/{id}/export`
- `GET /api/workflow-runs`
- `POST /api/workflow-runs`
- `GET /api/workflow-runs/{id}`
- `GET /api/workflow-runs/{id}/artifacts`
- `POST /api/workflow-runs/{id}/files?key=...`
- `GET /api/workflow-runs/{id}/events`
- `POST /api/workflow-runs/{id}/pause`
- `POST /api/workflow-runs/{id}/resume`
- `POST /api/workflow-runs/{id}/cancel`
- `POST /api/workflow-runs/{id}/deliver` (manually (re)send the signed result to `_meta.reply.callback_url`)
- `GET /api/approvals`
- `POST /api/approvals/{id}/approve`
- `POST /api/approvals/{id}/reject`
- `POST /api/approvals/{id}/choose`
- `GET /api/artifacts/{id}`
- `GET /api/artifacts/{id}/content`
- `POST /api/artifacts`
- `GET /api/workflow-triggers`
- `POST /api/workflow-triggers`
- `GET /api/workflow-triggers/{id}`
- `PUT /api/workflow-triggers/{id}`
- `DELETE /api/workflow-triggers/{id}`
- `POST /api/workflow-triggers/{id}/fire`
- `GET /api/workflow-triggers/{id}/events`
- `GET /api/audit`
- `GET /api/audit/verify` (admin/auditor only)
- `GET /api/usage?from=&to=&format=json|csv` (admin/auditor only)
- `GET /api/metrics` (aggregate operational counters; any authenticated role)
- `GET /api/deliveries?run_id=&status=` (list outbound deliveries; operator/auditor)
- `POST /api/deliveries/{id}/retry` (one bounded manual re-attempt; operator)
- `POST /api/auth/login`
- `POST /api/auth/logout`
- `GET /api/me`
- admin-only CRUD under `/api/users` and `/api/tokens`

## Configuration

Environment variables:

```text
ATLAS_HOST=127.0.0.1
ATLAS_PORT=8787
ATLAS_HOME=.
ATLAS_DB=./data/atlas.sqlite
ATLAS_API_TOKEN=
ATLAS_LOOPBACK_NO_AUTH=false
ATLAS_SECRET_KEY=
ATLAS_REQUEST_TIMEOUT=30
ATLAS_UPLOAD_DIR=./data/uploads
ATLAS_MAX_UPLOAD_BYTES=10485760
ATLAS_REQUEST_LOG=false
ATLAS_REQUIRE_SIGNED_PACKS=false
ATLAS_PUBLIC_BASE_URL=
ATLAS_CALLBACK_TIMEOUT_SECONDS=3600
ATLAS_OUTBOUND_ALLOWLIST=
ATLAS_OUTBOUND_MAX_ATTEMPTS=5
ATLAS_OUTBOUND_TIMEOUT=10
ATLAS_APPROVAL_WEBHOOK_URL=
ATLAS_APPROVAL_OVERDUE_HOURS=
```

[`.env.example`](.env.example) carries every name the code reads — more than the list above — with the reason for each;
copy it to `.env` for local development. The `scripts/run.sh` development launcher
loads that repo-local file and exports its values before starting Atlas. A direct
`python3 -m atlas` invocation still requires the shell export shown below:

```bash
set -a; source .env; set +a
python3 -m atlas
```

Under systemd, use its own `EnvironmentFile` instead (see
[docs/ops/deployment.md](docs/ops/deployment.md)).

`ATLAS_APPROVAL_WEBHOOK_URL` and `ATLAS_APPROVAL_OVERDUE_HOURS` (comma-separated
ascending hours, e.g. `72,168`) are the deployment defaults for approval-overdue
reminders; each workflow may override both through `policy.approval_webhook_url` and
`policy.approval_overdue_hours`. With no URL configured anywhere the sweep is inert.
The URL is subject to `ATLAS_OUTBOUND_ALLOWLIST` like every other delivery, and it must
point at a receiver you run — Atlas only POSTs a signed body, it sends no email or chat
([`poc/approval_reminder_receiver.py`](poc/approval_reminder_receiver.py) is a runnable
reference, and [`notify/`](notify/README.md) is the deployable sidecar with durable
dedup + SMTP/Telegram channels). The POSTed body is a declared **contract v1** —
additive-only, with any breaking change arriving as a new event name — so a receiver
written today keeps working (see
[docs/specs/api-reference-en.md](docs/specs/api-reference-en.md) §14).

`ATLAS_REQUEST_LOG=true` emits one JSON line per request to stderr (method, path,
status, client, duration); it leaves response bodies unchanged and is off by default.

`ATLAS_HOME` sets the root used to build the *default* `ATLAS_DB`/`ATLAS_UPLOAD_DIR`
paths when those are left unset (defaults to the current working directory). If you
set `ATLAS_DB` or `ATLAS_UPLOAD_DIR` explicitly, a relative path resolves against the
process's current working directory, not `ATLAS_HOME` — use an absolute path if the
service's cwd isn't guaranteed. `ATLAS_PUBLIC_BASE_URL`
is the externally reachable Atlas base URL that workers deliver
`execution: "callback"` job results to; leaving it unset rejects callback
jobs at submit time. `ATLAS_CALLBACK_TIMEOUT_SECONDS` bounds how long Atlas
waits for that callback before reaping the job. `ATLAS_OUTBOUND_ALLOWLIST` is
a comma-separated list of hosts/CIDRs the Return Path (`OB-1`) may deliver
signed webhooks to — an empty allowlist disables outbound delivery entirely.
`ATLAS_OUTBOUND_MAX_ATTEMPTS` and `ATLAS_OUTBOUND_TIMEOUT` bound its retry
count and per-attempt timeout. `ATLAS_REQUIRE_SIGNED_PACKS` rejects
unsigned/unverifiable solution-pack imports when set.

Create the first administrator (the token is printed once):

```bash
python3 -m atlas.admin create-admin admin
```

Atlas stores only password and API-token hashes. Roles are `admin`, `operator`,
`viewer`, `auditor`, and `approver` (read plus approval decisions only). Use `python3 -m atlas.admin --help` for user and token
management commands.

`ATLAS_API_TOKEN`, when set, remains accepted as a legacy bootstrap admin token.
For explicit local development without auth:

```bash
ATLAS_LOOPBACK_NO_AUTH=true python3 -m atlas
```

This bypass applies only to clients seen as `127.0.0.1` or `::1`. Production
defaults require a valid bearer token. Authenticated API calls include:

```text
Authorization: Bearer <per-user-api-token>
```

For remote access, put Atlas behind a VPN, Tailscale, SSH tunnel, or a real TLS
reverse proxy with authentication. For a production runbook (secure launcher,
systemd unit, reverse-proxy TLS/gzip/size limits, request logging) see
[docs/ops/deployment.md](docs/ops/deployment.md); for backups see
[docs/ops/backup-restore.md](docs/ops/backup-restore.md).

## Usage Metering And Offline Export

Administrators and auditors can read a period from the raw per-instance ledger:

```bash
curl -H 'Authorization: Bearer <token>' \
  'http://127.0.0.1:8787/api/usage?from=2026-06-01&to=2026-06-30&format=json'

curl -H 'Authorization: Bearer <token>' \
  'http://127.0.0.1:8787/api/usage?from=2026-06-01&to=2026-06-30&format=csv'
```

For an air-gapped transfer, use the same high-entropy `ATLAS_SECRET_KEY` as the
running instance to sign and verify the JSON file:

```bash
ATLAS_SECRET_KEY='<secret>' python3 -m atlas.usage export usage-2026-06.json \
  --from 2026-06-01 --to 2026-06-30

ATLAS_SECRET_KEY='<secret>' python3 -m atlas.usage verify usage-2026-06.json

ATLAS_SECRET_KEY='<secret>' python3 -m atlas.usage audit-export audit.json

ATLAS_SECRET_KEY='<secret>' python3 -m atlas.usage audit-verify audit.json
```

`--db /path/to/atlas.sqlite` overrides `ATLAS_DB` for both export commands. Atlas
emits raw usage/CDR source data only; Atlas does not rate usage or issue invoices.

## Security Notes

- Treat Atlas as an operator console and assign least-privilege roles.
- Do not expose Atlas or thClaws workers directly to the public internet.
- Use real tokens for thClaws workers.
- `THCLAWS_API_TOKEN=disable-auth` is only safe on loopback binds.
- Set a high-entropy `ATLAS_SECRET_KEY` to store worker tokens as authenticated
  ciphertext and sign offline usage exports. Without it, Atlas preserves worker
  token plaintext compatibility and cannot create or verify signed exports.
- Worker tokens are never returned to the dashboard API. API responses expose
  only `token_set: true`.
- `data/` is intentionally ignored by Git.

## Troubleshooting

### Worker stays offline

Check thClaws health:

```bash
curl http://127.0.0.1:4317/healthz
```

Check thClaws API token:

```bash
curl -H "Authorization: Bearer dev-token-1" \
  http://127.0.0.1:4317/v1/agent/info
```

Common causes:

- thClaws is not running.
- wrong port.
- wrong token.
- Atlas cannot reach the worker host.
- thClaws was started without `THCLAWS_API_TOKEN`, so `/v1/*` is disabled.

### `/healthz` returns `ok`, not JSON

This is expected. Atlas accepts plain-text `ok` and JSON health responses.

### Dashboard still shows an old JavaScript error

Hard refresh the browser:

```text
Cmd+Shift+R
```

Atlas serves static assets with `Cache-Control: no-store`, and the HTML includes
cache-busting query strings, but old browser tabs may still hold the previous
module in memory.

### Handoff did not start

Check:

- source job state is `succeeded`
- source job produced assistant text
- handoff worker or workspace was selected
- target worker is reachable
- `GET /api/jobs/{id}` on the source job does not report a handoff error

### Logs are long

The dashboard constrains job text, event log, job list, and audit log into
scrollable lists within each view. SQLite still stores the full event history.

## Current Limitations

Atlas features fall into three levels:

- **Works today without changing thClaws**: health, capability discovery,
  `/agent/run`, live SSE streaming, `x_callback`, session continuation,
  deploy/sync, restart, workflow-level human approval gates, central workflow
  audit, and the multi-machine dashboard built by Atlas.
- **Possible as workarounds**: cancel, live reconnect, and team control. These
  can be approximated by Atlas but are not fully native in thClaws yet.
- **Not native without thClaws changes**: per-tool remote approval, list running
  jobs, job status, cancel by job id, stream resume cursor, structured remote
  Team API, and first-class cross-machine tool-decision audit.

The current APIs are enough for a control-plane MVP, but production-grade deep
orchestration would benefit from native thClaws additions. The highest-value
requests are `job_id + status + cancel` and a remote approval protocol for
`/agent/run`.

Current missing native surfaces include:

- No native thClaws remote job id.
- No native thClaws job status API.
- No native thClaws job cancellation API.
- No native remote approval protocol.
- No native thClaws stream resume cursor.
- No structured HTTP API for thClaws team graph operations.

After restart, Atlas marks interrupted workflow worker/manager nodes as
`recovery_required`. It cannot inspect or resume the old thClaws stream, so an
operator must verify possible side effects and explicitly authorize retry.

thClaws does not currently emit model/token usage, so those visibility-only
fields remain empty. Fleet aggregation, the final NT CDR contract, rating, and
invoicing are separate later milestones.

Atlas handles these at the control-plane layer where possible. See
[docs/thclaws-capability-matrix.md](docs/thclaws-capability-matrix.md).

## Project Layout

```text
atlas/
  __main__.py         CLI entry point (`python3 -m atlas`)
  app.py              HTTP API and static dashboard server
  admin.py            admin CLI: create-admin, user/token/role management
  auth.py             password hashing and API-token verification primitives
  config.py           environment configuration
  db.py               SQLite schema, versioned migration runner, persistence methods
  jobs.py             job runner, streaming bridge, handoff, worker polling
  sync_files.py       shared upload-store and path-safety primitives for file artifacts
  router.py           routing decisions
  workflows.py        workflow engine: graph execution, conditions, gates, manager nodes
  workflow_templates.py  built-in workflow templates
  thclaws_client.py   thClaws HTTP/SSE client
  usage.py            usage totals, CSV, signed offline export, verification
  packs.py            solution pack validate/import/export/sign
  packs/              shipped pack bundles (gov_complaint.json)
  outbound.py         signed outbound webhook delivery + retry (Return Path)
  byok.py             write-only BYOK key injection (no model key in core)
  static/             dashboard HTML/CSS/JS
fleet/                Atlas Fleet: instance registry + atlas-fleet CLI (separate component)
docs/
  architecture.md
  demo-script.md
  thclaws-capability-matrix.md
  guides/             web-user-guide-en.md · web-user-guide-th.md
  workflow-examples.md
  ops/                deployment + backup/restore runbooks, systemd unit
scripts/
  run.sh              dev launcher
  run-prod.sh         production launcher (secure defaults)
  backup.sh           online SQLite backup (.backup)
```

## Development

Run syntax checks:

```bash
python3 -B - <<'PY'
from pathlib import Path
for path in sorted(Path("atlas").rglob("*.py")):
    compile(path.read_text(), str(path), "exec")
print("python syntax ok")
PY

node --check atlas/static/app.js
```

Run Atlas:

```bash
python3 -B -m atlas --host 127.0.0.1 --port 8787
```

## Roadmap

The deterministic workflow engine now includes graph execution, conditions,
fan-out, all/any/quorum joins, loop/time/job/budget guards, text/JSON/file
artifacts, lifecycle and restart-recovery controls, event triggers, human
approval/choice gates, bounded manager-directed routing, the validated builder
surface, worker suggestions, and built-in templates. Milestones 1–15 are
complete.

## License

Atlas is **source-available** under the [Atlas Source-Available License 1.0](LICENSE)
— © 2026 Pornthep Nivatyakul ([@kaebmoo](https://github.com/kaebmoo)).

- **Internal and personal use is free.** Individuals and organizations may use,
  modify, and self-host Atlas for their own internal purposes, with no fee and no
  obligation to publish their changes.
- **Offering Atlas to third parties as a service** (SaaS, hosted, managed,
  white-labeled, or embedded in a product for others) requires a **commercial
  license** from the author, which carries a license fee and a source-disclosure
  requirement.

This is not an OSI-approved open-source license. For commercial licensing,
contact [@kaebmoo](https://github.com/kaebmoo).
