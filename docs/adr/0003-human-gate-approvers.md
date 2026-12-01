# ADR 0003 — Assign approvers to human gates

- **Status:** Accepted (2026-12-01)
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
role grants. An `approver` can review in the embedded console. Decisions are
API-only for this role until [Flow Designer U1](../plans/governance-proof-plan.md#5-definition-of-done-per-stage)
adds support in its login and identity guards, role labels and decision UI.
G1 makes no changes under `atlas/static/`.
The console's existing buttons can decide as an eligible admin or operator.
An out-of-set admin using those buttons receives `403 approval_not_eligible`.

### Authenticate a bearer before the loopback bypass

Keep the `ATLAS_LOOPBACK_NO_AUTH` development bypass required by AGENTS.md.
After clearing the request identity, `AtlasHandler._is_authorized` checks
a presented bearer against the configured `ATLAS_API_TOKEN` before the
account database. Under N1, on bypass-enabled loopback it returns `local`
only when `Authorization` is absent. Any present header that does not
authenticate is refused. This includes a well-formed non-Bearer scheme
such as Basic, an empty value, and duplicate `Authorization` headers.
Refuse duplicates even when one value carries a valid bearer. With the bypass off,
duplicate-header handling stays as it is today.

The bypass applies only when the flag is on and the socket peer is `127.0.0.1`
or `::1`. Distinguish an absent `Authorization` header from a present empty
one before applying the existing case-sensitive `Bearer ` prefix rule. A
matching legacy token authenticates as `legacy` (ID-less admin), and a database
match authenticates as the active account with its current role. Missing bearer
text in a present header, a malformed header, an unknown, expired or revoked
token, and a token for a disabled or deleted account all fail authorization
on bypass-enabled loopback. `_dispatch` returns the existing HTTP 401.
Successful authentication goes through normal route RBAC, including a 403
for a viewer's write. RBAC refusal never falls back to the bypass.

Keep the query-token behavior in `atlas/app.py::AtlasHandler._is_authorized`.
On bypass-enabled loopback, a headerless request uses `local` even on
`GET /api/jobs/{job_id}/events` with `?token=` present. The query value is
ignored. A present header that fails authentication receives 401 even with
a valid query token. When the bypass does not apply, a non-empty header bearer
takes precedence. Only if that bearer is absent or empty does the handler
look for the first value of `token` returned by `parse_qs` on an actual `GET`
whose parsed path ends in `/events`. The legacy-token and account-token checks
then apply as usual. A bad non-empty header bearer blocks query fallback.

**D2 — uncomparable credentials.** In the shared authorization helper,
reject a bearer or selected query token that cannot be compared with the
configured legacy token, including a non-ASCII token that would raise
`TypeError`. Use the existing HTTP 401 `{"error":"unauthorized"}` in every
bypass mode. This is the owner-approved exception to byte-for-byte
bypass-off authentication responses. Query selection still follows the
rules above, so a headerless bypassed request still ignores `?token=`.

Account bearer verification now performs the usual token lifecycle work on
loopback, too. Success updates `last_used_at` even if route RBAC later denies
the request. `/api/me` returns session metadata for an authenticated session,
and logout revokes the authenticated token and audits the account. The first
expiry check of an unrevoked token for an active account records revocation
and the normal expiry audit. Headerless loopback access uses the existing
`local` response without session metadata.

### Resolve eligibility when the approval is inserted

A `human_gate` with `approvers` is restricted. In
`WorkflowRunner._execute_run`'s human-gate branch, check for key presence
in the run's graph snapshot and apply the structural portion of the shared
G1 selector validator before inserting the approval. Under N2, only
`invalid_shape` (including explicit null or an unknown role) and
`role_cannot_decide` (a known role without `approvals.decide`) force
restricted `[]` with a structural diagnostic, even if another selector
would match. If the value is structurally invalid, still honor a literal
`exclude_requester: true` in an object with another invalid field.

Under D1, resolve structurally valid selectors from one consistent directory
read. Take the union of named users who exist, are active and hold
`approvals.decide`, and active users whose role is selected in `roles` and
grants `approvals.decide`. An unknown, renamed, deleted, disabled or
non-deciding named account simply stops matching. Other eligible accounts
can still decide. A structurally valid gate is unstaffed only if nothing
resolves or requester exclusion removes the last match. Directory errors
`unknown_user`, `inactive_user` and `user_cannot_decide` belong to the
definition, activation, pack and AI validation rules below.
With `exclude_requester: true`, copy the
requesting account ID from `workflow_runs.created_by` to the approval's
private `excluded_requester_id` and remove it from the eligible set, even
when the selectors would not have included it. Store NULL when exclusion
is off or the requester is a system identity. If a pre-G1 run with
`workflow_runs.created_by` set to NULL reaches a gate configured with
`approvers` and `exclude_requester: true`, restrict the gate according to
its eligibility snapshot and exclude nobody. Persist the exclusion and
sorted, deduplicated eligible IDs together. A repeated insert for the same
`(run_id, approval_key)` returns the original snapshots. Each new gate visit
takes its own snapshots. The runner's existing graph checks at start and
execution must let a stored graph with structurally invalid selectors reach
the restricted unstaffed path.

Pass `self.auth_identity` explicitly to the decision methods. For a restricted
approval re-check the account's active status and current decision permission,
then test the saved IDs. Selector membership is fixed for the visit. Renaming
preserves assignment. Downgrade that removes decision permission, disablement
or deletion blocks the account, and re-enabling the same eligible ID restores
access when it can decide again. Recycling a username cannot transfer a pending
assignment. `local` and `legacy` cannot decide restricted approvals, even with
override fields. Both retain today's legacy authorization, including policy
iteration approvals. A signed-in user with a valid bearer over loopback uses
their account and can decide a restricted gate in development or demo when
eligible. Exercise restricted gates with the bypass on and off.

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

Direct API starts use the authenticated Atlas user ID, including a signed-in
user over loopback or an authenticated relay service account. ID-less direct
starts use `system:local` or `system:legacy`. Caller-free synchronous starts
use `system:internal`.
Manual, webhook, scheduled and internal trigger starts all use
`system:trigger`, regardless of who fired or created the trigger. A held run
keeps its original requester on resume. G2 audit actors remain the actors of
the actual operations.

> **Amended by [ADR 0004](0004-gate-required-workers.md#use-the-firing-account-as-the-requester-of-an-api-trigger-fire)
> (owner decision 12, 2026-12-01).** A run started through
> `POST /api/workflow-triggers/{trigger_id}/fire` uses the firing identity as its
> requester, under the direct-start rule above. Only scheduler ticks and internal
> event fires keep `system:trigger`. The creator receipt is unchanged and is never
> used for exclusion. This supersedes the trigger sentences in this section, the
> rejected alternative "Attribute a manual trigger fire to the caller", and the
> "use the firing … user for exclusion" mutation in the check table.

Record the creating account ID and its username at trigger creation, including
authenticated pack imports. Store SQL NULL for both fields for ID-less
`local`, `legacy` and other caller-free creation. Later trigger edits, account
renames and account deletion leave both values intact. Pass the trigger ID
and stored creator fields to the runner through a private start argument
and persist the receipt at the run insert before execution. Show the receipt
on new trigger-started runs only. The run requester is private and only its
account ID can be used for exclusion. No person is excluded on a trigger-started run.

For every decision, record `decided_by`, `decided_by_username` and
`decided_via` in the guarded pending-to-terminal transaction. Use
`eligible` for a saved eligible member, `admin_override` for an explicit
out-of-set override, and `legacy` for an approval with NULL eligibility.
That includes gates without selectors, policy iteration approvals and
pre-G1 approvals decided after migration. Take the username from the deciding
account at decision time, alongside the ID. For legacy gates preserve the
authenticated account's receipt if its row disappeared after authentication.
For `local` and `legacy` on legacy approvals the ID and username are null.
The synthetic actor still appears in the existing audit, and the method is `legacy`.
Cancellation leaves all three fields null.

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
event. The audit and run event carry
`{approval_id, run_id, node_key, cause, reason}`. For valid selectors with
no matches after filtering and exclusion, use `cause: "empty_eligible_set"`
and `reason: null`. For structurally invalid stored selectors use
`cause: "invalid_gate_approvers"` and `reason: "invalid_shape"` or
`reason: "role_cannot_decide"`. The delivery payload uses the same cause
and reason.
When the outbound service is available and a webhook URL is configured,
insert one `approval_unstaffed` delivery row with a non-NULL event payload
and its creation audit in the same transaction. In the runner's approval
creation path, load the live definition by the run's workflow definition ID
and resolve the URL before the insert. Extract the precedence into a shared
helper in `atlas/workflows.py` used by this path and
`WorkflowTriggerService._approval_reminder_due`. The helper takes the live
definition and deployment default and prefers `policy.approval_webhook_url`
over `ATLAS_APPROVAL_WEBHOOK_URL`. `AtlasRuntime.__init__` supplies the same
configured default to both the runner and trigger service. Freeze the resolved
URL on the delivery row and reuse it on retry. The immediate alert needs
no overdue threshold and consumes no overdue level. For an allowlist-blocked
URL, create the row and let the existing outbound attempt path record it as
`blocked` in the delivery ledger, as for `approval_overdue`. With no URL at
creation or with `outbound_service is None`, write only the unstaffed audit
row and workflow event for this notification. Adding a URL later applies
to future unstaffed approvals and to the existing reminder sweep.

Keep the gate-without-`approvers` creation and park path byte-for-byte as
today, including its separate writes. A staffed restricted gate also uses
the ordinary park sequence. Unifying that sequence and the atomic unstaffed
park is outside G1 and tracked in [backlog L5](../specs/backlog.md).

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
  Today the loopback return precedes both header parsing and query lookup.
  Outside the bypass, `_is_authorized` uses the first parsed query `token`
  only for `GET` paths ending in `/events` without a non-empty header bearer.
  The jobs event-stream route uses that fallback. `_dispatch` already returns
  401 with `{"error":"unauthorized"}` when `_is_authorized` returns false.
  When the bypass is off and `ATLAS_API_TOKEN` is configured, a non-ASCII
  bearer or selected event-stream query token raises `TypeError` in
  `hmac.compare_digest`. The generic `_dispatch` handler currently returns
  HTTP 500 with the exception text in the `error` field.
  `atlas/config.py::Config.from_env` defaults the bypass off, while
  `.env.example` enables it. `atlas/db.py::Database.authenticate_api_token`
  currently skips revoked tokens and inactive accounts, marks a first observed
  expiry as revoked with a lifecycle audit, and updates `last_used_at` on
  success. The `/api/me` and logout branches of `AtlasHandler._handle_api`
  depend on the resulting session metadata and token ID. The decision calls
  in `_handle_api` currently pass no identity. The `WorkflowNotRunnable`
  typed handler is the pattern for handling `ApprovalNotEligible` before the
  generic `ValueError` handler.
- `atlas/static/app.js::api` attaches the bearer in `localStorage`, and
  `loadAll` takes the displayed identity from `/api/me`. Today a stale bearer
  over bypassed loopback returns 200 as `local`, so the console keeps it and
  presents admin. With G1, `api` receives 401, removes `atlasApiToken` from
  `localStorage`, and calls `showLogin`, which clears the displayed identity
  and asks the user to sign in again. Both polling intervals skip their work
  while the overlay is visible. On reload, `loadAll` requests `/api/me`
  without the cleared token and hides the overlay when it gets `local`.
  `signOut` opens the login form even for `local`. The usage, audit and
  artifact downloads and `openJobStream` use their own bearer fetches.
- `poc/try_ai_draft.py` sends a bearer when `--token` or `ATLAS_API_TOKEN`
  supplies one. `poc/permit_web/app.py`, `poc/permit_web/setup.py`,
  `poc/booth_demo/app.py` and `poc/booth_demo/setup.py` send a bearer when
  `ATLAS_TOKEN` is set. A stale
  bearer in any of those clients currently goes through as `local` on
  bypass-enabled loopback.
- Flow Designer's local setup in `../flow-designer/docs/guides/web-user-guide-en.md`
  uses a loopback Atlas origin and a signed-in browser session.
  `../flow-designer/src/lib/atlas-api.server.ts::atlasRequest`
  forwards the session bearer and maps Atlas's 401 to `unauthorized`. On a
  stale session with G1, `auth.server.ts::currentIdentity` clears the sealed
  session on that result from `atlasGetMeResponse`, and the protected layout
  in `routes/_app.tsx` redirects to `/auth` for sign-in. The shared read and
  mutation wrappers also clear the session on `unauthorized`, and
  `components/atlas/states.tsx::AtlasErrorState` sends the user to `/auth`
  when it renders that error. Private calls require a session bearer through
  `auth.server.ts::requireAtlasToken`.
- `../flow-designer/src/lib/atlas-types.ts::ATLAS_ROLES` lists four roles.
  `isAtlasRole` and `isAtlasUser` reject `approver`. In
  `atlas-api.server.ts`, both `atlasLogin` and `atlasGetMeResponse` pass
  through `hasUser` and fail the response shape check for this role.
  `atlas-mappers.ts::ROLE_LABELS` uses the same four-role type.
- No existing check sends an Atlas bearer to a bypass-on loopback fixture.
  The bypass-on fixtures are in `scripts/check_headless.py`,
  `check_input_adapter.py`, `check_job_artifacts.py`, `check_outbound.py`,
  `check_workflow_api.py`, `check_workflow_interface.py`,
  `check_workflow_status.py` and `check_workflows.py`. Their Atlas requests
  are headerless with respect to auth. `check_auth.py`, `check_guarantees.py`,
  `check_audit_chain.py`, `check_usage.py` and `check_observability.py` use
  real Atlas bearers with the bypass off. Worker bearers and per-job callback
  credentials exercise separate paths. Preserve all existing assertions.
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
  writes `approval_created` in separate writes. The iteration pause has no
  runtime gate ID and keeps legacy eligibility. `atlas/db.py::Database.create_approval` makes the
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
  Future snapshots resolve names again. A renamed account stops matching its
  old name, and a disabled account stops matching either selector type.
  G1 uses any remaining active deciders from the name/role union.
- The published `workflow-definition.schema.json::$defs.humanGateNode`
  already closes the node with `additionalProperties: false`.
  `atlas/workflows.py::validate_workflow_graph` checks `choices` in its
  human-gate branch and has no node key allowlist. A pre-G1 stored definition
  or run snapshot can therefore carry an unchecked `approvers` value.
  `WorkflowRunner.start_workflow`, `run_graph` and `_execute_run` call that
  shared graph validator. G1 must preserve the route to approval creation
  for stored graphs and apply the new validation there without rejecting
  other node keys that the runtime accepts today.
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
  records. The three decision receipt fields follow that precedent. Non-admins
  cannot resolve other account IDs through `atlas/app.py::_required_permission` on
  user list/detail, so the decision-time username belongs in the receipt.
- `atlas/workflows.py::WorkflowTriggerService._approval_reminder_due` resolves
  the live reminder URL. `sweep_overdue_approvals` claims a threshold with
  `atlas/db.py::Database.claim_approval_overdue_level` and calls
  `atlas/outbound.py::OutboundService.deliver_approval_overdue`. That method
  uses `Database.claim_delivery` and `_insert_delivery` for a deterministic
  approval/level ID and a stored event body. `OutboundService._drive_owned`
  serializes attempts. `_attempt` checks the allowlist after the row exists
  and calls `_block` to persist the blocked outcome and audit. It signs the
  allowed body over raw bytes. The sweep skips delivery when the service
  is absent, and `_approval_reminder_due` returns no reminder without a URL.
  Reuse these delivery paths for the separate event.
- As of B1 (`0ab2dc6`), `atlas/db.py::Database.runs_missing_webhook_delivery`
  scans succeeded and failed runs requesting a completion webhook and matches
  existing completion rows with `d.payload IS NULL`.
  `atlas/outbound.py::OutboundService.reconcile` first drives pending rows
  and then creates any missing completion delivery. Every unstaffed delivery
  row must have a non-NULL payload so it can never satisfy the completion
  join or mask a missing completion row.
- `scripts/check_guarantees.py::ROLES` has four roles and every
  `ROLE_ROUTES` expectation is a four-tuple. The hand-written
  `check_role_routes` expectations exercise actual handlers, separate from
  `atlas/app.py::ROLE_PERMISSIONS`. G1 needs an independent fifth column.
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
  Set `additionalProperties: false` on the new `approvers` object. The node
  schema is already closed. Preserve existing runtime handling of other
  human-gate node keys. `users` and `roles` are unique-item arrays evaluated
  as empty when omitted. Usernames are non-empty strings matched
  case-sensitively. Reject leading or trailing whitespace as `invalid_shape`
  everywhere, including definition saves, activation, explicit validation,
  pack import and AI draft/repair. Do not trim or normalize a username.
  Only `admin | operator | approver` are in the
  `roles` item enum. `exclude_requester` is a boolean defaulting to false.
  Require at least one non-empty array via `anyOf`. Omit the object for a
  legacy gate. Structural validation reports `invalid_shape` for shape
  violations and unknown roles and `role_cannot_decide` for known roles
  without decision permission. Both apply at save time and at approval
  creation, including in mixed lists. Check named users separately on the
  authoring paths below. A resolved non-decider gets `user_cannot_decide`
  there and is skipped during resolution at approval creation.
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
- Exempt a status-only PUT to `draft` or `disabled` from G1 selector
  validation so operators can take a stored definition out of service even
  when its selectors are invalid. This follows ADR 0004's metadata and
  demotion exemption for unchanged graphs and policies. A graph edit or a
  transition to `active` still requires the applicable G1 validation.
- The typed reason follows a fixed precedence. When a selector fails several
  rules, report the first of `invalid_shape`, `role_cannot_decide`,
  `unknown_user`, `inactive_user`, `user_cannot_decide`. When several gates
  fail, report the first failing gate in `graph.nodes` order. Use this order
  at every validation entry point for the rules it applies. At approval
  creation only the first two (the structural reasons) apply to that gate.
  Pin the selected reason and gate in compound-failure checks.
- On routes that use bearer authentication, `/api/me`, route permission checks
  and attribution use the identity selected by the order above. A present
  `Authorization` header that fails authentication on bypass-enabled loopback
  returns HTTP 401 through the existing `_dispatch` failure path, as does an
  uncomparable bearer or selected query token in every bypass mode. The body
  is the existing `application/json` object with the single `error` field,
  serialized as `{"error":"unauthorized"}`. `HEAD` still sends headers only.
  Keep existing login, logout and `/api/me` response shapes.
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
- Add the always-present nullable strings `decided_by` and
  `decided_by_username` and the nullable enum `decided_via`
  (`eligible | admin_override | legacy`) to every public Approval,
  including historical, legacy, policy and pending rows, in the list,
  run detail and decision responses. The method is null for pending,
  cancelled and historical decisions made before G1. Keep the authored
  gate `reason` and existing decision fields. The override reason is audit-only.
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
  contains `event`, `delivery_id`, `signed_at`, `cause` and `reason`,
  `approval: {id, label, reason, created_at}` and
  `run: {id, node_key, workflow_definition_id, workflow_name}`.
  For `cause: "empty_eligible_set"` the top-level `reason` is null.
  For `cause: "invalid_gate_approvers"` it is `invalid_shape` or
  `role_cannot_decide`. Never include the invalid value or a selector
  username. Nested `approval.label` and `approval.reason`
  are the authored gate text already sent on reminders.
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
`approvals.decided_via TEXT` (the nullable receipt enum),
`workflow_runs.created_by TEXT` (account ID or system attribution),
`workflow_runs.trigger_id TEXT`, `workflow_runs.trigger_created_by TEXT`,
`workflow_runs.trigger_created_by_username TEXT`, and
`workflow_triggers.created_by TEXT` and `workflow_triggers.created_by_username TEXT`.
These historical values have no foreign keys to live accounts or triggers.
Existing rows start NULL. Leave historical runs without a trigger receipt,
even where a surviving `started` event links the run to a trigger.
Do not infer user IDs from audit actor names or input.
Null eligibility retains the legacy rule for approvals already inserted
before migration. New visits apply D1 and N2 even when the definition or run
snapshot predates G1. Structurally invalid `approvers` writes restricted `[]`
with `invalid_shape` or `role_cannot_decide`. Structurally valid selectors
retain every eligible match after skipping directory misses and applying
requester exclusion. If none remain, write `[]` with `empty_eligible_set`
as the unstaffed cause. No repair or backfill of stored graphs is required.
The unstaffed alert uses the existing delivery ledger's payload column,
workflow events and chained audit.

Existing endpoints, request shapes, success statuses, envelopes and paging
retain today's contracts, with the following owner-approved exceptions to
AGENTS.md's rule that all `/api/*` changes are additive. Both return the
existing 401 body `{"error":"unauthorized"}`.

- **N1 (200 → 401).** A failed `Authorization` header on bypass-enabled
  loopback now gets 401 where the request could succeed as `local`.
- **D2 (500 → 401).** An uncomparable bearer or selected event-stream
  query token gets 401 in every bypass mode. This replaces the 500 with
  exception text when the legacy token comparison previously raised.

Bypass-off authentication responses stay byte-for-byte the same apart from
D2 and existing dynamic values. Headerless loopback responses, including
query-only event streams, stay as today. N1 makes a valid bearer on
bypass-enabled loopback receive its own identity's existing responses and
permissions. A configured `ATLAS_API_TOKEN` match still uses the existing
`legacy` identity and response shape, including when supplied as a header
on bypass-enabled loopback. `legacy` and `local` retain legacy approval
authorization and are ineligible on restricted approvals.

Legacy and historical Approval objects gain the three receipt fields, and
WorkflowTrigger objects gain both creator fields, even when null.
Standalone run objects without trigger provenance, existing trigger
events, pack export documents for unchanged inputs, run-completion bodies
and the `approval_overdue` v1 envelope and signing bytes stay as today.
Existing run-control and policy-only approval behavior is preserved.

## Alternatives considered

- **Keep loopback ahead of bearer authentication.** Authenticate the account
  first so its role, audit identity and requester attribution work in local
  development and demos. Retain loopback fallback for existing dev callers.
- **Option A: Use `local` for both absent and unauthenticating headers.**
  The owner rejected this on 2026-12-01 because a stale session would keep
  operating as the ID-less local admin on legacy routes. Option B preserves
  headerless development access and lets both clients use their existing
  sign-in flow when a presented credential fails.
- **Implicit admin override, optional reason, or override by the excluded requester.**
  Require explicit opt-in and an audit reason from an admin who is eligible to override.
  Requester exclusion applies to admins too.
- **Re-resolve eligibility at decision time.** Snapshot selector membership per visit
  so assignment survives directory edits and restarts. Recheck current permission and account status.
- **Attribute a manual trigger fire to the caller.** Use `system:trigger` consistently
  for trigger starts and retain the caller on the existing audit entries.
  *Reversed for API fires by ADR 0004 owner decision 12 (2026-12-01).*
- **Fail or auto-decide on an empty eligible set.** Keep the gate pending and signal
  that it is unstaffed so an authorized admin can override or an authorized caller can cancel the run.
- **Treat a structurally invalid stored `approvers` value as absent.** Park
  it as restricted and unstaffed, with `invalid_shape` or `role_cannot_decide`
  available for recovery.
- **Limit the decision receipt to restricted gates or infer its method from
  the audit at read time.** Store the method with the ID and username for
  every decision, using nullable account fields when attribution is unavailable.
- **Drop invalid selectors during authoring validation.** Return typed errors
  where the save, activation, validation, pack and AI rules require them so
  authors can correct the configuration.
- **Disqualify an entire gate when a named account drifts.** At approval
  creation keep the other eligible name or role matches and alert only if
  the final set is empty. Structural errors still force an empty set.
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

The bypass remains off by default and applies only to loopback socket peers.
With it explicitly enabled, a valid account bearer uses its account role and
a valid `ATLAS_API_TOKEN` uses the ID-less `legacy` admin. A headerless
loopback caller is `local` admin, including on an event stream with a query
token. That caller can create a real admin account and use it to override
a restricted gate, subject to requester exclusion and the override checks.
Atlas audits these actions and permits this path. With no CORS allow-list,
`Access-Control-Allow-Origin` is `*`, so any page in the developer's browser
has that headerless path. This access predates G1. Under the bypass,
restricted gates and the 401 for a bad header serve attribution and UX.
They provide no security boundary against loopback callers. The restricted
decision guarantee holds in production with the bypass off, including behind
a co-located BFF or reverse proxy. Decision receipts show the method, and
any override rationale remains in the chained audit.

The unstaffed signal uses the already configured signed outbound channel.
Treat it as an operator notification at that destination, subject to the
existing receiver trust and allowlist. Its ledger proves delivery attempts
and receiver acknowledgement. Structurally invalid selectors are recorded by
reason code without their content. Threshold reminders remain the only timed
approval behavior. Gate expiry, automatic decisions, artifact read ACLs,
independent proof of a person's identity, per-tool approval, and reminder
routing to named approvers remain outside G1.

## Consequences

- Reviewers gain durable assignments and instance-wide reads without job
  execution or workflow management privileges. Until U1 adds `approver`
  to the Flow Designer role list and labels, its login and `/api/me` guards
  reject the role and approver decisions are API-only. Explicit admin
  override also requires the API until U1.
- Local signed-in accounts use their own roles and requester IDs. After a dev
  DB reset, the embedded console's shared `api()` helper gets 401 with the
  stale token, clears it and opens the sign-in prompt. Both poll intervals
  skip their work while the login overlay is visible. If the reset DB has no
  accounts, the form cannot sign anyone in. Reload after the token clears to
  enter headerless as `local`. To sign in as a real account under the bypass,
  sign out from `local`, then log in. Downloads and the SSE fetch call `fetch`
  directly and leave the token in storage. Downloads show `HTTP 401` and SSE
  shows `stream failed (401)`. Flow Designer clears its stale session and
  prompts for sign-in on the new 401.
- `poc/try_ai_draft.py`, `poc/permit_web/app.py`, `poc/permit_web/setup.py`,
  `poc/booth_demo/app.py` and `poc/booth_demo/setup.py` now get 401 where a stale bearer could return
  200 as `local`. A proxy or tunnel forwarding its own `Authorization`
  header, for example HTTP Basic, also gets 401 on bearer-protected routes
  under the bypass. A dev caller can omit the header for `local` access or
  send a valid Atlas bearer for account attribution.
- An excluded requester cannot release their own restricted gate. A snapshot
  can be empty when no selectors resolve, exclusion removes the last eligible
  account, or stored `approvers` is structurally invalid. Renamed or disabled
  accounts stop matching their affected selectors on new visits. Atlas alerts
  on creation and leaves the decision or cancellation to another authorized
  actor. Later account changes can also leave a staffed snapshot unusable.
- Non-admin readers can display decision-time usernames and distinguish
  eligible, override and legacy decisions without user administration or
  audit access. They can also see who created a trigger. Trigger creators
  are never treated as requesters solely by creating the trigger.
- Existing receivers can keep processing reminders. Operators need the updated
  sidecar to turn the new event into a human notification. Active validation
  surfaces broken selectors while draft saves can accommodate planned accounts.
- An unstaffed approval can wait indefinitely. The existing reminder sweep
  can starve older rows at its scan limit. Track that separately in
  [backlog L8](../specs/backlog.md).

## Enforcement and guarantee matrix

Add `scripts/check_gate_approvers.py` to the compile and run lists in
`scripts/gate.sh`. Use a temporary DB, ephemeral Atlas and webhook ports,
a mock worker, and real account bearers. Exercise restricted gates with the
bypass on, with and without a bearer, and with the bypass off.

| Case | Mutation the check must catch |
| --- | --- |
| Approve, reject and choose as eligible members, and deny out-of-set operators on all three routes. Exercise rename, downgrade, disable/re-enable, delete, recycled username, restart, duplicate insert and a fresh gate visit. | Remove the guard independently in each method, re-resolve live graph/selector roles, use username as identity, or recreate either snapshot on a repeated insert. |
| For each decision route, verify a real out-of-set admin needs boolean opt-in and a valid trimmed reason. Check audited 403s for malformed and non-object bodies, audited 400s for each invalid reason class, eligible ignored fields and the atomic approval-keyed override audit. Repeat identical 403 and 400 attempts and count every chained denial. Assert rejected reason text is absent from audit. | Permit implicit/truthy opt-in, check the general body before eligibility, accept a bad reason, retain untrimmed text, omit/deduplicate either denial audit, log invalid reason text, or mis-key or split the override audit. |
| With exclusion on, deny an admin requester with valid opt-in and reason even if the selectors never matched that account. Repeat after a live graph edit that disables exclusion, restart and a repeated approval insert. Verify an otherwise qualified non-requesting admin can override and test exclusion off. | Omit the excluded ID, store it only for eligible selectors, recompute exclusion from the live definition, look only at eligible IDs, or allow the excluded requester's override. |
| With bypass on, a valid account bearer supplies its actual ID and role on `/api/me`, a viewer gets 403 on a write, an eligible account can decide a restricted gate, and a signed-in direct start records the account and enforces requester exclusion. A valid configured token yields `legacy`. A request with no `Authorization` header yields the existing `local` admin response without session metadata. | Restore bypass-first ordering, use admin for a valid viewer, fall back after a 403, shadow the legacy token, or remove the headerless bypass. |
| On `GET /api/me` with bypass enabled on loopback, assert HTTP 401, `Content-Type: application/json`, and exactly `{"error":"unauthorized"}` for an empty or malformed header, a well-formed non-Bearer scheme, duplicate `Authorization` headers (including a valid bearer among them), and any unknown, expired or revoked token or token for a disabled/deleted account. With bypass off, retain existing valid-account and `legacy` responses and the existing 401 for missing or unauthenticating credentials. With bypass on, assert a headerless non-loopback peer gets 401. The hermetic check may patch the handler's `client_address` while keeping the socket local. | Restore failed-header fallback to `local`, treat an empty header as absent, accept a non-Bearer scheme or one of the duplicate headers, change the 401 body, apply the bypass off loopback, or regress the bypass-off contract. |
| With `ATLAS_API_TOKEN` configured, assert the exact existing 401 JSON for a non-ASCII bearer on `GET /api/me` with bypass on and off. Assert the same for a non-ASCII event-stream query token when selected with bypass off and with bypass on for a patched non-loopback peer. Check that bypass-enabled loopback still ignores a query-only credential. | Restore the unguarded `compare_digest` on the bypass-off path for the header or selected query token and require the 500 regression to fail the check. Also restore it on bypass-enabled loopback for a header and require that check to fail. |
| Keep the existing event-stream query behavior. On bypass-enabled loopback, a headerless request with `?token=` still uses `local` regardless of the query value. With a bad header and valid query token, assert 401 and the existing body. When the bypass does not apply, a valid query token works on `GET /api/jobs/{job_id}/events` when there is no non-empty header bearer, including with a malformed or empty header. A bad non-empty header bearer blocks the fallback, and the query credential is ignored on non-GETs and paths without the `/events` suffix. | Authenticate a query-only bypass request with the query token, try the query after a failed header under bypass, change the existing header precedence, or broaden the query fallback beyond the existing method and suffix. |
| Verify loopback bearer success updates `last_used_at` including a later RBAC refusal. A valid session exposes metadata and logout revokes and audits it. First observation of an expired token records revocation and the lifecycle audit once and returns the existing 401 on that and subsequent requests. | Skip token verification bookkeeping under bypass, ignore the token ID on logout, or skip or duplicate expiry handling. |
| Refuse `local` and `legacy` even with opt-in and reason. Preserve both identities' legacy decisions and audit actors. Check normal legacy gate creation and parking with the existing node/run state, queue, event and audit behavior. | Authorize each ID-less identity on a restricted gate independently, or change the legacy gate's auth, body or park behavior. |
| Verify authenticated, ID-less, held and synchronous direct starts and all trigger ingress paths. Forge requester and creator inputs. Check both public creator fields and the run receipt as an approver after trigger edits, account rename/deletion, pack import/export and ignored fires. A pre-G1 run with a surviving started event still has no receipt. | Trust request provenance, use the firing or creating user for exclusion, omit an ingress stamp or public creator field, overwrite the creator, backfill old runs, resolve names from the live directory or leak attribution into packs or worker input. |
| Empty snapshot commits one approval-keyed audit, run event and immediate signed alert without reminder thresholds. Test live URL precedence against a different run snapshot URL, deployment default, dedup across insert/restart/retry, coexistence with overdue reminders and override/cancel recovery. Assert an allowlist-blocked URL creates a ledger row with a blocked outcome and makes no POST. With no URL or no outbound service, assert an unstaffed audit and event and zero delivery rows. | Auto-decide, wait for a threshold, use the snapshot URL, skip the blocked ledger row or bypass outbound checks, create a row without a URL or service, drop evidence, split the ledger insert, duplicate IDs or consume an overdue level. |
| Save a valid post-G1 active definition with two named users, then disable one before a new approval is inserted. Assert the approval is restricted to the remaining user and produces no unstaffed audit, event or delivery. Check that the remaining user can decide and an unrelated operator cannot. On a fresh visit after all named users are gone and no role matches, assert restricted `[]`, `cause: "empty_eligible_set"` and `reason: null`. Cover requester exclusion removing the last match and a mixed case where only a role match survives. | Let one directory miss empty the whole snapshot, retain a disabled or deleted account, drop the surviving role match, treat an empty set as legacy, report a directory validation reason, or skip exclusion of the final match. |
| Seed a pre-G1 definition and a pre-G1 run snapshot with structurally invalid `approvers`. Exercise both a new start and a resumed stored run. Include null and other shape failures (`invalid_shape`) and a known non-deciding role alongside a valid match (`role_cannot_decide`). Assert pending restricted `[]`, atomic park, the approval-keyed `approval.unstaffed` audit, `approval_unstaffed` event and signed alert with cause `invalid_gate_approvers` and the exact structural reason. Deny an ordinary decider and the explicitly excluded requester, and exercise authorized override and cancellation. | Treat structurally invalid or falsy content as an absent key, retain eligible matches despite a structural error, reject the old graph before parking, lose the explicit exclusion, split the park writes or omit/misreport the structural reason. |
| Assert the unstaffed row's stored SQL payload is non-NULL. Using B1's reconcile path, a terminal run with that row and no completion row gets exactly one completion delivery with SQL NULL payload, including across repeated reconcile. | Insert the event with SQL NULL payload, or restore the join that matches any delivery row. |
| In `notify/check_notify.py`, check signed recognition, durable delivery-ID dedup, unstaffed message content and level-1 routing/fallback. Verify the old receiver's 204-and-drop behavior and preserve the existing reminder cases. | Drop recognition, dedup, distinct message composition or reminder-equivalent routing. |
| Assert all three receipt fields on every public Approval path and all outcomes, including each `decided_via` value on approve, reject and choose as applicable. Historical, pending and cancelled rows retain nulls. ID-less legacy decisions have method `legacy` with null ID and username. Verify a later rename/delete does not change the receipt, the override reason appears only in audit, and existing bytes match after removing only the documented additions. | Omit a receipt field on any path, serialize only on restricted rows, omit or misclassify the method, leak the override reason, use a live username lookup, backfill a historical value, or split the guarded decision and receipt writes. |
| Check all five selector reasons, draft save with unresolved names, disallowed roles/users in mixed lists, active saves/activation, stored-draft validation, pack preflight, builder shape and local and AI repair. Exercise leading/trailing whitespace at every entry and require `invalid_shape`. Check the restricted role enum, closure of the nested selector object and preservation of other runtime-accepted human-gate keys. | Skip the role or named user permission check separately, broaden the enum, silently trim names or skip shape validation at an entry point, accept an unknown selector property or reject an unrelated node key. |
| Assert the documented `node_key` and typed reason when one `approvers` value fails several rules and when several gates fail. Also assert structural reason precedence at approval creation. Seed a stored definition with structurally invalid `approvers`. Allow status-only PUTs to `draft` and `disabled` with the graph preserved. Require a typed 400 on activation and on a graph edit that leaves the structural error. | Reorder reason or gate precedence, apply directory validation at approval creation, block a permitted status-only demotion, or exempt activation or graph edits. |
| Deny before state/choice for terminal restricted approvals and malformed or invalid choices from callers ineligible without body inspection. With explicit opt-in, verify invalid reason wins over a competing state or choice error. Verify approval-keyed denial audits survive the 403, outer RBAC behavior and legacy/unknown-ID precedence. | Check state or choice before restricted eligibility or override rationale, drop or mis-key the chained denial audit, or roll it back with the error. |
| As an approver read across the documented scope and decide through the API. Deny unrelated writes and admin reads. Verify the console control predicate stays read-only for the role and out-of-set admin console requests fail. Verify eligible inbox pagination and query validation. | Broaden approver grants or enable console decision controls for the role, make console requests implicit overrides, leak internal IDs, or limit before filtering. |

Restore each mutation and confirm a green gate. On G1 delivery, narrow GM-17
to configured gate snapshots, current decision permission and the explicit,
reasoned override with requester exclusion, then move the scoped claim from
`not-guaranteed` to `enforced-atlas`. GM-06 and GM-07 stay
`enforced-atlas` with updated claims, limits and evidence for the fifth role,
bearer precedence, and the new approval audits and decision attribution.
In `scripts/check_guarantees.py`, append `approver` to `ROLES` and a fifth
expectation to every hand-written `ROLE_ROUTES` tuple. Allow the three
approval decisions on the legacy RBAC fixtures, GETs for packs, workflows
and `/api/me`, and POST logout. Deny all other rows. Keep the existing role
and anonymous assertions, and assert the approver is the actor in the
three approval decision audits.
Reword GM-06 Limits so `approvals.decide` is held by admin, operator and
approver. The other paired permissions remain admin/operator only. Replace
the wording that legacy token and bypass authenticate as admin. A matching
legacy token authenticates as `legacy`, valid account bearers retain their
own role, and only a headerless bypass-enabled loopback request uses the
`local` admin. A present header that fails authentication there returns 401.
Record the bypass limits in GM-06 and GM-17 and scope the restricted gate
guarantee to production with the bypass off.
Update GM-07's actor and lifecycle wording accordingly. GM-08 retains its
integrity scope. GM-16 and GM-19 remain `not-guaranteed`.

Update OpenAPI, both API references, both concepts and visual-builder specs,
the workflow schema and threat model. Document bearer precedence, N1, D2 and
the bypass limits in both API-reference auth sections, both concepts docs
and the threat model. Record the bypass and dev DB reset behavior from
Consequences in the `.env.example` comments and
[`docs/ops/deployment.md`](../ops/deployment.md). Correct the `.env.example`
CORS comment to describe the actual wildcard default. Include the sign-in
and reload steps, polling pause, and separate download and SSE errors. G1 leaves
`atlas/static/` unchanged. In the AI draft demo instructions and both demo
READMEs (`poc/permit_web` and `poc/booth_demo`), explain that stale configured
tokens and forwarded non-Atlas authorization get 401 under the bypass and
document the valid-bearer and headerless choices.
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
| 2. ID-less admins | Refuse restricted decisions by `local` and `legacy`. | A signed-in account can decide on loopback through N1 if eligible. Check the bypass both on and off. |
| 3. Requester attribution | Attribute direct starts to the account and all trigger starts to the system, with a separate trigger-creator receipt. | A reader can identify the trigger's creator without changing requester exclusion. |
| 4. Empty snapshot | Keep the gate pending, record audit and run events, and send one logical alert over the configured approval webhook. Update `notify/` and its docs to turn the alert into a human notification. | An authorized override or cancellation can resolve the wait. An un-updated receiver acknowledges and drops the alert. |
| 5. Decision receipt | Return the deciding ID and decision-time username on every Approval, with the method in N3. | Non-admin clients can display who decided and how. Historical rows have null receipts. |
| 6. Selectors without decision permission | Reject with `role_cannot_decide` or `user_cannot_decide` during authoring validation, and limit the role enum. | A non-deciding selector fails authoring validation even alongside a valid selector. At approval creation, apply N2 for roles and D1 for named users. |
| 7. Decision precedence and audit resource | Eligibility first for an existing restricted row. Audit every 403 eligibility refusal and 400 invalid override reason by approval ID. | Repeated denied attempts remain evidence, with unbounded audit growth accepted. |
| 8. Approver decision UI | API until Flow Designer U1, then both. | U1 adds the role to Flow Designer's guards and labels. The embedded console remains read-only for approvers. |
| 9. Trigger-creator display | Store the creator username at trigger creation and expose it with the stored ID. | Later account renames and deletion preserve the display on triggers and run receipts. |
| 10. Historical trigger-run linkage | Write the trigger receipt for new runs only. | Historical runs remain as stored. |
| N1. Loopback bearer precedence and failed credentials | Option B. A valid bearer takes precedence. On bypass-enabled loopback, any present `Authorization` header that fails authentication, including empty, non-Bearer and duplicate headers, returns the existing HTTP 401. An absent header uses `local`. Keep event-stream query-token handling as specified above. | Owner-approved 200 → 401 compatibility exception. Valid accounts keep their role and direct-start attribution. ID-less admins still cannot decide restricted gates. |
| N2. Structurally invalid stored selectors | For `invalid_shape` or `role_cannot_decide`, create a pending restricted approval with an empty eligible set and report that structural reason. | An authorized admin override or run cancellation can resolve the wait. |
| N3. Decision method | Store `decided_via` in migration 019 and return it on every Approval. Keep override rationale audit-only. | The receipt distinguishes eligible, admin override and legacy decisions and is null for undecided or historical rows. |
| D1. Directory drift at approval creation | Resolve the union of eligible named users and role matches. Skip names that no longer resolve to active deciders. Keep named-user errors in authoring validation under the rules above. | Other eligible accounts still decide. When nothing resolves or requester exclusion removes the last match, the approval is unstaffed with cause `empty_eligible_set`. |
| D2. Uncomparable credentials | Use the existing HTTP 401 `{"error":"unauthorized"}` for an uncomparable bearer or selected query token in every bypass mode. | Owner-approved 500 → 401 compatibility exception. Bypass-off auth responses otherwise keep their existing contract. |

## Remaining questions

None.
