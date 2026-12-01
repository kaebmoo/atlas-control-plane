# Atlas API Reference

**English** · [ภาษาไทย](api-reference-th.md) · [OpenAPI 3.1](openapi.yaml)

Status: **Current API specification v1.3**<br>
System baseline: `atlas/app.py` as of 2026-07-01<br>
Default base URL: `http://127.0.0.1:8787`

This document describes the HTTP API implemented by the current Atlas server.
Machine-readable workflow and trigger contracts are available in:

- [Workflow Definition JSON Schema](workflow-definition.schema.json)
- [Workflow Trigger JSON Schema](workflow-trigger.schema.json)
- [Visual Workflow Builder Specification](workflow-visual-builder-spec-en.md)

## 1. Quick start

```bash
BASE_URL=http://127.0.0.1:8787
curl -sS "$BASE_URL/api/health"
```

Response:

```json
{"ok":true,"service":"atlas-control-plane","db":"/path/data/atlas.sqlite","workers":2}
```

The API currently has no `/v1` prefix. Clients should pin the deployed commit or
release and review this specification when contracts change.

## 2. Authentication, CORS, and security

Atlas requires a per-user API token by default. Create the first administrator:

```bash
python3 -m atlas.admin create-admin admin
```

Send the token in a header:

```bash
curl -H 'Authorization: Bearer <token>' "$BASE_URL/api/workers"
```

Or as a query parameter:

```text
GET /api/jobs/{job_id}/events?token=<token>
```

Atlas recognizes the case-sensitive `Bearer ` prefix. It checks the selected
credential against `ATLAS_API_TOKEN` first, yielding the ID-less `legacy` admin
on a match. Otherwise it checks the account directory and uses the active
account's current role. A valid viewer bearer still receives 403 on a write.

Without the loopback bypass, a non-empty header bearer takes precedence. If
there is no non-empty header bearer, Atlas selects the first parsed `token`
query value only on a GET whose path ends in `/events`. A failed non-empty
bearer prevents query fallback. The query option supports browser
`EventSource`. Prefer the header when possible because URLs can be logged.

**N1.** `ATLAS_LOOPBACK_NO_AUTH` defaults to `false`. When explicitly enabled
for development, it applies only to socket peers `127.0.0.1` and `::1`. A
headerless request uses the ID-less `local` admin and ignores any query token.
A present header must authenticate. Empty, non-Bearer, malformed and duplicate
headers all get HTTP 401, including duplicates with a valid bearer. Unknown,
expired and revoked tokens and tokens for disabled or deleted accounts also
get 401. A query token cannot rescue a failed header, and RBAC refusal never
falls back to `local`. Duplicate-header handling outside the bypass is unchanged.

**D2.** An uncomparable credential, such as a non-ASCII bearer or selected
event-stream query token, gets the same HTTP 401 in every bypass mode. The
authentication error is `application/json` with `{"error":"unauthorized"}`.
`HEAD` sends headers only.

The bypass grants headerless admin access, including to browser pages when the
CORS allowlist is unset. A `local` admin can create a real admin account that
can decide restricted approvals under the normal decision rules. Keep the
bypass off in shared and production deployments, including behind a co-located
proxy or BFF. Restricted-gate security assumes the bypass is off.

Current limitations:

- No built-in TLS; use an HTTPS reverse proxy for remote access.
- With no `ATLAS_CORS_ORIGINS` allowlist, CORS uses
  `Access-Control-Allow-Origin: *`. It allows `authorization`, `content-type`,
  and `x-filename` headers.
- Worker tokens use authenticated ciphertext when `ATLAS_SECRET_KEY` is set;
  without it Atlas warns and preserves plaintext compatibility. Responses expose
  only `token_set`.

Identity endpoints:

- `POST /api/auth/login` with `username` and `password` returns a one-time raw
  **dashboard session** plus public user metadata and `session.expires_at`. Sessions
  expire after 8 hours by default and are capped at five active sessions per user;
  creating another revokes only the oldest session. `GET /api/me` repeats the
  session metadata so a UI can warn before expiry.
- Account bearer verification updates `last_used_at` even on loopback or
  before a later RBAC refusal. `POST /api/auth/logout` revokes the authenticated
  token and audits the account. The first expiry check of an unrevoked token
  for an active account revokes it and writes the expiry audit. Headerless
  `local` has no session metadata.
- Failed login attempts are bounded in memory by normalized username + direct peer
  IP before password verification (default: 5 attempts/minute, then 60-second
  cooldown). A limited login returns `429` with `Retry-After`; Atlas deliberately
  does not trust `X-Forwarded-For`. A process restart resets this short defensive
  window, so production reverse proxies must also rate-limit their public edge.
- Admin-created API tokens have immutable `purpose: "api"`; pass an optional future
  UTC `expires_at` to `POST /api/tokens`, or omit it for an explicitly non-expiring
  integration token. Token metadata exposes `purpose`, `expires_at`, and `revoked_at`,
  never a raw token or hash.
- Admin-only CRUD: `/api/users`, `/api/users/{id}`, `/api/tokens`, and
  `/api/tokens/{id}`. `POST /api/tokens/{id}/revoke` is an additive revoke alias.
- `viewer` has ordinary read access. `operator` runs jobs/workflows and
  decides approvals. `auditor` also reads audit, usage and deliveries.
  `admin` has all permissions. `approver` has exactly `read` and
  `approvals.decide`, including instance-wide ordinary reads, downloads,
  `/api/me` and logout. Use
  `python3 -m atlas.admin create-user USERNAME --role approver` to provision one.

## 3. Request and response conventions

### JSON

- A JSON request body must be an object; root arrays are rejected.
- Use `Content-Type: application/json`.
- Actions without payload may use an empty body or `{}`.
- Response timestamps use ISO 8601 UTC, for example `2026-06-29T10:00:00Z`.
- Server-generated IDs use prefixes such as `wrk_`, `wsp_`, `job_`, `wfd_`,
  `wfr_`, `art_`, `apr_`, `wtr_`, and `usg_`.

### Errors

Every error uses one JSON shape:

```json
{"error":"message"}
```

| HTTP | Meaning |
| --- | --- |
| `400` | Invalid payload, state transition, or reference |
| `401` | Missing or incorrect token |
| `403` | Authenticated role lacks the route permission |
| `429` | Login rate limit reached; obey the `Retry-After` response header |
| `405` | Method is unsupported; inspect the response `Allow` header |
| `404` | Resource or route not found |
| `500` | Exception not converted into a validation error |

### Lists and asynchronous operations

- Most lists accept `?limit=N`, default 100; cursor pagination is not implemented.
- Job/run creation and some approval/trigger actions return `202` before background work finishes.
- Continue with GET, workflow events, or job SSE to observe completion.
- There is no general idempotency key; trigger fire supports `dedupe_key`.
- `HEAD` mirrors a successful `GET` route's status and headers but has no body.
  `PATCH` is not a partial-update contract in Atlas and returns `405` with `Allow`.
- If Atlas rejects a request before consuming a declared request body (for example,
  auth/RBAC or an unsupported method), it closes that HTTP/1.1 connection instead
  of risking body bytes being parsed as the next keep-alive request. Clients should
  retry only on a fresh connection.

## 4. Endpoint catalog

### System, Fleet, and Routing

| Method | Path | Result |
| --- | --- | --- |
| GET | `/healthz` | Unauthenticated liveness probe (`{ok, service, version}`) |
| GET | `/api/health` | Atlas health (authenticated; includes worker count) |
| GET | `/api/workers` | List workers |
| POST | `/api/workers` | Create/upsert worker (admin) |
| POST | `/api/workers/poll` | Poll all workers |
| GET | `/api/workers/{worker_id}` | Get worker |
| DELETE | `/api/workers/{worker_id}` | Delete worker and its workspaces (admin) |
| POST | `/api/workers/{worker_id}/poll` | Poll one worker |
| POST | `/api/workers/{worker_id}/sync-mode` | Set sync trust mode (admin); enabling `tunnel`/`forward_auth` runs a pre-enable sync probe — a failed probe returns 400 and leaves the mode unchanged; audited (`worker.sync_mode_changed`) |
| POST | `/api/workers/{worker_id}/gate-required` | Set the gate requirement (admin), with a chained audit for changes |
| GET | `/api/workspaces` | List workspaces |
| POST | `/api/workspaces` | Create/upsert workspace |
| GET | `/api/workspaces/{workspace_id}` | Get workspace |
| DELETE | `/api/workspaces/{workspace_id}` | Delete workspace |
| GET | `/api/conversations` | 100 most recent conversations |
| POST | `/api/conversations` | Create conversation |
| POST | `/api/routes/resolve` | Preview routing without creating a job |

### Jobs

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/jobs?limit=100` | List jobs |
| POST | `/api/jobs` | Route and start job (`202`) |
| GET | `/api/jobs/{job_id}` | Job detail |
| POST | `/api/jobs/{job_id}/cancel` | Best-effort cancellation |
| GET | `/api/jobs/{job_id}/events?after=0` | Replay/follow SSE |
| GET | `/api/jobs/{job_id}/artifacts` | Collected frozen Job Artifacts for the job (T9a `file_ref` artifacts) |
| POST | `/api/worker-callbacks/{job_id}` | Worker-only terminal delivery for `execution: "callback"` jobs (signed callback token, not user auth) |

### Workflow definitions and AI builder

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/workflows` | Definitions |
| POST | `/api/workflows` | Validate and create definition |
| GET | `/api/workflow-templates` | Built-in templates |
| POST | `/api/workflows/draft` | Validated AI draft |
| POST | `/api/workflows/{workflow_id}/test-approval-webhook` | Send one probe to the reminder webhook |
| POST | `/api/workflows/suggest-workers` | Worker suggestions |
| GET | `/api/workflows/{workflow_id}` | Definition detail |
| PUT | `/api/workflows/{workflow_id}` | Validate and update |
| DELETE | `/api/workflows/{workflow_id}` | Delete definition |
| POST | `/api/workflows/{workflow_id}/validate` | Validate preview |
| POST | `/api/workflows/{workflow_id}/explain` | Explain definition |
| POST | `/api/workflows/{workflow_id}/repair` | Unsaved repair preview |
| POST | `/api/workflows/{workflow_id}/suggest-triggers` | Trigger suggestions |

### Solution packs

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/packs` | List available solution packs |
| POST | `/api/packs/import` | Validate a bundle and create its definitions + triggers |
| GET | `/api/packs/{workflow_id}/export` | Export a definition back to a bundle |

Bundle format: [pack-format.md](pack-format.md). Import reuses the workflow graph and
trigger validators (no bypass); an invalid bundle is rejected with a clear error. A
signed bundle is verified with `ATLAS_SECRET_KEY` on import (a tampered signed pack is
rejected); unsigned packs are accepted. `import` requires `workflows.manage`; the reads
require `read`. Export and import intentionally omit `default_reply`: its callback URL
is deployment-specific, so a portable bundle never carries one — set it per instance
after import via `PUT /api/workflows/{id}`.

### Runs, Artifacts, and Approvals

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/workflow-runs` | List runs |
| POST | `/api/workflow-runs` | Start run (`202`) |
| GET | `/api/workflow-runs/{run_id}` | Run + nodes + traversed edges + approvals |
| GET | `/api/workflow-runs/{run_id}/events` | Lifecycle events |
| POST | `/api/workflow-runs/{run_id}/pause` | Pause |
| POST | `/api/workflow-runs/{run_id}/resume` | Resume/recovery retry (`202`) |
| POST | `/api/workflow-runs/{run_id}/cancel` | Cancel |
| POST | `/api/workflow-runs/{run_id}/deliver` | Manual (re)send the signed result to `_meta.reply.callback_url` (`202`) |
| GET | `/api/workflow-runs/{run_id}/artifacts` | Run artifacts |
| POST | `/api/workflow-runs/{run_id}/files?key=...` | Upload binary file artifact |
| GET | `/api/artifacts` | Windowed newest-first listing across all runs/jobs (`?limit&run_id&job_id&key&kind`; default rows include `content`; add `include_content=false` or `view=metadata` for metadata-only rows; response carries `total`) |
| POST | `/api/artifacts` | Create inline artifact |
| GET | `/api/artifacts/{artifact_id}` | Artifact detail |
| GET | `/api/artifacts/{artifact_id}/content` | Download `file_ref` |
| GET | `/api/approvals` | Approvals with filters |
| POST | `/api/approvals/{approval_id}/approve` | Approve gate (`202`) |
| POST | `/api/approvals/{approval_id}/reject` | Reject and fail run |
| POST | `/api/approvals/{approval_id}/choose` | Choose branch (`202`) |

### Triggers, Audit, and Usage

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/workflow-triggers` | Trigger list |
| POST | `/api/workflow-triggers` | Create trigger |
| GET | `/api/workflow-triggers/{trigger_id}` | Trigger detail |
| PUT | `/api/workflow-triggers/{trigger_id}` | Update/revalidate |
| DELETE | `/api/workflow-triggers/{trigger_id}` | Delete trigger/events |
| POST | `/api/workflow-triggers/{trigger_id}/fire` | Fire manual/schedule/webhook (`202`) |
| GET | `/api/workflow-triggers/{trigger_id}/events` | Trigger event history |
| GET | `/api/audit?limit=100&from=&to=&format=json\|csv` | Audit log / CSV export |
| GET | `/api/audit/verify` | Verify the local audit chain and return its head (admin/auditor) |
| GET | `/api/usage?from=&to=&format=json\|csv` | Raw usage ledger (admin/auditor only) |
| GET | `/api/metrics` | Aggregate operational counters (any authenticated role) |

### Deliveries

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/deliveries?run_id=&status=` | List outbound deliveries (operator/auditor) |
| POST | `/api/deliveries/{delivery_id}/retry` | One bounded manual (re)attempt (operator, `202`) |

## 5. Workers and Workspaces

### Create or update a Worker

`POST /api/workers` upserts by `id` or `base_url`. Like `DELETE
/api/workers/{worker_id}`, this route resolves to the `admin` permission — an
`operator` token gets `403`; only `admin` can register or delete workers:

```bash
curl -sS -X POST "$BASE_URL/api/workers" \
  -H 'content-type: application/json' \
  -d '{
    "name":"Reporter",
    "base_url":"http://127.0.0.1:4317",
    "token":"worker-secret",
    "role":"reporter",
    "tags":["local","news"]
  }'
```

`base_url` is required. Leave `token` blank during upsert to retain the stored
token. The response never returns the secret:

```json
{"worker":{"id":"wrk_xxx","name":"Reporter","token_set":true,"gate_required":false,"status":"unknown"}}
```

Saving through the API does not poll automatically. Follow with:

```bash
curl -sS -X POST "$BASE_URL/api/workers/wrk_xxx/poll"
```

Polling returns 200 even when the worker is offline; inspect `status: "offline"`
and `last_error`.

### Gate-required workers

Every public Worker includes the boolean `gate_required`, defaulting to
`false` on new and migrated entries. Admins set it through
`POST /api/workers/{worker_id}/gate-required` with a body containing exactly
`{"gate_required":true}` or `{"gate_required":false}`. Upsert and polling
leave the flag under the setter's control. Success is HTTP 200 `{worker}`.
Authentication and permission checks keep their HTTP 401/403 responses.
After those checks, Atlas looks up the worker before validating the body.
An unknown ID returns HTTP 404 `{"error":"not found"}`. Invalid JSON,
missing, extra or duplicate fields, and non-boolean values return HTTP 400
`{"error":"invalid_gate_required"}`. A same-value request changes neither
the timestamp nor the audit log.

HTTP 403 `{"error":"worker_gate_required","worker_id":"wrk_xxx"}` identifies
a refused worker. It can come from an otherwise valid `POST /api/jobs` (the winning target or
a known handoff target), `POST /api/routes/resolve` (the winning preview
target), or these routes when they need to invoke the selected builder:

- `POST /api/workflows/draft`
- `POST /api/workflows/{workflow_id}/suggest-triggers`
- `POST /api/workflows/{workflow_id}/explain`
- `POST /api/workflows/suggest-workers`
- `POST /api/workflows/{workflow_id}/repair`

A refused builder call ends the request, including when the worker is
marked after submit but before outbound admission. Existing local results
remain available on paths that take them without invoking a builder.

Background refusals put `worker_gate_required` in the existing workflow
node, job, or handoff error field as applicable. If the snapshot guard qualifies
but the visit has a prior attempt, Atlas uses `worker_gate_required_recovery_replay`.
This includes a plain resume after a work attempt failed or timed out while paused, without
an Atlas restart. Starts and resumes retain their existing HTTP 202
envelopes and the explicit authorization requirement for interrupted work.
A late handoff refusal preserves the terminal parent outcome. See
[Gate-required workers](../concepts-en.md#17-gate-required-workers).

### Create or update a Workspace

```bash
curl -sS -X POST "$BASE_URL/api/workspaces" \
  -H 'content-type: application/json' \
  -d '{
    "worker_id":"wrk_xxx",
    "workspace_key":"atlas",
    "workspace_dir":"/srv/atlas",
    "company":"Example",
    "tags":["backend"]
  }'
```

Required fields are `worker_id`, `workspace_key`, and `workspace_dir`. The path
is interpreted on the worker machine, not the Atlas host.

## 6. Conversations, Routing, and Jobs

### Conversation

```bash
curl -sS -X POST "$BASE_URL/api/conversations" \
  -H 'content-type: application/json' \
  -d '{"title":"News research","workspace_key":"atlas"}'
```

If job creation omits `conversation_id`, Atlas creates a conversation from the
prompt. An existing conversation may bind to an existing thClaws session.

### Preview routing

```bash
curl -sS -X POST "$BASE_URL/api/routes/resolve" \
  -H 'content-type: application/json' \
  -d '{"role":"reporter","workspace_key":"atlas","prompt":"Research AI news"}'
```

Routing precedence is explicit `workspace_id` → explicit `worker_id` →
conversation binding → auto-route by online status, workspace key, company,
tags, role, and prompt hints.

### Start a Job

```bash
curl -sS -X POST "$BASE_URL/api/jobs" \
  -H 'content-type: application/json' \
  -d '{
    "prompt":"Research AI news",
    "role":"reporter",
    "workspace_key":"atlas",
    "model":"optional-model"
  }'
```

The API returns `202` with a `queued` job. Job states are `queued`, `running`,
`cancel_requested`, `succeeded`, `failed`, and `cancelled`.

### Async execution (`execution: "callback"`)

Long-running jobs can run fire-and-forget by adding `execution: "callback"` to
the job request (default is `"stream"`, byte-identical to today; workflow
worker and manager nodes accept the same optional `execution` field):

```json
{"prompt": "Summarize this repo", "worker_id": "wrk_reporter", "execution": "callback"}
```

The worker 202-ACKs and keeps running independently of Atlas's connection; the
job stays `running` with `callback_deadline_at` set. When the run finishes, the
worker POSTs the terminal payload to `POST /api/worker-callbacks/{job_id}`,
authorized by a per-dispatch signed token Atlas minted into the callback
envelope — **not** a user API token (this is the one documented pre-auth
exception; see `docs/specs/threat-model.md`). Atlas applies the result
idempotently: terminal state, `summary` → `assistant_text`, token usage into the
metering ledger, and a structural `callback_result` event (tool **names** and
counters only — tool input/output is never stored). Duplicate deliveries and a
delivery racing the reaper converge to one terminal state (`200` with
`applied: false` on the losing side). Audit rows on this path use the
`system:worker-callback` actor.

Requirements and bounds:

- `ATLAS_PUBLIC_BASE_URL` (the URL workers can reach Atlas on) and
  `ATLAS_SECRET_KEY` must be set, or the request is rejected with `400` — the
  same applies to starting a workflow run whose graph contains callback nodes
  (rejected synchronously, no run is created).
- A job that never calls back is failed by a reaper after
  `ATLAS_CALLBACK_TIMEOUT_SECONDS` (default 3600). The callback token stays
  valid past that deadline long enough to cover the worker's retry envelope
  (3 attempts at ~0/10/60 s) plus clock-skew margin.
- Callback bodies are capped (4 MiB) before reading; bad or expired tokens get
  `401` and leave the job untouched (audited as `job.callback_rejected` when
  the job id is real, rate-limited per job — junk requests write nothing
  durable). A payload whose `run_id` is missing or not exactly the URL's job id
  is rejected with `400`.
- Atlas restarts preserve callback-pending **jobs** — they are running
  remotely, not interrupted — and a late callback after the restart still
  completes them. A **workflow run** whose node dispatched a callback job still
  follows the standard explicit-recovery rule after a restart: the run parks as
  `recovery_required`, the recovery entry is flagged `callback_pending`, and
  the remote job's terminal result lands on the job row. Check that outcome
  before authorizing retry — retry always submits a new job.

### Frozen Job Artifacts (`collect_files`, T9a)

A job (or a workflow worker/manager node) can collect real output files from its
worker after the run finishes, instead of passing only assistant text downstream.
Add an explicit list of relative paths:

```json
{"prompt": "Write the report", "worker_id": "wrk_reporter", "collect_files": ["reports/out.md", "data/summary.csv"]}
```

Atlas forwards these thClaws glob patterns on `/agent/run` (stream and
`execution:"callback"`). After successful completion it reads the frozen
session manifest from `GET /v1/sessions/{sid}/artifacts?workspace_dir=...` and
each member from `GET /v1/sessions/{sid}/artifacts/{aid}?workspace_dir=...`.
It validates unique ids/paths after POSIX normalization, safe relative paths (including control-character rejection), non-negative sizes,
lowercase SHA-256 values, the 256-file/300-MiB aggregate caps, and `skipped[]`.
Each downloaded body must have a matching `x-sha256` header, exact length, and
local SHA-256 before it is stored as a `file_ref` artifact:

- **No sync fallback.** Job Artifacts use the worker Bearer API; Atlas never
  calls `/workspace/sync/export` and never consults `sync_mode`. An old or
  non-conforming worker records `files.collection_failed` and the job remains
  successful.
- **Pre-terminal barrier.** Collection resolves *before* the `succeeded` state is
  written, so downstream handoff and workflow nodes always observe a settled
  artifact set. The barrier is deadline-bounded by `ATLAS_COLLECT_DEADLINE_SECONDS`
  (default 120 s).
- **Failure-isolated and atomic.** Collection never changes the job outcome — a
  deadline, cap, malformed manifest, skipped entry, or integrity mismatch
  records `files.collection_failed` (audit contains counts only), and a job
  still reaches `succeeded`. Rows and opaque blobs publish all-or-nothing.
- An empty manifest with no `skipped[]` is a valid zero-file result. A job
  without `collect_files` makes no Artifact API request. Callback collection
  runs outside the terminal DB transaction and continued sessions are
  serialized by a durable worker/workspace/session lease.
- **Visible at run level.** When the job belongs to a workflow node, the same
  outcome is mirrored onto the run timeline (`GET
  /api/workflow-runs/{id}/events`) tagged with the node key: `files.collected`
  with `{count, requested}`, or `files.collection_failed` with `{error,
  requested}` (the error is the token-redacted one from the job timeline).
  Counts only, never a file list — the audit rule holds here too. A standalone
  job is unchanged: job timeline and audit only.

#### Strict collection (`collect_required`)

Collection is failure-isolated, so by default a node whose collection fails
still completes and the run can close green with no files. A workflow
worker/manager node can opt into strict mode instead:

```json
{"id": "analyst", "type": "worker", "collect_files": ["executive_brief.md"], "collect_required": true}
```

- If the job finishes and **no** `file_ref` artifact keyed `files.<node_key>.*`
  exists for it, the NODE fails with `declared collect_files produced no
  artifacts (collection failed or matched nothing)` and the run follows the
  normal node-failure rules (`stop_on_first_failure`, `failure_summary`).
- The JOB still reaches `succeeded` — collection never changes a job's outcome.
  Strictness is enforced at the workflow layer, above that guarantee.
- Boolean only; allowed solely on a `worker`/`manager` node that also declares
  `collect_files` (otherwise a save-time validation error) — no other node type
  ever runs a job, so none can collect. Default `false` is exactly the previous
  behavior.

### Handoff

```json
{
  "prompt": "Collect source facts",
  "worker_id": "wrk_reporter",
  "handoff": {
    "enabled": true,
    "worker_id": "wrk_writer",
    "prompt": "Write from this result:\n\n{result}"
  }
}
```

A handoff starts only after the source job succeeds with non-empty assistant
text. Supported variables are `{result}`, `{source_prompt}`, and
`{source_job_id}`. Cancellation is best effort; the worker may already have
performed side effects.

### Job SSE

```bash
curl -N "$BASE_URL/api/jobs/job_xxx/events?after=0"
```

Frame:

```text
id: 4
event: text
data: {"text":"hello","seq":4,"created_at":"..."}
```

Common events are `route`, `session`, `state`, `text`, `error`, `done`,
`cancel_requested`, `handoff_configured`, `handoff_started`, `handoff_skipped`,
`handoff_error`, `message`, and `close`. Atlas itself also appends
`session_lease_waiting`, `session_lease_acquired`, `callback_dispatched`, and
`callback_dispatch_unconfirmed` around callback-mode session leasing and
dispatch. Workers also emit structured events — `thinking`,
`user_message_injected`, `usage`, `result`, and the tool/skill events
`tool_use_start`, `tool_use_result`, `tool_use_denied`, `skill_invoked`,
`skill_invoked_result`. Atlas or the worker may emit additional event names not
listed here; treat any unrecognized name as safe to ignore.

Tool and skill events carry **structural metadata only** — never the tool
`input`/`output` payload (which can hold secrets Atlas cannot detect). Their
`data` is projected to `{id, name, status, input_bytes, output_bytes,
input_sha256, output_sha256}` (byte/hash fields present only when that side had
content). `status` is commonly `started`, `ok`, `error`, or `denied`, but a
worker may report any other value — treat it as an open string. This projection
is applied on read too, so events replayed from older databases never expose a
raw payload:

```text
id: 7
event: tool_use_result
data: {"id":"t1","name":"Bash","status":"ok","output_bytes":20,"output_sha256":"…","seq":7,"created_at":"…"}
```

Use `after=<last_seq>` to resume/replay. When the job is terminal and no events
remain, the server sends `close` and closes the connection. While a live job is
quiet, Atlas emits an SSE comment `: keepalive` every 15 seconds and an initial
`retry: 3000` reconnect hint; comments have no sequence and must not be persisted
as timeline events.

## 7. Workflow Definitions and AI Builder

### Create a definition

```bash
curl -sS -X POST "$BASE_URL/api/workflows" \
  -H 'content-type: application/json' \
  -d '{
    "name":"Research to writer",
    "graph":{
      "start":"researcher",
      "nodes":[
        {"id":"researcher","type":"worker","role":"researcher","prompt":"Research {input.topic}","outputs":["research"]},
        {"id":"writer","type":"worker","role":"writer","prompt":"Write from {artifact.research}"}
      ],
      "edges":[{"from":"researcher","to":"writer","condition":{"type":"always"}}]
    },
    "policy":{"max_jobs":3,"max_iterations":3}
  }'
```

The backend requires `graph`; name and policy have defaults, but clients should
send the canonical [Workflow Definition Schema](workflow-definition.schema.json).
Before persistence, the server validates graph, policy, worker/workspace
references, and allowlists.

`default_reply` is optional and uses the same shape as `input._meta.reply`, for example
`{"mode":"webhook","callback_url":"https://relay.internal.nt.th/atlas/reply"}`.
Atlas validates its callback against `ATLAS_OUTBOUND_ALLOWLIST` when the definition is
created or updated. When a new run has no `input._meta.reply`, Atlas copies this default
into the persisted run input; a run-level reply always wins. The stored default is
re-checked against the current allowlist at the moment a run inherits it — a default made
undeliverable by a later allowlist change rejects only runs that would use it, never a
run that supplies its own reply. Use `{"mode":"none"}` for a default poll reply, or
`null` in a `PUT` to clear the default.

`PUT /api/workflows/{id}` is a partial update, but the merged graph/policy must
remain valid. `"policy": null` clears the policy (it then reads back as `null` and is
treated as `{}`). `DELETE` removes the definition and its triggers. Historical runs
remain, while their `workflow_definition_id` may become null according to the
foreign-key behavior.

### Human gate approver selectors

Set `approvers` on a `human_gate` to restrict decisions for new visits:

```json
{"id":"review","type":"human_gate","approvers":{"users":["reviewer"],"roles":["approver"],"exclude_requester":true}}
```

The object accepts only `users`, `roles` and `exclude_requester`. Each
array is optional, defaults to empty and must contain unique strings. At
least one array must be non-empty. Usernames are exact, case-sensitive
and non-empty. Surrounding whitespace is invalid. Allowed roles are
`admin`, `operator` and `approver`. `exclude_requester` is a boolean
and defaults to false. Omit `approvers` for a legacy gate.

Selector errors return HTTP 400 with
`{"error":"invalid_gate_approvers","node_key":"review","reason":"invalid_shape"}`.
For the first failing gate in `graph.nodes` order, Atlas returns the first
applicable reason below.

1. `invalid_shape` for null, invalid types, unknown properties or roles,
   missing selections, duplicates or invalid strings.
2. `role_cannot_decide` for a known Atlas role without `approvals.decide`.
3. `unknown_user` when a required username cannot be resolved.
4. `inactive_user` when an account must be active and is inactive.
5. `user_cannot_decide` when a resolved account lacks `approvals.decide`.

Active saves and activation, explicit validation, and AI draft/repair
validation require known, active accounts. Ordinary non-active saves can
retain unresolved or inactive names and still check resolved users'
decision permission. Pack import always requires known accounts and requires
active accounts for active entries, including entries with omitted status.
A status-only PUT to `draft` or `disabled` skips selector validation
and preserves the stored graph. Graph edits apply the validation for the
resulting status.

### Gate-required worker pin validation

A worker or manager pin to a marked worker, directly or through its workspace,
must have a qualifying guard. A failing pin returns HTTP 400 with
`{"error":"workflow_worker_gate_required","worker_id":"wrk_xxx","node_key":"send","reason":"invalid_predecessor"}`.
This applies to `POST /api/workflows`, `PUT /api/workflows/{workflow_id}`,
`POST /api/workflows/{workflow_id}/validate`, `POST /api/packs/import`,
and invalid final results from draft and repair. A draft may use its existing
single correction attempt and repair may ask an admitted builder to fix the
graph. Malformed approver selectors still use `invalid_gate_approvers`.

| `reason` | Condition |
| --- | --- |
| `node_is_start` | The protected node is the graph start. |
| `missing_incoming_edges` | The protected node has no incoming edge. |
| `invalid_predecessor` | The incoming edges fail the direct-gate or single `all` join rule. |
| `guard_join_is_start` | The guarding join is the graph start. |
| `guard_join_missing_incoming_edges` | The guarding join has no incoming edge. |
| `guard_gate_requires_approvers_and_exclusion` | A guarding gate lacks valid `approvers` with `exclude_requester: true`. |

A PUT with the same effective graph and policy skips this pin check unless
it transitions to `active`. Omitted graph or policy inherits the stored value.
The comparison treats a null whole policy as `{}` and ignores key order and
whitespace. Array order and nested key presence still matter.

### Workflow status is execution policy

`status` accepts exactly `draft`, `active`, or `disabled` (on create, omitted or
`null` defaults to `draft`; every other value, including `""`, `false`, and `0`,
is a `400`). It is enforced at every start path — direct
`POST /api/workflow-runs`, trigger fire, and internal definition-backed starts:

| Status | Test run | Production run | Trigger run |
| --- | --- | --- | --- |
| `draft` | allowed | blocked | blocked |
| `active` | allowed | allowed | allowed |
| `disabled` | blocked | blocked | blocked |

A status change is audited as `workflow_definition.status_change` with the
old/new pair. Workflow `status` and trigger `enabled` are independent switches:
disabling a trigger silences that trigger only, while a non-`active` workflow
status blocks production starts from every entry point. Rows that existed
before this rule were backfilled to `active` (migration 016, audited as
`workflow_definition.status_backfill`) so nothing stopped running; explicit
`disabled` rows were preserved.

Create, update, and validation responses include a top-level `warnings` array. For
backward compatibility, `collect_files` on a non-`worker`/`manager` node is still
accepted so an older graph can be saved, but it is ignored at runtime; move the field
to a job node if file collection is intended. `POST /api/packs/import` returns the
same array so importing is not a quieter way in — its lines are prefixed with the
workflow name, since one bundle can hold several. Read responses carry it too,
inside each definition (`GET /api/workflows`, `GET /api/workflows/{id}`), computed
per read and ignored by write paths; the ops console uses that to flag the run of a
workflow whose declared setting does nothing.

For a visual editor, send the version the client loaded as `expected_version`
(and do not also send `version`). A matching save increments the definition's
version atomically; a stale concurrent save returns `409`, so the editor can
refresh, present a merge choice, and avoid silently overwriting another user.

### Input/output interface (v1)

`interface` is optional and nullable. See
[ADR 0002](../adr/0002-workflow-interface-contract.md) for the full contract and
[Workflow Definition Schema](workflow-definition.schema.json) (`$defs.workflowInterface`)
for the exact shape.

```json
{
  "interface": {
    "schema_version": 1,
    "input_schema": {
      "type": "object",
      "properties": {"topic": {"type": "string", "minLength": 1}},
      "required": ["topic"],
      "additionalProperties": false
    },
    "sample_input": {"topic": "AI"},
    "outputs": [{"key": "notes", "kind": "text", "title": "Notes"}],
    "primary_output": "notes"
  }
}
```

- `input_schema` is a **bounded profile**, not full JSON Schema: `type`,
  `properties`, `required`, boolean `additionalProperties`, `items`, `enum`,
  `const`, `minLength`/`maxLength`/`minimum`/`maximum`/`minItems`/`maxItems`,
  and annotation-only `title`/`description`/`default`/`examples`. No `$ref`,
  combinators (`oneOf`/`anyOf`/`allOf`/`not`/`if`-`then`-`else`), `pattern`, or
  `format` — every unknown or unsupported keyword is rejected, nothing is
  silently ignored. The root must declare exactly `"type": "object"`. Bounds:
  depth ≤ 16, ≤ 256 total declared properties, ≤ 256 entries per
  `required`/`enum` list, `title` ≤ 256 / `description` ≤ 2048 Unicode code
  points. Serialized `interface` and `sample_input` are each capped at 64 KiB.
- **Business input** is the run's complete input minus exactly the two
  reserved top-level keys (`_meta`, `_trigger_chain`) — never every
  underscore-prefixed key. A run's complete effective input (including
  reserved keys, after any `default_reply` merge) is capped at 1 MiB.
- `sample_input`, when present, must conform to `input_schema` and must be
  **synthetic** — documentation/test data, never real secrets or personal
  data, and never silently merged into a production run.
- `outputs[].key` matches `^[A-Za-z_][A-Za-z0-9_]{0,127}$`, is produced by
  exactly one worker node, and `kind` (`text`/`json`) matches that node's
  `output_format`. All outputs are **possible, not guaranteed** — a graph can
  branch, so an omitted output does not fail an otherwise successful run, and
  every artifact (declared or not) still flows through the existing polling
  and webhook shapes. `primary_output`, when present, names one `outputs[]`
  key as a client hint — it creates no execution dependency.
- Atlas cross-checks a saved interface against its graph: every `{input.*}`
  path referenced anywhere must be representable under the schema (a closed
  schema cannot make a referenced path impossible), and every path the graph's
  **start** node's prompt references must be declared and required at every
  object segment (each intermediate segment exactly `"type": "object"`, never
  nullable or a mixed union) — this also applies to a manager start node, now
  that manager prompts render `{input.*}`/`{artifact.*}`/`{run.*}`/`{node.*}`
  the same way worker prompts do (previously a manager's authored prompt was
  never substituted — see ADR 0002's prerequisite fix). Downstream/conditional
  paths may stay optional.
- `PUT` follows the `default_reply` pattern: omitting `interface` preserves
  the stored value, an explicit `null` clears it, an object replaces it after
  validation. If `graph` changes while `interface` is omitted, the **stored**
  interface is re-validated against the merged graph before the write lands.
  Changing only `interface` still goes through `expected_version` and
  increments the definition's version exactly once.
- `POST /api/workflows/{id}/validate` additively accepts `interface` in the
  body (merged like `graph`/`policy`); when omitted, it validates the stored
  interface against the candidate graph. `default_reply` remains excluded
  from this endpoint, unchanged.

### File handoff between nodes (`push_files`, T9b)

An edge can hand previously-collected files (see `collect_files`, T9a) to the
**next** worker before the downstream node's job starts — so a
Coder→Reviewer or Reporter→Anchor chain hands over real deliverables, not just
text. Opt-in per workflow:

```json
{
  "policy": {"file_handoff": true},
  "graph": {
    "nodes": [
      {"id": "coder", "type": "worker", "role": "coder", "collect_files": ["src/app.py"]},
      {"id": "reviewer", "type": "worker", "role": "reviewer", "prompt": "Review the files in {files_dir}"}
    ],
    "edges": [{"from": "coder", "to": "reviewer", "condition": {"type": "always"}, "push_files": ["files.coder.*"]}]
  }
}
```

- **`policy.file_handoff` is required** for any edge `push_files` — enforced at
  save time (validation error) AND as a runtime guard. Off by default.
- A `push_files` edge may also leave a `human_gate`: the push intent is stored
  in the run's persisted counters when the edge is taken, so it survives the
  gate's approve/choice handoff to a fresh runner thread (and an Atlas restart
  mid-run). Earlier builds dropped gate-edge push intents silently.
- `push_files` is a list of artifact-key glob patterns, matched against the run's
  collected `file_ref` artifacts (keyed `files.<node_key>.<relpath>`).
- **Additive and jailed.** Atlas sends the files through the worker's
  Bearer-authenticated `POST /v1/inputs`; they land under
  `inputs/incoming/<run_id>/<node_key>/…` — inside thClaws's default `inputs/`
  destination jail — and the API has no delete/replace semantics, so a handoff
  can never clobber the target's own files. The downstream prompt's
  `{files_dir}` token is substituted with that prefix.
- Capped at min(`ATLAS_SYNC_MAX_FILES`/`ATLAS_SYNC_MAX_BYTES`, thClaws's
  100-file / 64-MiB input limits), validated before anything is sent. Exactly
  ONE request per edge — the upstream API has no transaction or idempotency
  key — and Atlas requires a `written[]` acknowledgment matching every file's
  size and SHA-256 before the `files.pushed` audit and the downstream job. Any
  transport or acknowledgment failure fails the edge loudly. Workspace sync,
  tar, and `sync_mode` are not used: a handoff works on a sync-`disabled`
  worker.
- The handoff shares the collection deadline (`ATLAS_COLLECT_DEADLINE_SECONDS`,
  default 120 s). A near-cap batch (tens of MiB) over a slow link can need
  more — raise the env var; the deadline bounds the whole request including
  the acknowledgment read.

### Validate, Explain, and Repair

```bash
curl -sS -X POST "$BASE_URL/api/workflows/wfd_xxx/validate" \
  -H 'content-type: application/json' \
  -d '{"graph":{...},"policy":{...}}'
```

Validate requires a saved workflow ID; omitted fields fall back to saved
values. Explain reads the saved definition and uses a workflow_builder when
configured, otherwise a local explanation. Repair accepts graph/policy/trigger
previews and returns an unsaved draft.

### AI Draft

A worker with role/tag `workflow_builder` is required:

```bash
curl -sS -X POST "$BASE_URL/api/workflows/draft" \
  -H 'content-type: application/json' \
  -d '{"plain_language_prompt":"Create researcher to writer with max 3 jobs"}'
```

AI must return one JSON object, and deterministic validation runs before the API
returns it. The endpoint never automatically saves or runs the draft.

To try the AI draft demo, run `python3 poc/try_ai_draft.py`. On
bypass-enabled loopback, use a valid Atlas bearer via `--token` or
`ATLAS_API_TOKEN`, or leave both unset for headerless `local` access.
A stale configured token or a non-Atlas `Authorization` header forwarded
by a proxy or tunnel, such as Basic, gets HTTP 401.

If the first reply is not one JSON object or fails validation, Atlas feeds the
error (and the rejected draft) back to the builder for exactly one bounded
retry, so a draft spends at most two builder jobs and can take up to twice the
model time. A successful retry appends a `Draft needed one self-repair retry…`
entry to the draft's `warnings`; a second failure returns the validation error
as a normal `400`. Infrastructure failures (no `workflow_builder` configured,
or the builder job itself fails) are never retried. The builder context also
spells out the nested contracts — the `human_gate` `choices` item shape
(`{"id","label"}`) and the required fields per edge-condition type — so drafts
do not have to guess them.

The context also lists `available_roles`, the lowercase union of configured
worker roles and tags, and tells the builder to omit an unmatched role or use a
real `worker_id`; invented roles are rejected by deterministic validation.

`trigger_types` is a per-type contract map (config keys per type; `manual` and
`webhook` are documented as open configs), paired with a `trigger_item` example
and rules stating that `triggers` is a list of objects using only
`type`/`name`/`config`/`enabled`. A `dsl_boundary` block states that
`node_types`, `condition_types`, `trigger_types` and `artifact_kinds` are
complete vocabularies, and — importantly — that **actions are not a vocabulary**:
sending an email, calling an API or classifying a value are all `worker` nodes,
so a missing capability is a roster gap (add a worker with that role) rather
than an Atlas limitation. It also states how to branch on a number (a worker
classifies the value into a bucket artifact, then `artifact_equals` /
`artifact_in` branch on it), that the GRAPH has no timer/reminder/escalation node, condition or trigger — while a time-based rule on a human gate is policy, not topology, and maps to `policy.approval_overdue_hours` (see Approval SLA reminders) —
and that anything unmodellable belongs in `warnings` with the rest of the draft
still returned.

Two shapes in a model reply are normalized instead of costing a retry: a reply
wrapped in a ```` ```json ```` fence is unwrapped and parsed, and non-object
items inside `triggers` are dropped with a `warnings` entry quoting each dropped
value. Neither applies to client input — `triggers` supplied to
`POST /api/workflows` is still validated strictly, and a `triggers` value that is
not a list at all remains a `400`.

`POST /api/workflows/suggest-workers` works locally without an AI worker and
accepts `{"graph":...,"policy":...}`. Suggestions can reference only real
worker/workspace IDs.

## 8. Workflow Runs and Events

### Start a run

```bash
curl -sS -X POST "$BASE_URL/api/workflow-runs" \
  -H 'content-type: application/json' \
  -d '{"workflow_definition_id":"wfd_xxx","input":{"topic":"AI"}}'
```

The API returns `202`. Run states are `running`, `paused`, `waiting_for_human`,
`recovery_required`, `succeeded`, `failed`, and `cancelled`.

`execution_mode` is optional and accepts `test` or `production` (anything else
is a `400`). Omitted means `production`, so legacy callers fail closed against
a `draft` workflow. The workflow's status gates the start: `draft` allows only
`"execution_mode":"test"`, `active` allows both modes, `disabled` allows
neither. A refusal is `409` with a stable machine-readable body and creates no
run:

```json
{"error":"workflow_not_runnable","reason":"draft_requires_test_mode","status":"draft"}
```

`reason` is one of `draft_requires_test_mode`, `workflow_disabled`, or
`status_not_runnable`. Trigger-created runs always start in production mode, so
a draft or disabled workflow never runs from a trigger; the refusal is recorded
on the trigger as a `failed` event whose error names `workflow_not_runnable`.

When the target workflow has an [interface](#7-workflow-definitions-and-ai-builder),
this same call validates `input` before creating any run: the reserved-key
projection (`_meta`/`_trigger_chain` excluded) is checked against
`interface.input_schema`, and the complete effective input (after any
`default_reply` merge) must stay within 1 MiB. Invalid input returns `400`
with no run, runtime node, event, job, or audit created. An optional
`expected_workflow_version` (positive integer) is compared against the same
definition row; a mismatch returns `409` with no run created. Both checks
run before business-schema validation — an invalid `_meta` envelope is `400`
regardless of `expected_workflow_version`, and once `_meta` is valid a stale
version is `409` even if `input` would also have failed business validation.
A workflow without an interface, or a request that omits
`expected_workflow_version`, keeps exact legacy behavior. Every
definition-backed run's response includes `interface_snapshot` and
`workflow_version_snapshot` — the values the run actually started with,
immune to a later edit or delete of the definition.

### Start a held run (attach files first)

```bash
curl -sS -X POST "$BASE_URL/api/workflow-runs" \
  -H 'content-type: application/json' \
  -d '{"workflow_definition_id":"wfd_xxx","input":{},"hold":true}'
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/files?key=upload_report" \
  -H 'content-type: application/pdf' -H 'X-Filename: report.pdf' \
  --data-binary @report.pdf
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/resume" \
  -H 'content-type: application/json' -d '{}'
```

`"hold": true` creates the run born-paused (state `paused`, event
`run_created_held`, audit `workflow.run_created_held`) and nothing executes
until the explicit resume — so file uploads can never race the first node's
dispatch. Anything but a JSON boolean for `hold` is a `400`. Interface/input
validation and `expected_workflow_version` behave exactly as for an immediate
start. This replaces the earlier workaround of uploading while a long-running
intake node buys time.

`X-Filename` note: header values are Latin-1 on the wire, and browser `fetch`
refuses any header byte above U+00FF — so a non-ASCII filename (Thai, emoji)
must be sent percent-encoded (RFC 3986, e.g. `encodeURIComponent`). Atlas
percent-decodes on receipt and stores the real name in the artifact's
`metadata.filename`; a plain ASCII name without `%XX` escapes is unchanged.

Filter the list:

```text
GET /api/workflow-runs?workflow_definition_id=wfd_xxx&limit=20
```

Run detail contains `run`, runtime `nodes`, traversed `edges`, and `approvals`.
Lifecycle events are a JSON cursor page, not SSE. Persist `next_after`, then request
only sequences after it; `has_more` says whether the same run has another page:

```text
GET /api/workflow-runs/wfr_xxx/events?limit=500&after=0
```

### Pause, Resume, Recovery, and Cancel

```bash
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/pause"
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/resume" \
  -H 'content-type: application/json' -d '{}'
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/cancel"
```

Atlas saves successful node outcomes and their queue advances together.
Ordinary Resume works from `paused`. If a worker or manager node was still in flight
when Atlas restarted, the paused run moves to `recovery_required`. A plain resume
then returns 400 with `{"error":"workflow run requires explicit retry_interrupted authorization"}`.
Set the following flag to accept the risk of duplicate side effects.

```json
{"retry_interrupted":true}
```

A state-changing pause, ordinary resume, or cancel writes one audit row with the caller as
`workflow_run.paused`, `workflow_run.resumed`, or `workflow_run.cancelled`. The cancel row lists
the pending approvals cancelled by that request in `details.cancelled_approval_ids`.
Cancelling a run also requests cancellation of active jobs linked to interrupted attempts.
Recovery retry authorization continues to use `workflow.recovery_retry_authorized`.
A gate-required destination still refuses replay of a visit with a prior attempt,
including on plain resume after a paused failure. See
[Gate-required workers](../concepts-en.md#17-gate-required-workers).

## 9. Artifacts and Files

### Global listing

```bash
curl -sS "$BASE_URL/api/artifacts?limit=50&kind=file_ref"
curl -sS "$BASE_URL/api/artifacts?limit=50&kind=file_ref&include_content=false"
```

A newest-first display window across all runs and jobs, with optional
`run_id`, `job_id`, `key`, and `kind` filters. By default rows preserve the
legacy `Artifact` shape and include `content`. For dashboard lists that only
need metadata, add `include_content=false` (or `view=metadata`): rows then omit
the top-level `content` property, and the server never reads or serializes
inline content for that list request (content has no size cap, so a listing
that included it could materialize arbitrarily large payloads). Use
`GET /api/artifacts/{artifact_id}` for on-demand inline content and
`GET /api/artifacts/{artifact_id}/content` for `file_ref` bytes. The response
is `{"artifacts": [...], "total": N, "limit": M}` — `total` counts every
artifact matching the filters, computed from the same database snapshot as
the rows, so a UI can say "showing latest M of N" instead of pretending the
window is complete. Consumers that must see the full set (nothing truncated)
keep using `/api/workflow-runs/{run_id}/artifacts` and
`/api/jobs/{job_id}/artifacts`.
`include_content` accepts only boolean values. `view` accepts only `full` or
`metadata`; when both selectors are supplied they must agree (`true` + `full`,
or `false` + `metadata`). Invalid or conflicting selector values return `400`.

### Inline artifact

```bash
curl -sS -X POST "$BASE_URL/api/artifacts" \
  -H 'content-type: application/json' \
  -d '{
    "run_id":"wfr_xxx",
    "key":"fact_check",
    "kind":"json",
    "content":{"verdict":"approved"},
    "metadata":{"source":"manual"}
  }'
```

Kinds are `text`, `json`, `markdown`, `file_ref`, `summary`, and `decision`.
JSON artifact content is decoded back to an object/list in API responses. Do not
create an inline `file_ref` when download is required; use the file-upload
endpoint.

An optional `classification` field (`public`, `internal`, `confidential`,
`secret`) tags the artifact for data-classification policy; it is validated on
create and stored as `metadata.classification`. Any other value is a `400`.

### File upload

The body is direct binary, not multipart or base64:

```bash
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/files?key=contract" \
  -H 'content-type: application/pdf' \
  -H 'x-filename: contract.pdf' \
  --data-binary @contract.pdf
```

- `key` must match `[A-Za-z_][A-Za-z0-9_.-]{0,127}`.
- `Content-Length` is required; curl provides it automatically.
- Default limit is 10 MiB, configurable through `ATLAS_MAX_UPLOAD_BYTES`.
- The response is a `file_ref` with filename, media_type, size, and SHA-256.
- Upload ties a file to the run; it does not place it in a worker workspace, and workers do not read it automatically.
- **The run must not have finished.** A run in a terminal state (`succeeded`,
  `failed`, `cancelled`) returns `409` and stores nothing: the file could never
  be pushed to a worker or read by a node, so a `201` there would only leave a
  stranded artifact that looks like a successful attachment. Every non-terminal
  state (including `paused` and `waiting_for_human`) still accepts uploads —
  attach files while the run is held, then resume. The check is re-applied
  atomically with the artifact insert, so cancelling (or finishing) a run while
  its body is still streaming in also returns `409` and leaves nothing behind.

Download:

```bash
curl -OJ "$BASE_URL/api/artifacts/art_xxx/content"
```

The content endpoint works only for `file_ref` artifacts.

## 10. Approvals

```text
GET /api/approvals?state=pending&run_id=wfr_xxx&eligible=me&limit=100
```

The optional `eligible=me` filter intersects `state` and `run_id` before
newest-first sorting and limiting. Omit `state` to include all states.
It returns restricted rows for saved members with current decision permission,
and legacy rows for any caller with that permission, including `legacy`
and `local`. Override authority alone does not qualify. An empty, repeated
or unsupported value returns HTTP 400 `{"error":"invalid_eligible_filter"}`.

Normal gate:

```bash
curl -sS -X POST "$BASE_URL/api/approvals/apr_xxx/approve"
curl -sS -X POST "$BASE_URL/api/approvals/apr_xxx/reject"
```

A gate with choices requires choose and cannot be approved directly:

```bash
curl -sS -X POST "$BASE_URL/api/approvals/apr_xxx/choose" \
  -H 'content-type: application/json' \
  -d '{"choice":"publish"}'
```

An approval can be decided once, and its run must be `waiting_for_human`.
Reject fails the run. Approve and choose return HTTP 202, and reject returns
200. All three return `{approval, run}`.

For restricted gates, Atlas saves the eligible account IDs when the visit
opens, using the union of active deciders matched by username or role in
the run's graph snapshot. Names that no longer match an active decider
are skipped. With `exclude_requester: true`, Atlas saves and excludes the
requesting account even if it did not match a selector. Direct API starts
and API trigger fires use the authenticated account, which may be a relay
service account. The run keeps its original requester through hold and resume.
ID-less starts, scheduler and Atlas internal starts, and pre-G1 runs without
a requester exclude no account.
Repeated inserts preserve both snapshots. Each new visit takes new snapshots.

Restricted member decisions require a saved account ID and the account's
current active status and decision permission. A rename preserves assignment,
while reusing a username for a new account does not transfer it. An otherwise
eligible account can decide again after re-enablement with decision permission.
`local` and `legacy` can decide legacy approvals, including policy iteration
approvals and approvals inserted before G1. Restricted approvals require a
real account. An active out-of-set admin with decision permission may send
`{"override":true,"reason":"Documented exception"}` and, for choose, a
non-empty string `choice` in the same object. A saved excluded requester
cannot override.

After authentication, route RBAC and lookup of an existing restricted
approval, Atlas checks eligibility before state or choice. An otherwise
qualified admin must send the JSON boolean `override: true`. Missing,
malformed or non-object bodies and other override values give HTTP 403
`{"error":"approval_not_eligible"}`, as does any other eligibility refusal.
With opt-in, Atlas checks the reason before state or choice. It must be a
UTF-8-encodable JSON string of 1–500 Unicode code points after Python
`str.strip()`. Missing, null, non-string, blank, overlong or invalid
Unicode reasons give HTTP 400 `{"error":"invalid_override_reason"}`.
Both denials are audited on every attempt. Eligible and legacy callers'
override fields are ignored, and their approve/reject calls ignore the
body. Authentication, outer RBAC and legacy and unknown-ID errors retain
their existing contracts.

Every public approval includes nullable `decided_by`, `decided_by_username`
and `decided_via`. These record the deciding account ID, decision-time
username and method `eligible`, `admin_override` or `legacy`. A decision
by an ID-less identity has null ID and username and method `legacy`.
Pending and cancelled approvals and decisions made before G1 have null receipt fields. Later
renames and deletions leave the receipt intact. The authored gate `reason`
remains public. Override rationale appears only in audit. The eligibility
IDs, excluded ID and run requester are private.

The embedded console remains read-only for `approver`. Approver decisions
and admin overrides use the API until Flow Designer U1. The console's
existing decision buttons cannot request an override.

## 11. Workflow Triggers

### Create a trigger

```bash
curl -sS -X POST "$BASE_URL/api/workflow-triggers" \
  -H 'content-type: application/json' \
  -d '{
    "workflow_definition_id":"wfd_xxx",
    "name":"Every 15 minutes",
    "type":"schedule",
    "config":{"interval_minutes":15},
    "enabled":true
  }'
```

Types/config:

- `manual`: `{}`
- `webhook`: `{}`
- `schedule`: `{"interval_minutes":15}` or `{"daily_time":"09:30"}` in the Atlas host's local timezone
- `workflow_run_completed`: filters `source_workflow_definition_id`, `state`
- `artifact_created`: filters `source_workflow_definition_id`, `key`, `kind`
- `worker_status_changed`: filters `worker_id`, `status`

Public trigger objects, including pack-import and fire results, expose
read-only `created_by` (account ID) and `created_by_username`. Atlas captures
both at creation, including authenticated pack imports. ID-less or
caller-free creations and pre-G1 entries have null fields. Trigger edits,
account renames and account deletion leave the stored values intact.
Trigger inputs and pack exports exclude the fields.

### Fire and deduplication

```bash
curl -sS -X POST "$BASE_URL/api/workflow-triggers/wtr_xxx/fire" \
  -H 'content-type: application/json' \
  -d '{"payload":{"topic":"AI"},"dedupe_key":"event-001"}'
```

Only manual, schedule, and webhook triggers can be fired directly. Atlas emits
the three internal trigger types. Reusing the same `dedupe_key` returns an
`ignored` event instead of starting another run.

PUT is partial. When type/config changes, the server recalculates
`next_fire_at`. Common trigger-event states are `received`, `started`, `ignored`,
and `failed`.

When the target workflow has an interface, `fire` passes `payload` through
the same shared validator `POST /api/workflow-runs` uses. An **object**
payload that fails `_meta`/business-schema validation still returns `202`:
the trigger event is recorded `failed` with a path-aware error, `run` is
`null`, and no run or runtime work is created — existing dedupe-claim and
received/failed bookkeeping is unchanged. A **non-object** `payload` keeps the
separate existing `400`, before any trigger bookkeeping (no event is
recorded). v1 does not add a trigger-level `expected_workflow_version` pin —
deferred (ADR 0002). A fixed-payload trigger (schedule, or an internal event
trigger) that can never satisfy an interface records a `failed` event, starts
no run, and still advances `next_fire_at`/`last_fired_at` normally rather than
wedging the schedule slot.

Every public run object for a new trigger start includes a
`trigger: {id, created_by, created_by_username}` receipt with the trigger ID
and its stored creator fields. This applies to manual, webhook, scheduled
and internal starts, including nested run objects in fire results, run
controls and approval decisions. Direct runs and historical runs without
recorded provenance omit `trigger`. The receipt is readable with `read`
and is separate from business input, worker payloads and completion webhooks.
Under [ADR 0004 decision 12](../adr/0004-gate-required-workers.md#owner-decisions-2026-12-01),
a run started by `POST /api/workflow-triggers/{trigger_id}/fire` uses the firing
identity as its private requester for every accepted trigger type, including
pack-imported triggers. Atlas uses the account ID or `system:local` /
`system:legacy` for an ID-less caller. A firing account is excluded from
deciding or overriding a gate with `exclude_requester: true`. Scheduler ticks
and Atlas internal-event fires use `system:trigger` and exclude no account.
The trigger creator receipt records provenance only.

## 12. Audit

```bash
curl -sS "$BASE_URL/api/audit?limit=100"
```

Each JSON entry contains `id`, `action`, `actor`, `resource_type`, `resource_id`, `details`,
`created_at`, `prev_hash` and `row_hash`. Account-authenticated requests use
the username. The configured legacy bearer uses `legacy`. Headerless dev
bypass and default background work use `local`. There is no audit deletion
endpoint (append-only by design).

Approval audits key on the approval ID. Atlas commits `approval.admin_override`
with the successful decision and records `run_id`, `node_key`, `caller_user_id`,
`decision` and the trimmed `reason`. Every eligibility or invalid-reason
denial writes `approval.decision_denied` with the same identifying fields,
omitting the reason. Invalid-reason denials add `error: "invalid_override_reason"`.
The attempted or committed `decision` is `approved`, `rejected` or `chosen`.

Worker gate audits are keyed by worker ID:

- `worker.gate_required_changed` records boolean `{old,new}` in the same
  transaction as a changed flag.
- `worker.gate_required_denied` records `source` as `job`, `route_preview`,
  `workflow`, `handoff`, or `builder`, with `run_id` and `node_key` when
  available. A replay denial adds `reason: "recovery_replay"`,
  `prior_attempt_ids`, and `prior_job_ids` when known. Atlas uses the request
  or inherited actor.
- `worker.delete` includes the prior `{gate_required}` boolean, including
  `false`, in the deletion transaction. The job-history restriction still applies.

Each non-preview gate refusal is audited. Previews return HTTP 403 on every
refusal, with at most one denial audit per worker per 60 seconds across callers.
Atlas keeps a process-local table of at most 1,024 live entries, removes expired
entries and suppresses new reservations when full. Restarting resets the window.

For compliance hand-off, `from`/`to` (inclusive ISO 8601 date or timestamp) bound
the entries and `format=csv` exports them as CSV — same conventions as
`/api/usage`, same `audit.read` RBAC:

```bash
curl -sS -H 'Authorization: Bearer <token>' \
  "$BASE_URL/api/audit?from=2026-06-01&to=2026-06-30&format=csv"
```

`GET /api/audit/verify` requires `audit.read` (admin or auditor) and checks the complete log
in ascending ID order. It returns HTTP 200 with `{ok, count, head_id, head_hash, first_bad_id}`.
`count` counts the stored rows and the head fields describe the latest stored row, even if
`ok` is false. Both head fields are null for an empty log. `head_hash` is also null if
the stored hash is unreadable as text. `first_bad_id` is null for a valid chain. After a
middle deletion it identifies the first surviving row with a broken link.

The existing CSV format is unsigned. For canonical encoding, the signed JSON export and
the limits of checking the local chain, see [Audit chain](../concepts-en.md#16-audit-chain).

`GET /api/metrics` returns aggregate operational counters for dashboards and
Fleet scraping — counts by state for workers/jobs/workflow runs, definition/
trigger/approval/artifact/usage totals, `schema_version`, `version`, and `time`.
Aggregates only, so it needs just the `read` permission:

```bash
curl -sS -H 'Authorization: Bearer <token>' "$BASE_URL/api/metrics"
```

Retention: artifacts of **terminal** runs can be purged from the CLI
(`python3 -m atlas.admin purge-artifacts --older-than-days N [--dry-run]`);
file_ref bytes are deleted with the rows and the purge itself is audited as
`artifact.purge`. Artifacts may carry an optional `classification` tag
(`public`/`internal`/`confidential`/`secret`) stored in their metadata — see the
Artifacts section.

## 13. Usage Metering and Export

`GET /api/usage` is restricted to `admin` and `auditor`. `from` and `to` accept
ISO 8601 dates or timestamps and are inclusive. `format` defaults to `json` and
also accepts `csv`.

```bash
curl -sS -H 'Authorization: Bearer <token>' \
  "$BASE_URL/api/usage?from=2026-06-01&to=2026-06-30&format=json"
```

The JSON response is:

```json
{
  "usage": [{
    "id": "usg_xxx",
    "idempotency_key": "run:wfr_xxx",
    "kind": "workflow_run",
    "run_id": "wfr_xxx",
    "job_id": null,
    "node_key": null,
    "worker_id": null,
    "actor": "admin",
    "status": "succeeded",
    "units": 3,
    "seconds": 4.0,
    "started_at": "2026-06-29T10:00:00Z",
    "finished_at": "2026-06-29T10:00:04Z",
    "model": null,
    "tokens_prompt": null,
    "tokens_output": null,
    "created_at": "2026-06-29T10:00:04Z",
    "metadata": {"billing_unit":"workflow_run","billable":true}
  }],
  "totals": {
    "workflow_runs": 1,
    "successful_workflow_runs": 1,
    "jobs": 1,
    "budget_units": 3,
    "wall_seconds": 4.0,
    "job_wall_seconds": 3.0,
    "tokens_prompt": 0,
    "tokens_output": 0,
    "estimated_cost_usd": 0.0
  },
  "from": "2026-06-01T00:00:00Z",
  "to": "2026-06-30T23:59:59Z"
}
```

Atlas emits one idempotent `job` event per terminal job (`units=1`) and one
`workflow_run` event per terminal run (`units=budget_units_spent`). The headline
workflow-run count is the number of run events; `metadata.billable` is true only
for successful runs. Model/token fields are visibility-only under BYOK
(`byok_token_counts_billable` stays false): `tokens_prompt`/`tokens_output` are
captured from the worker's `usage` SSE event (thClaws v0.85.0+) with the full
usage payload under `metadata.measures`, and stay null for older workers.
When the effective model is present in the worker's `/v1/models` catalogue,
`metadata` also freezes `effective_model`, its source (`worker` or `requested`),
the USD `pricing_snapshot`, and `estimated_cost_usd`. Partial pricing covers only
token types with a published rate and sets `pricing_partial: true`; tier-billed or
unknown models have no estimate. These values are visibility-only, never billing.
`totals` includes additive token sums and `estimated_cost_usd` read strictly from
the immutable event snapshots; current worker pricing never reprices history.
Metering failures are logged and never change job/run outcomes.

CSV uses one row per raw event with columns `id`, `idempotency_key`, `kind`,
`status`, `units`, `seconds`, `run_id`, `job_id`, `node_key`, `worker_id`,
`actor`, `started_at`, `finished_at`, `model`, `tokens_prompt`, `tokens_output`,
`created_at`, and JSON-encoded `metadata`.

Air-gapped instances can write and verify an HMAC-SHA256 envelope using
`ATLAS_SECRET_KEY`:

```bash
ATLAS_SECRET_KEY='<secret>' python3 -m atlas.usage export usage.json \
  --from 2026-06-01 --to 2026-06-30
ATLAS_SECRET_KEY='<secret>' python3 -m atlas.usage verify usage.json
```

Use `--db /path/to/atlas.sqlite` to override `ATLAS_DB`. Atlas exports raw CDR
source data only; Fleet/NT systems perform later aggregation, rating, and
invoicing.

## 14. Deliveries and the Return Path

OB-1 subscribes an outbound delivery sender to the same `workflow_run_completed`
event the engine already emits internally (see
[Input Adapter Contract §7](input-adapter-contract.md#7-return-path-forward-reference)
and the
[Input Adapter & Return Path Plan](../plans/input-adapter-return-path-plan.md)).
When a run reaches `succeeded` or `failed` and its input carries
`_meta.reply.mode: "webhook"` with a `callback_url`, Atlas POSTs a signed result
to that URL — a failure-isolated side effect that never changes the run's own
outcome.

```bash
curl -sS -H 'Authorization: Bearer <operator-token>' \
  "$BASE_URL/api/deliveries?run_id=wfr_xxx"
curl -sS -X POST -H 'Authorization: Bearer <operator-token>' \
  "$BASE_URL/api/deliveries/dlv_xxx/retry"
curl -sS -X POST -H 'Authorization: Bearer <operator-token>' \
  "$BASE_URL/api/workflow-runs/wfr_xxx/deliver"
```

The signed body:

```json
{
  "delivery_id": "dlv_xxx",
  "run_id": "wfr_xxx",
  "state": "succeeded",
  "correlation_id": "line:U1234:msg-4f2a",
  "artifacts": [{"key": "reply_letter", "kind": "text", "content": "…"}],
  "signed_at": "2026-07-01T09:13:11Z"
}
```

signed with header `X-Atlas-Signature: sha256=<hex>` — HMAC-SHA256 over
`ATLAS_SECRET_KEY`, the same primitive as the signed usage export
([§13](#13-usage-metering-and-export)), computed over the exact bytes POSTed.
A `callback_url` must resolve to a host covered by `ATLAS_OUTBOUND_ALLOWLIST`
(comma-separated hostnames or CIDRs; matched by exact hostname, or by every
resolved address falling inside an allowlisted CIDR). **An empty allowlist
disables outbound delivery entirely** (secure default); a disallowed or
private target is recorded `blocked` and never sent. A missing
`ATLAS_SECRET_KEY` also refuses to send (never unsigned).

`status` is one of `pending`, `delivered`, `failed`, or `blocked`. A failed
attempt is retried with a short bounded backoff up to
`ATLAS_OUTBOUND_MAX_ATTEMPTS` (default 5, `ATLAS_OUTBOUND_TIMEOUT` seconds per
attempt, default 10) before being dead-lettered as `failed`. `delivery_id` is
stable across every retry of the same delivery so a receiver can dedupe.
`POST /api/deliveries/{delivery_id}/retry` gives a `failed` or `blocked`
delivery one more bounded attempt (re-validating the callback against the
current allowlist); `POST /api/workflow-runs/{run_id}/deliver` (re)sends using
the run's own `_meta.reply.callback_url` regardless of the original `mode`.
`POST /api/workflow-runs/{run_id}/deliver` requires the run to have already completed. `POST /api/deliveries/{delivery_id}/retry` does not — an `approval_overdue` reminder belongs to a run that is still `waiting_for_human` by definition.

If the effective persisted `_meta.reply` is absent or `mode: "none"`, the adapter instead polls
`GET /api/workflow-runs/{run_id}` until terminal, then reads
`GET /api/workflow-runs/{run_id}/artifacts`.

### Approval SLA reminders

A pending `human_gate` approval that stays undecided past a configured threshold
produces a signed delivery on the same ledger. Nothing needs to poll Atlas: the
scheduler tick that advances schedule triggers also ages pending approvals, so no
inbound Atlas credential is required on the receiving side.

Configure the destination and thresholds globally with
`ATLAS_APPROVAL_WEBHOOK_URL` and `ATLAS_APPROVAL_OVERDUE_HOURS` (comma-separated,
e.g. `48,120`), and override either per workflow with `policy.approval_webhook_url`
and `policy.approval_overdue_hours` (a non-empty, ascending, duplicate-free list of
positive integers) — useful when several departments share one Atlas. **With no URL
configured, the sweep is inert and nothing is sent.** The URL is validated against
`ATLAS_OUTBOUND_ALLOWLIST` at send time like any other delivery, so a workflow
author can only address hosts the operator already allows. The workflow
definition's current policy is read, not the run's `policy_snapshot`, so
correcting a wrong URL starts working for approvals that are already waiting.

Each threshold notifies exactly once, tracked by `approvals.overdue_level`:

```json
{
  "event": "approval_overdue",
  "delivery_id": "dlv_apr_apr_123_l2",
  "approval": {
    "id": "apr_123", "label": "Approve purchase", "reason": "250,000 THB",
    "choices": [{"id": "approve", "label": "Approve"}],
    "created_at": "2026-08-07T02:00:00Z",
    "age_hours": 130.5, "level": 2, "threshold_hours": 120
  },
  "run": {
    "id": "wfr_…", "node_key": "dept_head_approval",
    "workflow_definition_id": "wfd_…", "workflow_name": "Purchase approval"
  },
  "signed_at": "2026-08-12T12:30:00Z"
}
```

`POST /api/workflows/{workflow_id}/test-approval-webhook` sends one synthetic
event to the URL this workflow would really use, right now, and answers
`{"test":{"ok":true,"status":204}}` or `{"test":{"ok":false,"reason":"…"}}` with
Atlas's own words. It writes no delivery row — the ledger stays an answer to
"did a real reminder go out" — and the body carries `test: true` so a receiver
can decline to page anyone. An unconfigured webhook URL is the only 400; every other failure — including a missing `ATLAS_SECRET_KEY` and an off-allowlist host — is a 200 with `ok: false` carrying the reason.
Each reported probe outcome writes one `workflow.approval_webhook_tested` audit row with
the caller and the boolean `details.ok`.

A runnable reference receiver — signature verification, deduplication, and routing, in
stdlib Python — ships at `poc/approval_reminder_receiver.py`. Start there rather than from
this prose: a signature computed over re-serialized JSON instead of the raw request bytes is
the one mistake that makes every reminder fail silently.

The body is self-sufficient on purpose — a receiver composes a human message from
it without calling Atlas back, which is what keeps a long-lived read credential
off worker hosts. Atlas states the fact and stops there: **who** to notify at
`level` 2 rather than 1 is routing, which needs an org chart Atlas does not have,
and "two business days" is a calendar, not an age. Thresholds are wall-clock
hours; pick values with a margin for weekends (e.g. `72,168`) and let the receiver
decide the exact moment to send.

### approval_overdue contract v1

The body above is a declared contract, not an implementation detail. A receiver
written against it today keeps working, because v1 promises:

- **The field inventory is frozen at v1**: `event`, `delivery_id`,
  `approval{id, label, reason, choices, created_at, age_hours, level, threshold_hours}`,
  `run{id, node_key, workflow_definition_id, workflow_name}`, `signed_at` — plus
  `test: true` on synthetic probe sends only.
- **Changes are additive-only.** New fields may appear at any level; existing
  fields never change name, type, or meaning. Parse what you know, ignore what
  you don't.
- **A breaking change ships as a new event name** — `approval_overdue.v2` on the
  same signed channel — never as a mutation of v1. There is deliberately no
  version field in the payload: the `event` name *is* the version. A v1 receiver
  that branches on `event` and ignores unrecognised events (see
  [input-adapter-contract.md](input-adapter-contract.md) §7.1) is untouched by a
  future v2 by construction.
- **The wire rules are part of the contract**: the HMAC-SHA256 signature in
  `X-Atlas-Signature: sha256=<hex>` is computed over the exact bytes on the wire;
  a receiver answers 2xx fast and notifies after; `delivery_id`
  (`dlv_apr_<approval_id>_l<level>`) is deterministic and stable across every
  retry of the same delivery, so the receiver deduplicates on it; Atlas retries
  up to `ATLAS_OUTBOUND_MAX_ATTEMPTS` then dead-letters the row as `failed`;
  routing stays the receiver's job.

The same declaration in machine shape — a named `ApprovalOverdueEvent` schema
with an example — lives under `webhooks:` in [openapi.yaml](openapi.yaml).

### approval_unstaffed contract v1

A new restricted approval with no eligible account stays pending and
parks the run at `waiting_for_human`. Atlas records an approval-keyed
`approval.unstaffed` audit and an `approval_unstaffed` run event, each with
`{approval_id, run_id, node_key, cause, reason}`. An authorized admin can
override or an authorized operator can cancel the run.

When the outbound service is available and a URL is configured, Atlas
creates one delivery with the park transaction and dispatches it
immediately. The live definition's `policy.approval_webhook_url` takes
precedence over `ATLAS_APPROVAL_WEBHOOK_URL`, and the resolved URL is kept
for retries. The existing outbound allowlist and pinned target resolution
apply. A blocked URL gets a ledger row marked `blocked`. Without a URL or
outbound service, only the audit and run event record the unstaffed signal.
This alert needs no threshold and consumes no overdue reminder level.
The webhook test still sends an `approval_overdue` probe.

The signed v1 body has `event: "approval_unstaffed"`, `delivery_id`,
`signed_at`, `cause`, `reason`, `approval: {id, label, reason, created_at}`
and `run: {id, node_key, workflow_definition_id, workflow_name}`.
For valid selectors that resolve to nobody after requester exclusion,
`cause` is `empty_eligible_set` and the top-level `reason` is null.
For structurally invalid stored selectors, `cause` is
`invalid_gate_approvers` and `reason` is `invalid_shape` or
`role_cannot_decide` in the same precedence as selector validation. An
explicit boolean `exclude_requester: true` in an object still applies.
The nested `approval.reason` is authored gate text. The event carries no
selector values, account or eligibility IDs, override rationale,
credentials, recipients, run input, artifacts or callback URL.

Rules for the signed wire bytes, fast acknowledgement and bounded retries
are the same as for reminders. The stable ID
`dlv_apr_<approval_id>_unstaffed` deduplicates a logical alert across
automatic and manual retries. Use `event` to distinguish it from reminders
and run completion. V1 permits additive fields, and a breaking change uses
a new event name such as `approval_unstaffed.v2`. An un-updated receiver
acknowledges with HTTP 204 and drops the event. The updated Atlas Notify
routes it through level-1 targets and fallback. The
`ApprovalUnstaffedEvent` schema is referenced from `webhooks:` in
[openapi.yaml](openapi.yaml), and the delivery API exposes the stored event
payload with send-time stamps added on dispatch.

## 15. OpenAPI 3.1

[openapi.yaml](openapi.yaml) defines 65 paths and 85 operations, including
security schemes, parameters, request bodies, response wrappers, and schema
references. It can drive Swagger UI, Redoc, code generation, or contract tests.

Workflow and trigger schemas in OpenAPI use the canonical client shape, which is
stricter than the backend in a few places. The backend may default omitted
fields, but new clients should emit canonical form for stable validation and
round trips.

OpenAPI does not replace workflow semantic validation such as duplicate node
IDs, cycle guards, manager/human edge coupling, quorum, or live worker/workspace
references. See the
[Visual Workflow Builder Specification](workflow-visual-builder-spec-en.md).

## 16. API client checklist

- Set timeouts for JSON requests, but do not use a short timeout for SSE.
- Persist the latest SSE `seq` and reconnect with `after`.
- Check HTTP status before reading a success shape.
- Never log Authorization/query tokens or worker tokens.
- Retry POST carefully because there is no general idempotency support.
- Use trigger `dedupe_key` when an external event may be retried.
- Treat cancellation/recovery as side-effect-sensitive operations.
- Validate workflow/trigger schemas and let the server validate again.
- Never assume file upload makes a file readable by a worker.
