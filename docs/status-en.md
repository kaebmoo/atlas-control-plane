# Atlas status and positioning

## 1. What Atlas is

Atlas is a **process control plane** for work carried out by thClaws workers. The
**workflow is the unit of control**. Atlas applies the workflow's graph and policy,
routes jobs, holds execution at human decision points, and records run state.
Atlas is neither an agent workspace nor a chat room.

## 2. What is shipped

The [governance guarantee matrix](specs/guarantee-matrix.md) defines the scope and
evidence for each claim below. Atlas enforces these controls unless a line
explicitly names the worker as the enforcer.

- **Human gates and decisions (GM-01, GM-02).** A gate holds downstream dispatch until a decision is
  recorded and survives an Atlas restart if the SQLite database survives. A decision can be made once,
  and rejection fails the run. A gate does not stop already-dispatched work, and rejection cannot undo
  prior worker side effects.
- **Run policy caps (GM-03).** Positive configured caps bound jobs, iterations, attempts per node,
  minutes, and integer budget units. Iterations count jobs, and the configured human threshold pauses
  once. Budget units are an abstract counter. Credited human wait is excluded from the minute cap and may
  be overcounted for concurrent gates. The cap does not guarantee remote process termination.
- **Routing allowlists (GM-04).** Configured nonempty allowlists restrict which workers and workspaces
  workflow nodes can use. Worker tools, filesystem access, and network activity remain outside this
  routing control.
- **Workflow status (GM-05).** A draft definition can only test-run, and a disabled definition cannot
  start. These rules apply to definition-backed starts. Disabling a definition leaves existing runs in
  place.
- **Role-based access control (RBAC) (GM-06).** Atlas checks roles for approval decisions, execution,
  workflow and resource management, delivery operations, audit and usage reads, and access
  administration. Admin, operator and approver can decide approvals subject to gate eligibility.
  A matching legacy token uses `legacy`, and a valid account bearer keeps its role. Only headerless
  loopback uses `local` when the bypass is enabled. A failed header there gets HTTP 401.
- **Audit attribution (GM-07).** Under the authenticated request's actor context, checked audit records
  carry the acting user. This includes run creation, pause, ordinary resume, cancel with the IDs of the
  approvals cancelled, approval decisions, override and denial attempts, recovery-retry authorization,
  and approval-webhook probe outcomes. Decision receipts show the account ID, decision-time username
  and method. The application programming interface (API) exposes no audit-row edit or delete operation.
  Coverage and attribution limits are listed below.
- **Tamper-evident audit (GM-08).** Atlas detects changes that leave the audit chain internally
  inconsistent. A consistent rewrite passes local verification because the chain is unkeyed.
  To detect such a rewrite, the operator compares the hash at the original head ID with a head
  recorded earlier outside the database. `GET /api/audit/verify` and the signed audit export
  provide the head. Truncation or consistent rewriting of a tail that no recorded head covers
  is undetectable. Audit CSV is unsigned.
- **File handoff (GM-10).** With file handoff enabled, Atlas requires the worker's acknowledgment to
  match the declared set, sizes, and SHA-256 hashes before dispatching downstream work. This checks the
  acknowledgment, which a dishonest worker can falsify. Files already written on the worker are not
  rolled back on failure.
- **Delivery and input provenance (GM-11).** Atlas signs outbound deliveries and checks the allowlist at
  send time. No signing key means no send. Retries may duplicate delivery. For inbound envelopes, Atlas
  records optional caller-supplied source information, which does not authenticate the sender.
- **Worker callbacks (GM-12).** Callback mode requires a per-job Hash-based Message Authentication Code
  (HMAC) credential tied to the job and expiry. A valid credential authenticates its holder. The result
  content remains a worker assertion.
- **Assigned gate approvers (GM-17, `enforced-atlas`).** A configured gate saves eligible account
  IDs per visit and checks current account status and decision permission. An out-of-set admin must
  opt in to override and give a reason. An excluded requester cannot override. Legacy approvals follow
  role permissions. An API trigger fire uses the firing account for requester exclusion. Scheduler
  and internal-event starts exclude nobody. This security guarantee assumes the loopback bypass is off.
- **Gate-required workers (GM-18, `enforced-atlas`).** For marked worker entries, Atlas admits
  workflow file pushes and job dispatch only after a qualifying G1 human gate release via direct
  gate predecessors or one gate-fed `all` join. Atlas checks at pre-push, submit and outbound
  admission, including on resume and recovery. It refuses replay of a visit with a prior attempt,
  including after a paused failure without a restart. This scope covers Atlas-mediated operations
  to marked entries. [Gate-required workers](concepts-en.md#17-gate-required-workers)
- **Silo architecture check (GM-22).** The repository gate enforces the absence of `tenant_id` in Atlas
  core Python source. Tenant deployment separation is an operator responsibility (GM-13).
- **Bring Your Own Key (BYOK) helper (GM-23).** The helper writes a model key to a worker environment
  file with mode `0600`. It keeps the key value out of the Atlas database, audit log, and return value.
  The operator supplies the trusted path, and the helper does not scan unrelated content.
- **Worker token encryption (GM-24).** With `ATLAS_SECRET_KEY` configured, worker-token writes are
  encrypted. Legacy plaintext is rewritten on worker updates. Previously stored plaintext may remain in
  old backups or SQLite remnants.
- **Signed usage files and signed solution packs (GM-25).** The supported signed formats verify offline
  and fail verification after tampering. HMAC-SHA256 uses a shared secret, so anyone who can verify can
  also sign. Verification establishes integrity under that key, with no attestation of the underlying
  usage.
- **Built-in tool filtering (GM-26, `enforced-worker`).** A correctly deployed thClaws package applies
  its allow/deny lists to built-in tools registered before the HTTP runtime filter. Skill tools and Model
  Context Protocol (MCP) tools are outside that filter. The Atlas gate has no live worker evidence for
  this control.
- **Overdue-approval reminders (GM-27).** With the scheduler, thresholds, destination, signing key, and
  allowlist configured, Atlas schedules one signed reminder per threshold. Retries can repeat requests.
  Human receipt and recipient selection are outside the guarantee.
- **Restart recovery (GM-28).** Worker and manager nodes interrupted during an Atlas restart
  require explicit authorization before retry, including when the run was paused. Atlas commits
  node outcomes, events, edges, and resulting queue and counter updates together. Plain resume continues from
  the saved queue. An allowed retry creates a new job, and the original job may already
  have caused remote side effects.
  With stop-on-first-failure, plain resume retries a visit to an unmarked target that was recorded
  as failed while paused. This includes a failed job, rejected output or manager decision from a
  successful job, and a job wait timeout where Atlas only requested best-effort cancellation.
  Continue-on-failure records the failure and advances the queue. If a checkpoint write fails,
  Atlas tries to fail the run even if it was paused.

## 3. What is not guaranteed

- **Complete audit coverage (GM-07).**
  - Unaudited effects include probes and data refreshes on worker polls with unchanged status and
    error (which can also re-encrypt a legacy token), timestamp updates for unchanged sync mode, and the
    probes when enabling sync mode. Atlas also writes no audit row for ignored trigger fires with a
    disabled trigger or a duplicate deduplication key, for a failed delivery retry that stays pending, or
    for token last-used updates. Login rate-limiter changes are unaudited except when a failure first
    triggers a limit or when login issues a session.
  - Checked attribution covers representative authenticated writes. The legacy token actor and the local
    actor used by the loopback bypass and background work do not identify an individual. The actor claim
    excludes general handoff events, manager and file events, trigger internal errors, and other
    delivery outcomes. Gate-required preview refusal audits are bounded, and a same-value flag
    setter adds no audit row. Worker callback rejection auditing is throttled, and unknown job IDs
    produce no audit row.
    Command-line BYOK injection and artifact purge are outside this API coverage. Atlas provides neither
    independent identity attestation nor a guarantee that every action and its audit write are atomic.
- **Signing every usage export and pack (GM-09).** Ordinary JSON and CSV usage exports are unsigned.
  Exported or bundled packs can be unsigned, and Atlas accepts unsigned imports by default. Use the
  signed formats (GM-25) and set `ATLAS_REQUIRE_SIGNED_PACKS=true` to reject unsigned pack imports.
- **Tenant separation at deployment (GM-13, `declared`).** One instance per tenant is the deployment
  model. The operator must provision separate processes and databases and route tenants to their own
  instances. Atlas cannot recognize a second tenant sharing an instance and provides no pooled row
  isolation. The source check in GM-22 covers the silo design only.
- **Universal secret exclusion and encryption (GM-14).** The BYOK helper has a scoped guarantee (GM-23).
  Atlas does not scan arbitrary prompts, outputs, or sample input for secrets. Configure
  `ATLAS_SECRET_KEY` to encrypt worker-token writes (GM-24). Without it, worker-token writes use
  plaintext and emit a warning.
- **A worker's complete effective tool set (GM-15).** Atlas cannot inspect that set remotely. Use the
  intended worker package settings, keep the `HAL` and media groups disabled as in generated packages,
  and audit MCP configuration separately. Skill and MCP tools register outside the built-in filter
  (GM-26).
- **Human approval of individual tool calls (GM-16).** The thClaws HTTP agent uses automatic approval.
  Atlas gates apply between workflow nodes. Dedicated least-privilege packages reduce exposure, with no
  remote per-tool approval protocol.
- **Gate expiry or automatic escalation of a decision (GM-19).** A gate can wait indefinitely. Configured
  reminders (GM-27) can prompt an operator to act. They do not expire, decide, or reassign a gate.
- **Host failover (GM-20).** Atlas runs as a single process with local SQLite. The deployment must
  maintain one writer per database. Recover using the [backup and restore
  runbook](ops/backup-restore.md).
- **Organisation sign-in (GM-21).** Atlas provides local passwords, sessions, and API tokens. Single
  sign-on (SSO) and OpenID Connect (OIDC) integration are future work.

## 4. Components and repositories

- **Atlas (`atlas-control-plane`)** owns workflow execution, routing, policy, state, audit, and usage.
  [Architecture](architecture.md)
- **flow-designer** is the **product graphical user interface (GUI)**. It is maintained in a separate
  repository and uses Atlas's API for workflow authoring and operations.
  [flow-designer](https://github.com/kaebmoo/flow-designer)
- **The embedded ops console** is the **minimal operational fallback** shipped with Atlas. [Embedded
  console guide](guides/web-user-guide-en.md)
- **thClaws** is the separately deployed worker runtime that executes jobs. [Worker
  protocol](specs/thclaws-worker-contract.md)
- **agent-builder** is the separate package factory that compiles an AgentSpec into thClaws packages and
  Atlas registration data.
- **`fleet/`** is the separate Atlas Fleet component for provisioning, tracking, health-checking, and
  pulling usage from instances. [Fleet](../fleet/README.md)
- **`notify/`** is the sidecar that receives signed approval reminders and routes notifications. [Atlas
  Notify](../notify/README.md)
- **atlas-control-web** was retired on 2026-11-30. Its repository was archived.

## 5. Where Atlas sits

### Layer comparison as of 2026-11-30

Atlas sits at the process-control layer. Two unrelated projects are both called
OpenBot, and both describe themselves as workspaces (for "AI teammates" and "AI
coworkers" respectively). Their features below were read from their own
documentation and were not tested. Both release frequently, so this is a snapshot.
[nightly-labs/openbot](https://github.com/nightly-labs/openbot) and
[CopilotKit/OpenBot](https://github.com/CopilotKit/OpenBot), accessed 2026-11-30.

The name also refers to an unrelated robotics project that uses a smartphone as
the robot's brain. [OpenBot robotics project](https://www.openbot.org), accessed
2026-11-30.

- **OpenBot (nightly-labs/openbot), desktop workspace.** Its README describes a local-first desktop
  workspace for persistent AI teammates. It runs multiple coding-agent sessions with their own
  workspaces. The README states that agents run with full local access and no per-action confirmation
  after an explicit first-launch consent. The project also documents optional accounts that use one-time email
  codes. [Project README](https://github.com/nightly-labs/openbot), accessed 2026-11-30.
- **nightly-labs/openbot licensing.** The repository uses the PolyForm Noncommercial License 1.0.0, and
  its README says commercial use requires a separate licence from the copyright owner and that versions
  up to 0.1.11 remain available under Apache-2.0. [Project
  LICENSE](https://github.com/nightly-labs/openbot/blob/main/LICENSE) and [project
  README](https://github.com/nightly-labs/openbot), accessed 2026-11-30.
- **OpenBot (CopilotKit/OpenBot), self-hostable workspace.** Its README describes a modular workspace for
  AI coworkers. For its team edition it describes company sign-in, roles, tool permissions, approvals,
  fail-closed policies, and an audit view of permitted, refused, and failed actions. [Project
  README](https://github.com/CopilotKit/OpenBot), accessed 2026-11-30.
- **CopilotKit/OpenBot licensing and deployment.** The application template uses the MIT licence.
  [Project LICENSE](https://github.com/CopilotKit/OpenBot/blob/main/LICENSE), accessed 2026-11-30. The
  README says every deployment mode requires separately licensed CopilotKit Intelligence. It describes a
  free, renewable 30-day local licence for laptop or personal use as a preview that needs internet access
  for renewal, and says production use needs a production licence. Which team features reside in the MIT
  source and which are gated by the Intelligence licence was not verified. [Project
  README](https://github.com/CopilotKit/OpenBot), accessed 2026-11-30. The official pricing page says its
  annual plan supports offline and air-gapped deployment. [Official pricing](https://open.bot/pricing),
  accessed 2026-11-30.

### What Atlas is measured on

- **Deterministic, versioned, auditable process.** Atlas executes a versioned workflow graph with
  declared conditions, fixed fan-out, and `all`, `any`, or `quorum` joins. Determinism describes the
  control-plane rules, with worker outputs supplied as inputs to those rules. Evidence covers human
  gates, configured caps, definition status, and explicit authorization to retry interrupted worker
  and manager nodes in running or paused runs after restart (GM-01, GM-02, GM-03, GM-05, GM-28). Audit
  attribution is scoped (GM-07). Atlas checks chain consistency, and operators can compare against
  an externally recorded head to detect consistent rewrites of covered rows (GM-08).
  [Workflow concepts](concepts-en.md) · [Versioning and run
  snapshots](adr/0002-workflow-interface-contract.md)
- **Sovereign operation.** The core uses only the Python standard library and local SQLite. It can run on
  a closed network without a licence key, licence server or internet dependency for the core. Atlas
  itself is source-available under the [Atlas Source-Available License 1.0](../LICENSE): internal use is
  free, and offering Atlas to third parties as a service requires a commercial licence. Workers, models,
  and integrations have their own deployment requirements. Offline verification of supported signed usage
  files and packs uses a shared secret (GM-25). Availability still depends on the host and database
  (GM-20). [Production deployment](ops/deployment.md)
- **Service-provider operations.** Atlas meters jobs and workflow runs. Fleet manages separate instances
  under the instance-per-tenant deployment model (GM-13, GM-22). Atlas can produce a signed usage export
  (GM-25). Fleet aggregates usage into a per-tenant, per-period Charge Detail Record (CDR) export with a
  proposed schema. Rating and invoicing are outside this export. [Usage
  metering](concepts-en.md#14-usage-metering) · [Fleet](../fleet/README.md) · [Proposed CDR
  schema](specs/cdr-schema.md)
