# Governance Proof Plan — evidence, governance depth, one GUI, pilot

> TL;DR (ภาษาไทย): แผนนี้เกิดจากการทบทวนตำแหน่งของ Atlas เมื่อ พ.ย. 2569 หลังมีเครื่องมือ
> "ทีม AI agent" แบบเปิดใช้ฟรีและแบบมีระบบกำกับออกมาหลายตัว ข้อสรุปคือ engine ของ Atlas
> B1 แก้การกู้คืน workflow การบันทึกผลของ node ในธุรกรรมเดียว และการส่งผลลัพธ์หลังเริ่มระบบใหม่ ส่วนเป้าหมายคือ **(1) หลักฐานพิสูจน์ว่าการกำกับ
> "บังคับได้จริง" (2) ความลึกของการกำกับในจุดที่เป็นแกน (3) GUI ตัวเดียว และ (4) pilot จริง**
>
> ลำดับงาน: **S0 → E1 → S1 → G2 → (ADR) → B1 → G1 → G4 → E2 → U0 → U1 → U2 → U3 → W**
> G3 (SSO) พักไว้ตามการตัดสินใจของเจ้าของระบบและใช้บัญชี Atlas ต่อไป ส่วน U5
> (สั่งงานเฉพาะกิจ) เจ้าของระบบตัดออกแล้วเมื่อ 2026-12-02 งานสาย L (pilot,
> เรื่องที่ต้องยืนยันกับภายนอก, การออก release) เป็นงานของเจ้าของระบบ เดินคู่ขนานได้ทันที
>
> หลักการ: ทุกขั้นมี Definition of Done + check ที่รันได้หนึ่งตัว + mutation test เหมือนแผนก่อนหน้า
> ขั้นที่เปลี่ยนขอบเขตสิทธิ์ (G1, G4, G3) ต้องมี ADR ที่เจ้าของระบบเห็นชอบก่อนเขียนโค้ด
> ทำทีละขั้นบน branch แยก commit เมื่อ gate เขียว ไม่ push และไม่เปิด PR จนกว่าจะสั่ง
> ชุด prompt คู่กันอยู่ที่ [../prompts/governance-proof-spin-prompts.md](../prompts/governance-proof-spin-prompts.md)

Stage B1 covers workflow restart recovery, atomic node checkpoints, and completion-delivery reconciliation. This plan makes Atlas's governance claims
provable, closes governance gaps,
consolidates the GUI on flow-designer, and prepares a real pilot. It is written so an
agent (Claude Code) can execute it stage by stage; every stage has an explicit
**Definition of Done (DoD)** and **one runnable check**, matching the repo's
"one hermetic check per behavior, mutation-tested" culture (`AGENTS.md`).

---

## 1. Why this plan exists

Reviewed 2026-11-29/30 against the code and against two unrelated products that share the
name "OpenBot" (secondary sources; **S1 must re-verify against the projects' own README and
license before anything is published**):

- A desktop "team of agents" workspace (Nightly Labs) — free for non-commercial use under
  PolyForm Noncommercial, agents run with full access and no per-action approval.
- A self-hosted agent workspace with governance (CopilotKit) — company sign-in, roles,
  per-action policy, approvals and an audit log; it depends on a separately licensed
  component and is not fully offline.

Consequences for Atlas:

1. "Several agents work together" and "we have human-in-the-loop / policy" are no longer
   differentiators on their own (the same conclusion was reached for Langflow and n8n in
   2026-08).
2. Three things remain that those products do not offer together, and they are what Atlas
   should be measured on:
   - a **deterministic, versioned, auditable process** — the workflow, not a chat room, is
     the unit of control;
   - **sovereign operation** — stdlib-only core, no third-party license or internet
     dependency, runs in a closed network;
   - **service-provider plumbing** — instance-per-tenant Fleet, usage metering, signed
     export, CDR.
3. Those claims must be **provable** and must not overstate. Two honest limits found in
   this review drive stages G1 and G4:
   - Atlas blocks a run at a `human_gate` **between nodes**; inside one job the thClaws
     HTTP agent still auto-approves tool calls. thClaws does apply
     `allowedTools`/`disallowedTools` on `/agent/run` (verified by agent-builder at 0.138.0
     and re-verified here at 0.146.0 `9f69995`), so a worker can be least-privilege by
     construction — but there is no per-tool remote approval.
   - Any holder of `approvals.decide` (admin or operator) can decide **any** gate; a gate
     has no assigned approver.

## 2. Where we are (verified 2026-11-30)

### 2.1 Repositories

| Repo | State | Note |
|---|---|---|
| `atlas-control-plane` | `main` @ `375ac85` (2026-09-16), local = origin, clean | v0.2.0 + Unreleased; the gate runs 34 hermetic checks |
| `flow-designer` | `main` @ `7ab7856` (2026-10-31), local = origin, clean | requalified against Atlas `375ac85`; checklist 131/132 — the open item is the owner's release confirmation; production blocked on deployment inputs |
| `thClaws` (fork) | `main` @ `9f69995` (2026-10-27), v0.146.0 | worker runtime; Atlas uses only its public HTTP surface |
| `agent-builder` | `origin/main` @ `e6902dd`; local branch `ai/delegate-20261102-1028` is 3 commits ahead (PR #12) | compiles an AgentSpec into audited thClaws packages + Atlas registration data |
| `atlas-control-web` | **retired 2026-11-30** — GitHub repo archived at `8e86aa6`; local copy in `~/Documents/GitHub/_archive/` (plus one local-only commit, `4f39635`) | superseded by flow-designer; see [§9](#9-atlas-control-web-retirement-record) |

### 2.2 Shipped and covered by the gate (do not redo)

Deterministic workflow engine (graph, conditions, fan-out, `all`/`any`/`quorum` joins,
bounded loops, manager nodes, human gates with choices, restart recovery) · policy caps
(`max_jobs`, `max_iterations`, `max_attempts_per_node`, `max_minutes`, `max_budget_units`,
`requires_human_after_iterations`) and worker/workspace allow-lists · draft/active/disabled
status enforcement · per-user auth, session lifecycle, RBAC (`admin`, `operator`, `viewer`,
`auditor`) · append-only audit trail with actor · usage metering, signed export, CDR ·
solution packs with signing · Fleet (instance per tenant) · headless API/UI split ·
`workflow.interface` v1 · input adapter envelope and signed outbound deliveries · file
handoff with exact-set/size/SHA-256 acknowledgment · approval SLA reminders and the
`notify/` sidecar.

### 2.3 Verified gaps this plan closes

| # | Gap | Evidence in code (tree `375ac85`) |
|---|---|---|
| a | No single document states which governance claims are enforced, by what, and proved by which check | — (claims are spread over README, PRODUCT, concepts, threat model) |
| b | Role-based denial of approval decisions is enforced but **not covered by any check** | `_required_permission` `atlas/app.py:1579`; `scripts/check_auth.py` has no approval case |
| c | The audit log is append-only by convention only — no tamper evidence | `audit_log` schema `atlas/db.py:488` has no hash columns; `audit_csv` export is unsigned (`atlas/usage.py:127`) |
| d | A gate has no approver; the decider is recorded only as the audit actor | `humanGateNode` schema is closed to `id/type/label/reason/choices`; `approve_approval` `atlas/workflows.py:831`, `decide_approval` `atlas/db.py:1745` take no identity; `approvals` table has no `decided_by` |
| e | A privileged worker can be reached without any human gate — by a workflow with no gate, by an ad-hoc `POST /api/jobs`, or by a job handoff | single dispatch choke point `JobManager.submit` `atlas/jobs.py:367` has no such rule; handoff child submit `atlas/jobs.py:1503` |
| f | Atlas cannot read a worker's effective tool list remotely | thClaws `GET /v1/agent/info` returns skills, MCP servers and models, not tools (upstream request #179 still open) |
| g | No SSO; "OIDC extension point" is a sentence, not a design | `PROGRESS.md` "External confirmations", no spec or ADR |
| h | Three GUIs existed; one is now retired but nothing in either live repo records the decision | no mention of `atlas-control-web` in `atlas-control-plane` or `flow-designer` docs |
| i | flow-designer has no approver-first surface and cannot yet express gap d/e fields | `docs/ATLAS_LIMITATIONS.md` "P2 — A human gate has no approver and no deadline" (flow-designer `7ab7856`) |

## 3. Scope, in three tiers

### Tier A — build to full DoD (self-contained, codeable now)
`E1` guarantee matrix + permission-matrix check · `S1` status/positioning docs ·
`G2` tamper-evident audit log · `B1` restart recovery, atomic checkpoints and completion delivery ·
`G1` gate approvers (after B1 and ADR 0003 sign-off) ·
`G4` gate-required workers (after B1, G1 and ADR 0004 sign-off) · `E2` proof harness (hermetic part) ·
`U0` retirement/parity record · `U1` approver inbox · `U2` flow-designer adoption of G1/G4 ·
`U3` one-command demo stack · `W` wrap.

### Tier B — build to the boundary + readiness (blocked by a human or an external party)
`E2` live evidence run (needs the operator's machine, real thClaws workers and a model
key) · `G3` SSO/OIDC (parked, local Atlas users for now).

Cut: `U5` minimal ad-hoc test job in flow-designer (**cut by the owner on
2026-12-02**: flow-designer `PRODUCT.md` keeps ad-hoc job composition out of scope).

### Tier C — owner-led, no agent code
`L1` internal pilot charter · `L2` external confirmations · `L3` release decisions.
An agent may draft documents for these on request but never decides them.

### Explicitly NOT in scope
- New engine features (dynamic fan-out/map, timers, gate auto-expiry, new node types).
- Chat rooms, an embedded browser, or a mobile app for agent teams.
- Per-tool remote approval inside a job (needs a thClaws protocol that does not exist).
- Pooled multi-tenancy (`docs/adr/0001`), HA topology, a rating/billing engine.
- Changes to the embedded ops console beyond what a stage's docs require. flow-designer is
  the product GUI.
- Reviving `atlas-control-web`.

## 4. Sequence

```
S0   land this plan + prompts (docs index, commit)                    atlas
E1   guarantee matrix + permission-matrix check                       atlas   ← closes gaps a, b
S1   status + positioning docs, GUI decision record                   atlas   ← closes gap h (needs E1 ids)
G2   tamper-evident audit log                                         atlas   ← closes gap c
ADR  draft ADR 0003 / 0004 / 0005                                     atlas   (docs only)
B1   restart recovery, atomic checkpoints and completion delivery    atlas   (no ADR gate)
G1   gate approvers + approver role + decision receipts               atlas   ← gap d   (after B1; needs accepted ADR 0003)
G4   gate-required workers                                            atlas   ← gap e   (after B1 and G1; needs accepted ADR 0004)
E2   proof harness + first evidence run                               atlas + operator machine
U0   atlas-control-web retirement / parity record                     flow-designer (docs only)
U1   approver inbox (mobile-first)                                    flow-designer   (uses G1 when present)
U2   adopt G1 + G4 in the editor, Fleet and Users pages               flow-designer   (needs G1, G4)
U3   one-command demo stack                                           atlas + flow-designer runbook
W    wrap: ledger, changelog, v0.3.0 release notes draft, final report
— parked —
G3   SSO/OIDC                                                         atlas + flow-designer (owner parked; needs accepted ADR 0005 + IdP facts)
— cut —
U5   minimal ad-hoc test job                                          flow-designer (cut by the owner 2026-12-02)
— owner-led, in parallel from day one —
L1   pilot charter      L2   external confirmations      L3   release decisions
```

E1, G2 and U0 have no prerequisites and may start in any order. Land B1 before
G1 on its own branch. B1 can run while the ADRs await acceptance. G1 and G4 both edit
`atlas/workflows.py` and each add a migration, so run them one after the other, not in
parallel. E2 is re-runnable by design: run it once when its harness lands and again at the
close-out of every later G stage.

## 5. Definition of Done per stage

Tick the box (☐ → ✅) only when the DoD holds **and** the full gate is green.

| Stage | Definition of Done | New check |
|---|---|---|
| ✅ **S0** | Both docs indexed in `docs/README.md` (list + ASCII tree); exactly those three paths staged (the tree has unrelated untracked files — never `git add -A`); `check_docs` green; one `docs(plans)` commit. | `scripts/check_docs.py` (existing) |
| ✅ **E1** | `docs/specs/guarantee-matrix.md`: every governance claim has an id (`GM-xx`), exactly one level (`enforced-atlas` · `enforced-worker` · `declared` · `not-guaranteed`), the mechanism (file + symbol), the hermetic check that proves it (script + function) and its limits. All seed rows in [§6.0](#60-e1--seed-rows-for-the-guarantee-matrix) are resolved against code; a row whose proof is missing gets the check written — at minimum the role × route permission matrix including approval decisions denied to `viewer`/`auditor`. No behavior change in `atlas/`. | `scripts/check_guarantees.py`: (a) fails when an `enforced-atlas` row cites a script not wired into `scripts/gate.sh` or a function that does not exist; (b) table-driven role × route test against a hermetic server, with expectations written by hand in the check (not imported from `ROLE_PERMISSIONS`) |
| ✅ **S1** | `docs/status-en.md` + `docs/status-th.md` with identical heading structure: what Atlas is (a process control plane, not an agent workspace); shipped capabilities, each linked to a `GM-xx`; what is not guaranteed; components and repos; the GUI decision (flow-designer = product GUI, embedded console = minimal ops fallback, atlas-control-web retired 2026-11-30); a dated layer comparison with sources re-verified on the writing day. `PRODUCT.md`, the `README.md` status line and `docs/README.md` updated. Any doc that still describes shipped engine features as future work gets a "superseded by status" banner. Docs only. | extend `scripts/check_docs.py`: EN/TH heading parity for the status pair; every `GM-xx` cited exists in the matrix |
| ✅ **G2** | Per [§6.3](#63-g2--tamper-evident-audit-log): new migration adds `prev_hash`/`row_hash` to `audit_log` and backfills existing rows in id order; **every** audit writer goes through one helper that chains inside the same transaction (including the in-transaction job-terminal insert at `atlas/db.py:2952`); `GET /api/audit/verify` (`audit.read`) reports `{ok, count, head_id, head_hash, first_bad_id}`; `python3 -m atlas.admin audit-verify`; a signed audit export + offline verify mirroring the usage export; audit rows gain the two hash fields (additive). **Also in G2 (owner decision 2026-11-30, §8):** run pause / plain resume / cancel — including the approval cancellation a cancel causes — and `POST /api/workflows/{id}/test-approval-webhook` write an audit row with the acting identity; GM-07 Claim + Limits updated. openapi + api-reference EN/TH, concepts EN/TH, threat model, backup-restore runbook updated. | `scripts/check_audit_chain.py`: fresh DB verifies; a legacy DB without hashes migrates and verifies; editing a row, deleting a middle row, and reordering are each detected at the right id; concurrent writers leave a valid chain; signed export verifies and a tampered one fails; run pause / resume / cancel and the webhook test each leave an audit row carrying the caller |
| ✅ **ADR** | `docs/adr/0003-human-gate-approvers.md`, `0004-gate-required-workers.md`, `0005-sso-oidc.md` drafted from §6.1, §6.2, §6.4 — decision, forces, alternatives rejected, API surface, migration, threat-model delta, open questions. Indexed. **Then stop: no code for G1/G4/G3 until the owner marks the ADR `Accepted`.** | `scripts/check_docs.py` |
| ✅ **B1** | **Restart recovery, atomic checkpoints and completion delivery.** Land before G1 on its own branch through the standard mutation, gate, lint and independent review loop. Additive only, with no ADR gate. Restart reconciliation scans queued, running and paused runs without a history cap and skips stale running attempts for completed nodes. A paused run with an in-flight worker or manager moves to the existing `recovery_required` state and records `counters.recovery`. Plain `POST /api/workflow-runs/{run_id}/resume` returns the existing 400 `workflow run requires explicit retry_interrupted authorization`. `cancel_run` requests cancellation of active jobs linked to interrupted attempts. **Atomic terminal checkpoint (owner-approved 2026-12-01):** commit the node outcome, events and edges, and queue and counters together, including the failed-run transition on stop-on-first-failure. Recover missing completion delivery alongside unrelated delivery rows. Update OpenAPI, API reference and concepts EN/TH, GM-28, status EN/TH, delivery recovery docs, threat model and CHANGELOG. | In `scripts/check_workflows.py`, use `check_paused_attempt_recovery` for restart authorization and the state-filtered scan, `check_clean_pause_recovery` for stale attempts, `check_cancel_interrupted_callback` for interrupted-job cancellation, and `check_terminal_checkpoint_recovery` for crash cuts of successful and failed visits. Restore the paused-run skip, bypass explicit authorization, restore the capped scan or remove its state filter, stop skipping completed nodes, omit interrupted jobs, and split each terminal checkpoint into separate commits. Use `check_budget_and_failure_policy` to catch omitted failed-run fields, error payload, usage and notification, `check_joins_and_fan_out` for the aliased join payload, and `check_terminal_checkpoint_write_error` for rolled-back checkpoint failure. In `scripts/check_outbound.py::main`, restore the unrestricted delivery join to verify the missing-completion check. |
| ✅ **G1** | After B1 and ADR 0003 = Accepted, implement the binding ADR. **Owner-approved exceptions to AGENTS.md's all-`/api/*`-changes-are-additive rule:** N1 (200 → 401) refuses any failed `Authorization` header on bypass-enabled loopback, including empty, non-Bearer and duplicate headers. A valid bearer selects its identity and only an absent header uses `local`. D2 (500 → 401) rejects an uncomparable bearer or selected event-stream query token in every bypass mode. Both use the existing `{"error":"unauthorized"}` body. Preserve query precedence and other bypass-off auth responses. D1 resolves the eligible name/role union, skipping directory misses, with `empty_eligible_set` when nothing remains after requester exclusion. Only structural `invalid_shape` or `role_cannot_decide` forces an empty set under N2. An unstaffed gate parks restricted and alerts immediately through `notify/`. Keep typed authoring validation with fixed error precedence and allow status-only PUTs to draft/disabled. Require reasoned admin opt-in, persist requester exclusion and audit every eligibility refusal. Return the decision and trigger receipts. Scope the GM-06 and GM-17 guarantees in light of headerless `local` admin access and wildcard CORS under the bypass. Document console reset, reload and sign-in behavior in `.env.example` and the deployment notes, and stale bearers and forwarded auth headers in the demo docs. Keep `atlas/static/` unchanged. | `scripts/check_gate_approvers.py` and `notify/check_notify.py` cover the ADR's checks and mutations, including account attribution and RBAC, headerless `local`, bad-header and duplicate-header 401s, bypass-off comparison regression and event-stream precedence. The non-loopback case may patch the handler's peer address. Cover partial and total directory drift, structural failures, reason precedence, demotion, decision method and non-NULL event payload alongside B1 completion recovery. Add the fifth hand-written role column to `scripts/check_guarantees.py`. |
| ✅ **G4** | After B1, G1 and ADR 0004 = Accepted, implement the binding ADR. Validate the immediate gate predecessors or sole gate-only `all` join, with G1 approvers and requester exclusion. Recheck admission against the run snapshot and live flag. Emit the boolean on every Worker, refuse replay of an already-dispatched visit at every admission (restart or a paused failure without restart) and bound only preview denial audit. An API trigger fire stamps the firing account as requester (amends ADR 0003). Move the docs named in the ADR. | `scripts/check_gate_required.py`: cases and mutations in ADR 0004, including never-dispatched versus already-dispatched visits, paused restart/plain resume, a paused failure without restart, the API-fire requester, and a second crash. |
| ✅ **E2** | `poc/governance_proof/` (README, `setup.py`, `run.py`): one scenario per `enforced-*` matrix row that can be shown end to end, in two modes — `--mock` (in-repo mock worker, hermetic) and `--live` (operator-supplied Atlas + two real thClaws workers built by agent-builder: one read-only, one publisher). `--live` writes `docs/evidence/<date>-atlas-<sha>-thclaws-<version>.md` plus JSON, redacted (ids, states, tool names and hashes only — never tokens, prompts or outputs). Mock output is labelled MOCK and never written under `docs/evidence/`. The live run itself is an operator step; the agent prepares the exact commands and never fabricates a result. | `scripts/check_governance_proof.py` (mock mode) + assertion that every `enforced-atlas` row is either covered by a scenario or marked `hermetic-only` in the matrix |
| ✅ **U0** | flow-designer `docs/ATLAS_CONTROL_WEB_RETIREMENT.md`: capability-by-capability comparison of the retired console against flow-designer, with a disposition for every difference (see §9), plus the retirement facts. `PRODUCT.md` and `docs/README.md` point to it. Docs only. | — (docs only) |
| ✅ **U1** | flow-designer route `/approvals`: pending approvals across runs, newest first, usable on a 380 px viewport; each item shows gate label and reason, run, age and reminder level, and links to what is under review; approve / reject / choose with confirmation; explicit loading, empty, error and forbidden states. Reuse `listApprovalsFn`/`decideApprovalFn`. Add `approver` to `ATLAS_ROLES` and role labels so login and `/api/me` accept this role. Approver decisions are API-only until U1. With G1, list `eligible=me` and show `decided_by`, `decided_by_username` and `decided_via` on decisions. On run detail, show the trigger and its creator on trigger-started runs and show “No eligible approver” for pending unstaffed gates using the `approval_unstaffed` event. Flow-designer is the only UI that can send an admin override with explicit `override: true` and a mandatory `reason`. Show distinct states for `403 approval_not_eligible` and `400 invalid_override_reason`. See [ADR 0003](../adr/0003-human-gate-approvers.md). A user with only `read` + `approvals.decide` gets a usable navigation. | Unit and contract tests cover approver login and `/api/me` and the decision method. One Playwright spec at a mobile viewport. |
| ✅ **U2** | flow-designer adopts G1 + G4: gate inspector edits `approvers` (replacing the current "no approver" notice); Users page offers the `approver` role; Fleet shows and (admin only) sets `gate_required`; Atlas validation errors for unguarded nodes surface in the editor. Map `403 worker_gate_required` and `400 workflow_worker_gate_required` to their own states: today `src/lib/atlas-api.server.ts` turns every 403 into `forbidden`, which pack import and AI draft present as a role problem. `docs/BACKEND_INTEGRATION.md` and `docs/ATLAS_LIMITATIONS.md` updated (approver part of the P2 item resolved; the deadline part stays open). Contract tests requalified against the new Atlas SHA. | unit + contract + e2e for each surface |
| ✅ **U3** | `scripts/demo_stack.py` in Atlas: one command starts Atlas on a temporary DB with a scripted mock worker, imports the bundled packs, and leaves one run parked at a human gate — real Atlas, no fabricated client-side data. flow-designer `docs/runbooks/demo-stack.md` shows how to point the GUI at it. | `scripts/check_demo_stack.py`: boots, seeds, `/healthz` ok, one run in `waiting_for_human`, clean shutdown |
| ✅ **W** | `PROGRESS.md` ledger and `CHANGELOG.md` Unreleased reflect every stage; `docs/RELEASE_NOTES_v0.3.0.md` + `-th.md` drafted (tagging and release are L3); full gate + lint green from a clean tree; final report of done vs readiness-with-reason and the open decision register. | `scripts/gate.sh` + `scripts/lint.sh` |
| ☐ **G3** *(parked)* | Keep local Atlas users. Resume only with owner go-ahead, accepted ADR 0005 and confirmed IdP facts. Implement the Atlas side with a hermetic mock-IdP check before the flow-designer sign-in entry point. | `scripts/check_sso.py` |
| ✂️ **U5** *(cut 2026-12-02)* | **Cut by the owner on 2026-12-02** (recorded in flow-designer `98d40e2`); ad-hoc job composition stays out of scope in flow-designer `PRODUCT.md`. Scope it would have had: after an explicit scope decision and G4, a minimal "send a test job" action for `jobs.run` holders with a routing preview and the existing live job view; flow-designer `PRODUCT.md` scope line updated in the same change. | unit + contract + e2e |

> Every row also carries its docs deliverable (see §7). "Done" is never code-only.

## 6. Design notes and ADRs

The G1 and G4 summaries reflect the decisions in §8. Their ADRs become
binding when accepted. G3 stays parked under ADR 0005.

### 6.0 E1 — seed rows for the guarantee matrix

Resolve each against code; do not copy the level from this table without checking.

| Id | Claim | Expected level |
|---|---|---|
| GM-01 | A run stops at a human gate until a decision is recorded, and the stop survives an Atlas restart | enforced-atlas |
| GM-02 | Rejecting a gate fails the run; a decided approval cannot be decided twice | enforced-atlas |
| GM-03 | Policy caps stop a run: jobs, iterations, attempts per node, minutes, budget units, human check after N iterations | enforced-atlas |
| GM-04 | A workflow can only use workers/workspaces on its allow-lists | enforced-atlas |
| GM-05 | A draft definition can only test-run; a disabled one cannot run | enforced-atlas |
| GM-06 | Each role can do exactly what the permission table says (incl. who may decide approvals, manage workflows, read audit) | enforced-atlas — **check missing today** |
| GM-07 | State-changing actions are recorded with the acting identity; the API offers no way to edit or delete audit rows | enforced-atlas |
| GM-08 | Audit rows cannot be altered without detection | not-guaranteed → enforced-atlas after G2 |
| GM-09 | Usage exports and solution packs are signed and verifiable offline | enforced-atlas |
| GM-10 | A file handoff delivers exactly the declared set (size + SHA-256) or fails | enforced-atlas |
| GM-11 | Outbound deliveries are signed and limited to an allow-list; inbound envelopes carry provenance | enforced-atlas |
| GM-12 | A worker callback is accepted only with the per-job HMAC | enforced-atlas |
| GM-13 | One instance serves one tenant; core tables carry no tenant id | enforced-atlas |
| GM-14 | Atlas never stores model keys; worker tokens are encrypted at rest | enforced-atlas |
| GM-15 | A worker only has the tools its package allows | enforced-worker (thClaws `allowedTools`, verified at 0.138.0 and 0.146.0; packaged and audited by agent-builder); Atlas cannot verify it remotely |
| GM-16 | A human approves each tool call inside a job | not-guaranteed (no remote approval protocol); mitigation is GM-18 |
| GM-17 | Only the assigned approver can decide a given gate | not-guaranteed → enforced-atlas after G1 |
| GM-18 | A privileged worker runs only behind an approved human gate | not-guaranteed → enforced-atlas after G4 |
| GM-19 | A gate expires or escalates by itself | not-guaranteed (reminders only) |
| GM-20 | Atlas keeps running when its host fails | not-guaranteed (single process + SQLite; backup/restore documented) |
| GM-21 | Users sign in with the organisation's identity provider | not-guaranteed until G3 |

### 6.1 G1 — gate approvers (ADR 0003)

B1 must land first. [ADR 0003](../adr/0003-human-gate-approvers.md) is the
binding spec once its status is Accepted.

- An out-of-set admin needs explicit boolean opt-in and a valid mandatory
  reason. Persist the excluded requester with eligibility for each visit.
  Every eligibility refusal or invalid override reason is audited.
- With the loopback bypass enabled, a valid bearer selects its identity, an
  absent `Authorization` header uses `local`, and any present header that
  fails authentication returns the existing 401 body
  `{"error":"unauthorized"}` (N1). This includes well-formed non-Bearer schemes,
  empty headers and duplicate headers. D2 uses the same 401 for an
  uncomparable bearer or selected event-stream query token in every bypass
  mode. Keep other bypass-off authentication responses and existing query
  precedence. The hermetic non-loopback case may patch the handler's peer
  address.
- ID-less identities remain ineligible on restricted gates. With the bypass
  on, a headerless `local` admin can create an account and use it to override
  a restricted gate, with audit. The pre-existing wildcard CORS default
  allows the headerless path from any page in the developer's browser.
  Restricted gates and bad-header 401s serve attribution and UX in this
  mode. The security guarantee holds in production with the bypass off.
- Record the dev DB reset behavior in `.env.example` and the deployment notes.
  A shared console API call clears a stale token on 401 and opens sign-in,
  pausing polling. Reload enters as headerless `local` after the token
  clears, which is needed when the reset DB has no accounts. Sign out from
  `local` before signing in as a real account. Direct downloads show
  `HTTP 401` and SSE shows `stream failed (401)` without clearing the token.
  Keep `atlas/static/` unchanged. Document the 401 for configured stale
  bearers in the AI draft, permit and booth demos, and for proxies or tunnels
  forwarding non-Atlas authorization such as Basic.
- Every Approval carries `decided_by`, `decided_by_username` and `decided_via`. Trigger
  creator ID and username are captured at creation and exposed on triggers
  and new trigger-started runs. Historical runs receive no backfill.
- Apply the ADR's typed selector rules to saves, activation, validation,
  packs and AI draft/repair. Apply the ADR's fixed error order for competing rules
  and failing gates. Permit status-only PUTs to draft or disabled even when
  stored selectors are invalid. At approval creation (D1), resolve the union
  of eligible names and roles and skip missing, inactive and non-deciding
  named accounts. Use unstaffed cause `empty_eligible_set` when no matches
  remain after requester exclusion. Only `invalid_shape` and
  `role_cannot_decide` force restricted empty eligibility with a structural
  diagnostic under N2. Add the immediate unstaffed alert, its `notify/`
  handling and docs, and prove it cannot mask completion recovery.
  Named-approver routing remains outside G1.

### 6.2 G4 — gate-required workers (ADR 0004)

B1 and G1 must land first. [ADR 0004](../adr/0004-gate-required-workers.md) is
the binding spec once its status is Accepted.

- Validate immediate predecessors in place of a separate reachability or
  cycle analysis. Require direct guarding gates or a sole gate-only `all`
  join, with valid G1 approvers and `exclude_requester: true` at each gate.
  Recheck the snapshot and live flag at pre-push, submit and outbound admission.
- Every public Worker carries a JSON boolean. Refuse the winning marked
  route without authority. Audit every refusal except for the bounded
  route-preview audit.
- After restart, a visit with no attempt or job may use its existing gate
  release under B1's ordinary recovery rules. A visit that reached running
  or has a job requires a fresh guarded run. Verify both outcomes across
  resume and reconcile paths and a second crash.

### 6.3 G2 — tamper-evident audit log

- **Chain:** `row_hash = SHA-256(prev_hash ‖ canonical(id, action, actor, resource_type,
  resource_id, details, created_at))`, computed inside the writing transaction. Unkeyed on
  purpose: no key custody or rotation problem inside the chain.
- **Anchor:** integrity comes from comparing the current head with a head recorded
  earlier somewhere else. Ship (a) the head in `GET /api/audit/verify` and (b) a signed
  export (HMAC with `ATLAS_SECRET_KEY`, same construction as `create_signed_usage_export`,
  `atlas/usage.py:140`) that carries the head.
- **State the limit honestly in the threat model:** this detects modification, deletion
  or reordering of any row covered by a previously recorded head; it cannot detect
  truncation or rewriting of a tail that was never anchored. Recording heads off-box
  (for example by Fleet during `usage-pull`) is the natural follow-up and is **not** in G2.
- **Migration order:** steps `014` and `016` insert audit rows directly; the new step
  runs after them and backfills, so fresh and legacy databases end in the same state.

### 6.4 G3 — SSO (ADR 0005, design only for now)

The owner deferred IdP integration on 2026-12-01. Keep local Atlas users,
sessions and API tokens. G3 stays parked.

flow-designer must not become a second auth system (its `CLAUDE.md`, ADR 0001), and Atlas
core must stay stdlib-only, which rules out local JWT signature verification. Options the
ADR must compare:

- **A (recommended):** OIDC authorization-code flow completed **inside Atlas**. The
  browser redirect is handled by flow-designer as transport only; Atlas exchanges the code
  at the IdP token endpoint over TLS and, as OIDC Core §3.1.3.7 permits for tokens received
  directly from the token endpoint, relies on TLS server validation instead of verifying
  the ID-token signature. Atlas maps the subject to a pre-provisioned Atlas user and issues
  its normal session token; roles stay Atlas-managed.
- **B:** trusted reverse-proxy identity header, for sites that already run an
  authenticating proxy.
- **C (rejected by the rules above):** an OIDC library in flow-designer.

If G3 is reopened, the organisation needs to supply the issuer and client registration,
the claim that carries the username, the provisioning policy (pre-provisioned vs first-login),
logout semantics, and whether a local break-glass admin remains.

## 7. Execution contract

1. **One stage at a time, on its own branch** off `main` (`feat/g2-audit-chain`, …).
   Commit when the stage's gate is green. **Do not push and do not open a PR unless the
   owner asks.** Never rewrite pushed history in flow-designer (it is connected to Lovable).
2. **The per-stage loop is the one in the thClaws adoption prompts:** implement →
   mutation-test every new check (break the code, the gate must go red, restore) →
   `./scripts/gate.sh` → `./scripts/lint.sh` → independent review by a fresh reviewer
   context → fix → re-run → tick the box here + one row in `PROGRESS.md` → commit.
3. **ADR gates are hard stops for G1, G4 and G3.** Wait for the relevant
   `Status: Accepted` before its code begins. B1 has no ADR gate.
4. **House rules are unchanged** (`AGENTS.md`): stdlib-only core; no framework or build
   step in the embedded dashboard; additive `/api/*` changes with the two owner-approved
   G1 exceptions in §5; silo invariant; never log,
   store or return tokens or model keys; gate-marker substrings preserved; a new trust
   boundary or assumption updates `docs/specs/threat-model.md`.
5. **flow-designer stages follow flow-designer's rules** (`CLAUDE.md`, `AGENTS.md`,
   `docs/CHECKLIST.md`): Atlas is the only authorization authority; server functions call
   typed, fixed Atlas operations; every phase stops at its gate for the owner's
   confirmation. Each U stage first writes its own short plan under `flow-designer/docs/`
   in that repo's house style.
6. **Scope discipline.** Do exactly the stage's DoD. Work excluded by §3 or by
   the “Threat-model delta and scope” sections of [ADR 0003](../adr/0003-human-gate-approvers.md#threat-model-delta-and-scope)
   and [ADR 0004](../adr/0004-gate-required-workers.md#threat-model-delta-and-scope) needs a
   human go-ahead. If a DoD cannot be met as written, stop and report.
7. **Docs move with code**, in the same commit: every `/api/*` change updates
   `openapi.yaml` + `api-reference-en.md` + `api-reference-th.md`; EN + TH parity for the
   bilingual families; the guarantee matrix row for the behavior; `docs/README.md` for any
   new doc.
8. **Evidence is never invented.** A live result is recorded only from a real run on the
   operator's machine. If the agent cannot run a live step it hands over the exact
   commands and leaves the evidence file absent.
9. **This repository is public.** Pilot details, customer names, internal figures and
   commercial terms stay out of it (the existing `.gitignore` already keeps internal plans
   local).

## 8. Decision register

Owner decisions below record scope. ADR acceptance remains a separate gate.

| Question or decision | Affects | Outcome or current default | Decide / confirm with |
|---|---|---|---|
| Gate expiry or automatic decision on timeout | GM-19 | not built; reminders only | owner |
| Off-box anchoring of the audit head (cadence, who records it) | G2 follow-up | head + signed export now; Fleet anchor later | owner / NT security |
| Ad-hoc job composition in the GUI | U5 | cut: not built and stays out of scope (flow-designer `PRODUCT.md`; recorded in flow-designer `98d40e2`) | decided by owner 2026-12-02 |
| Tool list / permissions in the worker capability snapshot; remote per-tool approval | GM-15, GM-16 | unavailable; G4 is the mitigation | thClaws upstream (#179 and a new request) |
| CDR schema · provisioning target · BYOK save-key endpoint · HA | carried over from `ga-completion-plan.md` §7 | unchanged | NT billing / NT infra / thClaws |
| Pilot scope, owner, success measures, data boundary | L1 | internal charter kept outside this repository | owner |
| flow-designer requests after U3 (non-blocking): (1) the demo's gate sets `approvers` with `exclude_requester` so the demo shows separation of duties; (2) `scripts/check_demo_stack.py` runs from an export that is not a git checkout | U3 follow-up | done: the demo patches its stored copy of the workflow so the `review` gate has `approvers` `{"roles": ["approver"], "exclude_requester": true}` (bundled pack untouched), and the check snapshots a non-git export by walking the tree | built at the owner's request 2026-12-03 |
| Atlas v0.3.0 tag; flow-designer release gate and deployment inputs; agent-builder PR #12 | L3 | Atlas v0.3.0 released on the owner's decision 2026-12-04 (version bump, `CHANGELOG.md` `[0.3.0]`, notes no longer draft; tag `v0.3.0` on the release merge commit); flow-designer's release gate and deployment inputs and agent-builder PR #12 remain open | owner |
| Unaudited run control (pause / resume / cancel, incl. the approval cancellation a cancel causes) and test-approval-webhook, found in E1 (GM-07 Limits) | G2 | fix together with G2 | decided by owner 2026-11-30 |
| E1 downgrades of GM-09, GM-13, GM-14, GM-15 with narrower rows GM-22..GM-26 | S1, E2 (E2 labels GM-26, not GM-15, as enforced-worker) | accepted | decided by owner 2026-11-30 |
| ADR 0003 — gate approvers | G1, U1, U2 | Explicit reasoned override with requester exclusion, creation-time trigger creator and new-run-only receipts, decision receipts and unstaffed alert through `notify/`. Audit every denied attempt. See §6.1 and ADR 0003. | decided by owner 2026-12-01 |
| ADR 0003 N1 — loopback bearer precedence and failed credentials | G1 | Option B. A valid bearer selects its identity. On bypass-enabled loopback, an absent `Authorization` header uses `local` and any failed header, including empty, non-Bearer and duplicate headers, returns the existing HTTP 401 with `{"error":"unauthorized"}` (200 → 401). Keep event-stream query-token handling as specified in ADR 0003. Update GM-06 Limits and add the fifth independent route expectation for `approver`. | decided by owner 2026-12-01 |
| ADR 0003 N2 — structurally invalid stored selectors | G1 | Only `invalid_shape` and `role_cannot_decide` force a restricted empty snapshot independent of directory matches. Audit the structural reason and include it in the unstaffed alert. | decided by owner 2026-12-01 |
| ADR 0003 N3 — decision method | G1, U1 | Store and return `decided_via` and keep the override reason in audit. U1 displays the method and adds `approver` to its role list and labels so the user can sign in. | decided by owner 2026-12-01 |
| ADR 0003 D1 — directory drift | G1 | At approval creation, resolve the eligible name/role union and skip named users who no longer match. If no match remains after exclusion, use `empty_eligible_set`. Named-user errors remain authoring validation errors under the ADR's save, activation and pack rules. | decided by owner 2026-12-01 |
| ADR 0003 D2 — uncomparable credentials | G1 | In every bypass mode, an uncomparable bearer or selected event-stream query token gets the existing HTTP 401 with `{"error":"unauthorized"}` (500 → 401). Preserve credential selection and other bypass-off auth responses. | decided by owner 2026-12-01 |
| ADR 0004 — gate-required workers | G4, U2, U5 | Validate qualifying immediate predecessors, always serialize the boolean, and distinguish queued from already-dispatched visits at every admission, including a paused failure without restart. Bound only preview denial audits. See §6.2 and ADR 0004. | decided by owner 2026-12-01 |
| ADR 0004 decision 12 — requester of an API trigger fire | G4, ADR 0003 | The firing account is the requester of a run started through the fire route. Scheduler and internal event fires keep `system:trigger`. Amends ADR 0003. | decided by owner 2026-12-01 |
| ADR 0004 decision 13 — run inputs after a guarding release | G4, GM-18 | Accept the risk: an approval does not freeze artifacts or files; documented in GM-18 and the threat model. | decided by owner 2026-12-01 |
| ADR 0005 — IdP integration | G3 | Defer IdP integration and retain local Atlas users, sessions and API tokens. G3 stays parked. | decided by owner 2026-12-01 |
| Paused-run replay gap and completion-delivery reconciliation gap | B1, G1, G4 | Fix both in independent stage B1 on its own branch before G1, with hermetic checks, mutation tests and independent review. | decided by owner 2026-12-01 |
| Terminal node checkpoint and restart recovery follow-through | B1 | Commit the node outcome, events and edges, and queue and counters in one transaction. Cancel active jobs of interrupted attempts when cancelling their run, skip stale attempts for completed nodes, and scan queued, running and paused runs without a history cap. | decided by owner 2026-12-01 |

## 9. atlas-control-web retirement record

Retired on 2026-11-30 in favour of flow-designer. The GitHub repository is archived
(read-only) at `8e86aa6`; the local copy holds one further commit (`4f39635`, which records
work left uncommitted since 2026-10-06) that exists only on the owner's machine. Disposition of what only
that console had (to be confirmed row by row in U0):

| Capability | Disposition | Stage |
|---|---|---|
| "Command" — ad-hoc job composer with routing preview | Not ported by default; flow-designer lists it as out of scope and it is an ungated path until G4. U5 (a minimal test-job action) was cut by the owner on 2026-12-02. | U5 (cut) |
| Client-side demo mode with fabricated data | Not ported. Replaced by a demo stack that runs the real product against a mock worker: Atlas `scripts/demo_stack.py` (#70) and flow-designer `docs/runbooks/demo-stack.md` (`6f411a2`). | U3 ✅ |
| Worker `sync_mode` control | Not ported by default. Since the T9b file-handoff work `sync_mode` only feeds the advisory busy probe; the API remains. | — |
| Static single-page deployment without a Node server | Not carried over. The embedded ops console remains the no-build fallback. | — |
| Fixes in `4f39635` (role-gated reads, draft vs active runs, error surfacing, JSON input validation) | Confirmed in U0 against flow-designer code and tests: all four are present. The one gap, a trigger fire on a non-runnable workflow reporting "Fire accepted", was closed by flow-designer follow-up F1 (`b277a53`, 2026-12-02). See flow-designer `docs/ATLAS_CONTROL_WEB_RETIREMENT.md`. | U0 ✅ |

## 10. Gates

- **Atlas:** `./scripts/gate.sh` (hermetic, offline, stdlib-only; Python 3.11+ and node)
  and `./scripts/lint.sh` (pinned ruff/bandit/mypy through `uvx`). New checks are appended
  to `gate.sh`: `check_guarantees.py`, `check_audit_chain.py`, `check_gate_approvers.py`,
  `check_gate_required.py`, `check_governance_proof.py`, `check_demo_stack.py`.
  `check_docs.py` reads `git ls-files` — stage a new doc by path (`git add <path>`) before
  running it. Never `git add -A`: the working tree holds unrelated untracked files.
- **flow-designer:** `bun run lint && bun run typecheck && bun run test &&
  bun run test:contract && bun run scan:bundle && bun run build`, plus `bun run test:e2e`
  for any stage that adds a route or a mutation.

## 11. Definition of "all done"

Every Tier A stage is ticked with a green gate and a commit on its branch; the three ADRs
are either accepted and implemented or explicitly parked with the owner's reason; one
live evidence file exists under `docs/evidence/` or the exact commands to produce it have
been handed to the operator; the guarantee matrix, the status docs, the threat model and
`PROGRESS.md` agree with the code; and the decision register in §8 is current.
