# ADR 0004 — Require a human gate before privileged worker dispatch

- **Status:** Accepted (2026-12-01)
- **Date:** 2026-11-30
- **Deciders:** Atlas owner, before G4 begins. G4 requires B1 and G1.

On acceptance, this ADR supersedes [plan §6.2](../plans/governance-proof-plan.md#62-g4--gate-required-workers-adr-0004),
the [G4 DoD row](../plans/governance-proof-plan.md#5-definition-of-done-per-stage)
and the [Stage G4 prompt](../prompts/governance-proof-spin-prompts.md#stage-g4--gate-required-workers-atlas-needs-adr-0004--accepted-run-after-b1-and-g1)
where they differ.

## Context and forces

[GM-18](../specs/guarantee-matrix.md) records that Atlas can dispatch to a
privileged worker through a gate-free workflow, an ad-hoc job or a handoff.
Deploy the capability that changes or sends data on a dedicated least-privilege
worker and let an administrator mark its registry entry. Atlas controls workflow
file pushes and both job transports. The daemon's package and direct access to
it remain deployment concerns.

## Decision

### Store an admin-owned registry flag

Add `workers.gate_required`, default false. A dedicated admin setter changes it
and appends `worker.gate_required_changed` with boolean `{old, new}` in the
same transaction. A same-value request succeeds without another audit row or
timestamp update. Upsert, polling, tags and worker metadata cannot write the
flag. After auth and RBAC, look up the worker before validating the body.
Every successful deletion records the prior flag, including false, in an
atomic `worker.delete` audit. The flag adds no deletion restriction.

Enabling the flag applies to new admissions immediately, including those of
already-started runs. Admitted work can finish. Definitions are not rewritten.
An unguarded active pin fails on its next protected admission. Allow metadata
edits and status changes to draft or disabled when the effective graph and
policy are unchanged. Compare canonical JSON in the update transaction:
omitted top-level values inherit the stored values, a null whole policy is
equivalent to `{}`, object key order and whitespace are irrelevant, and array
order and nested key presence matter. New definitions, graph or policy changes
and transitions into active must pass G4 validation.

For a smoke test, use a guarded workflow or explicitly clear the flag using
the audited setter. Clearing permits future admissions and schedules no retries.

### Validate the immediate predecessors

For every worker or manager node `W` targeting a marked worker, apply the
following rule to a validated graph. Use the saved graph for a definition
check and the run's own `graph_snapshot` at execution. A guarding gate is a
`human_gate` with valid ADR 0003 `approvers` and `exclude_requester: true`.
This is a G1 dependency. A legacy gate, a gate without requester exclusion and
a policy-only iteration approval cannot serve as a guard.
Use G1's static shape and deciding-role checks on the snapshot. Named users
are checked on definition validation and approval creation per ADR 0003.
Dispatch does not resolve the names again after the decision.

1. `W` differs from `graph.start` and has at least one incoming edge.
2. Either every incoming edge to `W` originates at a guarding gate, or
   `W` has exactly one incoming edge from a single `all` join. An omitted
   join mode means `all`, as in the engine.
3. A guarding join differs from `graph.start`, has at least one incoming
   edge, and every incoming edge originates at a guarding gate.

Count all authored edges, regardless of condition or current routability.
Parallel edges from gates are allowed and contribute one arrival per source
to an `all` join. Parallel gate edges directly into `W` are also allowed,
because the ready queue holds at most one entry per target. The single-edge
requirement for the join case is deliberately stricter. Parallel `J→W` edges
would be harmless for the same reason, but the rule keeps one exact shape
for the join case. A mix of direct gate and join inputs, several join inputs
to `W`, additional intermediates, or an `any`/`quorum` join in this last
hop fails. The rule implies both former G4 reachability and cycle properties:
after deleting the qualifying gates, `W` has no remaining predecessor, or
only a join that itself has no remaining predecessor. Neither can be the
start. No start-to-`W` path or cycle through `W` remains. No separate
reachability or cycle test is needed for G4. Core graph validation still
requires the existing loop bounds.

After an `approved` or applicable `chosen` decision, the engine can normally
release the same protected node at most once from that decision. A single
decision can release several different protected nodes via fan-out. A
rejection takes no outgoing edge. A conditional edge can prevent a release,
and an `all` join requires a distinct arrival from each gate, which may span
different gate visits. An admitted node's inputs or external effects are not
attested by its approval.

| Graph case | Result and authoring consequence |
| --- | --- |
| Gate fan-out | `G→W1` and `G→W2` can both release protected nodes. `G→A→W`, including a gated branch that rejoins at W, fails when A is an ordinary node. Put a qualifying gate after A, or use one qualifying gate per branch into an `all` join that feeds W. A sibling gate cannot authorize a branch that bypasses it. |
| Joins | Accept `G1,G2→J(all)→W` if J is not the start and this is W's sole incoming edge. Reject `any` and `quorum` even when every upstream is gated or quorum equals the upstream count. Also reject an `all` join fed by ordinary nodes that ran behind gates. Change to a qualifying `all` join or put one qualifying gate after the join. |
| Manager selection | Reject `M→W` via `manager_selected`, including when M runs after a gate. If W is resolved to a marked worker dynamically, refuse that target at runtime. Route `M→G→W` instead, and use workflow-defined routing on W. `G→M` can admit a manager that itself targets a marked worker. Its output does not grant downstream authority. |
| Conditional edges | Count a conditional edge from an ordinary predecessor even if the author expects it to be skipped. Qualifying gate choices and other valid conditions on allowed edges can restrict release. An `all` join with a skipped input waits for a matching arrival. Use gate choices or move the condition before the final qualifying gate. |
| Start and self-loops | Reject W as `graph.start`, even with qualifying incoming edges. Reject J as `graph.start`, since the startup queue would bypass J's gates. Reject W's self-loop and a guarding join's self-loop. Starting at a qualifying gate is allowed, and a loop on such a gate requires a new gate decision on each scheduled visit. |
| Bounded loops | `G→W→G` and `G→J(all)→W→G` can pass with the existing loop bounds and a new qualifying gate release per ordinary re-entry. A loop ending in an ordinary predecessor, such as `G→A→W→G`, fails even with a one-iteration bound. Put G immediately before W or move each branch's gate next to the guarding join. |
| Split paths to a protected worker | Reject a gate G branching through ordinary nodes along `G→A→W` and `G→B→C→W` to a protected W, with a conditional return edge `W→G`. One decision can release W twice even if the return edge is skipped. Removing `W→G`, merging A and C at an `all` join before W, or making `W→G` unconditional with a policy bound can avoid that duplicate while leaving W without a qualifying last hop. Put a qualifying gate after convergence and connect it directly to W. |
| Single-cycle-edge repeat | Reject `G→A→W` with a bounded repeat of A and a conditional `W→G` back edge. A can take its sole edge to W again even if the back edge is skipped. A resettable join fed by ordinary nodes has the same last-hop problem. Move the qualifying gate after the repeating source, or feed the sole `all` join exclusively from qualifying gates. |

### Recover by persisted visit state

Apply the same rule at every admission of a worker or manager visit at a
gate-required target, with or without an Atlas restart, however the visit
reaches admission (the ordinary run loop, `retry_interrupted`, plain resume
of a paused run, or startup reconciliation). No restart is needed for a
replay. Under stop-on-first-failure, a visit that failed or timed out while
its run was paused stays in the saved queue (GM-28). Without this rule, a
plain resume would dispatch it again under the same release, while the
first job may still be running on the daemon after a timeout.

- A queued visit with no runtime attempt or job for that visit may use its
  existing gate release. Keep any ordinary B1 recovery authorization required
  by the engine.
- Refuse to replay the visit if an attempt reached `running` or a job exists
  for it, including a callback-pending job, a running attempt with no
  recorded job ID and an attempt that failed or timed out. The attempt is
  sufficient evidence even if the previous network outcome is unknown. A
  protected retry requires a fresh guarded run. An audited flag clear
  permits ordinary recovery.

Store the visit-to-attempt mapping in the existing `workflow_runs.counters`
JSON under the private `_gate_required_visits` key. For each queued worker or
manager node key in `current_nodes`, store the visit ID and the associated
`workflow_nodes.id` values. Use the referenced attempt rows and their job
links as evidence. The mapping needs no schema migration. Omit the private
key from `counters` on every public run response, including nested runs.
Public node responses keep their existing fields.
Keep the prior attempt reference through reconciliation and requeue, even
when recovery updates the attempt state from `running` to `interrupted`.
Identifying a visit by node key alone would confuse a later
qualifying loop visit with a replay. Persist the association in the same
transaction as the running attempt row, before any file push or job creation.
Carry it across authorization, a flag change and a second crash until the
visit is consumed and the queue advance is durable.
A new qualifying gate release creates a new visit. Use prior attempt evidence
at pre-push, submit and outbound admission. The current attempt's own row
belongs to its initial admission. The guard and live flag checks still apply.

B1 closes the paused-run replay gap by requiring explicit authorization for
interrupted work in a paused run after restart. G4 relies on that baseline
and still must prove that neither plain resume nor explicit retry can replay
an already-dispatched visit to a marked target, and that a never-dispatched
visit can use its existing approval. G4 also refuses the paused-failure
replay, which needs no restart and does not use B1's recovery state.

### Authorize the resolved destination at each admission

Run the same graph validator on direct worker pins and workspace-owner pins
on definition save and activation, pack preflight, explicit validation and
AI draft/repair validation, including local repair success. Role-only or
automatic routes remain resolvable at runtime. A known pin fails with the
typed validation error below. Validate the final graph after an existing
AI correction or repair attempt. Include the flag and the immediate-predecessor
and requester-exclusion rules in `_builder_context`.

At execution enforce the live flag and verify the guard against the run
snapshot before `_push_files_to_worker`, in `JobManager.submit` before creating
a job or conversation, and at actual outbound stream/callback admission after
any session-lease wait. Serialize each admission's live flag read with the
setter and release the lock before network I/O. A file push admitted before
enablement may finish while the subsequent job is refused. Keep files in the
existing run/node prefix. A missing or unusable run snapshot provides no
authorization, including on retry. A pre-G1 run with no requester stamp
also provides no authorization. Its graph can contain fields that the old
engine did not enforce and any approval it already took may have been legacy.
Check the run's snapshot again at outbound admission. A private engine-only
argument binds the run and node to the exact
resolved worker and workspace (or absence of a workspace) through all checks.
The DB stores no G4 grant. Request JSON, manager output, conversation/session
bindings and handoff payloads confer no authority.

Keep route precedence and ranking. If the winning target is marked and lacks
authorization, return a typed refusal and audit it. No fallthrough to a
different worker, workspace, conversation binding or builder. Preview refusals
always return 403. Audit every other gate-required refusal, including repeated
job submits and protected replay refusals. For preview only, keep a
lock-protected monotonic table of at most 1,024 live
worker entries per Atlas process. Reserve at most one preview denial audit
per worker per 60 seconds across all callers, evict only expired entries and
suppress new entries when saturated. A restart resets the window.

An ad-hoc job with a known marked handoff target is refused before parent
creation. For an existing parent or a later flag flip, check the child at its
own submit and outbound boundaries, including callback replay. A late denial
fails the handoff and keeps the already terminal parent outcome. Replay can
link an existing child without creating another dispatch.

### Reject a marked workflow builder

When the selected builder must be invoked, enforce the live flag at submit
and outbound admission. Return typed 403 `worker_gate_required` with the
worker ID and audit source `builder`. `_run_workflow_builder` propagates
synchronous refusal directly. For a queued job denied at outbound admission,
read a private Atlas-owned typed result available when the terminal job is
visible, and rethrow before wrapping ordinary worker errors. Worker output
cannot manufacture a policy refusal. No retry, alternate builder or local
fallback follows a refusal. The independent graph validation error can still
use the existing single draft-correction attempt or go to an admitted builder
for repair.

### Use the firing account as the requester of an API trigger fire

This amends [ADR 0003](0003-human-gate-approvers.md) (owner decision 12).
A run started by `POST /api/workflow-triggers/{trigger_id}/fire` stamps its
private requester with the firing identity, using the same rule as a direct
API start: the authenticated account ID, or `system:local` or `system:legacy`
for an ID-less caller. This covers every trigger type the route accepts
(manual, webhook and schedule, including pack-imported triggers). Scheduler
ticks and Atlas internal event fires keep `system:trigger`. The handler passes
the identity through a private keyword argument of
`WorkflowTriggerService.fire_trigger`, never from the request body. A fire
that starts no run (disabled, duplicate dedupe key or failed start) stamps
nothing. A held run keeps its requester on resume. The trigger creator receipt
is unchanged, stays informational and is never used for exclusion. The
requester stays private.

The rule applies to every gate with `exclude_requester: true`, not only to
guarding gates. A firer who is also an approver therefore cannot decide or
override that run's restricted gates. Update G1's trigger case in
`scripts/check_gate_approvers.py`: API fires now exclude the firing account,
while scheduler and internal fires still exclude nobody.

A requester can still create a scheduled or internal-event trigger, or cause
its event, for example by adding an artifact. The resulting run excludes
nobody and shows the trigger creator on its receipt. GM-18 Limits and the
threat model state this residual.

## Findings from the code

- `atlas/db.py::_migration_009_worker_sync_mode`,
  `Database.set_worker_sync_mode`, `Database.upsert_worker` and
  `Database.update_worker_status` provide the setter and explicit-write-list
  precedent. `atlas/app.py::_required_permission` makes the existing setter
  admin-only, and `AtlasHandler._handle_api` looks up the worker before reading
  the body. `atlas/app.py::_public_worker` projects worker rows across public
  routes. It must explicitly normalize the new flag to JSON boolean. G4 needs
  no worker probe and uses `Database._append_audit` in the flag transaction.
- `atlas/router.py::Router.resolve` checks explicit workspace, explicit worker
  and conversation binding before `_rank_candidates`. Role filters and tag
  scoring operate in the ranked path. Apply the check to the final target for
  every path. `atlas/jobs.py::JobManager._record_session` persists bindings
  for stream and callback jobs. A binding can outlive flag enablement.
  `atlas/app.py::_required_permission` grants preview to `jobs.run`.
  Its repeatability motivates the bounded audit, following the precedent in
  `AtlasHandler._handle_worker_callback`.
- `atlas/jobs.py::JobManager.submit` is called by the public jobs handler,
  `atlas/app.py::_run_workflow_builder`,
  `JobManager._start_handoff_locked` and
  `atlas/workflows.py::WorkflowRunner._reserve_and_submit_job`.
  Its keyword-only `explicit_id` and `on_created` illustrate how engine-only
  context is kept separate from the public payload.
  `WorkflowRunner._prepare_worker_node_payload` pins the route.
  `_execute_run` pushes inputs before submit, and submit resolves again with
  workspace precedence. Bind and verify both IDs so push, submit and outbound
  use the same target. `JobManager._start_thread`, `_run`,
  `_run_callback_dispatch` and `_dispatch_callback` show the async dispatch
  and session wait that make a later flag recheck necessary.
- `atlas/workflows.py::WorkflowRunner._validate_manager_decision` restricts
  proposals to graph outgoing edges and preflights their routes through
  `_prepare_worker_node_payload`. `_parse_manager_decision` reads a node key,
  artifact keys and instructions, so the manager selects a graph route while
  the target node's authored routing fields determine its worker. The engine
  records selected nodes and stores
  manager actions for worker targets. `_execute_run` evaluates
  `manager_selected` in `schedule_outgoing`. None of those operations grants
  a protected target. Runtime admission must re-resolve and validate the winner
  even after manager preflight.
- `atlas/workflows.py::WorkflowRunner._create_run` seeds `current_nodes` with
  `graph.start` and `_initial_join_states` initializes a start join as ready.
  `_execute_run` takes the queue head directly. G4 therefore excludes both a
  protected start and a start serving as its guarding join. Ordinary
  `validate_workflow_graph` and `_has_loop_guard` still validate loop bounds.
- `atlas/workflows.py::WorkflowRunner._continue_human_gate_decision` takes
  outgoing edges in one batch after the atomic pending decision, uses
  `_schedule_node`, then persists the queue. A new gate visit creates an
  attempt-qualified approval in `_execute_run`. `reject_approval` schedules
  no outgoing edges. `_schedule_node` deduplicates a ready target and counts
  distinct upstream IDs for a join. `_cycle_edges` marks a static edge cyclic
  even when the return edge is skipped at runtime. When a cyclic input reaches
  a completed target, `_schedule_node` clears completion and resets a join's
  arrival list before adding the new source. A guarded join emits edges once
  per completion in `_execute_run`. Therefore, during one decision batch, a
  direct W can be queued at most once, or the sole qualifying join can record
  the approving gate once and queue at most one visit. After that W or join
  executes, every ordinary requeue of W or refill of that join needs another
  qualifying gate decision. The start rule rules out any initial synthetic
  arrival.
- The former reachability/cycle rule admitted `G→A→W`,
  `G→B→C→W`, `W→G` with `max_iterations_below` on W's back edge
  (`node: W, max: 1`). The engine dispatched A, B, W, C, W after one
  approval: W completed before C's static cycle-edge arrival. Removing the
  back edge made C's arrival acyclic and yielded one W. An `all` join fed
  by A and C also yielded one W. An unconditional back edge with a policy
  iteration bound put a new pending G before the second W. The new
  predecessor validator rejects all four graphs. The single-incoming-edge
  variant is also possible under the former rule: on `G→A→W`, order
  `A→W` before a bounded `A→A` repeat and give W the same conditional back
  edge. One G decision runs A, W, A, W. W's sole incoming edge stays
  cyclic in `_cycle_edges`, though its back edge is skipped in both visits.
  G4 rejects the ordinary predecessor A.
- `atlas/workflows.py::WorkflowRunner.reconcile_runs` identifies incomplete
  runtime attempts and queued worker/manager entries in active runs. It skips
  paused runs. In the paused-run replay gap, `WorkflowRunner.resume_run`
  follows its plain paused path and `_execute_run` revisits persisted
  `current_nodes` after a restart without a recovery event or retry authorization,
  so one gate decision can produce two jobs for the same visit. For a run in
  `recovery_required`, explicit retry
  also requeues a visit without a new gate decision. `_execute_run` writes
  the running `workflow_nodes` attempt before any push or submit.
  `_reserve_and_submit_job` links the job via `Database.update_workflow_node`
  using `JobManager.submit`'s `on_created` callback before job dispatch starts.
  `atlas/jobs.py::JobManager.reconcile_jobs` preserves valid callback-pending
  work. Callback completion/reaping does not resend it. This is why the
  protected recovery check also applies after a queue wait.
  `WorkflowRunner._run_graph_policy` can fall back to a live definition on
  older rows, which does not establish a G4 guard. A pre-G1 snapshot alone is
  also insufficient. `atlas/workflows.py::workflow_graph_warnings` can report
  unrecognized fields without rejecting the definition. ADR 0003 adds a
  requester stamp to every new run and leaves historical values null.
- `WorkflowRunner._execute_run` writes the queue and counters with
  `Database.update_workflow_run` and then the running attempt with
  `Database.create_workflow_node`, in separate transactions. G4 needs one DB
  method that writes the attempt row and its `_gate_required_visits`
  association together. Under stop-on-first-failure,
  `Database.checkpoint_workflow_node` leaves the queue unchanged when a visit
  fails while its run is paused, and a plain `WorkflowRunner.resume_run`
  executes it again without a restart (GM-28,
  `scripts/check_workflows.py::check_paused_failed_job_retry`).
- `AtlasHandler._handle_api` calls `WorkflowTriggerService.fire_trigger`
  without the caller's identity, and `WorkflowRunner.start_workflow` stamps
  every trigger start as `system:trigger`. `ROLE_PERMISSIONS` grants an
  operator both `workflows.manage` and `workflows.run`, so before G4 an
  operator who creates and fires a manual trigger is excluded from nothing.
- `POST /api/artifacts` and run file uploads need `workflows.run` and accept
  any non-terminal run. `_execute_run` loads artifacts when a runner thread
  starts, and `_push_files_to_worker` reads the latest artifact values when
  it pushes. A guarding release therefore does not freeze the inputs.
- `atlas/workflows.py::validate_workflow_references` already checks worker pins
  and workspace ownership. It is reached by
  `atlas/app.py::_validate_workflow_payload` and
  `atlas/packs.py::_validate_pack_references`. Pack preflight allows
  unresolved roles and currently flattens `ValueError`. Preserve the G4
  typed error there. Workflow PUT always validates the effective stored graph
  today. Exempt only the G4 check for the allowed unchanged updates and
  compare against the actual row being updated. `atlas/db.py::Database.update_workflow_definition`
  uses `encode_json`, which preserves object order, so compare parsed,
  canonicalized values.
- In `atlas/app.py`, `_workflow_builder_worker` selects the first role/tag
  match. `_run_workflow_builder` wraps terminal failures as ordinary 400s.
  `_build_workflow_draft` and `_suggest_workflow_triggers` need a builder.
  `_explain_workflow` and `_suggest_workflow_workers` have local paths when
  no builder is selected, and worker suggestions can return empty without
  invoking one. `_repair_workflow` can return locally after successful validation.
  `_attempt_workflow_draft` and `_repair_workflow` use validation failures for
  correction. Separate those paths from a typed builder admission refusal.
  `_builder_context` already projects public worker rows.
- `atlas/db.py::Database.delete_worker` blocks deletion when a job references
  the worker. Otherwise it deletes and separately audits with no details.
  `Database.upsert_worker` accepts a caller-supplied ID, so deletion followed
  by reuse can reset the flag. Include the prior flag in the delete transaction.

## API and schema

- Add admin-only `POST /api/workers/{worker_id}/gate-required`. Its closed
  request is `{gate_required: boolean}`. Success is HTTP 200 `{worker: Worker}`.
  Missing/extra fields, wrong types and malformed bodies return HTTP 400
  `{error:"invalid_gate_required"}`. An unknown worker returns HTTP 404
  `{error:"not found"}` even with an invalid body. Authentication and route
  RBAC come first and retain their existing 401/403 bodies.
- Add required boolean `gate_required` to the public OpenAPI `Worker` schema.
  Serialize both true and false on every Worker response through the shared
  serializer, including list, detail, create/upsert, single and bulk poll,
  route preview, sync-mode and the new setter. Worker write schemas gain
  no field on existing routes. `DELETE /api/workers/{worker_id}` keeps its
  response and existing job-history restriction. Each successful delete
  includes `{gate_required: boolean}` in the chained audit detail.
- Existing `POST /api/jobs` success (202 `{job}`) and
  `POST /api/routes/resolve` success (200
  `{worker,workspace,reason,thclaws_session_id}`) retain their envelopes.
  Refuse a marked winner without authority with HTTP 403
  `{error:"worker_gate_required", worker_id}` via typed `WorkerGateRequired`.
  Append `worker.gate_required_denied` against the worker with `{source}`,
  using `job | route_preview | workflow | handoff | builder`. Include `run_id`
  and `node_key` when known. Preview dedup and saturation affect audit only.
  Use the request or inherited actor. A background refusal uses the stable
  code `worker_gate_required` in the existing node, job or handoff error
  field. For refusal of an already-dispatched visit, with or without a
  restart, use
  `worker_gate_required_recovery_replay` in that field. Append the same
  `worker.gate_required_denied` action with `source: "workflow"`,
  `reason: "recovery_replay"`, the run ID and node key, and the prior runtime
  attempt and job IDs when known. The reason distinguishes it from an
  ordinary missing-guard refusal. Workflow start/resume retain the existing
  202 success envelope and B1's explicit-authorization rejection. Downstream
  failure follows existing `stop_on_first_failure` handling. Handoff keeps its existing
  failure event/audit.
- A builder admission refusal returns the same typed 403 and is audited with
  `source: "builder"` on `POST /api/workflows/draft`,
  `POST /api/workflows/{workflow_id}/suggest-triggers`,
  `POST /api/workflows/{workflow_id}/explain`,
  `POST /api/workflows/suggest-workers` when it invokes the builder, and
  `POST /api/workflows/{workflow_id}/repair` when AI repair is needed.
  Existing local-success and no-builder behavior still applies when those
  paths are selected before any invocation. Map the typed error in
  `AtlasHandler._dispatch` ahead of the generic 400.
- A pin that fails G4 validation gives HTTP 400
  `{error:"workflow_worker_gate_required", worker_id, node_key, reason}`.
  The stable reasons are `node_is_start`, `missing_incoming_edges`,
  `invalid_predecessor`, `guard_join_is_start`,
  `guard_join_missing_incoming_edges`, and `guard_gate_requires_approvers_and_exclusion`.
  Check start, then edge presence and predecessor shape, then the guarding
  gates' qualification. Use `invalid_predecessor` for mixed sources, an
  invalid join mode, an ordinary last hop or any ordinary source into a
  guarding join. Apply G1's own validation to malformed supplied selectors.
  The G4 code covers `POST /api/workflows`, `PUT /api/workflows/{workflow_id}`,
  `POST /api/workflows/{workflow_id}/validate`, `POST /api/packs/import`
  and invalid final draft/repair results. On PUT skip only this G4 check
  for an unchanged effective graph and policy with no transition into active.
  Validate independently against the snapshot during workflow admission.
  No additional G4 fields in the workflow or pack format and no new CLI option.

## Migration and compatibility

G1 adds **019** after `atlas/db.py::_migration_018_audit_chain`; G4 adds
**020**, before parked G3's **021**. Idempotently add
`workers.gate_required INTEGER NOT NULL DEFAULT 0 CHECK (gate_required IN (0, 1))`.
Existing workers and newly registered IDs start at false. Store no workflow
or job grant. The G4 definition guard consumes G1 fields and snapshots.

Successful API envelopes and existing Worker fields keep their current
bytes, apart from existing dynamic values. Every Worker gains the boolean
even for an unmarked worker or migrated row. For unchanged, allowed uses,
existing route ranking, request bodies, worker payloads, callback and
collection contracts, polling and sync probes stay as today. Keep workflow
and pack success envelopes, pack version and signing. The ignore-on-upsert
behavior for the new response field preserves existing upsert request
handling. Existing runs and definitions are kept when a flag is enabled.

## Alternatives considered

- **Worker tag or capability:** upsert replaces tags and polling overwrites
  worker metadata. Protection is an Atlas admin assertion.
- **Reachability and cycles alone:** a possible gated path proves too little
  about the scheduler's actual arrivals, as both repeat cases show.
- **Definition validation alone:** misses older definitions, flag changes,
  dynamic routing, ad-hoc jobs and handoffs.
- **Submit-only enforcement:** misses file pushes and a later flag flip
  before the actual outbound request.
- **Workspace sync as the boundary:** `/v1/inputs` file handoff is independent
  of `sync_mode`.

## Threat-model delta and scope

Trust the registry administrator to flag every Atlas entry for the protected
daemon and to isolate the package. Trust the run snapshot and Atlas queue and
decision state. Audited admin clear or deletion can remove protection. On ID
reuse the deletion's prior flag identifies that reset. Direct daemon access
and unmarked aliases are outside the guarantee. Only route-preview denial
auditing is bounded. The owner **accepted the risk** on 2026-12-01 that an
authenticated, identified caller can grow the audit log with repeated
refusals, including `POST /api/jobs`. Record every non-preview denial because
attempts to act without authority are evidence.

A guarding gate requires G1 eligibility and requester exclusion. A recorded
requesting account, including an admin, cannot decide or override. Every
ordinary decision needs an eligible Atlas account and current permission.
The only exception is ADR 0003's real, non-excluded admin override with
explicit opt-in and a valid reason. An API trigger fire excludes the firing
account. Scheduled and internal-event trigger runs have a system requester,
so no person is excluded. That includes a run whose trigger or event the
requester created. Those runs still require a G1 eligible approver for
ordinary review or the same audited override. The creator is visible on
the run for information only. The rule does not separate authorship, prove
personal identity behind a relayed or ID-less start, or certify the data
sent to the worker.

The owner **accepted the risk** on 2026-12-01 (decision 13) that a release
does not freeze the run's inputs. A caller with `workflows.run`, including
the excluded requester, can add artifacts or files to a non-terminal run
while it waits at a guarding gate or after the release. Dispatch renders and
pushes the latest values, so the approver may not have seen exactly what
the protected worker receives.

G4 covers Atlas-mediated job dispatch and workflow file writes. Polling,
sync probes, completion of admitted work, per-tool approval, daemon
verification, worker sandboxing and reversal of side effects have separate
boundaries. The agent-builder registration follow-up belongs in that repo.
Its `forge/atlas_export.py` T2 `isolated_daemon_required` metadata should
lead to an admin setter call on the registered Atlas worker before use.

## Consequences

- Flagging takes effect at the next admission. Stale definitions can still be
  annotated or demoted while their graphs are repaired.
- Authors must move a qualifying gate next to the protected operation or
  use one gate-only `all` join. Existing safe graphs with more intervening
  routing steps can require rewrites. Fan-out lets one decision dispatch
  several distinct nodes pinned to the same marked worker. After restart,
  an already-dispatched visit to a marked target requires a fresh guarded run.
- Marking the selected builder causes an audited policy error when invoked.
  The supported smoke-test paths are a guarded workflow or an audited
  flag clear.
- Every public Worker has a boolean flag. Deletion keeps its existing
  availability and records the prior value. Every refused preview returns
  403, and repeated or over-capacity previews can share or omit audit rows.

## Enforcement and guarantee matrix

Add `scripts/check_gate_required.py` to the compile and run lists in
`scripts/gate.sh`. Use a temporary DB, an ephemeral Atlas port, separate
normal and protected mock workers, real user bearers and the loopback bypass
off. For refused operations assert zero file or job network calls to the
protected target, stable errors and chained audits, subject to the preview
dedup rule.

| Case | Mutation the check must catch |
| --- | --- |
| Refuse the winning marked explicit, workspace, ranked role/tag and session-bound route, with an eligible lower-ranked worker available. Check ad-hoc, preview, workflow runtime, early/late handoff and callback replay. | Skip the winner, bypass any route or handoff path, or accept the private context from JSON. |
| Exercise every graph row above and both repeat traces as baseline scheduler controls. For `G→A→W`, `G→B→C→W` and `W→G`, also test removing `W→G`, merging A and C at an `all` join before W, and making `W→G` unconditional with a policy bound. Cover graph start with incoming edges, guarding join as start, empty inputs, both self-loops, mixed or multiple join predecessors, conditional bypass and a legal bounded gate loop. Check approve, choose, reject, fan-out and distinct join arrivals through cyclic reset. Assert one ready entry per target after a decision batch with parallel edges. | Accept empty or invalid predecessors, count a condition as deleting an edge, omit either start check, allow any/quorum or diluted join guards, or remove ready-queue or join-arrival deduplication. |
| Check status-only activation, new draft/active saves, explicit validation, worker/workspace pins, pack preflight and AI draft/repair including local repair. Exercise a dynamic manager selection to a protected worker and a protected manager admitted after a qualifying gate. Use a snapshot different from the current graph, a missing snapshot and a pre-G1 run with inert selector fields. | Skip any validation entry point, flatten the typed error, drop admission for manager or workspace pins, trust a live graph, accept a pre-G1 guard, or authorize from a saved boolean. |
| Verify qualifying gates require G1 approvers and exclusion, including named or role selectors. Reject legacy and iteration gates and gates with exclusion missing/false. Refuse the direct requester even via admin override. An API trigger fire, including a webhook, schedule or pack-imported trigger fired through the route, excludes the firing account, also via admin override. Scheduler and internal fires exclude nobody, no creator is excluded as creator, and the public run shows the creator. | Accept legacy or non-excluding gates, allow requester override, treat a trigger creator as the requester, stamp an API fire as `system:trigger`, or take the firer from the request body. |
| Set the flag with jobs already admitted, queued, or waiting on a lease (stream/callback), and between file push and submit. Check live effects, old flags after restart, and reorder keys on metadata/demotion PUTs. Graph/policy changes and activation must fail on an unguarded pin. | Move authorization after push, remove live outbound recheck or change its order with the setter, revoke admitted work, block a valid metadata/demotion PUT, or exempt a changed graph, changed policy or activation. |
| Restart with a queued protected worker or manager visit with no attempt or job. Drive it through reconciliation and authorized resume as applicable, and through plain resume of a paused never-dispatched visit. It uses the existing approval and dispatches once. Repeat a restart before its first attempt. Then verify a new qualifying release of a previously visited node can dispatch. | Deny solely because of recovery origin, borrow another visit's attempt evidence, or carry the denial into a new gate-released visit. |
| Restart after a protected worker or manager attempt reached running. Cover a jobless attempt, a callback-pending job and a finished job with a stale ready entry for the same visit. With pause + restart, plain resume requires B1 authorization and makes zero requests. Explicit retry hits the G4 replay code and audit detail without a file or job request. Exercise a second crash after requeue, ordinary unmarked retry and a flag flip before outbound. At shared admission also assert replay refusal from persisted evidence without a retry-origin marker. | Restore the paused plain-resume bypass, enforce G4 only for `retry_interrupted`, erase prior attempt evidence on requeue or second startup, key only on job ID, exempt an admission boundary, or drop the replay code or audit reason. |
| Without a restart, pause a run while a protected visit's job runs, then let that job fail while the run stays paused under stop-on-first-failure. Repeat with a job Atlas fails on its stream or callback deadline. Plain resume refuses the visit with the replay code and audit detail and makes zero file or job requests. An unmarked worker in the same case still retries as GM-28 states. | Enforce the replay rule only after a restart or only on recovery paths, clear the visit's attempt evidence when the paused failure is checkpointed, or refuse the unmarked retry. |
| Smoke-test through the ordinary API, a guarded workflow and an audited flag clear. | Add an ad-hoc exception or clear the flag without audit. |
| Exercise all builder endpoints that require invocation, submit and queued outbound refusals, no alternate or fallback after refusal, the normal local paths and the allowed repair/draft correction. Worker text cannot supply a policy refusal. | Allow a marked builder, flatten an outbound denial, retry or fall back after refusal, or treat worker error text as authoritative. |
| Assert true and false on every Worker response, migration defaults, upsert/poll preservation, same-value setter, lookup-before-body and atomic flag audit. Delete both flag values, assert rollback on audit failure, preserve the job-history restriction, and reuse an ID with false. | Omit false, emit an integer, let input/poll edit it, change setter ordering, split flag/delete from audit, omit the old flag, or make the flag alone block delete. |
| Repeat and race previews across actors for the same/different workers, through expiry, saturation without early eviction and restart. Each refusal returns 403. | Allow the marked preview, audit every request, key by actor, exceed capacity, evict live entries or suppress the 403. |
| Repeat refused `POST /api/jobs` and other non-preview denials for the same marked worker, including a worker with a full preview window. Count one chained audit per refusal. | Apply preview limits or deduplication to any non-preview refusal. |

Every mutation must turn the gate red before restoring a green run.
After G4, narrow GM-18 to marked worker entries and Atlas-mediated file
push/job dispatch after a qualifying G1 gate release through the specified
predecessors, with the admission and recovery boundaries above. Move the
scoped claim from `not-guaranteed` to `enforced-atlas`. GM-06 and GM-07
retain their levels with setter and refusal evidence. GM-28 retains its
explicit authorization boundary for ordinary interrupted retry established by
B1, with the G4 limit on replaying an already-dispatched visit to a marked
target. GM-16 stays `not-guaranteed`, and GM-26 stays
`enforced-worker` within its existing filter limits. Update OpenAPI, both API
references, both concepts and the threat model. Keep matrix citations in identical
order in both status docs as required by `scripts/check_docs.py`.

## Revisit trigger

Reopen if protected work needs in-place retry with fresh approval, review of
the exact dispatch inputs, trigger-author separation, a coordinated worker
drain or flag persistence across registry entry replacement.

## Owner decisions (2026-12-01)

| Former question | Chosen option | Consequence |
| --- | --- | --- |
| 1. Routing refusal or skip | Refuse the winning marked route without authority. | A typed denial and audit preserve the intended destination. |
| 2. Structural or fresh approval | Validate immediate gate predecessors or one gate-only `all` join and recheck the run snapshot at admission. | Ordinary schedules require a new qualifying release to dispatch the same protected node again. |
| 3. Enablement during existing work | Apply the flag to new admissions and allow unchanged metadata edits and draft/disabled demotions. | Admitted work finishes and stale workflows can be taken out of service. |
| 4. Smoke-test exception | Use a guarded workflow or an audited flag clear. | Ad-hoc tests follow the same admission rule as other jobs. |
| 5. Independent requester review | Require G1 `approvers` and `exclude_requester: true`. | The identified requester cannot approve or override, and trigger creators are visible without exclusion. |
| 6. Marked workflow builder | Return the typed policy 403 and audit the refusal. | AI routes surface the selected builder's flag, including a refusal after queuing. |
| 7. Public flag shape | Always emit a JSON boolean. | Every worker response includes the flag, even for false. |
| 8. Registry deletion and ID reuse | Audit the prior flag on every successful delete. | Ordinary deletion stays available and an ID reset is visible in audit. |
| 9. Preview denial audit volume | Always refuse with 403 and audit at most once per worker per 60 seconds in a bounded table. | Polling does not produce an audit row for every refusal. |
| 10. Restarted visits | Allow the queued visit under its existing approval if it has no attempt or job. Refuse replay of an already-dispatched visit to a marked worker at every admission, with or without a restart (wording amended 2026-12-01). | The persisted visit evidence applies to every recovery path, to a plain resume after a paused failure without restart, and across a second restart. B1 closes the existing paused-resume gap first. |
| 11. Other denial audit volume | Audit every gate-required refusal outside route preview. | Unbounded growth by an authenticated, identified caller is accepted so each denied attempt remains evidence. |
| 12. Requester of an API trigger fire (amends ADR 0003) | Use the firing account as the run's requester. Scheduler and internal event fires keep `system:trigger`. | A firer cannot decide or override their own run's restricted gates. A requester-created scheduled or internal-event trigger still excludes nobody, and GM-18 states this. |
| 13. Run inputs after a guarding release | Accept the risk: an approval does not freeze the run's artifacts or files. | A `workflows.run` caller, including the excluded requester, can change inputs before dispatch. GM-18 and the threat model state this. Review of the exact dispatch inputs stays a revisit trigger. |

## Remaining questions

None.
