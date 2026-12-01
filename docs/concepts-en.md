# Atlas Concepts & Reference

**English** · [ภาษาไทย](concepts-th.md)

This is the single reference for every term Atlas actually uses. The values shown
(node types, modes, condition types, kinds, policy keys, states) are the exact
literals the API accepts and the engine checks — all taken from the source code.

> See also: [Workflow Examples](workflow-examples.md) ·
> [Architecture](architecture.md) · [Web Guide](guides/web-user-guide-en.md)

## Contents

1. [Core objects](#1-core-objects)
2. [Routing order](#2-routing-order)
3. [Job states](#3-job-states)
4. [Workflow run states](#4-workflow-run-states)
5. [Node types](#5-node-types)
6. [Join modes](#6-join-modes)
7. [Edge conditions](#7-edge-conditions)
8. [Prompt variables](#8-prompt-variables)
8a. [Workflow input contract](#8a-workflow-input-contract)
9. [Artifact kinds](#9-artifact-kinds)
10. [Policy](#10-policy)
11. [Manager decision](#11-manager-decision-manager_decision_v1)
12. [Triggers](#12-triggers)
13. [Human gates & approvals](#13-human-gates--approvals)
14. [Usage metering](#14-usage-metering)
15. [Fleet, packs, BYOK & health](#15-fleet-packs-byok--health)
16. [Audit chain](#16-audit-chain)
17. [Gate-required workers](#17-gate-required-workers)

---

## 1. Core objects

Atlas is the control plane; thClaws workers do the work. These are the records
Atlas persists in SQLite.

| Object | Meaning |
| --- | --- |
| **worker** | One thClaws API endpoint per machine/runtime |
| **workspace** | A concrete project directory bound to a worker |
| **conversation** | Atlas-level conversation identity |
| **session binding** | Maps an Atlas conversation to a thClaws `session_id` |
| **job** | One routed execution on a worker |
| **job event** | Append-only event persisted from a worker's SSE stream |
| **workflow definition** | Versioned graph + policy JSON |
| **workflow run** | One execution of a definition |
| **workflow node / edge** | Persisted runtime state of graph nodes and edges |
| **workflow event** | Append-only run lifecycle timeline |
| **artifact** | A typed entry on the workflow blackboard |
| **trigger / trigger event** | Automation source and its dedupe/run history |
| **audit log** | Operator and system actions |
| **usage event** | Idempotent raw usage record for one terminal job or workflow run |

### Accounts and loopback access

Atlas checks a selected bearer against `ATLAS_API_TOKEN` before checking
per-account tokens. A legacy match uses the ID-less `legacy` admin.
Valid account bearers keep the account's current role, including on loopback.
The `approver` role has instance-wide ordinary `read` and
`approvals.decide`, with no execution or workflow management permissions.

Under N1, `ATLAS_LOOPBACK_NO_AUTH=true` applies only to socket peers
`127.0.0.1` and `::1`. Only a request with no `Authorization` header
uses ID-less `local` admin, even if it has a query token. Empty, non-Bearer,
malformed, duplicate or otherwise failing headers get HTTP 401. RBAC
still applies after authentication. Outside the bypass, a non-empty
`Bearer ` header takes precedence over the first parsed query token,
which is eligible only on GET requests whose path ends in `/events`.
Under D2, an uncomparable credential such as a non-ASCII bearer or a
selected non-ASCII query token gets HTTP 401 `{"error":"unauthorized"}`
in every mode.

The bypass defaults to off. With it enabled and CORS left at its wildcard
default, pages in the developer's browser can make headerless admin requests.
A `local` admin can create a real admin account and use the restricted-gate
override path. The restricted decision guarantee assumes production with
the bypass off, including behind a same-host proxy or BFF.

---

## 2. Routing order

When a job is submitted, Atlas picks a worker/workspace in this strict order. The
first rule that resolves wins.

1. Explicit `workspace_id`
2. Explicit `worker_id`
3. Existing conversation's session binding
4. Auto-route by online state, workspace key, company, tags, and prompt hints (a requested
   `role` is a hard filter applied first: if no candidate worker advertises it, the request
   fails instead of falling back to a lower-ranked worker)

A flowchart of this is in the
[web guide §4](guides/web-user-guide-en.md#4-command-jobs-and-handoffs).

---

## 3. Job states

| State | Meaning |
| --- | --- |
| `queued` | Waiting to start |
| `running` | Worker is executing |
| `cancel_requested` | Atlas accepted a cancellation request |
| `succeeded` | Completed successfully |
| `failed` | Failed; inspect events/error |
| `cancelled` | Cancelled |

Cancellation is best effort: a job becomes `cancel_requested` first, and the
worker may already have produced side effects.

Jobs run in one of two execution modes. The default, `stream`, holds an SSE
connection to the worker for the whole run. Opt-in `execution: "callback"` (per
job, or per workflow worker node) dispatches fire-and-forget: the job stays
`running` while the worker executes independently of Atlas's connection, and
the worker later delivers the terminal result to a signed callback endpoint. A
callback job that never reports back is failed by a reaper after
`ATLAS_CALLBACK_TIMEOUT_SECONDS`. An Atlas restart does **not** fail
callback-pending jobs — they are still running remotely and finish via their
late callback (or the reaper) — unlike stream jobs, whose connection dies with
the restart. A workflow run interrupted mid-node moves to `recovery_required`,
including when the run was paused. The recovery entry marks the node's job
`callback_pending`, and its result still lands on the job row.
Details: [API reference §6](specs/api-reference-en.md).

---

## 4. Workflow run states

| State | Meaning |
| --- | --- |
| `running` | Executing nodes |
| `paused` | Paused by an operator or created on hold. After restart, a run with no interrupted worker or manager attempt stays paused |
| `waiting_for_human` | Blocked on a human gate |
| `recovery_required` | Restart recovery needs explicit retry authorization, including when a paused run had an in-flight worker or manager node |
| `succeeded` | All reachable nodes finished |
| `failed` | A node failed or a guard tripped |
| `cancelled` | Cancelled by an operator |

After a restart, use **Retry interrupted** to authorize a new job for an
interrupted worker or manager node after reviewing the risk of duplicate side
effects. A finished job still counts as interrupted if the workflow attempt
is still marked running for an incomplete node. Atlas commits a successful
node attempt, its outgoing edges and events, and its queue advance together.
A paused run with no interrupted attempts stays paused and resumes from the
saved queue. A run lifecycle diagram is in the
[web guide §7](guides/web-user-guide-en.md#7-monitor-workflow-operations).

---

## 5. Node types

Every node has an `id` and a `type`. Only `worker` and `manager` nodes create
thClaws jobs and consume budget; `join` and `human_gate` run in the control plane
only.

### `worker`

Creates a thClaws job.

| Field | Meaning |
| --- | --- |
| `role` | Routing role, e.g. `reporter` (auto-route) |
| `worker_id` / `workspace_id` | Pin to a specific worker/workspace |
| `prompt` | The task; supports prompt variables |
| `outputs` | Artifact keys this node writes |
| `output_format` | `json` parses the reply as JSON (node fails if unparseable) |
| `collect_files` | List of relative file-path globs to collect from the worker as `file_ref` artifacts once the job succeeds (T9a; see [API reference](specs/api-reference-en.md)) |
| `collect_required` | `true` fails the NODE when a declared `collect_files` produced no artifact (collection failed or matched nothing). Default `false` — collection is failure-isolated, so the node still completes with no files. Allowed only alongside `collect_files`; the JOB still succeeds either way |
| `budget_units` | Cost against `max_budget_units` (default `1`) |

The reply is stored under the **first** declared `outputs` key (parsed JSON when
`output_format: json`).

### `manager`

Proposes the allowed next node(s); Atlas validates and decides.

| Field | Meaning |
| --- | --- |
| `worker_id` | The worker that runs the manager |
| `schema` | Output contract — `manager_decision_v1` |
| `prompt` / `budget_units` | As for worker nodes |

See [§11](#11-manager-decision-manager_decision_v1).

### `join`

Joins fan-out branches. Creates no job. Has a `mode` (see [§6](#6-join-modes))
and, for quorum, a `quorum` integer. Duplicate incoming edges count an upstream
once.

### `human_gate`

Pauses for a person. Creates no job.

| Field | Meaning |
| --- | --- |
| `label` | Button/title shown to the operator |
| `reason` | Why approval is needed |
| `choices` | For a choice gate: list of `{id, label}` |
| `approvers` | Optional username/role selectors and requester exclusion for a restricted gate |

See [§13](#13-human-gates--approvals).

---

## 6. Join modes

A join node continues downstream only when its upstream branches satisfy the
mode. Downstream is scheduled exactly once.

| Mode | Ready when… |
| --- | --- |
| `all` *(default)* | **every** declared upstream node has completed |
| `any` | **at least one** upstream has completed |
| `quorum` | the number of completed upstreams is **≥ `quorum`** |

With `any` and `quorum`, the other branches keep running, but the join and its
downstream are never scheduled twice. Failed nodes do not traverse their outgoing
edges.

---

## 7. Edge conditions

Each edge has a `condition`. If omitted it defaults to `always`. **Conditions are
independent** — two edges out of the same node are an OR, not an AND. There is no
expression engine; only these six types exist.

| Type | Matches when… | Required fields |
| --- | --- | --- |
| `always` | always | — |
| `artifact_equals` | `artifact[path]` **equals** `value` | `artifact`, `value` (optional `path`) |
| `artifact_in` | `artifact[path]` **is in** `values[]` | `artifact`, `values` (optional `path`) |
| `manager_selected` | the manager selected `target` | `target` (a node id) |
| `human_selected` | the operator chose `choice` | `choice` (a string) |
| `max_iterations_below` | `node` has run **fewer than** `max` times | `node` (a node id), `max` (positive int) |

`path` walks a dot-path into a JSON artifact (e.g. `verdict`, or `items.0.id` for
lists).

`max_iterations_below` reads the per-node execution count and is the building
block for bounded loops; do not confuse it with the global `max_iterations`
policy guard ([§10](#10-policy)).

An edge may also carry `push_files`: a list of artifact-key glob patterns that
hand previously-collected files (`collect_files`, [§5](#5-node-types)) to the
downstream worker before its job starts. This requires `policy.file_handoff`
([§10](#10-policy)); see [API reference](specs/api-reference-en.md) (T9b).

---

## 8. Prompt variables

Worker and manager `prompt` strings interpolate `{...}` placeholders from
several roots:

| Placeholder | Source |
| --- | --- |
| `{input.X}` | The run input JSON |
| `{artifact.KEY}` | An artifact's content by key |
| `{run.KEY}` *(advanced)* | Run metadata |
| `{node.KEY}` *(advanced)* | The current node's own definition fields |

- Dot-paths walk into nested JSON, e.g. `{artifact.fact_check.verdict}`.
- Dict/list values are inserted as compact JSON.
- An unknown root raises `unknown prompt variable`; a missing path raises
  `missing prompt variable`.
- A downstream worker reached by a `push_files` edge ([§7](#7-edge-conditions))
  also sees a special, non-dotted `{files_dir}` token — substituted with the
  path holding the handed-off files, or empty when no push occurred.

A `manager` node additionally reasons over the run state (`graph`,
`current_node`, `artifacts`, `counters`, `policy`) and must reply with
`manager_decision_v1` JSON.

---

## 8a. Workflow input contract

A workflow definition can optionally declare `interface`: a versioned,
machine-checkable description of the business input a run expects and the
artifacts it might produce. Without one, a caller — or Flow Designer's Test
Run dialog — can only *infer* a contract by walking `{input.*}` placeholders
in node prompts ([§8](#8-prompt-variables)); with one, Atlas validates a
run's input up front, before any job, event, or audit record is created.
`interface` is optional and nullable: a workflow with none (the default)
keeps exact legacy behavior — no extra validation, no new size cap.

`interface.input_schema` is a **bounded profile**, not full JSON Schema: a
deliberately smaller keyword set (`type`, `properties`, `required`,
`additionalProperties`, `items`, `enum`, `const`, length/range bounds, and
annotation-only `title`/`description`) — enough to describe a
flat-to-moderately-nested business object, without a general-purpose
validator's attack surface (`$ref`, regex `pattern`, schema composition).
Anything outside that profile is rejected at save time, never silently
ignored.

What gets checked against `input_schema` is the run's **business input** —
the complete input minus exactly two reserved top-level keys, `_meta` and
`_trigger_chain` (never every underscore-prefixed key). This is the same
reserved-key convention Atlas already applies to run input elsewhere:
workers normally read only the business fields, while `_meta`/
`_trigger_chain` carry Atlas's own provenance/reply and loop-guard
bookkeeping and are stored with the run untouched.

`interface.outputs[]` names artifact keys the workflow might write, each
with a `kind` of `text` or `json` — the same [artifact kind](#9-artifact-kinds)
vocabulary used elsewhere. Like any artifact, a declared output is
**possible, not guaranteed**: a graph can branch, so a successful run need
not produce every declared output, and every artifact — declared or not —
still flows through the existing polling and webhook shapes unchanged. An
optional `primary_output` names one `outputs[]` key as a client hint, not an
execution dependency.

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

Full contract: [ADR 0002](adr/0002-workflow-interface-contract.md).
Field-level detail: [API reference §7](specs/api-reference-en.md).

---

## 9. Artifact kinds

### The shortest useful definition

**An artifact is a named result saved on a workflow run so another step can use
it later.**

For example, a `reporter` node returns news notes. Atlas saves the response as an
artifact named `notes`; a `writer` node then reads `{artifact.notes}` without an
operator copying output or passing an entire log manually.

```mermaid
flowchart LR
  input["Run input<br/>topic"] --> reporter["reporter node"]
  reporter --> notes["artifact: notes<br/>kind: text"]
  notes --> writer["writer node<br/>{artifact.notes}"]
  writer --> script["artifact: script<br/>kind: text"]
```

Related terms are not interchangeable:

| Item | What it is | How a later node uses it |
| --- | --- | --- |
| **Run input** | Data supplied when the run starts, such as `{"topic":"AI"}` | `{input.topic}` |
| **Job output** | The raw response from one worker job, visible in Jobs | It is not an artifact unless the node declares `outputs` |
| **Artifact** | A keyed copy of a result persisted on the run | `{artifact.KEY}` or an edge condition |
| **File artifact (`file_ref`)** | A pointer to binary bytes stored by Atlas | A person downloads it or an external system calls the content API; workers do not read it automatically |

Artifacts are shared only by nodes in the **same run**. Each persisted record is
`{key, kind, content, metadata}`. Prompts (`{artifact.KEY}`), edge conditions,
and `artifact_created` triggers read them; **Monitor → Artifacts** displays them
for inspection.

An artifact may also carry an optional data-classification tag (`public`,
`internal`, `confidential`, `secret`) stored in `metadata.classification` — see
[API reference](specs/api-reference-en.md).

### How worker output becomes an artifact

A node must declare at least one `outputs` key:

```json
{
  "id": "reporter",
  "type": "worker",
  "prompt": "Summarize news about {input.topic}",
  "outputs": ["notes"]
}
```

After the job succeeds, Atlas stores its entire `assistant_text` as the `notes`
artifact with kind `text`. A node without `outputs` can still succeed, but it
does not produce an artifact.

> The current engine uses only the **first key** in `outputs`. To expose multiple
> fields, store one `json` artifact and address its fields with dot-paths.

| Kind | Behaviour |
| --- | --- |
| `json` | **Parsed on load** — enables dot-paths in conditions/prompts |
| `file_ref` | **A pointer to an uploaded file** (not the bytes) |
| `text` | Plain string; the default for worker output |
| `markdown` | Plain string, labelled markdown |
| `summary` | Plain string, labelled a summary |
| `decision` | Plain string, labelled a decision |

Only two kinds change engine behaviour: **`json`** (content is `json.loads`-ed,
so `{artifact.fact_check.verdict}` and `path` conditions work) and **`file_ref`**
(a binary file Atlas stores and serves on demand). `text`, `markdown`, `summary`,
and `decision` are **semantic labels only** — the engine treats their content as
a plain string, though a label is still useful as an `artifact_created` trigger
filter.

### Setting the kind

- **Worker output** defaults to `text`; set the node's `output_format: "json"` to
  parse and store the entire response as `json` (the response must be valid JSON
  only, or the node fails).
- **Manual** — `POST /api/artifacts` with any `kind` and inline `content`.
- **File upload** always produces a `file_ref` (below).

### File upload (`file_ref`)

`POST /api/workflow-runs/{run_id}/files?key=...` (or **Monitor → select a run →
Upload file**) attaches a binary file to an existing run as a `file_ref`,
recording its filename, size, and SHA-256. Download it with
`GET /api/artifacts/{id}/content`. Default limit 10 MiB (`ATLAS_MAX_UPLOAD_BYTES`).

> **Important:** a worker does **not** read an uploaded file automatically —
> `{artifact.KEY}` for a `file_ref` yields the pointer, not the file content. An
> upload is for **people** (a reviewer downloading it at a human gate) or for an
> **external system** that calls the content API itself, with an integrity hash
> tying the file to the run.

What Upload and Download actually do:

1. **Upload** copies a browser file into Atlas's upload storage and creates a
   `file_ref` on the selected run; it does not copy the file into a worker workspace.
2. **File key**, such as `contract` or `evidence`, is the artifact's lookup name in the run.
3. **Download** returns the bytes stored by Atlas; it does not expose arbitrary files from a worker.

Use this for contracts reviewed by a person, auditable evidence/final deliverables,
or files fetched by an external integration. Do not use it expecting a worker to
parse an uploaded PDF automatically, or as a general-purpose file manager.

To get files *into* a worker — including a worker on another machine — use the
file handoff path instead: `collect_files` on the upstream node freezes its real
output files as `file_ref` artifacts, and an edge with `push_files` (requires
`policy.file_handoff: true`) uploads them to the downstream worker, where the
prompt reads them via `{files_dir}`. An uploaded `file_ref` can be selected by
`push_files` too. See
[Architecture — Cross-Machine Worker Handoff](architecture.md) and the
[API Reference](specs/api-reference-en.md).

### Example 1 — a `json` artifact drives a branch

A `fact_checker` node sets `output_format: "json"` and replies
`{"verdict":"approved"}`. Atlas stores it as a `json` artifact, so the outgoing
edge can read the field by `path`:

```json
{"from":"fact_checker","to":"anchor","condition":{"type":"artifact_equals","artifact":"fact_check","path":"verdict","value":"approved"}}
```

Without `output_format: "json"` the content would be a plain string and
`path: "verdict"` would resolve to nothing. Full graph:
[Fact Checker Approved Branch](workflow-examples.md#fact-checker-approved-branch).

### Example 2 — a `file_ref` upload for human review

A contract-approval run pauses at a human gate. A person uploads the contract,
the reviewer downloads it to decide, then approves — the worker never reads the
PDF, the human does.

```bash
# 1) run is waiting_for_human at the gate
curl -sS -X POST 'http://127.0.0.1:8787/api/workflow-runs/wfr_xxx/files?key=contract' \
  -H 'content-type: application/pdf' \
  -H 'x-filename: contract.pdf' \
  --data-binary @contract.pdf
# 2) reviewer downloads it to read
curl -sS http://127.0.0.1:8787/api/artifacts/art_xxx/content -o contract.pdf
# 3) Approve in Monitor → the run continues
```

The file and its SHA-256 stay tied to the run for audit.

---

## 10. Policy

Policy bounds a run. When a guard trips, Atlas pauses or fails the run loudly
instead of continuing.

| Key | Meaning |
| --- | --- |
| `max_jobs` | Max jobs per run |
| `max_iterations` | Max total iterations |
| `max_attempts_per_node` | Max executions of any one node |
| `max_minutes` | Overall wall-clock limit, **excluding** time a run spends waiting on a pending approval — a `human_gate` node or a `requires_human_after_iterations` pause. A waiting run consumes no compute, so a person's thinking time never counts against it; the credit is measured per approval from when it was raised |
| `requires_human_after_iterations` | Require one human approval once this many jobs have started |
| `max_budget_units` | Total budget; an abstract unit, **not** money or tokens |
| `approval_webhook_url` | Where overdue-approval reminders are POSTed; overrides `ATLAS_APPROVAL_WEBHOOK_URL`. Still subject to the outbound allowlist |
| `approval_overdue_hours` | Ascending hours after which a still-pending approval notifies, e.g. `[48, 120]`; each level fires once |
| `allowed_worker_ids` | Allowlist of worker ids |
| `allowed_workspace_ids` | Allowlist of workspace ids |
| `stop_on_first_failure` | Stop the run on the first failed branch; **default `true`** |
| `file_handoff` | Opt-in gate required before any edge `push_files` may run ([§7](#7-edge-conditions)); default off |

With `stop_on_first_failure: false`, independent ready branches keep running, but
the run still finishes `failed` if any node failed. Each worker/manager node
costs `budget_units` (default `1`) against `max_budget_units`.

---

## 11. Manager decision (`manager_decision_v1`)

A manager node must return only this JSON. The manager proposes; Atlas validates
(allowed worker/workspace, iteration and budget guards, required artifacts exist,
no forbidden edge) and then decides.

| Field | Meaning |
| --- | --- |
| `stop` | `true` ends the run; `next` must be empty |
| `reason` | Why this decision |
| `next[]` | Selected actions, each `{node, input_artifacts[], instructions}` |

Only nodes reachable by a `manager_selected` edge from the manager may be chosen.

```json
{
  "stop": false,
  "reason": "Research artifact is ready.",
  "next": [
    {"node": "writer", "input_artifacts": ["research"], "instructions": "Produce one concise draft."}
  ]
}
```

---

## 12. Triggers

A trigger starts a workflow run. `manual`, `schedule`, and `webhook` are fired
externally; the three internal-event types are fired only by Atlas. Atlas blocks
unguarded self-triggering to prevent infinite loops.

| Type | Fires on… | Config / filter |
| --- | --- | --- |
| `manual` | A manual Fire | `{}` |
| `schedule` | An interval or daily local time | `{"interval_minutes": N}` or `{"daily_time": "HH:MM"}` |
| `webhook` | An external POST to the trigger | `{}`; reuse a stable `dedupe_key` per event |
| `workflow_run_completed` | Another run finishing | filter: `source_workflow_definition_id`, `state` |
| `artifact_created` | An artifact being created | filter: `source_workflow_definition_id`, `key`, `kind` |
| `worker_status_changed` | A worker changing status | filter: `worker_id`, `status` |

Trigger events progress through `received` → `started`, or `ignored` (e.g.
duplicate `dedupe_key`) or `failed`.

Trigger records preserve the creator's account ID and username at creation.
New trigger-started runs carry a `trigger` receipt with that attribution.
Under [ADR 0004 decision 12](adr/0004-gate-required-workers.md#owner-decisions-2026-12-01),
an API trigger fire uses the firing identity as requester. An authenticated
account is therefore excluded at gates that require requester exclusion.
The scheduler and Atlas internal-event fires use `system:trigger`, which
excludes no account. The creator receipt records provenance only.

API examples are in [Workflow Examples](workflow-examples.md).

---

## 13. Human gates & approvals

A `human_gate` node pauses the run as `waiting_for_human` and creates no job. A
gate can be decided **once**.

- **Normal gate** → **Approve** (state `approved`, continue) or **Reject** (state
  `rejected`, the run fails).
- **Choice gate** → one button per declared `choice`; the chosen id is matched by
  `human_selected` edges, plus **Reject**.
- The `requires_human_after_iterations` policy adds one approval pause after the
  given number of jobs have started, independent of explicit gate nodes.

Approval state literals: `pending` → `approved` | `rejected` | `chosen` (a
choice-gate decision; the picked id is stored in `selected_choice`) |
`cancelled` (set on any still-`pending` approval when the run is cancelled).

Omit `approvers` for legacy authorization by role. A configured gate
resolves `users` and `roles` to active accounts with decision permission
and saves their IDs for each visit. `exclude_requester: true` excludes
the identified requester of a direct API start or API trigger fire, including
from admin override. Atlas
rechecks account activity and decision permission at decision time. An
out-of-set active admin can override with explicit opt-in and a valid reason.
ID-less identities can decide legacy approvals. Approver decisions and
admin overrides use the API until Flow Designer U1. The embedded console
stays read-only for the approver role.

An empty snapshot, including one forced by structurally invalid stored
selectors, leaves a restricted approval pending for an authorized override
or run cancellation. Atlas records an audit and run event and, if the
outbound service and URL are configured, immediately creates a signed
`approval_unstaffed` alert. Decisions expose the account ID, decision-time
username and `decided_via` method. The override reason stays in the audit.
See the [API reference](specs/api-reference-en.md#10-approvals) for the
selector, inbox and decision contracts.

A still-`pending` approval ages. Each threshold in `policy.approval_overdue_hours`
(or the deployment default `ATLAS_APPROVAL_OVERDUE_HOURS`) fires exactly one signed
`approval_overdue` webhook, tracked on the approval row by `overdue_level` so a
second scheduler tick cannot re-notify. The position in the hours list is the
escalation level carried in the delivery, and Atlas states the fact rather than
choosing a recipient — who to tell needs an org chart Atlas does not have. Waiting
does not consume the run's `max_minutes`, and a gate still waits indefinitely: a
reminder chases a person, it does not expire the gate.

---

## 14. Usage metering

Atlas writes one `job` usage event for each terminal job and one `workflow_run`
event for each terminal workflow run. Unique `job:<id>` / `run:<id>` keys prevent
double counting across retry and restart recovery.

- Workflow-run event count is the headline consumption measure.
- Job count, `budget_units`, run/job wall seconds, and status remain raw measures.
- `metadata.billable` is true only for successful workflow runs.
- Per-job `tokens_prompt`/`tokens_output` are captured from the worker's `usage`
  event (thClaws v0.85.0+) and summed into the period totals; they stay NULL for
  workers that report no usage. Model/token fields are visibility-only under BYOK
  and are not billed (`byok_token_counts_billable` stays false).
- Metering errors are logged after outcomes are persisted and never change them.
- Atlas exports raw JSON/CSV or signed offline JSON; Fleet/NT systems aggregate,
  rate, and invoice later.

## 15. Fleet, packs, BYOK & health

These components sit at the edges of the control plane. Each has an authoritative spec;
this section is the one-paragraph definition.

- **Fleet** — a separate component (`fleet/`) with its own SQLite registry that
  provisions, health-checks, and pulls usage from Atlas instances over HTTP. Atlas core
  has no knowledge of Fleet and no tenant logic.
- **Instance-per-tenant (silo)** — each tenant runs its own Atlas instance and database;
  the instance *is* the tenant, so core tables carry no `tenant_id`. Pooled tenancy is
  deferred. See [ADR 0001](adr/0001-multi-tenancy-silo-vs-pooled.md).
- **Solution pack** — a signed, portable bundle of workflow definitions + triggers (and
  declared roles) that imports atomically through the real engine validators. See
  [Solution Pack Format](specs/pack-format.md).
- **CDR export** — Fleet aggregates pulled `usage_events` into a per-tenant, per-period
  CDR CSV for NT billing (export only; the schema is proposed). See
  [CDR Record Schema](specs/cdr-schema.md).
- **BYOK key injection** — a write-only helper that installs a provider key into a
  worker's env/config and audits the action without ever storing, logging, or returning
  the key. See [BYOK Key Injection](specs/byok-key-injection.md) and the
  [Managed Inference Gateway](specs/managed-inference.md) readiness note.
- **Health (`/healthz`)** — an unauthenticated liveness endpoint returning status +
  version; Fleet polls it to provision and track instances.

## 16. Audit chain

Atlas links audit rows in ascending `id` order and computes each hash in the transaction
that inserts the row. Migration backfills hashes for existing rows in the same order.

`row_hash` is the lowercase hexadecimal SHA-256 digest of the ASCII `prev_hash` followed
by the UTF-8 bytes of a compact JSON array with fields in this order:
`[id, action, actor, resource_type, resource_id, details, created_at]`.
Use Python's `json.dumps(fields, ensure_ascii=True, separators=(",", ":"))` encoding.
Encode the integer ID as a decimal string and every other field as its stored string
(SQL NULL becomes JSON `null`, distinct from `""`). The `details` element contains the
original stored TEXT with all its whitespace and escaping. The first `prev_hash` is 64
ASCII zeroes.

`GET /api/audit/verify` and `python3 -m atlas.admin audit-verify` check local consistency and
report the current head. The admin command exits nonzero on a broken chain. A signed export
contains the entire verified chain in ID order, the stored `details` strings, and the head
ID and hash from that same snapshot. Set `ATLAS_SECRET_KEY` in the environment to sign and
verify the export with HMAC-SHA256:

```bash
python3 -m atlas.usage audit-export audit.json
python3 -m atlas.usage audit-verify audit.json
```

The chain itself is unkeyed. Comparing against a previously recorded head at its original
ID detects modification, deletion or reordering of any covered row. Verification cannot
detect truncation or rewriting of a tail that was never anchored. Off-box head recording
is a follow-up. [Threat model](specs/threat-model.md#audit-chain-integrity)

## 17. Gate-required workers

An admin sets `gate_required: true` on a worker registry entry to require
a qualifying human gate release before Atlas pushes workflow files or
dispatches a job to that entry. Existing definitions and runs keep their
graphs. The flag takes effect at the next admission, including in existing
runs. Work that has passed a boundary may finish that operation.

For a worker or manager node `W`, every immediate predecessor must be
a qualifying `human_gate` (`G→W`), or `W` must have exactly one incoming
edge from an `all` join whose immediate predecessors are all qualifying
gates (`G1,G2→J(all)→W`). Both `W` and the guarding join must have incoming
edges and neither can be the graph start. Atlas counts all authored edges,
including conditional ones. A qualifying gate has valid G1 approver selectors
under ADR 0003 and `exclude_requester: true`. A legacy gate or policy-only
iteration approval cannot qualify. An approval or a choice that matches an
outgoing edge can release work. An `all` join requires an arrival from each
distinct predecessor. A rejection releases no work.

Atlas checks direct worker and workspace-owner pins on definition validation.
At runtime Atlas binds the authorization context to the resolved worker and
workspace and checks the guard against the run's graph snapshot before file
push, at job submit, and at outbound stream or callback admission after any
session-lease wait. Protected admission requires a usable snapshot and the
run's requester stamp. A file push can finish if it was admitted before
the flag changed, even if submit later
refuses the job. A role-based route or manager selection follows the same
runtime rule. A marked winner is refused without falling through to another
worker. Ad-hoc jobs, handoffs, route previews, and builder calls carry no
workflow gate authority.

At every protected admission, once the guard qualifies, Atlas checks for
replay of the same visit. A prior attempt that reached `running` blocks
admission, even without a job ID. This includes a pending callback or a visit
that failed or timed out while paused and is resumed without a restart.
A queued visit with no prior attempt may use the existing gate release,
subject to ordinary recovery authorization. A new qualifying gate release
can queue a new visit, including in a bounded loop. To retry protected work
after a refusal, start a fresh guarded run. For a smoke test, use a guarded
workflow or explicitly clear the flag through the audited admin setter.
Clearing affects future admissions and schedules no retries.

The boundary covers Atlas-mediated file pushes and job dispatch to marked
registry entries. Direct daemon access, unmarked aliases, polling, sync
probes, per-tool approval, worker sandboxing, and reversal of side effects
are outside its scope. An admin may clear the flag or delete an otherwise
deletable entry. Even with requester exclusion, scheduled and internal-event
fires exclude no account, and a caller with `workflows.run` can add artifacts
or files to a non-terminal run before dispatch, including after the gate
releases. A release does not attest to what the worker receives. See
[ADR 0004](adr/0004-gate-required-workers.md).
