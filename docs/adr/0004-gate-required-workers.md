# ADR 0004 — Require a human gate before privileged worker dispatch

- **Status:** Proposed
- **Date:** 2026-11-30
- **Deciders:** Atlas owner, before G4 begins. G4 follows G1.

## Context and forces

[GM-18](../specs/guarantee-matrix.md) records that Atlas can dispatch to a
privileged worker through a gate-free workflow, an ad-hoc job or a job
handoff. Put the capability that changes or sends data on a dedicated
least-privilege worker and let operators mark that registry entry. Enforcement
must cover both job transports and the earlier workflow file push. Atlas
knows the workflow graph and the registry assertion. The worker's actual
capabilities and direct access to its daemon are deployment concerns.

## Decision

### 1. Store an admin-owned registry flag

Add `workers.gate_required`, default false. A dedicated admin setter changes
it and writes `worker.gate_required_changed` with boolean `{old, new}` in the
same DB transaction through the chained audit helper. A same-value request
returns success without an audit change or timestamp rewrite. Upsert, polling,
routing tags and worker-reported metadata cannot set or clear it.
After authentication and route RBAC, look up the worker before validating
the setter body, so an unknown ID returns 404 even with an invalid body.
On every successful worker deletion, record the old boolean as
`{gate_required}` in `worker.delete` in the same transaction as deletion
(question 8).

Apply the live flag to new file pushes and job dispatches, including on an
already-started run. Enabling it changes neither existing workflow definitions
nor running remote jobs. A previously active definition with an unguarded pin
stays active, but that node fails on its next attempt. An unchanged graph
and policy may be renamed or demoted to `disabled` or `draft`. Compare
canonical JSON for the stored and candidate effective graph and policy in
the same update transaction. Omitted top-level fields inherit the stored
values, and a null whole policy compares as `{}`. Ignore object key order
and whitespace, preserve array order, and treat a missing nested key and
an explicitly stored default as different. New definitions, graph or policy
changes and transitions into `active` must pass G4 validation (question 3).
Clearing the flag is audited and permits subsequent ordinary dispatch.
It does not retry a failed node, restore a cancelled job,
or undo a request already admitted. For smoke tests, use a guarded workflow or
explicitly clear the flag.

### 2. Define the structural guard

Use the run's stored `graph_snapshot`. Remove every `human_gate` vertex and
its incident edges. A worker or manager node passes if both conditions hold
in the remaining directed graph:

1. It is unreachable from the original `graph.start`, counting zero edges
   from a surviving start. If the start is itself removed, the reachable set
   is empty.
2. It belongs to no directed cycle, including a self-loop. A cycle elsewhere
   is irrelevant to this test, even if reachable from the node.

Include every remaining edge regardless of its condition. A manager's possible
routes are the graph's `manager_selected` edges. A fan-out branch can run
before a sibling gate, so a surviving path to the protected node fails the
test. The same conservative rule applies through `any`, `quorum` and `all`
joins even where the runtime threshold would force a gated input. Artifact
conditions, a manager's current choice, and finite iteration or attempt bounds
do not erase a possible path or cycle. A policy-only
`requires_human_after_iterations` approval is a run pause with no gate vertex
and supplies no structural guard. Disconnected nodes may pass vacuously, but
the normal engine cannot schedule them. A missing or unusable run snapshot
provides no authorization for a marked worker.

The structural check proves that every start-to-node graph path crosses a
gate and every graph cycle through that node crosses a gate. Normal Atlas
execution can traverse a gate's outgoing edge only after a recorded
`approved` or applicable `chosen` decision. `rejected` fails the run and
schedules no outgoing edge. A chosen branch counts as a positive release of
that branch, regardless of its authored label. The proposed check relies on
the existing engine's persisted queue and decision transitions. It does not
consume a fresh approval per dispatch, infer that a human reviewed the exact
inputs sent, or require approval of every upstream branch. The scheduling
example below shows why these are separate guarantees.

The default guard counts any `human_gate`. A recorded decision does not
establish that someone other than the author or requester reviewed the run.
Question 5 considers counting only gates with G1 approver assignment and
requester exclusion.

### 3. Authorize the target before work can reach it

`JobManager.submit` is the job-admission backstop, after resolving the actual
worker/workspace and before creating a conversation or job. A marked worker
requires a private keyword, proposed as `_gate_guarded=False`, supplied only
by the workflow engine for the verified node and exact resolved destination.
Both the API and internal payloads lack this authority. Routing previews and
routing inside submit reject a winning marked candidate without that
authorization. Keep the existing precedence and ranking, so Atlas cannot
silently fall through to a different worker, workspace or conversation.
For workflow routing, the engine may pass its verified status privately and
then pin and recheck the destination. For ad-hoc routing and handoffs the
private status is always false. A conversation/session binding is a routing
hint and confers no grant. Each continuation follows the same check.
Refused previews always return 403. In each Atlas process, reserve at most
one chained denial audit per target worker per 60 seconds, across all
callers. Use a lock-protected monotonic cache of at most 1,024 live worker
entries, evict expired entries only, and skip the audit when saturated.
Restart resets the window (question 9).

Use the same admission rule for the workflow preflight before
`_push_files_to_worker` as for job creation. Recheck the live flag at each new
side-effect admission, including the actual outbound stream/callback dispatch
after a session-lease wait. Serialize those admissions with the setter to
define their order. A request admitted before enablement can finish. If a
file push is admitted before the flip but the subsequent job is refused, any
written files remain in the existing run/node prefix. Hold no shared runner
lock during network I/O. Pass the verified status to the job thread only in
memory and bind it to the pinned worker and workspace. A routing or workspace
change cannot redirect the push or the submitted job to another target
under that authorization. An interrupted-run retry resolves the worker again
and recomputes the guard from the stored graph, using no saved grant.

For an ad-hoc job with a handoff to an already marked worker, refuse the known
target before parent creation. Also check the child at its real submit boundary
for an existing parent, a flag flipped after parent submission, or callback
recovery. A late denial fails the handoff and leaves the already terminal
parent outcome intact. An already-created handoff child found on replay can
be linked without another dispatch.

### 4. Keep builder admission and workflow validation distinct

Enforce admission on the selected builder with source `builder` at submit
and outbound dispatch. A synchronous submit refusal propagates to
`AtlasHandler._dispatch` as a typed `WorkerGateRequired` error. When the
dispatch thread refuses a queued builder, pass the Atlas-owned typed
refusal to the waiting builder call through a private result, available by
the time the terminal job is visible. `_run_workflow_builder` raises that
same typed error before handling generic job failure. `_dispatch` maps it
to the public 403 before its generic `ValueError` handler. A worker reply
or arbitrary job error text cannot supply the typed refusal. Builder
admission failures do not cause retry or local fallback (question 6).

An unguarded pin in a candidate graph is a workflow validation failure.
Keep the existing single self-correction for a first generated draft
rejected with `workflow_worker_gate_required`. Let `/repair` send a stale
stored or supplied graph with that error to an admitted builder for repair.
If the final result still fails this check, return the typed 400 and its
worker and node identifiers. In `_builder_context`, describe `gate_required`
and add a rule for both worker and manager nodes. A marked worker selected
directly or through a workspace pin requires a `human_gate` on every path
from the start and on every cycle through the node. Apply the same advice
if an unpinned role or automatic route can resolve to a marked worker.

## Findings from the code

- `atlas/db.py::_migration_009_worker_sync_mode`, `Database.set_worker_sync_mode`,
  `upsert_worker` and `update_worker_status` provide the precedent for a dedicated
  column, an audited setter, and explicit write lists that preserve the flag
  on upsert and poll. `atlas/app.py::_required_permission` grants the existing
  worker setter only to admins. The sync-mode branch in
  `AtlasHandler._handle_api` looks up the worker before reading the body
  and probes before enabling. `Database.set_worker_sync_mode`
  writes its audit separately. G4 is a policy assertion and needs no
  capability probe. It can use G2's transaction-local `Database._append_audit`
  for an atomic flag change and audit row.
- `atlas/jobs.py::JobManager.submit` has four production entry points:
  `atlas/app.py::AtlasHandler._handle_api` for `POST /api/jobs`,
  `atlas/app.py::_run_workflow_builder` for builder-backed AI draft, repair,
  explain, trigger suggestions and worker suggestions,
  `atlas/jobs.py::JobManager._start_handoff_locked` for
  child jobs, and `atlas/workflows.py::WorkflowRunner._reserve_and_submit_job`
  for worker and manager nodes, including synchronous runs and retry. The
  builder sends an explicit worker ID but has no workflow gate authority.
  Role/tag, workspace and conversation routing are branches within submit's
  `Router.resolve`, not separate submit callers. The public route preview
  calls the router without submitting. Submit's keyword-only `explicit_id`
  and `on_created` illustrate the boundary because `POST /api/jobs` forwards
  the JSON dict as `payload` and neither keyword is read from it.
- `atlas/app.py::_required_permission` grants `POST /api/routes/resolve`
  to callers with `jobs.run`. A chained audit for every refusal on that
  route would give those callers a way to grow the log by polling. Follow
  the bounded rejection precedent in `AtlasHandler._handle_worker_callback`
  and the [threat model](../specs/threat-model.md) (question 9).
- `atlas/app.py::_workflow_builder_worker` selects the first matching role/tag.
  `_build_workflow_draft` and `_suggest_workflow_triggers` require a builder,
  so an absent one gives HTTP 400 through `_run_workflow_builder` and
  `AtlasHandler._dispatch`. `_explain_workflow` and
  `_suggest_workflow_workers` fall back locally only when no builder is
  selected. Worker suggestions return an empty list locally when there are
  no unresolved worker/manager nodes. `_repair_workflow` returns locally if
  validation already succeeds and otherwise needs a builder.
  `_attempt_workflow_draft` catches validation `ValueError` for the first
  draft's correction pass, and `_repair_workflow` catches it when deciding
  whether to send the graph to the builder. `_run_workflow_builder` uses
  `WorkflowRunner._wait_for_job` and turns a failed job into
  `ValueError("workflow_builder job failed: …")`, which `AtlasHandler._dispatch`
  returns as 400. The builder waiter needs an explicit mapping before that
  wrapper for the new outbound refusal (question 6).
- `atlas/app.py::_builder_context` uses `_public_worker` for worker entries,
  so the proposed flag would already reach the prompts. Its worker and
  manager rules cover routing and vocabulary, with no gate requirement.
  Add the structural rule to those entries so the builder knows how to
  use the flag when generating or repairing a graph.
- `atlas/router.py::Router.resolve` returns explicit workspace, explicit
  worker, or existing conversation binding before `_rank_candidates`.
  In ranked routing a role filters candidates (including matching worker
  tags), while requested tags are a score bonus. Checking only
  `_rank_candidates` would miss the earlier branches. Some ad-hoc tag
  requests can still select an unmarked winner with existing scoring.
  `JobManager._record_session` persists primary bindings for stream and
  callback jobs. A handoff child never repoints that binding. The setter
  does not remove bindings. A later use of a binding to a marked worker
  must be refused if the caller lacks workflow authorization.
- `atlas/workflows.py::WorkflowRunner._prepare_worker_node_payload` pins
  the routed worker. `_execute_run` checks budget and deadline ahead of
  `_push_files_to_worker`, which writes to `/v1/inputs`. It does that outside
  the runner lock and before `_reserve_and_submit_job`. A guard in submit
  alone would arrive too late to protect the workspace. The later submit
  resolves the payload again and explicit workspace takes precedence over
  explicit worker, so guard, push and dispatch must verify the same target.
  Put the live gate check beside the existing pre-push checks and retain
  the submit and outbound checks. `_validate_manager_decision` also calls
  `_prepare_worker_node_payload` to check proposed outgoing actions before
  scheduling. That preflight cannot stand in for admission at dispatch.
- `atlas/jobs.py::JobManager._start_thread`, `_run`,
  `_run_callback_dispatch` and `_dispatch_callback` start the stream or
  callback job asynchronously after submit. `_run` reloads the worker and
  can wait on a session lease, so submit-time state alone cannot cover a
  later flag flip. Finishing a callback, accepting its retransmission or
  reaping it does not dispatch the original job. The stream completion
  and callback apply/replay paths can call `_maybe_start_handoff`, where
  the child goes through submit again. `reconcile_jobs` fails orphaned
  jobs and leaves legitimate callback-pending jobs for delivery/reaping.
  `WorkflowRunner.reconcile_runs` and `resume_run(retry_interrupted=True)`
  can requeue a node and create a **new** job through the engine. The existing
  `workflow.recovery_retry_authorized` audit predates G2 and records
  permission to retry. G2 added the audits in `WorkflowRunner.pause_run`,
  the plain-resume branch of `resume_run`, and `cancel_run`.
  A retry still goes through G4 admission. The general
  `_run_graph_policy` fallback can load a live definition for old rows.
  Those rows cannot prove a G4 guard from the run's snapshot.
- `atlas/workflows.py::validate_workflow_references` already checks pinned
  workers and workspace ownership. API create, update (including
  activation) and validate pass through `atlas/app.py::_validate_workflow_payload`.
  AI draft validation uses that path too, and `_suggest_workflow_workers`
  calls the reference check separately. `atlas/packs.py::_validate_pack_references`
  calls it before writes with `allow_unresolved_roles=True`. Reuse that
  seam for worker **and workspace** pins on worker/manager nodes. Keep
  role-only pack portability and resolve those picks at runtime. The
  pack wrapper currently flattens `ValueError`. Preserve the new typed
  validation error through it.
  `AtlasHandler._handle_api` always validates the effective stored graph
  on workflow PUT, including disable/draft and rename requests.
  Adding the G4 check without the question 3 exemption would reject these
  requests after a flag flip. `Database.update_workflow_definition` encodes
  supplied graph and policy fields with `encode_json`, which preserves
  object key order. Compare canonicalized values for the exemption.
- `atlas/app.py::ROLE_PERMISSIONS` grants operators `workflows.manage`,
  `workflows.run` and `approvals.decide`. The approval handlers and
  `atlas/workflows.py::WorkflowRunner._pending_approval_context` require
  no distinct author, requester or reviewer today. An operator can write
  the workflow, start it and approve its gate.
- `atlas/workflows.py::_cycle_edges` marks cycles in the full graph.
  `_schedule_node` can requeue a completed target on arrival along a cycle
  edge. In this example, worker `W` lies on a cycle through the start gate
  `G`. One release fans out through `G→A→W` and `G→B→C→W`, with no join.
  Both incoming edges to `W` are cycle edges and are taken during the same
  release. `W` completes after `A→W` and before `C→W` arrives.
  The back edge `W→G` has condition `max_iterations_below` with
  `node: W, max: 1`, so `_evaluate_condition` skips it after the first
  visit. `W` passes the proposed structural test, and the real
  `WorkflowRunner._execute_run` dispatches `A, B, W, C, W` after one
  approval. Each of these controls limits the first release to one `W`
  dispatch:

  - Removing `W→G` makes both incoming edges acyclic, so `_schedule_node`
    ignores the second arrival at completed `W`.
  - Converging `A` and `C` on an `all` join with one edge to `W` produces
    `A, B, C, W`. The join waits for both inputs.
  - Making `W→G` unconditional, with a policy iteration bound, queues
    `G` before the second `W`. Dispatches are `A, B, W, C`, then
    `_wait_for_human` parks the queued `W` behind the next gate round.

  A recovery retry can also reuse the interrupted node's queue position.
  Question 2 weighs graph-shape restrictions and durable provenance.
- `atlas/db.py::Database.delete_worker` blocks deletion when any job
  references the entry. Otherwise it deletes the row and emits
  `worker.delete` without details, in a separate transaction.
  `Database.upsert_worker` accepts a caller-supplied ID
  and emits `worker.upsert`. Deleting a marked entry with no job history
  and registering it again under the same ID would reset the flag to
  false, with only those two lifecycle audits unless G4 records its value.

## API and schema

- Add `POST /api/workers/{worker_id}/gate-required` (`admin`).
  The closed JSON request is `{gate_required: boolean}`, with the key
  required. Return HTTP 200 `{worker: Worker}` through the same
  `atlas/app.py::_public_worker` serializer used by list, detail, poll,
  upsert, route preview and sync-mode. Emit Boolean `true` for marked
  entries and omit the field for unmarked entries on all of these paths,
  including the setter. A missing field, extra field, wrong type or
  malformed body returns HTTP 400 `{error:"invalid_gate_required"}`.
  Look up the worker before reading or validating the body. An unknown
  worker returns HTTP 404 `{error:"not found"}` even with a malformed
  body. Authentication and permission checks run first and use the
  existing 401 `unauthorized` and 403 `forbidden` bodies.
- Add an optional boolean `gate_required` to OpenAPI's public `Worker`
  schema. Clients read absence as false (question 7). Existing
  `WorkerInput` and poll requests
  gain no writable field. Supplying the name to upsert cannot change the flag.
- `DELETE /api/workers/{worker_id}` keeps its existing response. Every
  successful delete writes `worker.delete` with the prior boolean
  `{gate_required: true}` or `{gate_required: false}` in the deletion
  transaction. The existing job-history restriction still applies.
- `POST /api/jobs` (202 `{job}`) and `POST /api/routes/resolve` (200
  `{worker,workspace,reason,thclaws_session_id}`) retain their success
  contracts. The new refusal is HTTP 403
  `{error:"worker_gate_required", worker_id}` via a typed error.
  Request JSON gains no authorization field. Audit each refusal once as
  `worker.gate_required_denied` with resource type `worker`, target ID
  and detail `{source}`, using `job | route_preview | workflow | handoff | builder`,
  and include `run_id` and `node_key` when known. For `route_preview`, reserve
  at most one row per target worker per 60 seconds across all callers in the
  Atlas process, with the 1,024-entry cap above. Suppression leaves the 403
  response unchanged. Use the request actor or inherited worker/recovery
  actor. A background refusal records the
  same stable code string, `worker_gate_required`, in the existing node,
  job or handoff error field. A handoff also keeps its existing failure event
  and audit path. Asynchronous workflow start and resume keep their 202
  contracts, and downstream node/run failure follows existing error and
  `stop_on_first_failure` rules.
- If the selected builder is marked, any endpoint that needs to invoke it
  returns HTTP 403 `{error:"worker_gate_required", worker_id}` and the
  refusal is audited with source `builder`. Apply this to
  `POST /api/workflows/draft`,
  `POST /api/workflows/{workflow_id}/suggest-triggers`,
  `POST /api/workflows/{workflow_id}/explain`,
  `POST /api/workflows/suggest-workers` with unresolved nodes, and
  `POST /api/workflows/{workflow_id}/repair` when validation needs AI
  repair. For both submit and outbound refusals the typed error reaches
  `AtlasHandler._dispatch`, with `_run_workflow_builder` translating the
  private terminal refusal result before the generic job failure case.
  The existing local success paths and no-builder handling continue to
  apply when they already would have been selected. A flagged selection
  does not trigger local fallback
  or a different builder (question 6).
- A pinned unguarded worker or manager fails save, validation, activation
  or import with HTTP 400
  `{error:"workflow_worker_gate_required", worker_id, node_key}`.
  This applies to `POST /api/workflows`, `PUT /api/workflows/{workflow_id}`,
  `POST /api/workflows/{workflow_id}/validate`, and `POST /api/packs/import`,
  plus callers of the same validation helper. On PUT, exempt only updates
  with unchanged effective graph and policy and no transition into
  `active`. Compare canonical JSON with sorted object keys, ignoring
  whitespace and preserving array order. Omitted top-level values inherit
  the stored values and a null whole policy compares as `{}`. A nested
  key's absence differs from an explicit default. The exemption includes
  metadata edits and status-only demotions, including when the payload
  repeats the stored graph and policy. Skip only the new G4 check for these
  updates. Evaluate the exemption against
  the stored definition being updated so a concurrent edit cannot make a
  bypassed PUT into an activation or graph change. The workflow definition and
  pack JSON schemas require no additional fields. Existing workflow
  and pack success envelopes, pack format version and signing are preserved.
  The first generated draft and the `/repair` candidate may take their
  existing correction path on this validation error. Return the typed 400
  for a final draft or repair result that still has an unguarded pin.
  No CLI command or flag is added.

## Migration and compatibility

The current `MIGRATIONS` tail is `_migration_018_audit_chain`. G1 takes
**019**. Append G4 as **020**, adding
`workers.gate_required INTEGER NOT NULL DEFAULT 0 CHECK (gate_required IN (0, 1))`.
Use an idempotent add-column step. Existing workers and newly registered
workers start at false. Persist no job or workflow grant.

For an unmarked worker, the existing route selection, request payloads
to the worker, and public response shape remain byte-for-byte compatible
apart from existing dynamic values. Polling, collection, callback
completion and sync-mode keep their contracts. The guarantee takes effect
when the operator marks the entry. Existing active definitions are not
rewritten on enablement.

## Alternatives considered

- **Use a tag or worker capability.** Upsert replaces tags and polling
  overwrites metadata. The assertion belongs to the Atlas administrator.
- **Require a gate only in workflow validation.** This misses old active
  definitions, changes to the flag, dynamic routing, ad-hoc jobs and handoffs.
- **Enforce only at submit.** This leaves the pre-submit file push and a
  queued job's later network request outside the flag's live boundary.
- **Reuse workspace sync as the boundary.** The file handoff uses
  `/v1/inputs` independently of `sync_mode`.

## Threat-model delta and scope

Trust the registry administrator to flag every Atlas entry that reaches the
protected daemon and to deploy and isolate the intended worker package.
Trust the stored graph snapshot and Atlas engine state for graph and
decision provenance. An admin with registry access can explicitly clear
the flag and leaves an audit trail. A request to an unmarked alias of the
same daemon or direct access through worker APIs is outside the guarantee.
An admin can also delete a marked worker with no job history, then reuse
its ID with the flag reset. The prior flag in `worker.delete` lets audit
readers identify the loss of protection even when the ID is reused.
Preview denial auditing is bounded per process because callers with
`jobs.run` can repeat preview requests without creating work. Repeated
or over-capacity refusals may leave no additional audit row.
With a legacy gate, an operator can author, start and release their own
run. G1 selectors and requester exclusion can separate those duties for
an identified requester, subject to the chosen G1 override rule.
The gate covers Atlas job dispatch and workflow file writes. Polling, sync
probes and collection of already-dispatched work retain their own boundaries.

Per-tool approval, verification of the actual daemon package, worker
sandboxing, and reversal of external side effects are outside G4. The
agent-builder follow-up belongs in that repository.
`agent-builder/forge/atlas_export.py` already reports
`isolated_daemon_required` for T2. Have its registration output call the
admin setter on the registered worker ID, before use. Atlas consumes
neither deployment metadata nor the T2 label as authorization.

## Consequences

- A flagged worker rejects unguarded Atlas file writes and dispatches as
  soon as the flag takes effect. Incompatible definitions remain editable
  for metadata and can be disabled while their execution paths are repaired.
- Marking the selected builder can interrupt AI authoring. Existing local
  authoring paths remain available where they already applied. An admitted
  builder can repair a stale graph, with a typed 400 if the result still
  has an unguarded pin.
- Refused previews always return 403. Repeated refusals share an audit
  window and new targets may be omitted while the cache is full.
- The structural rule accepts guarded loops and fan-out. A single release
  can authorize multiple dispatches, and a legacy gate can be self-approved.
  Deletion and re-registration can reset protection and leave an audit record.

## Enforcement and guarantee matrix

Add `scripts/check_gate_required.py` to the compile and run lists in
`scripts/gate.sh`. Use a temporary DB, ephemeral Atlas port and separate
mock normal and protected workers. Test explicit, workspace, role/tag,
conversation/session and preview refusal, builder submission, workflow
worker/manager dispatch, preconfigured and late handoffs including callback
replay, and interrupted-run retry. Assert that refused cases send neither a
file nor a job request to the protected target and leave a chained audit row
except when preview audit suppression applies. Check repeat previews across
actors, concurrent requests, saturation without early eviction, and expiry.
All preview refusals still return 403.
Cover a guarded approve and choice, rejection, a bypass branch through a
join, a conditional manager path, a gate-free loop including a self-loop,
policy-only approval, and the multiple-dispatch scheduling example and its
three controls. Test save, status-only activation, rename and demotion after
enablement, pack import, migration, restart, upsert, poll, and a synchronized
flag flip while a dispatch is queued. Exercise every builder endpoint and its
local path where applicable. Force an outbound builder refusal after submit
and assert 403 without retry or fallback. Check the gate rule and flag in the
builder context, one correction on an invalid first draft, repair of a stale
stored graph, and the typed 400 for a final unguarded result. Test unchanged
PUTs with reordered object keys and reject a stale unguarded definition on
activation or on graph or policy changes, including an explicit nested
default replacing absence. Check setter lookup-before-body precedence, public
flag serialization, and rollback of the flag when its chained audit append
fails. Check the prior `true` and `false` values in chained deletion audits,
atomic rollback when the delete audit fails, and re-registration with false.

Mutation-test accepting the private flag from JSON, dropping the cycle
test, moving authorization after the file push, bypassing the handoff
check, using the live graph instead of the snapshot on retry, and skipping
the live-flag read after the queue/session wait. Also run separate mutations
that exempt activation on PUT, exempt a changed graph on PUT, exempt a changed
policy on PUT, allow the marked builder, flatten an outbound builder refusal
to generic 400, allow a marked route preview, allow a marked session-binding
target, emit an unbounded preview audit, move the setter audit outside the
transaction, and omit the old flag from `worker.delete`. Each must turn the
gate red.

On G4 delivery, narrow GM-18 to marked workers and Atlas-mediated dispatch
at structurally guarded nodes under the existing decision state machine.
Move that scoped claim from `not-guaranteed` to `enforced-atlas`. GM-06
and GM-07 remain `enforced-atlas` and gain the setter/refusal evidence.
GM-16 stays `not-guaranteed` and GM-26 stays `enforced-worker` with its
existing built-in filter limits. Update OpenAPI, both API references,
both concepts and the threat model on delivery. `scripts/check_docs.py`
requires every matrix row to be cited in both status docs in identical
EN/TH citation order.

## Revisit trigger

Reopen when a protected operation needs approval for each dispatch or retry,
independent review, or preservation of protection across registry entry
replacement. Revisit enablement if an operator needs a coordinated drain.

## Open questions for the owner

1. **Routing refusal or skip.** By default, refuse the existing winning route
   when it is marked and the caller lacks authorization. This preserves
   destination intent and surfaces misconfiguration. Skip marked workers
   only in ranked routing to preserve availability, at the cost of
   silently selecting a different destination unless the API explains the
   fallback. Explicit destinations and session bindings would still be refused.
2. **Structural or fresh approval.** Choose the scope of the guarantee.

   - **A. Structural guard (default).** Keep reachability and the cycle rule.
     It accepts guarded fan-out, joins, manager selections, conditional paths
     and loops that pass the conservative graph test. It accepts the
     demonstrated repeat and allows recovery retry without a fresh decision.
     This matches the graph guarantee in plan §6.2.
   - **B. Additional graph validation.** Reject riskier shapes without
     storing approval provenance. Apply the constraint to known pins at
     validation and dynamically resolved marked targets at admission using
     the run snapshot. Consider two candidate constraints.

     - Require every edge into the protected node to come from a human gate,
       or require its sole incoming edge to come from one `all` join fed
       exclusively by gates. This blocks the example and rejects safe
       acyclic fan-out with worker branches, an `all` join fed by already
       gated workers, and `any` or quorum joins even if every branch was
       gated. It rejects manager-to-worker selection and conditions on
       ordinary predecessors even when only one edge can fire. A loop
       returning through a qualifying gate can pass if it keeps the
       required last-hop shape. A safely gated loop with intervening workers
       fails that shape.
     - Reject two or more incoming edges to the protected node that
       `_cycle_edges` marks cyclic. This blocks the example and permits
       acyclic fan-out. A single edge from an `all`, `any` or quorum join,
       or a manager, can still pass. The rule rejects safe cyclic convergence
       even with mutually exclusive manager selections or conditions, or
       an unconditional back edge that pauses before a second dispatch.
       A bounded simple loop with a single cyclic incoming edge can pass.
       A single incoming cycle edge can itself be taken repeatedly if its
       source is requeued, including a join that can be reset. A late cycle
       edge can also requeue a node completed after an earlier acyclic
       arrival. This check closes the illustrated shape and still permits
       reuse on retry.

   - **C. Durable fresh approval.** Persist and consume per-dispatch approval
     provenance bound to the run, destination and attempt. Define which
     release authorizes each branch or join dispatch and whether recovery
     requires a new decision. This can enforce fresh review and close
     repeat/retry reuse, with new persisted state, recovery semantics and
     tests beyond the current stage.
3. **Enablement during existing work.** By default, apply the live flag to new
   admissions and leave definitions and already admitted work in place.
   Exempt unchanged graph/policy PUTs that keep the current status or move
   to `draft` or `disabled`, so operators can rename or take an affected
   workflow out of service. Compare the stored and candidate effective values
   by canonical JSON in the update transaction, with omitted top-level
   values inherited and a null whole policy treated as `{}`. A missing nested
   key differs from an explicit default. Retain G4 validation for graph/policy changes,
   validation requests, imports and activation. Strict revalidation on
   every PUT would surface stale guards immediately and block even demotions
   or renames. Rejecting flag enablement while incompatible active
   definitions or live jobs exist forces an explicit rollout and delays
   protection. A managed drain or cancel would need separate remote-side-effect
   semantics.
4. **Smoke-test exception.** By default, require a guarded workflow or an
   audited flag clear. An admin-only ad-hoc exception would add a separate
   audited path and weaken the proposed GM-18 claim.
5. **Independent requester review.** By default, any structurally guarding
   human gate counts. G1 restrictions apply where configured, and legacy
   workloads can ship with a recorded decision from their requester.
   Require a qualifying gate to carry `approvers` to constrain who may
   decide, while still allowing an eligible requester to decide. Or count
   only gates with G1 selectors and `exclude_requester: true`, with the
   excluded requester barred from override under ADR 0003. The latter
   requires every guarded path and cycle to cross a qualifying gate and
   rejects definitions or dispatches relying on legacy gates. It depends on
   G1 provenance and excludes identified requesters only. A system-triggered
   run can still have a decision from its workflow author.
6. **Marked workflow builder.** By default, return the typed 403 and audit
   any attempted use of the marked selection as source `builder`, including
   a refusal at outbound admission. This exposes the policy
   refusal consistently across AI endpoints. If treated as absent,
   draft, AI repair and trigger suggestions would return the existing 400,
   while explain and worker suggestions could fall back locally, obscuring
   the flag as the cause. Selecting another builder could preserve AI
   availability and would change the intended prompt destination. A separate
   error applies when graph validation finds an unguarded pin. By default,
   allow one draft correction and let repair send the invalid graph to an
   admitted builder, with a typed 400 if the final output still fails.
   Returning 400 immediately for the input graph would save a builder call
   and require manual repair of a stale definition.
7. **Public flag shape.** By default, serialize `true` for marked workers
   and omission for false through one public serializer, including setter
   responses. This preserves all unmarked response bytes and makes the
   field optional. Always emitting a boolean is also additive, as with
   `sync_mode`, and gives clients a uniform shape at the cost of changing
   existing unmarked rows.
8. **Registry deletion and ID reuse.** By default, include the prior boolean
   in every successful deletion's atomic audit, including false. This keeps
   ordinary deletion available and makes a reset visible. Require admins to
   clear the flag before delete
   to make removal an explicit, separately audited action, with another
   step for operators. Persist a tombstone or disallow ID reuse to carry
   protection across re-registration, with new registry lifecycle rules
   for departing workers.
9. **Preview denial audit volume.** By default, keep the 403 for every
   refusal and record at most one chained row per target worker per 60 seconds
   in each Atlas process, across callers. Cap the locked cache at 1,024 live
   entries and suppress new rows when the cache is full. Restart resets
   the window. This retains a first refusal when capacity is available.
   Per-request auditing gives complete attribution at the cost of letting a
   `jobs.run` holder grow the log by polling. Omitting preview audits
   entirely would lose the first-refusal signal too.
