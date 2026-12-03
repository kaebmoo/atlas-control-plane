# Governance Proof — Spin Prompts (S0 → E1 → S1 → G2 → ADR → B1 → G1 → G4 → E2 → U0 → U1 → U2 → U3 → W)

Ready-to-run prompts that drive a coding agent (Claude Code) through
[../plans/governance-proof-plan.md](../plans/governance-proof-plan.md). The plan file sets the
sequence and DoD (B1 before G1); these prompts only scope, sequence and set the stop
conditions. Accepted ADRs bind G1 and G4.

> Run **Shared Preamble + one stage block** per session — or paste one of the
> [kickoff prompts](#kickoff-prompts-paste-ready) below, which make the agent load both
> from this file by itself.
> - `S0`, `E1`, `S1`, `G2`, `ADR`, `B1`, `G1`, `G4`, `E2`, `U3`, `W` run in **atlas-control-plane**;
>   `U0`, `U1`, `U2` run in **flow-designer**.
> - `G1`, `G4` (and the parked `G3`) are **ADR-gated**: they must not start until the
>   owner has set the ADR to `Status: Accepted`.
> - `B1` has no ADR gate. Land it before G1 on its own branch.
> - The live half of `E2` spends real model money and needs the operator's machine.
> - `G3` is parked at the bottom; do not run it without the stated go-ahead. `U5` was cut by the
>   owner on 2026-12-02; its block below is kept for the record only.

---

## Kickoff prompts (paste-ready)

Each prompt below is all the operator has to paste. It makes the agent read this file and
apply the Shared Preamble itself, so the preamble never has to be pasted by hand.

### K1 — first session: land the docs (S0)

```text
Repo: /Users/seal/Documents/GitHub/atlas-control-plane

Read first, in this order:
1. AGENTS.md
2. docs/plans/governance-proof-plan.md
3. docs/prompts/governance-proof-spin-prompts.md

Files 2 and 3 are new and untracked. Treat the "Shared Preamble" in file 3 as binding
for this session (house rules, per-stage loop, hard stops).

Execute stage S0 exactly as its block in file 3 says. Stage only the three paths it
names — never `git add -A`. Commit on the branch it names. Do not push.

Report back in Thai: what changed, the check_docs result, and the commit.
```

### K2 — any Atlas stage (replace `<STAGE>` with E1, S1, G2, ADR, B1, G1, G4, E2, U3 or W)

```text
Repo: /Users/seal/Documents/GitHub/atlas-control-plane

Read first, in this order:
1. AGENTS.md
2. docs/plans/governance-proof-plan.md
3. docs/prompts/governance-proof-spin-prompts.md

Treat the "Shared Preamble" in file 3 as binding for this session.

Execute stage <STAGE>. Its row in plan §5 is the Definition of Done; its block in file 3
is the scope. Follow the per-stage loop in order, including the mutation tests and the
independent review. One stage only — stop when it is committed.

Branching: start from main. If the plan docs or an earlier stage are not merged into
main yet, branch from the branch that has them and say so in the report.

Do not push and do not open a PR. If a hard stop applies, stop and ask me.
Write code, commits and docs in the repo's language; report back in Thai.
```

### K3 — any flow-designer stage (replace `<STAGE>` with U0, U1 or U2)

```text
Repo: /Users/seal/Documents/GitHub/flow-designer

Read first, in this order:
1. CLAUDE.md and AGENTS.md of this repo (binding)
2. ../atlas-control-plane/docs/plans/governance-proof-plan.md
3. ../atlas-control-plane/docs/prompts/governance-proof-spin-prompts.md

Treat the "Shared Preamble" in file 3 as binding for this session, together with this
repo's own rules.

Execute stage <STAGE>. Its row in plan §5 is the Definition of Done; its block in file 3
is the scope. One stage only. Stop at the phase gate for my confirmation, as CLAUDE.md
requires.

Do not push and do not open a PR. Never rewrite pushed history. If a hard stop applies,
stop and ask me. Report back in Thai.
```

Notes for the operator:
- Before `G1` or `G4`, set the matching ADR to `Status: Accepted` and ensure
  the stage's prerequisites have landed.
- To let the agent publish its work, replace the "Do not push…" line with
  `After the commit, push the branch and open a PR against main.`

---

## Shared Preamble (paste first, every session)

```text
Repos (all under /Users/seal/Documents/GitHub):
  Atlas          atlas-control-plane   — the plan and most stages
  flow-designer  flow-designer         — the product GUI (U stages)
  thClaws        thClaws               — worker runtime; READ-ONLY reference, never edit
  agent-builder  agent-builder         — package factory; READ-ONLY reference, never edit
Retired:         _archive/atlas-control-web — READ-ONLY reference for U0 only; never edit,
                 never revive, never copy code out of it without the owner asking.

Atlas needs Python 3.11+ (datetime.UTC) and node. flow-designer uses bun + vite +
vitest + playwright. Start every stage from a clean, up-to-date `main` with that repo's
gate passing, on a NEW branch named for the stage (e.g. feat/g2-audit-chain).

Read FIRST, before editing, in this order:
- atlas-control-plane/AGENTS.md                              (invariants + workflow)
- atlas-control-plane/docs/plans/governance-proof-plan.md    (§5 is the DoD, §6 holds
  design notes, §7 is the execution contract. The accepted ADRs define the design.)
- The ADR for your stage, if it has one (docs/adr/0003…0005). If its status is not
  "Accepted", STOP.
- The files named in your stage block. Line anchors are for Atlas tree 375ac85 and
  flow-designer tree 7ab7856 — grep by name if they have drifted.
- scripts/gate.sh, and one existing check as a template: scripts/check_usage.py for
  API + DB behavior, scripts/check_workflows.py for engine behavior.
- For U stages also: flow-designer/CLAUDE.md, AGENTS.md, docs/CHECKLIST.md,
  docs/BACKEND_INTEGRATION.md, docs/ATLAS_LIMITATIONS.md.

House rules (binding — the gate and the review will catch violations):
- Atlas core is Python stdlib ONLY. The embedded dashboard has no framework or build
  step; this plan adds NO UI to the embedded console. Preserve its gate-marker substrings.
- Keep /api/* changes additive and preserve existing paths and response shapes.
  G1 has two owner-approved status-code exceptions, N1 and D2 in ADR 0003.
- No tenant_id in atlas/ core. Never log, store or return tokens or model keys.
- Schema changes: append a NEW numbered step to MIGRATIONS (atlas/db.py:783). Never edit
  a shipped step. Every step is idempotent and a legacy DB must migrate forward.
- Every non-trivial behavior gets ONE hermetic check (own temp DB, ephemeral port, mock
  worker) appended to scripts/gate.sh — both the py_compile list and the run list — and it
  is MUTATION-TESTED: break the code, prove the gate goes red, restore.
- Docs move with code, in the same commit: any /api/* change updates
  docs/specs/openapi.yaml + api-reference-en.md + api-reference-th.md (EN + TH parity,
  never English only); the matching row in docs/specs/guarantee-matrix.md; the threat
  model for any new trust boundary; docs/README.md (list + ASCII tree) for any new doc.
- flow-designer: Atlas is the only authorization authority; server functions call typed,
  fixed Atlas operations; client code never imports *.server.ts; never hand-edit
  src/routeTree.gen.ts (and if you regenerate it, keep the trailing
  `declare module '@tanstack/react-start'` block); do not commit a reinstalled bun.lock;
  never rewrite pushed history (the repo is connected to Lovable).
- This repository is PUBLIC. No pilot details, customer names, internal figures or
  commercial terms.
- Evidence is never invented: a live result is recorded only from a real run.

Per-stage loop (run in exactly this order; never skip a step):
1. Implement the stage to its DoD in plan §5 — nothing more.
2. Mutation-test every new check: break the code → the check MUST fail → restore → it
   MUST pass. Record the mutation used.
3. ./scripts/gate.sh        (fix until green; do not proceed while red)
4. ./scripts/lint.sh        (fix until clean)
   flow-designer stages instead run: bun run lint && bun run typecheck && bun run test &&
   bun run test:contract && bun run scan:bundle && bun run build   (+ bun run test:e2e
   when the stage adds a route or a mutation)
5. INDEPENDENT review of the uncommitted diff by a fresh reviewer context (a new
   code-review subagent or the /code-review skill — never the context that wrote the
   code). Rubric: "Review this diff against AGENTS.md and
   docs/plans/governance-proof-plan.md. Trace the stage end to end through the real
   execution path. Treat plan noncompliance, authorization or audit regressions,
   state-machine races, API compatibility breaks, missing hermetic checks, missing
   mutation tests and EN/TH documentation drift as findings. Report only actionable
   findings ordered by severity with file:line and evidence."
6. Fix every actionable finding. If a finding is invalid, record WHY with file:line
   evidence in the commit message. Re-run steps 3–4. Repeat 5–6 until a pass is clean.
7. Tick the stage's box in plan §5, add one close-out row to PROGRESS.md and an entry
   under "Unreleased" in CHANGELOG.md.
8. Commit on the stage branch — one commit per stage; the message lists the mutation
   tests and the review verdict. Stage only the files this stage created or changed
   (never `git add -A`: the tree holds unrelated untracked files). Do NOT push. Do NOT
   open a PR. The owner does both.
9. Print: what changed, files touched, gate + lint result, the new check, docs updated,
   and anything left as readiness-with-reason.

Hard stops (pause and ask the owner — do not improvise):
- an existing /api/* path or response shape would have to change;
- a runtime dependency looks unavoidable;
- an ADR-gated stage whose ADR is not "Accepted", or a binding design requirement
  that conflicts with what you find in the code;
- a newly found enforcement bug outside the authorized stage scope (report it for
  separate owner approval. B1 already covers the paused-run replay and
  completion-delivery reconciliation gaps);
- work excluded by plan §3 or by the "Threat-model delta and scope" sections of
  docs/adr/0003-human-gate-approvers.md and docs/adr/0004-gate-required-workers.md;
- the gate cannot run, or a live step needs the operator's machine or credentials.
Never weaken a check, relax an existing assertion, or suppress an error to get to green.
```

---

## Stage S0 — Land the plan docs (Atlas) [only if not already committed]

```text
Branch: docs/governance-proof-plan
The tree contains two new untracked docs:
  docs/plans/governance-proof-plan.md
  docs/prompts/governance-proof-spin-prompts.md
Add index entries for BOTH in docs/README.md, matching the style and placement of the
existing "AI Draft Contract Hardening Plan" / "… — Spin Prompts" entries, including the
ASCII tree block that lists plans/ and prompts/.
Then stage EXACTLY these three paths — the working tree holds unrelated untracked files
(.claude/, docs/articles/), so never `git add -A` or `git add .`:
  git add docs/README.md docs/plans/governance-proof-plan.md \
          docs/prompts/governance-proof-spin-prompts.md
→ python3 scripts/check_docs.py (must be green; it resolves README links against
`git ls-files`, which is why the docs are staged first) → commit, no push:
  docs(plans): governance proof plan + spin prompts
```

---

## Stage E1 — Guarantee matrix + permission-matrix check (Atlas)

```text
Apply the Shared Preamble. Execute E1 (plan §5 row E1, seed rows in §6.0).

Read: PRODUCT.md, README.md, docs/concepts-en.md, docs/specs/threat-model.md,
docs/thclaws-capability-matrix.md; atlas/app.py ROLE_PERMISSIONS @142 and
_required_permission @1579; scripts/check_auth.py; every check script you cite.

Deliver:
1. docs/specs/guarantee-matrix.md — one table. Columns: Id (GM-xx) · Claim (plain
   language) · Level (exactly one of enforced-atlas | enforced-worker | declared |
   not-guaranteed) · Mechanism (file + symbol) · Proved by (script::function, or
   "hermetic-only" / "—") · Limits. Resolve EVERY seed row in plan §6.0 against the code;
   do not copy a level from the plan without tracing the execution path. Add rows you
   discover; never delete a seed row — downgrade it with the reason instead.
2. scripts/check_guarantees.py (hermetic) and its two lines in scripts/gate.sh:
   a. parse the matrix; for every enforced-atlas row, fail if the cited script is not run
      by scripts/gate.sh or the cited function does not exist in it;
   b. a table-driven role × route test against a real hermetic server. Write the expected
      allow/deny table BY HAND in the check — do not import ROLE_PERMISSIONS — and cover
      at least: decide an approval, run a job, start a run, manage a workflow, read
      audit, read usage, manage users, for each of admin / operator / viewer / auditor.
      Today no check proves that viewer and auditor are refused on
      POST /api/approvals/{id}/approve|reject|choose — this closes that.
3. Index the new doc in docs/README.md.

No behavior change in atlas/. If proving a row uncovers a real bug, STOP and report it.

Mutations to prove the check bites: (1) point one enforced-atlas row at a function that
does not exist → red; (2) make _required_permission return "read" for /api/approvals →
red. Restore both.
```

---

## Stage S1 — Status and positioning docs (Atlas, docs only)

```text
Apply the Shared Preamble. Execute S1 (plan §5 row S1). Needs E1 merged (GM ids).

Deliver docs/status-en.md and docs/status-th.md with IDENTICAL heading structure:
1. What Atlas is — a process control plane; the workflow is the unit of control. Say
   plainly what it is not (an agent workspace or chat room).
2. What is shipped — by capability, each line citing its GM-xx.
3. What is not guaranteed — every not-guaranteed row, with the mitigation if one exists.
4. Components and repositories — Atlas, flow-designer (THE product GUI), the embedded
   ops console (minimal fallback), thClaws, agent-builder, fleet/, notify/; and one line
   recording that atlas-control-web was retired on 2026-11-30 (repository archived).
5. Where Atlas sits — a dated layer comparison. RE-VERIFY every external fact on the day
   you write it against the project's own README and LICENSE, and cite URL + date. Plan
   §1 is a lead, not a source. Note that two unrelated projects are both called
   "OpenBot". If you cannot reach the web, write this section as "pending verification"
   and say so — do not present unverified competitor facts.
Then update PRODUCT.md (positioning paragraph), the README.md status line and
docs/README.md. Grep the docs for text that still describes shipped engine features
(human gates, fan-out/joins, loop guards, budget caps) as future work and add a
"Superseded by docs/status-en.md / status-th.md" banner to each such doc.

Thai document: formal register, technical terms kept in English, uncommon
abbreviations expanded on first use.

Extend scripts/check_docs.py: (a) the status pair has the same heading levels in the
same order; (b) every GM-xx cited in either file exists in the matrix.
Mutations: drop a heading from the Thai file → red; cite GM-99 → red. Restore.
```

---

## Stage G2 — Tamper-evident audit log (Atlas)

```text
Apply the Shared Preamble. Execute G2 (plan §5 row G2, design in §6.3).

Anchors:
- atlas/db.py: audit_log schema @488; _AUDIT_INSERT @861 (seven call sites); audit() @879;
  list_audit @883; the in-transaction job-terminal insert @2952; MIGRATIONS @783.
  Steps 014 (@667) and 016 (@732) insert audit rows directly — they are SHIPPED steps:
  do not edit them; your new step runs after them and backfills.
- atlas/app.py: GET /api/audit @1118; _required_permission @1579.
- atlas/usage.py: audit_csv @127; create_signed_usage_export @140; _signature @196;
  CLI subcommands @253. atlas/admin.py: CLI subcommands @23.

Implement:
- New migration step: audit_log gains prev_hash + row_hash; backfill existing rows in
  id order so fresh and legacy databases end identical.
- ONE helper that every writer uses, chaining inside the writer's own transaction under
  the DB lock. Route all seven _AUDIT_INSERT call sites and the @2952 insert through it. Hash
  the stored `details` TEXT byte-for-byte — do not re-serialize JSON.
- Database.verify_audit_chain() → {ok, count, head_id, head_hash, first_bad_id}.
- GET /api/audit/verify. CAREFUL: _required_permission matches `parts == ["api","audit"]`
  exactly, so a sub-route would fall through to plain "read" and be visible to viewer.
  Widen the rule so everything under /api/audit needs audit.read, and add the route to
  the E1 permission table.
- python3 -m atlas.admin audit-verify (exit non-zero on a broken chain).
- Signed audit export + offline verify, same construction as the usage export, carrying
  the head id + hash. Audit rows returned by the API gain the two hash fields (additive).
- Docs: openapi + api-reference EN/TH, concepts EN/TH, docs/ops/backup-restore.md
  (verify after a restore), docs/specs/threat-model.md — state the limit exactly as plan
  §6.3 does (an un-anchored tail can be rewritten). Matrix: GM-08 → enforced-atlas with
  that limit.

- Also in G2 (owner decision 2026-11-30, plan §8): close the audit gap found in E1.
  WorkflowRunner.pause_run, cancel_run and a plain resume_run (atlas/workflows.py) and
  POST /api/workflows/{id}/test-approval-webhook write no audit row today. Each must write
  one, through the new chained helper, with the acting identity; a run cancel also records
  the approvals it cancels. Additive only. Update GM-07 (Claim + Limits) and the status
  docs in the same commit, and assert it in check_audit_chain.py.
- Note: scripts/check_docs.py requires every guarantee-matrix row to be cited in both
  files docs/status-en.md and docs/status-th.md, with identical EN and TH citation
  sequences — a new or renumbered GM row updates both status files in the same commit.

NOT in G2: recording heads off-box (Fleet), keyed chains, pruning or retention.

New check scripts/check_audit_chain.py (append to gate): fresh DB verifies; a legacy DB
built WITHOUT the hash columns migrates and verifies; UPDATE of one row's details,
DELETE of a middle row, and swapping two rows are each reported at the right id;
concurrent writers (threads) leave a valid chain; the job-terminal path is chained; the
signed export verifies and a tampered export fails; viewer is refused on
/api/audit/verify; run pause / plain resume / cancel (incl. the approvals a cancel
cancels) and test-approval-webhook each leave a chained audit row carrying the caller.
Mutations: skip chaining in one writer → red; make verify ignore prev_hash → red; drop
the permission widening → red; drop the audit write from cancel_run → red.
```

---

## Stage ADR — Draft the three ADRs, then stop (Atlas, docs only)

```text
Apply the Shared Preamble. Execute the ADR row of plan §5.

Write, with Status: Proposed —
  docs/adr/0003-human-gate-approvers.md      from plan §6.1
  docs/adr/0004-gate-required-workers.md     from plan §6.2
  docs/adr/0005-sso-oidc.md                  from plan §6.4
Follow the shape of docs/adr/0002-workflow-interface-contract.md. Each ADR states the
decision, forces, alternatives, API and schema surface, migration and threat-model
delta. Record the owner's decisions in plan §8 and list any outstanding questions.
Verify each current-behavior claim against the code.
Index the three ADRs in docs/README.md, run check_docs, commit:
  docs(adr): propose gate approvers, gate-required workers and SSO
Then STOP this docs session. Engineering sessions for G1, G4 and G3 need
acceptance of their ADRs. The separately approved B1 can proceed.
```

---

## Stage B1 — Restart recovery, atomic checkpoints and completion delivery

```text
Apply the Shared Preamble and plan §5 B1. Use a separate branch, for example
fix/b1-engine-recovery. Land B1 before G1. No ADR gate. Keep the API additive.

Grep these names if anchors move:
- atlas/app.py: AtlasRuntime.__init__ runs job recovery before run recovery and
  starts outbound reconciliation. AtlasHandler._handle_api passes retry_interrupted.
- atlas/workflows.py: WorkflowRunner.pause_run, reconcile_runs, _mark_recovery_required,
  resume_run, _execute_run and _reserve_and_submit_job. Inspect persisted
  workflow_runs.current_nodes and workflow_nodes attempts/job links.
- atlas/db.py: Database.checkpoint_workflow_node, finish_workflow_run,
  list_workflow_runs_for_reconciliation, runs_missing_webhook_delivery,
  _insert_delivery and claim_delivery. atlas/outbound.py: OutboundService.reconcile,
  deliver_run_completion, deliver_approval_overdue and _completion_delivery_id.

On restart, reconciliation moves a run paused with an in-flight worker or manager
node to the existing recovery_required state with the existing counters.recovery
record, so a plain POST /api/workflow-runs/{run_id}/resume returns the existing 400
"workflow run requires explicit retry_interrupted authorization" with the current
error and response shapes.

For paused-run replay, extend scripts/check_workflows.py::check_paused_attempt_recovery with a
paused in-flight worker and manager, a reopened DB/fresh runtime, startup reconcile, refusal
of plain resume with no new job, then explicit authorized retry with
recovery events and audit. Preserve ordinary resume of a held/clean pause.
Restore the unconditional paused-run skip as one mutation. Independently
bypass explicit authorization on the paused restart path. Each must turn
the check red.

The owner approved the atomic terminal checkpoint on 2026-12-01. Commit the
node outcome, events and edges, and queue and counters in one transaction,
including the failed run and run_finished event on stop-on-first-failure.
Use check_terminal_checkpoint_recovery for crash cuts of successful visits and
failed visits in both failure modes and both running and paused runs. Split
each of the three paths into separate commits as separate mutations. Use
check_budget_and_failure_policy to assert the persisted failed run, exact
run_finished error payload, one workflow run usage event and one completion
notification. Drop finished_at, queue clearing, counters, the payload error
and each completion side effect individually. In check_joins_and_fan_out, use
a direct join self-loop to catch replacing the snapshot with the live dict.
Use check_terminal_checkpoint_write_error to catch an unclosed attempt or a
resumable paused run after an injected checkpoint rollback.

In check_cancel_interrupted_callback, verify cancel_run requests cancellation
of active jobs linked to interrupted attempts. Remove the interrupted-attempt
handling as a mutation. In check_clean_pause_recovery, seed a stale running
attempt for a completed node and remove the completed-node skip as a mutation.
In check_paused_attempt_recovery, prove the state-filtered reconciliation scan
finds an older paused run behind terminal history. Reintroduce the capped scan
and remove the state filter as separate mutations.

For completion-delivery reconciliation, extend the restart case in scripts/check_outbound.py::main.
Leave a real approval_overdue delivery on a webhook run whose completion
delivery was never inserted. Use the existing payload column to distinguish
completion rows (SQL NULL) from event rows. Reconcile and verify exactly one completion
row and a signed completion POST, with the reminder intact. Repeat startup
reconciliation to prove no duplicate. Restore the join against any delivery
row as a mutation and require red.

Update docs/specs/openapi.yaml, docs/specs/api-reference-en.md,
docs/specs/api-reference-th.md, docs/concepts-en.md and docs/concepts-th.md.
Also update GM-28 evidence/Limits, status EN/TH in the same GM-id order, the
restart-delivery section of docs/plans/input-adapter-return-path-plan.md,
the threat model and CHANGELOG.md. Follow the standard mutation, full gate,
lint and independent review loop.
```

---

## Stage G1 — Gate approvers (Atlas) [needs ADR 0003 = Accepted; run after B1]

```text
Apply the Shared Preamble. Require B1 to have landed and use the accepted
docs/adr/0003-human-gate-approvers.md as the binding spec (plan §5 G1).
Use its Findings from the code for anchors and its full check/mutation table.

- Apply Option B for the loopback dev bypass. A valid Authorization bearer
  selects its identity, an absent header uses local, and any present header
  that fails authentication returns HTTP 401 with the exact existing JSON
  body {"error":"unauthorized"}. Check malformed and empty headers,
  well-formed non-Bearer schemes, duplicate Authorization headers even when
  one value is a valid bearer, and unknown, expired and revoked tokens and
  tokens for disabled or deleted accounts. Restore fallback to local and
  acceptance of duplicates as mutations. Check and mutate valid-bearer
  precedence, viewer write denial, account attribution, token lifecycle and
  legacy token handling. N1 (200 → 401) is an owner-approved exception to
  the AGENTS.md additive API rule.
- D2 (500 → 401) is the other owner-approved exception. In the shared auth
  helper, reject an uncomparable bearer or selected event-stream query token
  with the exact existing 401 in every bypass mode. Check a non-ASCII
  credential with a legacy token configured. Restore the unguarded
  comparison for a header and selected query token with bypass off and
  require both checks to fail. Preserve other bypass-off auth responses and
  event-stream query precedence. A query-only request on bypass-enabled
  loopback uses local, a bad header there gets 401 even with a valid query
  token, and outside the bypass the existing fallback applies to GET paths
  ending in /events without a non-empty header bearer. Exercise restricted
  gates with bypass on and off. For a hermetic flag-on, non-loopback peer
  check, patch the handler's client_address if needed.
- Document that a headerless loopback caller is local admin under the
  bypass and can create an account and use it to override a restricted
  gate, with audit. With no CORS allow-list, the pre-existing wildcard
  permits that headerless path from any page in the developer's browser.
  Restricted gates and bad-header 401s serve attribution and UX under the
  bypass. The security guarantee holds in production with the bypass off.
- Keep atlas/static/ unchanged. In .env.example and the deployment notes,
  explain that after a dev DB reset the shared console api() clears a stale
  token on 401, opens sign-in and pauses polling while the overlay is visible.
  With no accounts the form is a dead end until reload, which enters as
  headerless local after the token clears. To sign in as a real account,
  sign out from local first. Direct downloads show HTTP 401 and SSE shows
  stream failed (401), with neither path clearing the stored token. Document
  the new 401 for stale tokens in poc/try_ai_draft.py, poc/permit_web/app.py,
  poc/permit_web/setup.py, poc/booth_demo/app.py and
  poc/booth_demo/setup.py in the relevant demo
  instructions. Include proxies and tunnels forwarding a non-Atlas
  Authorization header such as Basic.
- Overrides require explicit boolean opt-in and a valid mandatory reason.
  Compare to the persisted excluded requester ID and audit every eligibility
  denial and invalid override reason.
- Every Approval returns decided_by, decided_by_username and decided_via.
  Persist the method in migration 019 in the decision transaction. Exercise
  and mutate method persistence and projection. Keep override rationale in
  audit only. Triggers expose both stored creator fields, copied to receipts
  on new trigger-started runs only. Keep the requester private.
- Implement the typed authoring validation rules, including unknown_user,
  inactive_user and user_cannot_decide where the ADR requires them. Apply
  the ADR's fixed precedence for competing rules and multiple failing
  gates. Assert the typed reason and gate in checks. Allow status-only PUTs
  to draft or disabled despite invalid stored approvers, consistent with
  ADR 0004 demotion. Check and mutate these behaviors.
- At approval creation, apply D1. Resolve the union of active deciders
  named by username or selected by role and skip named users who no longer
  match. Check and mutate a valid post-G1 definition with two named users
  after one is disabled. The other can decide and the gate stays staffed.
  Cover all names gone with no role match and exclusion of the last match.
  In both cases report unstaffed cause empty_eligible_set with null reason.
- Apply N2 only to structural invalid_shape and role_cannot_decide errors.
  Atomically park a restricted pending approval with empty eligibility and
  record the structural reason in audit, workflow event and any alert.
  Check and mutate both structural reasons using a pre-G1 definition and a
  stored run snapshot. Keep the ordinary legacy gate park path unchanged.
- Resolve the unstaffed webhook destination from the live definition and
  deployment default. Persist a non-NULL payload even for allowlist-blocked
  destinations. With no URL or service, record the audit and workflow event
  only. Update notify/ recognition, delivery-ID dedup,
  composition, level-1 reminder routing/fallback, notify/check_notify.py and
  its docs. An un-updated receiver acknowledges and drops the event.
- Extend the gate with scripts/check_gate_approvers.py. Implement the ADR's
  checks and mutations, including preserving B1 completion recovery when a
  run has an unstaffed delivery. Add the fifth hand-written ROLE_ROUTES
  column in scripts/check_guarantees.py and update GM-06 and GM-17 Limits for
  the bypass, bearer precedence and approver decision permission. Move all
  docs named in the ADR.
```

---

## Stage G4 — Gate-required workers (Atlas) [needs ADR 0004 = Accepted; run after B1 and G1]

```text
Apply the Shared Preamble. Require B1 and G1 to have landed and use the
accepted docs/adr/0004-gate-required-workers.md as the binding spec (plan §5 G4).
Use its Findings from the code for anchors and its full check/mutation table.

- Validate immediate guarding gates or a sole gate-only all join. Every
  guarding gate needs G1 approvers and exclude_requester: true. This replaces
  separate reachability and cycle tests. Apply snapshot and live-flag checks
  before file push, at submit and at outbound admission.
- Always emit a JSON boolean. Refuse the winning marked route. Audit every
  non-preview denial and bound only route-preview audits.
- Recover by persisted visit state. A queued visit with no attempt or job
  may use its existing approval under B1's recovery rules. An already-dispatched
  visit requires a fresh guarded run. Preserve evidence across every resume
  path and a second crash. Use the ADR's replay error and audit detail.
- Extend the gate with scripts/check_gate_required.py. Run all ADR cases and
  mutations, including predecessor shape/qualification, paused + restart +
  plain resume under B1, and attempts to erase replay evidence across restarts.
  Move all docs named in the ADR.
```

---

## Stage E2 — Proof harness and first evidence run (Atlas + operator machine)

```text
Apply the Shared Preamble. Execute E2 (plan §5 row E2).

Templates: poc/permit_web (mock_worker.py, setup.py), scripts/check_permit_poc.py.
Read agent-builder/docs/export.md and docs/deploy-runbook.md for how a read-only package
and the T2 publisher package are exported and registered. agent-builder is read-only.

Build poc/governance_proof/ (README.md, setup.py, run.py):
- One scenario per enforced-* matrix row that can be shown end to end; each scenario
  names its GM-xx. Minimum set: the gate holds until a decision and across an Atlas
  restart; a reject fails the run; a cap stops a run; a non-allow-listed worker is
  refused; a role without approvals.decide is refused; the signed usage export verifies
  and a tampered copy does not; plus, when present, the G2 chain, the G1 eligibility
  rule and the G4 bypass refusals.
- Tool allow-list (GM-15): Atlas cannot read a worker's tool list. Show it with (a) the
  package's own audit evidence from agent-builder and (b) a job on the read-only worker
  that asks for a shell command, asserting from the structured tool events Atlas already
  stores that no shell tool ran. Label this row enforced-worker, never enforced-atlas.
- --mock: in-repo mock worker, fully hermetic. Output is labelled MOCK and written only
  to a temp dir.
- --live: reads the Atlas URL/token and the two worker ids from environment variables;
  writes docs/evidence/<UTC date>-atlas-<sha>-thclaws-<version>.md and .json. Redact:
  ids, states, tool NAMES and hashes only — never tokens, prompts or model output.

Add scripts/check_governance_proof.py (mock mode) to the gate, plus the assertion that
every enforced-atlas row is covered by a scenario or marked hermetic-only.

You cannot run --live yourself. Print the exact commands for the operator (worker
start-up, registration, the run) and STOP. Do not create a file under docs/evidence/.
Re-run this stage's --live step after every later G stage closes.
```

---

## Stage U0 — Retirement and parity record (flow-designer, docs only)

```text
Apply the Shared Preamble. Work in flow-designer. Execute U0 (plan §5 row U0, plan §9).

Read the retired console at /Users/seal/Documents/GitHub/_archive/atlas-control-web
(src/app.tsx, src/lib/api.ts, ARCHITECTURE.md; `git log -2`). READ-ONLY.
Write docs/ATLAS_CONTROL_WEB_RETIREMENT.md: when and why it was retired, where the
archive lives, and a table of every capability it had against flow-designer —
"present" (with the route/component), "absent" (with a disposition from plan §9), or
"present, differs" (with what differs). Check each of the behaviors recorded in its
last commit (role-gated reads, draft vs active runs, error surfacing, JSON input
validation) against flow-designer's actual code and tests; file real gaps in
docs/ATLAS_LIMITATIONS.md or as a flow-designer follow-up, as appropriate.
Link the record from PRODUCT.md and docs/README.md. Do not change PRODUCT.md's
"out of scope" list — that is the owner's decision (U5).
Gate: bun run lint && bun run typecheck (docs only). Commit, no push.
```

---

## Stage U1 — Approver inbox (flow-designer)

```text
Apply the Shared Preamble. Work in flow-designer. Execute U1 (plan §5 row U1).

Anchors: src/lib/atlas-mutations.functions.ts listApprovalsFn @501 and decideApprovalFn
@922; src/lib/atlas-api.server.ts (approvals list ~@828); src/components/atlas/page.tsx
(shared primitives); src/components/atlas/run-live.tsx (existing decide UX);
src/routes/_app/ (route conventions).

First write docs/APPROVER_INBOX_PLAN.md in this repo's house style and add a section to
docs/IMPLEMENTATION_PLAN.md and items to docs/CHECKLIST.md. Then build route /approvals
to the DoD. Mobile first: design at 380 px and scale up. Reuse the existing server
functions — do not add a generic Atlas proxy. Role data is for UX only; Atlas decides.
When Atlas has G1, follow ADR 0003 (docs/adr/0003-human-gate-approvers.md).
Until U1 adds approver to ATLAS_ROLES in src/lib/atlas-types.ts and the role
labels in src/lib/atlas-mappers.ts, the BFF rejects approver on login and
/api/me, so approver decisions are API-only. Request eligible=me and show
decided_by, decided_by_username and decided_via on decisions. On run detail,
show the trigger and its creator on trigger-started runs and use the approval_unstaffed
event to show "No eligible approver" on pending unstaffed gates. Flow-designer is the
only UI that can send an admin override. Require explicit override: true and a reason.
Show distinct states for 403 approval_not_eligible and 400 invalid_override_reason.
Before G1, list all pending approvals. Use the Atlas capability to select the G1 path.
Stop at the phase gate for the owner's confirmation, as CLAUDE.md requires.
Tests: unit and contract, including approver login and /api/me and the
decision-method display, plus one Playwright spec at a mobile viewport.
```

---

## Stage U2 — Adopt G1 + G4 in the GUI (flow-designer) [needs G1 and G4 merged in Atlas]

```text
Apply the Shared Preamble. Work in flow-designer. Execute U2 (plan §5 row U2).

Re-read atlas-control-plane docs/specs/api-reference-en.md and openapi.yaml at the new
Atlas SHA; update docs/BACKEND_INTEGRATION.md ("verified against Atlas <sha>") first.
Then, each as its own small commit:
- gate inspector: edit approvers (users, roles, exclude requester) — this replaces the
  current "no approver" notice; the deadline half of that limitation stays documented;
- Users page: the approver role;
- Fleet page: show gate_required, and let an admin set it (confirm dialog, audited by
  Atlas);
- editor: surface Atlas's validation error for an unguarded node next to the node.
Update docs/ATLAS_LIMITATIONS.md (resolve the approver part of the P2 item only).
Requalify the contract tests against the new Atlas SHA. Stop at the phase gate.

Addendum after the G4 merge (Atlas main 163a943, #66):
- Verify against Atlas main 163a943 or later (G1 + G4 merged; ADR 0004 decisions 12
  and 13).
- Decision 12: a run started via POST /api/workflow-triggers/{id}/fire uses the FIRING
  account as its private requester, so whoever fires from flow-designer cannot decide or
  override a gate with exclude_requester: true in that run. The requester is not
  returned; the run's `trigger` receipt is provenance only, so do not present the
  trigger creator as the requester. Requalify any contract fixture that assumes
  fire => system:trigger (U1 was built before G4 merged).
- Fleet: POST /api/workers/{id}/gate-required, closed body {gate_required: boolean},
  admin only, 400 invalid_gate_required; Worker.gate_required is always a boolean.
- 403 {error:"worker_gate_required", worker_id} can come from POST /api/jobs,
  /api/routes/resolve and the builder routes; 400 {error:"workflow_worker_gate_required",
  worker_id, node_key, reason} from workflow save/PUT/validate, pack import and AI
  draft/repair. Map each of the six `reason` codes to copy shown next to node_key.
- Run detail may show node errors worker_gate_required and
  worker_gate_required_recovery_replay; explain them (a replay needs a new run and a
  new approval).
```

---

## Stage U3 — One-command demo stack (Atlas + a flow-designer runbook)

```text
Apply the Shared Preamble. Execute U3 (plan §5 row U3).

In Atlas: scripts/demo_stack.py — start Atlas on a temporary DB and loopback port with a
scripted mock worker (reuse poc/permit_web/mock_worker.py's approach), import the bundled
packs under atlas/packs/, create the users a demo needs, start one run and leave it
parked at its human gate, print the URL and credentials, and shut down cleanly on
Ctrl+C. This is the REAL product against a mock worker: no fabricated client-side data,
nothing written outside the temp dir.
New check scripts/check_demo_stack.py (append to gate): boots, seeds, /healthz ok, one
run in waiting_for_human, clean shutdown, temp dir removed.
In flow-designer (separate branch and commit): docs/runbooks/demo-stack.md — how to
point the GUI at the stack.
```

---

## Stage W — Wrap (Atlas)

```text
Apply the Shared Preamble. Execute W (plan §5 row W).

Reconcile plan §5 ticks, PROGRESS.md and CHANGELOG.md "Unreleased" with what actually
merged. Draft docs/RELEASE_NOTES_v0.3.0.md and -th.md in the style of the v0.2.0 notes;
do NOT bump the version, tag or release — that is the owner's decision (L3). Run
./scripts/gate.sh and ./scripts/lint.sh from a clean tree. Final report: each stage as
done / readiness-with-reason / parked, the commits, and the current decision register
(plan §8).
```

---

## Parked — do not run without the stated go-ahead

### G3 — SSO/OIDC [owner parked; needs go-ahead, ADR 0005 = Accepted and IdP facts]

```text
The owner deferred IdP integration on 2026-12-01. Keep local Atlas users.
On owner go-ahead, apply the Shared Preamble and the accepted docs/adr/0005.
Atlas side first, with scripts/check_sso.py (hermetic mock IdP; production must refuse
a non-HTTPS issuer). Atlas stays the only authorization authority and stays
stdlib-only; flow-designer adds the sign-in entry point as transport only. Update the
threat model before the code review.
```

### U5 — Minimal ad-hoc test job in flow-designer [CUT by the owner 2026-12-02 — do not run]

```text
Apply the Shared Preamble. Work in flow-designer. Only after the owner has confirmed
that ad-hoc job composition is back in scope: a "send a test job" action for jobs.run
holders with a routing preview (POST /api/routes/resolve) and the existing live job
view. Update PRODUCT.md's scope line in the same change. A gate-required worker must be
visibly unavailable for ad-hoc jobs; Atlas enforces it (G4).
```
