# ADR 0003 — Assign approvers to human gates

- **Status:** Proposed
- **Date:** 2026-11-30
- **Deciders:** Atlas owner, before G1 begins. G1 requires B1.

On acceptance, this ADR supersedes [plan §6.1](../plans/governance-proof-plan.md#61-g1--gate-approvers-adr-0003),
the [G1 DoD row](../plans/governance-proof-plan.md#5-definition-of-done-per-stage)
and the [Stage G1 prompt](../prompts/governance-proof-spin-prompts.md#stage-g1--gate-approvers-atlas-needs-adr-0003--accepted-run-after-b1)
where they differ.

## Context and forces

[GM-17](../specs/guarantee-matrix.md) records the absence of per-gate authorization.
A business reviewer needs to read the work and make a decision. Today the two roles
that can decide also run jobs and edit workflow definitions. An approval can stay
pending across a restart, a workflow edit or a directory change. The assignment,
decision authority and attribution need to survive those changes.

## Decision

### Separate review from execution

Add the `approver` role with exactly `read` and `approvals.decide`. Keep existing
role grants. An `approver` reviews in the embedded console and decides in
Flow Designer U1 or through the API. G1 makes no changes under `atlas/static/`.
The console's existing buttons can decide as an eligible admin or operator.
An out-of-set admin using those buttons receives `403 approval_not_eligible`.

### Resolve eligibility when the approval is inserted

A `human_gate` with `approvers` is restricted. Resolve the union of active
users named by exact username and active users with the selected Atlas roles.
Include only users with `approvals.decide`. Use the run's graph snapshot and
one consistent directory read. With `exclude_requester: true`, copy the
requesting account ID from `workflow_runs.created_by` to the approval's
private `excluded_requester_id` and remove it from the eligible set, even
when the selectors would not have included it. Store NULL when exclusion
is off or the requester is a system identity. If a pre-G1 run with
`workflow_runs.created_by` set to NULL reaches a gate configured with
`approvers` and `exclude_requester: true`, restrict the gate according to
its eligibility snapshot and exclude nobody. Persist the exclusion and
sorted, deduplicated eligible IDs together. A repeated insert for the same
`(run_id, approval_key)` returns the original snapshots. Each new gate visit
takes its own snapshots.

Pass `self.auth_identity` explicitly to the decision methods. For a restricted
approval re-check the account's active status and current decision permission,
then test the saved IDs. Selector membership is fixed for the visit. Renaming
preserves assignment. Downgrade that removes decision permission, disablement
or deletion blocks the account, and re-enabling the same eligible ID restores
access when it can decide again. Recycling a username cannot transfer a pending
assignment. `local` and `legacy` cannot decide restricted approvals, even with
override fields. Both retain today's legacy authorization, including policy
iteration approvals. Restricted checks and proof fixtures use the bypass off.

A real, active admin outside the set with current decision permission may
override with explicit JSON `override: true` and a valid, mandatory `reason`.
A requester excluded by the gate cannot override even as admin. Determine
this by comparing the authenticated account ID with the approval's stored
`excluded_requester_id`. Check eligibility after authentication, route RBAC
and lookup of an existing
restricted approval, before state or choice validation. Inspect the body at
this point only for an otherwise qualified out-of-set admin to establish
opt-in. Without an explicit boolean true the candidate is ineligible. With
opt-in, validate the mandatory reason before applying the existing state and
choice checks. Keep unknown-ID and legacy handling as today. Close the
connection on early rejection with an unread body.

### Record who requested the run and who decided the gate

Direct API starts use the authenticated Atlas user ID, including an authenticated
relay service account. ID-less direct starts use `system:local` or
`system:legacy`. Caller-free synchronous starts use `system:internal`.
Manual, webhook, scheduled and internal trigger starts all use
`system:trigger`, regardless of who fired or created the trigger. A held run
keeps its original requester on resume. G2 audit actors remain the actors of
the actual operations.

Record the creating account ID and its username at trigger creation, including
authenticated pack imports. Store SQL NULL for both fields for ID-less
`local`, `legacy` and other caller-free creation. Later trigger edits, account
renames and account deletion leave both values intact. Pass the trigger ID
and stored creator fields to the runner through a private start argument
and persist the receipt at the run insert before execution. Show the receipt
on new trigger-started runs only. The run requester is private and only its
account ID can be used for exclusion. No person is excluded on a trigger-started run.

For every decision, record `decided_by` and `decided_by_username` in the
guarded pending-to-terminal transaction. Take the username from the deciding
account at decision time, alongside the ID. For legacy gates preserve the
authenticated account's receipt if its row disappeared after authentication.
For `local` and `legacy` on legacy gates both fields are null. The synthetic
actor still appears in the existing audit. Cancellation leaves both fields null.

Append the existing decision audit and, for a successful override, append
`approval.admin_override` in the same transaction. Its details are
`{run_id, node_key, caller_user_id, decision, reason}`, with the trimmed reason.
Every eligibility refusal and every invalid override reason appends
`approval.decision_denied` with `{run_id, node_key, caller_user_id, decision}`,
where the ID can be null. For an invalid reason, add
`error: "invalid_override_reason"` and omit the submitted reason.
Commit each denial through the chained audit before returning the 403 or
400 so it survives rollback of the request. Apply no rate limit or deduplication.
The override and denial actions use `resource_type="approval"`
and `resource_id=approval_id`. Use `approved`, `rejected`, or `chosen` as the
attempted or committed outcome. Denial leaves approval and run state intact.

### Signal an empty snapshot immediately

An empty array means a restricted, unstaffed approval. Keep it pending for
an authorized override or run cancellation. For that first insert, commit
the approval and the node and run transitions to `waiting_for_human` together
with the usual `approval_created` event, one chained `approval.unstaffed` audit
(resource `approval`, keyed by approval ID) and one `approval_unstaffed` run
event. The two unstaffed records carry
`{approval_id, run_id, node_key, cause: "empty_eligible_set"}`. If a webhook
URL is configured at creation, insert one `approval_unstaffed` delivery row
and its creation audit in the same transaction. In the runner's approval
creation path, load the live definition by the run's workflow definition ID
and resolve the URL before the insert. Extract the precedence into a shared
helper in `atlas/workflows.py` used by this path and
`WorkflowTriggerService._approval_reminder_due`. The helper takes the live
definition and deployment default and prefers `policy.approval_webhook_url`
over `ATLAS_APPROVAL_WEBHOOK_URL`. `AtlasRuntime.__init__` supplies the same
configured default to both the runner and trigger service. Freeze the resolved
URL on the delivery row and reuse it on retry. The immediate alert needs
no overdue threshold and consumes no overdue level. With no URL at creation, the audit and
workflow event are the entire unstaffed notification. Adding a URL later
applies to future unstaffed approvals and to the existing reminder sweep.

Hand the committed delivery to the existing outbound dispatcher as soon as
the run is parked for human review. Keep network sends and retries out of the
runner lock and failure-isolated from the pending approval. Use a deterministic
ID `dlv_apr_{approval_id}_unstaffed`, distinct from overdue IDs. Startup
reconciliation drives pending records and manual retry uses the same ID and
stored payload. There is one logical alert per approval. A bounded HTTP
retry or a lost acknowledgement can repeat the POST with the same ID.
G1 also updates the `notify/` sidecar so a configured receiver can alert a
human. Recognize the event, deduplicate on delivery ID, compose an unstaffed
message and route through the level-1 reminder targets and fallback.
An un-updated receiver acknowledges the alert with HTTP 204 and drops it.
G1 includes `notify/check_notify.py` and the sidecar docs. Named-approver
routing remains outside G1.

## Findings from the code

- `atlas/db.py::ROLES` backs user validation and
  `atlas/admin.py::main` supplies the CLI role choices.
  `atlas/app.py::_required_permission` grants general GETs through `read`,
  covering approvals, workflow definitions, triggers, run detail and events,
  workers, jobs and outputs, workspaces, conversations, packs, and artifacts
  including downloads. An approver can read `/api/me` and log out. User and
  token administration, audit, usage and deliveries have separate permissions.
  Job submission, routing preview, run control, uploads, trigger fire, and
  workflow, pack, worker, workspace and conversation writes remain outside
  the new role's grants. Inbox filtering is independent of instance-wide reads.
- `atlas/app.py::AtlasHandler._dispatch` applies RBAC and sets the username
  audit actor. `AtlasHandler._is_authorized` creates `local` and `legacy`
  admin identities with `id=None`. `legacy` represents `ATLAS_API_TOKEN`.
  With `ATLAS_LOOPBACK_NO_AUTH` enabled
  (`atlas/config.py::Config.from_env`), the loopback return shadows even a valid
  bearer. The decision calls in `AtlasHandler._handle_api` currently pass no
  identity. The `WorkflowNotRunnable` typed handler is the pattern for handling
  `ApprovalNotEligible` before the generic `ValueError` handler.
- `atlas/app.py::AtlasHandler._handle_api` checks for a non-empty `choice`
  before calling the runner, while approve/reject skip body parsing.
  `AtlasHandler._read_json` maps no body to `{}` and rejects malformed or
  non-object JSON. `atlas/workflows.py::WorkflowRunner._pending_approval_context`
  checks pending and waiting-for-human state, and
  `atlas/db.py::Database.choose_approval` checks the choice and guards the
  update. `Database.decide_approval` and `Database.choose_approval` already
  key decision audits by approval ID. G1 moves the restricted eligibility
  check ahead of these validations and makes receipt and decision writes atomic.
- `atlas/static/app.js::renderRunApprovals` enables controls for admins and
  operators only. The `monApprovals` handler and `decideApproval` submit
  no body for approve/reject and only `choice` for choose. They therefore
  cannot opt in to an override. Flow Designer U1 supplies the review UI.
- `atlas/workflows.py::WorkflowRunner._execute_run` creates an attempt-keyed
  approval linked to a runtime node, then `_wait_for_human` parks the run and
  writes `approval_created`. The iteration pause has no runtime gate ID and
  keeps legacy eligibility. `atlas/db.py::Database.create_approval` makes the
  unique insert idempotent and today writes `approval.create` separately.
  Reuse the winning insert transaction for the unstaffed park, audit, events
  and optional ledger row. `Database.finalize_workflow_run` and `_cancel_pending_approvals`
  handle run cancellation separately from a gate decision.
- `atlas/app.py::AtlasHandler._handle_api` authenticates the direct start and
  manual/webhook fire. `atlas/workflows.py::WorkflowTriggerService.scheduler_tick`
  and `fire_internal` also call `fire_trigger`. That method starts the run
  before calling `atlas/db.py::Database.append_workflow_trigger_event` with
  `state="started"` and `run_id`, the current reverse link in
  `workflow_trigger_events.run_id`. Disabled, duplicate and failed fires
  have no started link. Trigger deletion cascades those event rows. Schedule
  input may contain `trigger_id`, and internal input may contain
  `_trigger_chain` or an upstream `run_id`. Other fire payloads supply their
  own input. `atlas/workflows.py::_audit_input_provenance` records optional
  caller-supplied `_meta.source`, and `Database.create_workflow_run` audits
  the definition ID. Neither establishes a trigger or a person's identity.
  `WorkflowRunner.start_workflow` and `_create_run` provide the trusted
  start-to-insert path independent of fire event timing, input or audit actor.
- `atlas/db.py::Database.create_workflow_trigger` currently stores no creator,
  while `update_workflow_trigger` already uses an explicit writable field
  list. The trigger POST in `atlas/app.py::AtlasHandler._handle_api` and
  `atlas/packs.py::import_pack` both use the writer. Pass authenticated
  identity separately through both. `atlas/packs.py::export_pack` builds
  portable trigger entries from an explicit field list. Preserve that list.
- `atlas/db.py::Database.get_user_by_username` is case-sensitive.
  `Database.update_user` can rename, downgrade or disable accounts.
  `delete_user` removes the row and cascades its tokens.
  `authenticate_api_token` joins the current active account. Restricted
  decisions also need a transaction-time check for changes after authentication.
  Future snapshots resolve names again, so a renamed account stops matching its
  old name, and a new account with that name can match future visits.
- `atlas/app.py::_validate_workflow_payload` serves create/update, explicit
  validation and AI validation. It needs the effective status for saves.
  `_validate_workflow_draft`, `_attempt_workflow_draft` and `_repair_workflow`
  use local validation and existing correction paths. In
  `atlas/packs.py::validate_pack`, `_validate_pack_references` and
  `import_pack`, shape and directory preflight run before writes, and omitted
  status imports as active. `atlas/db.py::ROLES` includes viewer and auditor,
  but `atlas/app.py::ROLE_PERMISSIONS` gives neither decision permission.
  `_builder_context` currently lists worker roles and tags. Add the selector
  shape and separate Atlas deciding roles, prefer role selectors in AI drafts
  and use usernames only when explicitly supplied. Keep the directory out of
  worker prompts.
- `atlas/app.py::AtlasHandler._handle_api` and
  `atlas/db.py::Database.list_approvals` already support `limit`, `state`
  and `run_id` and sort newest first. Filter eligibility before the limit and
  preserve explicit blanks for the new query key only. Raw `SELECT *` readers
  for approvals, runs and triggers feed public responses. Use public
  projection for internal fields. Migrations
  `_migration_017_approval_sla`, `_migration_018_audit_chain` and
  `_migration_009_worker_sync_mode` added public row fields even for older
  records. The two receipt fields follow that precedent. Non-admins cannot
  resolve other account IDs through `atlas/app.py::_required_permission` on
  user list/detail, so the decision-time username belongs in the receipt.
- `atlas/workflows.py::WorkflowTriggerService._approval_reminder_due` resolves
  the live reminder URL. `sweep_overdue_approvals` claims a threshold with
  `atlas/db.py::Database.claim_approval_overdue_level` and calls
  `atlas/outbound.py::OutboundService.deliver_approval_overdue`. That method
  uses `Database.claim_delivery` and `_insert_delivery` for a deterministic
  approval/level ID and a stored event body. `OutboundService._drive_owned`
  serializes attempts, `_attempt` rechecks the allowlist and signs the body
  over raw bytes, and `reconcile` drives pending rows. Reuse those paths for
  the separate event. In the completion-delivery reconciliation gap,
  `Database.runs_missing_webhook_delivery` joins any delivery for a run, so
  an existing reminder masks a completion delivery lost before insertion.
  B1 closes this gap before G1. G1 must still assert that an unstaffed alert row
  cannot mask a missing completion delivery.
- `scripts/check_docs.py::check_approval_overdue_contract` pins the v1
  declaration in both API references, OpenAPI webhooks and
  [input-adapter contract §7.1](../specs/input-adapter-contract.md#71-body-discrimination).
  `notify/notify.py::Handler.do_POST` verifies the signature and answers
  204 before calling `Notifier.handle`. Today `Notifier.handle` logs and
  ignores unknown event names before `Store.claim`. Updated receivers
  recognize the alert, deduplicate on delivery ID, and use
  `targets_for(config, node_key, 1)` and its existing fallback. Compose an
  unstaffed message with the gate and run IDs and recovery context, without an
  overdue age or threshold. Existing receivers acknowledge and ignore the new
  event, so a delivered ledger row records receipt by the sidecar only.
  The existing retry endpoint can resend the same alert after upgrade. The
  updated sidecar retains its current per-channel outcome and dedup behavior,
  including when a channel fails after the receiver has acknowledged the POST.
- `atlas/workflows.py::WorkflowRunner._prepare_worker_node_payload` passes the
  run object into `render_prompt` or `_manager_prompt`. Strip the new provenance
  fields from that run context as well as keeping them out of business input.

## API and schema

- Extend the user role enum to `admin | operator | viewer | auditor | approver`
  on user creates/updates and responses and in pack `roles[]`.
  `python3 -m atlas.admin create-user USERNAME --role approver` uses the existing
  flag and keeps `viewer` as the default.
- Add optional, non-null `approvers` under
  `workflow-definition.schema.json::$defs.humanGateNode.properties`.
  Set `additionalProperties: false`. `users` and `roles` are unique-item
  arrays evaluated as empty when omitted. Usernames are non-empty, trimmed
  strings matched case-sensitively. Only `admin | operator | approver` are in the
  `roles` item enum. `exclude_requester` is a boolean defaulting to false.
  Require at least one non-empty array via `anyOf`. Omit the object for a
  legacy gate. Runtime validation applies the same shape and checks deciding
  permission for every role and every resolved named user, including mixed
  lists. A known non-deciding role gets `role_cannot_decide`, an unknown role
  gets `invalid_shape`, and a resolved non-decider gets `user_cannot_decide`.
- Validate names as known and active on all saves whose resulting status is
  active, including status-only updates, on explicit `/validate`, and on AI
  draft/repair results including the local repair success path. Ordinary
  draft saves may keep unresolved or inactive names while enforcing shape and
  the decision-permission checks for resolved users. Pack preflight requires
  all names to resolve and requires active accounts for active entries,
  including omitted pack status. Return HTTP 400
  `{error:"invalid_gate_approvers", node_key, reason}`, where `reason` is
  `invalid_shape | unknown_user | inactive_user | role_cannot_decide | user_cannot_decide`.
  Preserve the typed error through pack preflight and on final draft/repair
  validation failure. Keep existing AI correction paths and pack schema v1
  and signing.
- Add optional `eligible=me` to `GET /api/approvals`. Intersect existing
  `state` and `run_id` filters before sorting and limiting. Omitted `state`
  retains all states. Include restricted rows for saved members with current
  decision permission and legacy rows for anyone with that permission, including
  ID-less admins. Override authority alone does not qualify. Empty, repeated
  or unsupported values return HTTP 400 `{error:"invalid_eligible_filter"}`.
- Preserve approve (202), reject (200) and choose (202) at
  `POST /api/approvals/{approval_id}/{action}`, each returning `{approval, run}`.
  Choose still requires a non-empty string `choice`. The otherwise qualified
  out-of-set admin must send a JSON object with the boolean `override: true`.
  An absent, malformed or non-object body supplies no opt-in, as does a
  missing or non-true value. Each returns the audited 403. On an override
  require a JSON string `reason` trimmed with Python `str.strip()`,
  of 1–500 Unicode code points after
  trimming and encodable as UTF-8. Missing, null, non-string, blank, overlong
  or invalid Unicode reasons return HTTP 400 `{error:"invalid_override_reason"}`
  and write the denial audit.
  Use the trimmed value only in the override audit. Eligible restricted and
  legacy callers ignore these fields,
  and their approve/reject routes continue to ignore the body. Return
  `403 {"error":"approval_not_eligible"}` for an eligibility denial without
  exposing state, choice or membership details. Existing authentication,
  outer RBAC, unknown-ID and legacy decision errors retain their contracts.
- Add the always-present, nullable strings `decided_by` and
  `decided_by_username` to every public Approval, including historical,
  legacy, policy and pending rows, in the list, run detail and decision
  responses. Keep the authored gate `reason` and existing decision fields.
  Keep `eligible_user_ids`, `excluded_requester_id` and the run requester private.
- Add read-only `created_by: string | null` and
  `created_by_username: string | null` to every public WorkflowTrigger
  (list, create, get, update, fire results and pack-import result trigger
  objects). Keep creator fields out of trigger inputs and pack exports.
  On every public WorkflowRun representation of a trigger-started run with
  recorded provenance, add
  `trigger: {id: string, created_by: string | null, created_by_username: string | null}`.
  This covers run list/detail, nested fire results and run-control and
  decision responses. Omit `trigger` on direct runs and old runs without
  stored provenance. The read permission, including an `approver`'s,
  permits seeing these fields. Project only the documented fields. Store the
  attribution outside run input so it does not enter schemas for business
  input, interpolation, worker payloads or completion webhooks.
- Add an OpenAPI webhook and a named `ApprovalUnstaffedEvent` schema for
  `event: "approval_unstaffed"` (its own contract v1). The signed JSON
  contains `event`, `delivery_id`, `signed_at`,
  `cause: "empty_eligible_set"`,
  `approval: {id, label, reason, created_at}` and
  `run: {id, node_key, workflow_definition_id, workflow_name}`.
  Label and reason are the authored gate text already sent on reminders.
  Include no credentials, eligibility IDs, user data, override rationale,
  recipient details, run input, artifacts or callback URL. Reuse the
  `X-Atlas-Signature` HMAC, outbound allowlist, pinned target resolution
  and retry rules from `approval_overdue`. The existing delivery API exposes
  the new ledger rows and describes their payload with the additional event
  schema. The existing approval-webhook test continues to send its
  `approval_overdue` probe.

## Migration and compatibility

Append **019** after `atlas/db.py::_migration_018_audit_chain`. G4 uses **020**
and parked G3 reserves **021**. Add nullable
`approvals.eligible_user_ids TEXT` (JSON array of user IDs),
`approvals.excluded_requester_id TEXT`,
`approvals.decided_by TEXT`, `approvals.decided_by_username TEXT`,
`workflow_runs.created_by TEXT` (account ID or system attribution),
`workflow_runs.trigger_id TEXT`, `workflow_runs.trigger_created_by TEXT`,
`workflow_runs.trigger_created_by_username TEXT`, and
`workflow_triggers.created_by TEXT` and `workflow_triggers.created_by_username TEXT`.
These historical values have no foreign keys to live accounts or triggers.
Existing rows start NULL. Leave historical runs without a trigger receipt,
even where a surviving `started` event links the run to a trigger.
Do not infer user IDs from audit actor names or input.
Null eligibility retains the legacy rule. The unstaffed alert uses the existing
delivery ledger's payload column, workflow events and chained audit.

Existing endpoints, request shapes, success statuses, envelopes and paging
retain today's contracts. Legacy approval authorization and the existing
serialized fields and error bodies stay byte-for-byte as today, apart from
existing dynamic values. Legacy and historical Approval objects gain the two
receipt fields, and WorkflowTrigger objects gain both creator fields, even
when null. Standalone run objects without trigger provenance, existing trigger
events, pack export documents for unchanged inputs, run-completion bodies
and the `approval_overdue` v1 envelope and signing bytes stay as today.
Existing run-control and policy-only approval behavior is preserved.

## Alternatives considered

- **Implicit admin override, optional reason, or override by the excluded requester.**
  Require explicit opt-in and an audit reason from an admin who is eligible to override.
  Requester exclusion applies to admins too.
- **Re-resolve eligibility at decision time.** Snapshot selector membership per visit
  so assignment survives directory edits and restarts. Recheck current permission and account status.
- **Attribute a manual trigger fire to the caller.** Use `system:trigger` consistently
  for trigger starts and retain the caller on the existing audit entries.
- **Fail or auto-decide on an empty eligible set.** Keep the gate pending and signal
  that it is unstaffed so an authorized admin can override or an authorized caller can cancel the run.
- **Record `decided_by` only on restricted gates.** Record the ID and username on decisions
  for legacy gates too, using nullable fields when account attribution is unavailable.
- **Silently drop selectors that cannot decide.** Reject them with typed validation
  errors so authors can correct their configuration.
- **Add decision controls to the embedded console.** Keep its existing controls and put
  the new approver and override controls in flow-designer.

## Threat-model delta and scope

Trust Atlas account IDs, current account status and permission, internal
requester attribution, and the stored eligibility snapshot. Exclusion applies
to the identified requesting account. It does not attest the person behind a
relay or shared credential, a trigger creator, the author, or a separate admin.
Decision audits distinguish member decisions, explicit overrides and eligibility
refusals. G2's limits on unanchored history still apply. The owner **accepted
the risk** on 2026-12-01 that an authenticated, identified caller can grow the audit log
with repeated denied attempts. Record every denial because attempts to act
without authority are evidence. Treat valid override reasons as non-secret
operator-supplied audit text. Instance-wide readers see the trigger creator's
creation-time identity. The identity of the last editor of the trigger's
configuration is outside the receipt's scope. Reviewers have no visibility
into the run requester. Authors with validation access can learn whether a
named account exists.

The unstaffed signal uses the already configured signed outbound channel.
Treat it as an operator notification at that destination, subject to the
existing receiver trust and allowlist. Its ledger proves delivery attempts
and receiver acknowledgement. Threshold reminders remain the only timed
approval behavior. Gate expiry, automatic decisions, artifact read ACLs,
independent proof of a person's identity, per-tool approval, and reminder
routing to named approvers remain outside G1.

## Consequences

- Reviewers gain durable assignments and instance-wide reads without job
  execution or workflow management privileges. Flow Designer U1 or the API
  is required to decide as an approver or explicitly override as an admin.
- An excluded requester cannot release their own restricted gate. A snapshot
  can be empty after directory changes or requester exclusion. Atlas alerts
  on creation and leaves the decision or cancellation to another authorized
  actor. Later account changes can also leave a staffed snapshot unusable.
- Non-admin readers can display decision-time usernames and see who created
  a trigger without access to user administration. Trigger creators are never
  treated as requesters solely by creating the trigger.
- Existing receivers can keep processing reminders. Operators need the updated
  sidecar to turn the new event into a human notification. Active validation
  surfaces broken selectors while draft saves can accommodate planned accounts.

## Enforcement and guarantee matrix

Add `scripts/check_gate_approvers.py` to the compile and run lists in
`scripts/gate.sh`. Use a temporary DB, ephemeral Atlas and webhook ports,
a mock worker, and real account bearers. Set `ATLAS_LOOPBACK_NO_AUTH=0` in
restricted checks and proof fixtures. Use a separate bypass-on negative probe
for bearer shadowing, denied restricted access and direct-start attribution.

| Case | Mutation the check must catch |
| --- | --- |
| Approve, reject and choose as eligible members, and deny out-of-set operators on all three routes. Exercise rename, downgrade, disable/re-enable, delete, recycled username, restart, duplicate insert and a fresh gate visit. | Remove the guard independently in each method, re-resolve live graph/selector roles, use username as identity, or recreate either snapshot on a repeated insert. |
| For each decision route, verify a real out-of-set admin needs boolean opt-in and a valid trimmed reason. Check audited 403s for malformed and non-object bodies, audited 400s for each invalid reason class, eligible ignored fields and the atomic approval-keyed override audit. Repeat identical 403 and 400 attempts and count every chained denial. Assert rejected reason text is absent from audit. | Permit implicit/truthy opt-in, check the general body before eligibility, accept a bad reason, retain untrimmed text, omit/deduplicate either denial audit, log invalid reason text, or mis-key or split the override audit. |
| With exclusion on, deny an admin requester with valid opt-in and reason even if the selectors never matched that account. Repeat after a live graph edit that disables exclusion, restart and a repeated approval insert. Verify an otherwise qualified non-requesting admin can override and test exclusion off. | Omit the excluded ID, store it only for eligible selectors, recompute exclusion from the live definition, look only at eligible IDs, or allow the excluded requester's override. |
| Refuse `local` and `legacy` even with opt-in and reason. Preserve both legacy decisions and the audit actors. Exercise bypass shadowing and real bearers with the bypass off. | Authorize each ID-less identity on a restricted gate independently, or change the legacy gate's auth/body handling. |
| Verify authenticated, ID-less, held and synchronous direct starts and all trigger ingress paths. Forge requester and creator inputs. Check both public creator fields and the run receipt as an approver after trigger edits, account rename/deletion, pack import/export and ignored fires. A pre-G1 run with a surviving started event still has no receipt. | Trust request provenance, use the firing or creating user for exclusion, omit an ingress stamp or public creator field, overwrite the creator, backfill old runs, resolve names from the live directory or leak attribution into packs or worker input. |
| Empty snapshot commits one approval-keyed audit, run event and immediate signed alert without reminder thresholds. Test live URL precedence against a different run snapshot URL, deployment default, absent and blocked URLs, dedup across insert/restart/retry, coexistence with overdue reminders and override/cancel recovery. Using B1's reconcile path, assert a terminal run with an unstaffed delivery and no completion row gets exactly one completion delivery, including across repeated reconcile. | Auto-decide, wait for a threshold, use the snapshot URL, bypass outbound checks, drop evidence, split the ledger insert, duplicate IDs, consume an overdue level or let the new event mask completion recovery. |
| In `notify/check_notify.py`, check signed recognition, durable delivery-ID dedup, unstaffed message content and level-1 routing/fallback. Verify the old receiver's 204-and-drop behavior and preserve the existing reminder cases. | Drop recognition, dedup, distinct message composition or reminder-equivalent routing. |
| Assert both receipt fields on every public Approval path, on all outcomes and on historical, pending, cancelled and ID-less rows. Verify a later rename/delete does not change them, and compare existing bytes after removing only the documented additions. | Omit either field on any path, serialize it only on restricted rows, use a live username lookup, backfill a historical value, or split the guarded decision and receipt writes. |
| Check all five selector reasons, draft save with unresolved names, disallowed roles/users in mixed lists, active saves/activation, stored-draft validation, pack preflight, builder shape and local and AI repair. Check the restricted schema enum. | Skip the role or named user permission check separately, broaden the enum, or bypass each directory-validation entry point. |
| Deny before state/choice for terminal restricted approvals and malformed or invalid choices from callers ineligible without body inspection. With explicit opt-in, verify invalid reason wins over a competing state or choice error. Verify approval-keyed denial audits survive the 403, outer RBAC behavior and legacy/unknown-ID precedence. | Check state or choice before restricted eligibility or override rationale, drop or mis-key the chained denial audit, or roll it back with the error. |
| As an approver read across the documented scope and decide through the API. Deny unrelated writes and admin reads. Verify the console control predicate stays read-only for the role and out-of-set admin console requests fail. Verify eligible inbox pagination and query validation. | Broaden approver grants or enable console decision controls for the role, make console requests implicit overrides, leak internal IDs, or limit before filtering. |

Restore each mutation and confirm a green gate. On G1 delivery, narrow GM-17
to configured gate snapshots, current decision permission and the explicit,
reasoned override with requester exclusion, then move the scoped claim from
`not-guaranteed` to `enforced-atlas`. GM-06 and GM-07 retain their levels
with the new RBAC and audit evidence. GM-08 retains its integrity scope.
GM-16 and GM-19 remain `not-guaranteed`. Update OpenAPI, both API references,
both concepts and visual-builder specs, the workflow schema and threat model.
Document the additional contract alongside `approval_overdue` v1 in
input-adapter contract §7.1 and `notify/README.md`, and extend docs checks
while preserving the existing v1 markers and EN/TH heading parity. Keep
identically ordered GM citations in both status docs.

## Revisit trigger

Reopen when a deployment needs to reassign a pending approval, attest a
person on trigger or relay starts, narrow reviewer reads, route alerts to
individual approvers, or guarantee notification beyond receiver acknowledgement.

## Owner decisions (2026-12-01)

| Former question | Chosen option | Consequence |
| --- | --- | --- |
| 1. Admin override | Explicit boolean opt-in and mandatory reason, unavailable to the excluded requester. | Every successful exception records why, and ordinary console requests cannot override. |
| 2. ID-less admins | Refuse restricted decisions by `local` and `legacy`. | Legacy behavior remains available, and restricted fixtures use real accounts with bypass off. |
| 3. Requester attribution | Attribute direct starts to the account and all trigger starts to the system, with a separate trigger-creator receipt. | A reader can identify the trigger's creator without changing requester exclusion. |
| 4. Empty snapshot | Keep the gate pending, record audit and run events, and send one logical alert over the configured approval webhook. Update `notify/` and its docs to turn the alert into a human notification. | An authorized override or cancellation can resolve the wait. An un-updated receiver acknowledges and drops the alert. |
| 5. Decision receipt | Return the deciding ID and decision-time username on every Approval. | Non-admin clients can display names and historical rows have null receipts. |
| 6. Selectors without decision permission | Reject with `role_cannot_decide` or `user_cannot_decide`, and limit the role enum. | A non-deciding selector fails validation even alongside a valid selector. |
| 7. Decision precedence and audit resource | Eligibility first for an existing restricted row. Audit every 403 eligibility refusal and 400 invalid override reason by approval ID. | Repeated denied attempts remain evidence, with unbounded audit growth accepted. |
| 8. Approver decision UI | Flow Designer U1 or the API. | The embedded console remains read-only for approvers and G1 leaves its files untouched. |
| 9. Trigger-creator display | Store the creator username at trigger creation and expose it with the stored ID. | Later account renames and deletion preserve the display on triggers and run receipts. |
| 10. Historical trigger-run linkage | Write the trigger receipt for new runs only. | Historical runs remain as stored. |

## Remaining questions

None.
