# ADR 0003 — Assign approvers to human gates

- **Status:** Proposed
- **Date:** 2026-11-30
- **Deciders:** Atlas owner, before G1 begins.

## Context and forces

[GM-17](../specs/guarantee-matrix.md) records the absence of per-gate authorization.
A business reviewer needs to read the work and make a decision. Today the two roles
that can decide also run jobs and change workflow definitions. An approval can
remain pending across a restart and outlive a workflow edit or a role change. A
reviewer needs a durable assignment, and an auditor needs to distinguish a
regular decision, an override, and a refused attempt.

## Decision

### 1. Separate review from execution

Add the `approver` role with exactly `read` and `approvals.decide`. Keep the
existing role grants. A restricted gate requires both the caller's current
`approvals.decide` permission and membership in the gate's saved eligibility
set. A real, authenticated Atlas admin outside that set may override only
by sending JSON `override: true`. An admin excluded as the requester cannot
override. An otherwise qualified out-of-set admin who omits the opt-in
gets `403 approval_not_eligible`.
Record every successful override as `approval.admin_override`. An implicit
override would let an otherwise qualified admin outside the snapshot decide
with an ordinary request. Question 1 puts that alternative to the owner.

G1 stays within Atlas API, engine and documentation scope. An `approver`
can review in the embedded console and must decide through flow-designer
(U1) or the API. G1 makes no changes under `atlas/static/`. Its existing
buttons still work for eligible admins but return 403 for an admin who
needs to opt in. An implicit override would succeed from the same buttons
without an override indication or reason prompt (questions 1 and 8).

### 2. Resolve once, when the approval is inserted

A `human_gate` may declare `approvers`. Take the union of active users named by
username and active users with one of the specified Atlas roles. At snapshot
time include only users whose role grants `approvals.decide`. If
`exclude_requester` is true, remove the run's recorded requesting user ID.
Persist a sorted, deduplicated array of user IDs with the approval using the
run's graph snapshot and one consistent user-directory read. A repeated insert
for the same `(run_id, approval_key)` returns the original snapshot. A new
visit to a gate takes its own snapshot. An empty array is a restricted
approval with zero eligible users. Leave it pending, with the proposed
override for a non-excluded admin or run cancellation as recovery paths.

Pass `self.auth_identity` explicitly into each decision method. At the
decision, re-check active status and the current permission for a restricted
gate against the account row, then test the saved IDs. Role membership in
the selector is tested only at creation. A rename preserves the assignment.
A downgrade that removes the base permission, disablement, or deletion
blocks the decision while that condition holds. Re-enabling the same ID
restores its ability to act if it has the base permission. A new account
with a recycled username cannot take over a pending assignment. The two
ID-less admin identities, `local` and `legacy`, retain legacy gate decisions
and cannot use the restricted-gate override by default.

### 3. Record the decision and its authority

Persist the deciding user ID in the same guarded pending-to-terminal update
as the decision. Append the existing decision audit action and, on an
override, append `approval.admin_override` in that transaction. Its details
are `{run_id, node_key, caller_user_id, decision}` plus `reason` when supplied.
Use the existing outcome values `approved`, `rejected`, and `chosen`.
Both new audit actions use `resource_type="approval"` and
`resource_id=approval_id`, matching the existing decision audits.
An authenticated caller that reaches the per-gate check and fails it gets
`approval.decision_denied` with `{run_id, node_key, caller_user_id, decision}`
before the 403 is returned. `caller_user_id` can be null. The denial commits
through `Database.audit` or `Database._append_audit` before raising, so a
rollback cannot erase it. It changes neither approval state nor run state.
The outer RBAC and authentication failures retain their existing handling.
Use the request actor for attribution and the explicit identity for authorization.
For an existing restricted approval, check eligibility after authentication,
route RBAC and row lookup, ahead of pending/run state, choice validation and
override-reason validation. Only an otherwise qualified out-of-set admin
needs the body read at this point to establish opt-in. A malformed or
non-object body from that candidate returns 400 as specified below. A caller
without membership or an authorized override gets the audited 403 even on a
terminal approval or with an invalid choice. Early rejection closes an unread
request body. Once authorized, apply the existing state and choice checks
before validating an override reason. Legacy approvals and unknown IDs keep
their existing state and choice handling (question 7).

Apply selector shape and deciding-role checks wherever graph validation runs.
Check that named users exist, are active and can decide on active saves,
explicit workflow validation and draft/repair results, including repair's
local success path. Ordinary draft saves can retain unresolved names. Pack
preflight requires every name to resolve and have decision permission, with
an active account required for active entries (question 6).

## Findings from the code

- `atlas/db.py::ROLES` is used by user validation, pack role validation and
  `atlas/admin.py::main` for `create-user --role`. In
  `atlas/app.py::_required_permission`, the general GET branch comes before
  approval and workflow-run write checks. The proposed role can read
  `GET /api/approvals`, run list/detail/events, run artifacts, global artifact
  list/detail/content downloads, and ordinary workflow, trigger, worker, job
  (including job output/events), workspace, conversation and pack reads
  across this Atlas instance. It can read `/api/me` and call logout. It
  cannot list users or tokens, read audit or usage or list deliveries, submit
  or cancel jobs, preview job routing, start/pause/resume/cancel/deliver runs,
  create artifacts or upload files, manage workflows/packs/triggers, fire
  triggers, poll or change workers, or write workspaces/conversations.
  The inbox filter is a convenience, not a restriction on artifact or run reads.
- `atlas/app.py::AtlasHandler._dispatch` applies route RBAC and sets a username
  audit context. `AtlasHandler._is_authorized` creates the `local` and
  `legacy` admin identities with `id=None`. With `ATLAS_LOOPBACK_NO_AUTH`
  enabled (`atlas/config.py::Config.from_env`), the early loopback return
  selects `local` before reading `Authorization`, even for a valid eligible
  user's bearer. Under the proposed provenance rule, every direct API start
  from that peer records `system:local`, so requester exclusion has no person
  to remove. With the default ID-less rule, that peer cannot decide any
  restricted gate. This is why restricted-gate checks and demos require the
  bypass off. The three calls from `AtlasHandler._handle_api` to
  `WorkflowRunner.approve_approval`,
  `reject_approval`, and `choose_approval` pass no identity today. The
  synthetic usernames cannot stand in for an Atlas user ID. The typed
  `WorkflowNotRunnable` → 409 handler is the model for a typed
  `ApprovalNotEligible` → 403 handler before the generic `ValueError` → 400.
- `atlas/app.py::AtlasHandler._handle_api` checks the required `choice` body
  field before invoking the runner. Approve and reject skip body parsing.
  `AtlasHandler._read_json` treats an absent body as `{}` and rejects
  malformed JSON or a non-object. `atlas/workflows.py::WorkflowRunner._pending_approval_context`
  raises `ValueError` for an unknown or non-pending approval or a run outside
  `waiting_for_human`. `atlas/db.py::Database.choose_approval` also raises
  `ValueError` for an undeclared choice. These paths return HTTP 400 today
  via `AtlasHandler._dispatch`. `Database.decide_approval` and
  `Database.choose_approval` audit against the approval row ID.
- `atlas/static/app.js::renderRunApprovals` enables approve, reject and choose
  buttons for `admin` and `operator` on every displayed pending approval.
  Its `monApprovals` click handler and `decideApproval` send no body for
  Approve or Reject and only `choice` for Choose. Approve and Choose submit
  in one click. Reject uses the existing `armedClick` confirmation. None
  prompts for an override reason or indicates that the request is an
  override. Leaving the console as-is means those ordinary requests would
  override implicitly or return 403 under explicit opt-in for an otherwise
  qualified out-of-set admin. The proposed `approver` role sees the controls
  disabled. The [governance plan](../plans/governance-proof-plan.md) assigns
  the product approval UI to flow-designer U1.
- `atlas/workflows.py::WorkflowRunner._execute_run` inserts each gate's
  approval with the runtime node ID and an attempt-qualified key, then calls
  `_wait_for_human`. The separate `policy:requires_human_after_iterations`
  branch supplies the upcoming node's `node_key` but no `workflow_node_id`.
  It is a policy pause and keeps legacy eligibility. The
  `atlas/db.py::Database.create_approval` unique key already gives insertion
  the right idempotency boundary for a snapshot. The approval and run tables
  have no `decided_by` or `created_by`. Their `SELECT *` readers also feed
  API responses today, so publishing raw rows would change legacy JSON and
  disclose the internal eligibility list.
- `atlas/app.py::AtlasHandler._handle_api` can stamp its real user's ID on a
  direct `POST /api/workflow-runs`. Neither
  `WorkflowRunner.start_workflow` nor `_create_run` currently passes a
  creator. A manual or external webhook `/fire` call is authenticated and
  audited as that caller, but `atlas/workflows.py::WorkflowTriggerService.fire_trigger`
  has no requesting-person parameter. `scheduler_tick` starts from a
  background thread and `fire_internal` may inherit the actor of a different
  operation. Stamp `system:trigger` on every `fire_trigger` path,
  including webhook, manual, scheduled and internal triggers. Keep the G2
  audit actor independent. A direct inbound envelope is the same direct API
  route and can prove only its authenticated account (including a relay
  service account). The caller-supplied `_meta.source` is provenance and
  does not attest an end user. See the
  [input adapter contract](../specs/input-adapter-contract.md#31-_metasource-provenance--recorded-for-audit).
  A direct ID-less start uses `system:local` or `system:legacy`. Internal
  synchronous `run_workflow` / `run_graph` without a caller use
  `system:internal`. Held runs retain the creator on resume.
- The users table has a unique, case-sensitive `username` and a separate
  primary key. `Database.get_user_by_username` looks up the exact username.
  `Database.update_user` permits renaming, role changes and
  disablement. `delete_user` deletes the row and cascades tokens.
  `authenticate_api_token` joins the current active user. The decision
  re-check covers an in-flight account change after request authentication.
  Future gate snapshots resolve names again. An old definition that names a
  renamed/deactivated user no longer selects that account by the old name,
  and a re-created username can select the new account for **future** visits.
- `atlas/app.py::_validate_workflow_payload` sees the graph and policy, but
  the update path does not pass the resulting status. Creation defaults to
  draft in `Database.create_workflow_definition`. The explicit validate branch
  in `AtlasHandler._handle_api`, `_validate_workflow_draft` and the local
  validation in `_repair_workflow` call `_validate_workflow_payload` as well.
  `_attempt_workflow_draft` and `_repair_workflow` catch validation `ValueError`
  for their existing correction paths. In
  `atlas/packs.py::validate_pack`, `_validate_pack_references`, and
  `import_pack`, structural validation and DB-backed preflight run before
  writes, and omitted pack status imports as active. G1 needs separate shape
  and name checks so drafts can retain unresolved names, active saves always
  validate them, and an unknown user fails pack import even in a draft pack.
  `atlas/db.py::ROLES` includes `viewer` and `auditor`, while
  `atlas/app.py::ROLE_PERMISSIONS` grants neither role `approvals.decide`.
  Enum-only role validation would accept each as a selector that contributes
  no eligible IDs. An existence/active-only name check would likewise
  accept an active viewer or auditor who would then be dropped at snapshot
  time. This concerns the proposed G1 validation (question 6).
  The worker role/tag vocabulary in `atlas/app.py::_builder_context` is
  unrelated to Atlas user roles. Add the nested shape and a separate list of
  RBAC roles there. Prefer role selectors in AI drafts and use a username
  only when explicitly supplied, without adding the user directory to worker
  prompts.
- `atlas/app.py::AtlasHandler._handle_api` and `atlas/db.py::Database.list_approvals`
  currently support `limit`, `state`, and `run_id`, and sort newest first.
  Eligibility must be evaluated before applying the limit. The default
  `parse_qs` discards blank values, so preserve an explicit blank for the
  new filter without changing how legacy filters are parsed. G2's
  `Database.finalize_workflow_run` and `_cancel_pending_approvals` can cancel
  approvals as part of run control and record their IDs under the operator's
  actor. That transition is neither review nor override and leaves
  `decided_by` unset. `WorkflowRunner.resume_run` does not resume
  `waiting_for_human`. Decision, denial and override audit writers use the
  same G2 chain helper as run control.
- Existing additions expose new row fields on old and new records.
  `atlas/db.py::_migration_017_approval_sla` adds `overdue_level` to rows
  returned by `Database.list_approvals`, `_migration_018_audit_chain` adds
  `prev_hash` and `row_hash` to `Database.list_audit` JSON entries, and
  `_migration_009_worker_sync_mode` adds `sync_mode` through
  `Database.get_worker` / `list_workers` and `atlas/app.py::_public_worker`.
  The [governance plan §6.1](../plans/governance-proof-plan.md#61-g1--gate-approvers-adr-0003)
  says `decided_by` is “returned by the API”. Preserving byte-for-byte
  legacy approval rows is a stricter compatibility choice than these
  additive precedents (question 5).
- `atlas/app.py::_required_permission` requires `admin` for both user list
  and detail routes, which `AtlasHandler._handle_api` backs with
  `Database.list_users` and `Database.get_user`. A non-admin approver or
  Flow Designer session cannot resolve another decider's ID to a username
  using those routes. Question 5 asks whether the receipt should carry a
  display username.

## API and schema

- Extend the user role enum to `admin | operator | viewer | auditor | approver`
  in `POST /api/users`, `PUT /api/users/{user_id}`, user responses and pack
  `roles[]`. `python3 -m atlas.admin create-user USERNAME --role approver` uses
  the existing flag. The default stays `viewer`. No new CLI command.
- Extend `workflow-definition.schema.json` at `$defs.humanGateNode.properties`.
  The optional, non-null `approvers` object has `additionalProperties: false`.
  `users` and `roles` are unique-item arrays, defaulting to empty for
  evaluation. `users` items are non-empty, trimmed Atlas username strings
  compared case-sensitively. The proposed `roles` item enum contains only
  `admin | operator | approver`, the roles that can decide.
  `exclude_requester` is a JSON boolean, defaulting to false. An `anyOf`
  requires either `users` with `minItems: 1` or `roles` with `minItems: 1`.
  Omission of the whole object is the legacy form. Runtime validation enforces
  these constraints as well.
- Graphs on `POST /api/workflows` (201), `PUT /api/workflows/{workflow_id}`
  (200), `POST /api/workflows/{workflow_id}/validate` (200), draft/repair
  output and pack import/export may carry this field. Their envelopes stay
  as published. Validate named users on every save whose resulting status
  is `active`, including direct creation and status-only updates. Check the
  same name requirements on explicit `/validate` even for stored drafts,
  on generated draft and repair output, and on a repair candidate before
  returning local success. A generated draft that fails validation can use
  the existing single correction retry. Repair can ask the builder to fix
  an invalid candidate. Preserve the typed error if the final output still
  fails these checks. Before pack import writes, require all names to
  resolve to decision-capable users and require active users for active
  entries, including omitted pack status. Packs keep schema version 1 and
  existing signing. A malformed selector or failed selector check returns
  HTTP 400 `{error:"invalid_gate_approvers", node_key, reason}`, with
  `reason` in `invalid_shape | unknown_user | inactive_user |
  role_cannot_decide | user_cannot_decide`. Check every role selector for
  the base permission at graph validation. A known Atlas role without that
  permission gets `role_cannot_decide`, even in a mixed list. An unknown
  role value gets `invalid_shape`. Where the directory is checked, reject
  a resolved named user whose role lacks that
  permission with `user_cannot_decide`. Pack preflight preserves the typed
  error.
- Add optional `eligible=me` to `GET /api/approvals` (200
  `{approvals:[…]}`). Intersect with supplied `state` and `run_id` before
  ordering and limiting. With no `state`, include all states as today.
  The filter includes restricted approvals only for members who currently
  hold `approvals.decide`, and legacy approvals for holders of that
  permission, including ID-less legacy admins. An override by itself does
  not put a row in this inbox. An explicitly empty, repeated or unsupported
  `eligible` returns HTTP 400 `{error:"invalid_eligible_filter"}`.
- Keep `POST /api/approvals/{approval_id}/approve` (202),
  `/reject` (200), and `/choose` (202), all returning `{approval, run}`.
  Choose keeps its required non-empty string `choice`. An out-of-set admin
  who qualifies for override must send JSON boolean `override: true`. For
  that candidate, treat an absent body as `{}` and return HTTP 400
  `{error:"invalid_override_request"}` for a malformed or non-object body,
  including on approve/reject. A well-formed object with a missing or
  non-`true` opt-in gets the eligibility 403. Under the implicit
  alternative, apply the same body rule when reading the optional reason
  after eligibility and state checks. On an authorized
  override, `reason` is optional. If sent, it must be a non-blank string
  of at most 500 characters after trimming or the request returns HTTP 400
  `{error:"invalid_override_reason"}`. Ignore `reason` and `override` from
  eligible callers on restricted gates, even if the values are invalid.
  Eligible and legacy approve/reject retain their ignored-body behavior.
  Choose still requires a JSON object. For an authenticated caller with
  base permission but no membership or authorized override,
  return HTTP 403 `{error:"approval_not_eligible"}` and do not disclose the
  snapshot. Keep the ordinary HTTP 401 `{error:"unauthorized"}`, HTTP 403
  `{error:"forbidden"}`, and existing unknown-ID, state and choice errors
  with the precedence specified above.
- Add `decided_by` to the public Approval object only for restricted
  approvals, in the decision response, approval list and approvals embedded
  in run detail. It is a string Atlas user ID, or null while pending or
  after cancellation. The proposed receipt carries the ID alone. The gate's
  authored `reason` retains its meaning.
  `eligible_user_ids` and `created_by` are internal. No new run request field
  takes provenance, and server projection keeps those columns out of public
  rows, outgoing payloads and worker prompt interpolation.

## Migration and compatibility

The current tail of `atlas/db.py::MIGRATIONS` is
`_migration_018_audit_chain`. Append **019** for G1, before G4's **020**.
Add nullable `approvals.eligible_user_ids TEXT` (JSON array of unique user IDs),
`approvals.decided_by TEXT`, and `workflow_runs.created_by TEXT`. Use no
user foreign key on these historical identifiers. Existing rows stay SQL
NULL. Do not reconstruct identities from mutable usernames or the audit log.
Null eligibility signals the legacy rule. New decisions can record an ID
internally on legacy rows as well, but their wire representation omits it.

Legacy gates and iteration approvals keep their decision authorization,
existing HTTP statuses and serialized response fields byte-for-byte. The
existing run response, reminder envelope and non-review run-control behavior
also keep their wire shape. Test serialization explicitly, including embedded
approval rows. Existing clients need no new request field.

## Alternatives considered

- **Use only `operator`.** This grants execution and configuration rights to
  reviewers.
- **Re-resolve selectors at decision time.** A role or graph edit would change a
  pending authorization. A username snapshot would additionally let a
  re-created account take over an existing assignment.
- **Create approval-specific read ACLs.** That would require a separate resource
  visibility model for runs, jobs and artifacts. The proposed role uses the
  established instance-wide read boundary.

## Threat-model delta and scope

Add gate-specific decision authorization inside authenticated Atlas. Trust
Atlas user IDs, active account status, stored run provenance and the saved
snapshot. Audit records identify eligible decisions, attempted denials and
intentional admin exceptions, subject to G2's existing limits on unanchored
history. Authorized workflow authors choose the selectors and can learn whether
a proposed username exists through validation. Treat optional override reasons
as operator-supplied audit text and reserve them for non-secret rationale.
Artifact confidentiality within an instance, independent proof of a person's
identity, per-tool approval, gate expiry, automatic decisions, and named
reminder recipients in `notify/` are outside G1. Existing reminder thresholds
remain the time-based behavior.

## Consequences

- Reviewers get a durable assignment and can decide without job or workflow
  administration rights. The same role inherits instance-wide reads.
- A recorded requester, including an admin, cannot use that Atlas account
  to decide a gate that excludes them. Directory changes can leave a gate pending and require
  a non-excluded admin or cancellation.
- Clients keep the legacy receipt shape and must handle a gate-specific 403
  on configured approvals. Non-admin readers receive the decider ID on a
  restricted receipt and lack a user lookup for another decider.
- The embedded console remains read-only for `approver`. Under explicit
  opt-in an otherwise qualified out-of-set admin sees enabled controls but
  gets 403 and must override through the API or a U1 client that sends the
  opt-in. Under implicit override those same console controls can resolve
  a restricted gate, with a single click on Approve or Choose or the usual
  Reject confirmation, and give no override indication or reason prompt.
- Explicit validation and AI results surface directory problems before an
  active save. A draft can still be saved while its named accounts are being
  provisioned.

## Enforcement and guarantee matrix

Add one hermetic `scripts/check_gate_approvers.py` to the compile and run lists
in `scripts/gate.sh`. Use a temporary DB, ephemeral Atlas port, registered mock
worker and real user tokens. Cover all three successful decisions and all
three ineligible-operator 403s with a verified audit chain, RBAC read and write
boundaries, requester exclusion and provenance for each ingress path, renamed,
disabled, deleted and role-changed users, override and both ID-less identities,
empty snapshots, legacy and policy rows, pack validation, builder shape,
cancellation, migration, restart and eligibility pagination.
Set `ATLAS_LOOPBACK_NO_AUTH=0` for `check_gate_approvers.py` and every
demo/proof fixture that relies on restricted decisions. Use a separate
bypass-on negative regression probe only to verify that a real bearer is
shadowed and refused, including system attribution on direct starts.
Assert the two new audit actions' approval resource keys, 403 precedence on
terminal approvals and invalid choices, and all five invalid-selector reasons.
Exercise name checks on active saves, explicit validation of a stored draft,
AI draft and repair results, the local repair path and pack preflight. Test
ordinary draft saves with unresolved names. Cover all three override routes
with and without opt-in, ignored `reason` for eligible callers, malformed or
non-object override bodies, and an invalid override reason. Assert requester
exclusion even for an out-of-set admin who opts in.

Run separate mutations that remove the guard in each of approve/reject/choose,
re-read the live graph or roles for membership, serialize a recycled username
as identity, accept provenance from a request body, drop `decided_by`, omit or
bypass the chained denial audit, and limit before filtering. Also mutate
implicit override without opt-in, override by the excluded requester,
restricted decisions by `local` and by `legacy` independently, state or choice
validation ahead of eligibility, and skipping each of `role_cannot_decide`
and `user_cannot_decide` independently. Each must fail before restoring a
green gate.

On G1 delivery, narrow GM-17 to configured gates and the selected override
rule, and move that scoped claim from `not-guaranteed` to `enforced-atlas`.
GM-06 and GM-07 remain `enforced-atlas` with the distinct approver permission
boundary and new audit actions. GM-08's integrity level stays the same.
GM-16 and GM-19 remain `not-guaranteed`. Update OpenAPI, both API references,
both concepts and visual-builder specs, the workflow schema and the threat
model when G1 lands. `scripts/check_docs.py` requires every matrix row to be
cited in both `docs/status-en.md` and `docs/status-th.md` with identical
ordered GM citations.

## Revisit trigger

Reopen when a deployment needs to reassign a pending approval, attribute a
trigger to an attested person, or restrict reviewer reads. Revisit the public
receipt default if a client needs a uniform decider field.

## Open questions for the owner

1. **Admin override.** The proposed default requires an otherwise qualified
   out-of-set admin to send `override: true` and permits an optional reason.
   Embedded console buttons stay enabled and get `403 approval_not_eligible`
   for that admin. Recovery requires an API or U1 client that can opt in.
   Alternatively, allow an implicit override with an ordinary request.
   An out-of-set admin could then Approve or Choose in one click or Reject
   after the usual confirmation, without any override indication or reason
   prompt. Either option records `approval.admin_override`. Requiring a
   reason adds audit context and makes an override fail with a missing or
   invalid reason. Forbidding overrides makes cancellation the recovery
   path for an unstaffed gate. The proposed default also bars the excluded
   requester from overriding. Allowing that requester would give an admin
   a self-decision path. Preserving exclusion can require another admin or
   cancellation.
2. **ID-less admins.** By default, refuse restricted decisions by both synthetic
   identities, preserving their legacy access. Allow loopback override for
   local fixtures to simplify dev setup at the cost of person-level attribution
   there. Also allow the shared legacy credential only if a non-personal
   production override is acceptable. A loopback override would apply even
   when a real bearer is presented, since the bypass selects `local` first.
   With the default, any restricted decision from such a peer is refused.
   Direct starts with the bypass on record `system:local` under either
   option, so `exclude_requester` cannot identify the person who started the
   run. Turn the bypass off for the restricted-gate check and proof fixtures.
3. **Requester attribution.** By default, every trigger is a system requester, and
   direct starts use the authenticated account. Attribute authenticated manual
   fires to their users to exclude the person who clicked Fire, at the cost of
   a split trigger policy. An attested end-user mapping for direct relay traffic
   would require a new trusted adapter contract and a separate review.
4. **Empty snapshot.** By default, leave the gate pending for the selected admin
   override or run cancellation. Fail the run immediately to surface an
   unstaffed gate earlier, at the cost of recovery on that approval. Reassigning
   a pending gate would require an audited transfer policy and a new API.
5. **Decision receipt.** By default, expose only the `decided_by` user ID on
   configured gates to preserve legacy JSON. User list and detail are
   admin-only, so non-admin approvers and Flow Designer sessions cannot
   look up another decider. Also returning a decision-time display username
   would give those readers a human-readable receipt through renames and
   deletions, and would disclose that username to all approval readers.
   Independently, expose the receipt on all approvals for a uniform shape
   and a literal reading of plan §6.1, with null on historical rows. That
   changes legacy response bytes and follows the additive precedent of
   `overdue_level` (017), `prev_hash` / `row_hash` (018), and `sync_mode` (009).
6. **Selectors without decision permission.** Reject such roles at graph
   validation and such named users when the directory is checked, with
   `role_cannot_decide` and `user_cannot_decide`. This catches broken
   selectors early, including in mixed lists, and requires correcting a
   named account's role or removing it. Alternatively allow them and filter
   at snapshot time, which accommodates a future role change but silently
   drops current selections and can leave a gate unstaffed. The proposed
   default rejects at validation and still filters at snapshot time for
   later changes. Limit the selector schema enum to `admin`, `operator` and
   `approver`. Require a known, active, decision-capable named user for
   active saves, explicit `/validate`, and draft/repair results. Allow
   unresolved names on ordinary draft saves and require resolution on
   pack import, with active users required for active entries. Deferring the
   explicit validate and AI name checks until activation would let authors
   validate against planned accounts and surface those failures later.
7. **Decision-check precedence and audit resource.** Check eligibility first
   after the restricted row is found, giving 403 and a denial audit before
   revealing state or choices. For an otherwise qualified out-of-set admin,
   first read the opt-in. A malformed or non-object override body returns
   400. Eligible callers' `reason` is ignored. Alternatively keep the
   current validation first, returning its 400 before any eligibility denial
   and exposing which state or choice check failed. The proposed default
   checks eligibility first for existing restricted approvals. Anchor both new audits to the
   approval ID, matching decision audits and distinguishing repeat gate
   visits. A run-level resource would simplify run-wide lookup but require
   an extra approval ID in details to identify the specific visit.
   The proposed default uses `approval` / `approval_id`.
8. **Approver decision UI.** Use flow-designer U1 or the API, leaving
   `approver` with read-only review in the embedded console. Expanding that
   console would require changing the plan's scope and maintaining a second
   decision UI. The proposed default uses U1 and the API, with no G1 edits
   to `atlas/static/`. Under question 1's explicit opt-in default, the
   unchanged embedded controls also cannot perform admin overrides.
