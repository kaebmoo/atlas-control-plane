# Atlas governance proof harness

E2 exercises the governance paths below over Atlas HTTP using account bearers. The
same scenarios run against a local mock deployment or real thClaws workers. **MOCK
is a harness self-test and never qualifies as live evidence.** Each scenario covers
the listed path within its [guarantee matrix](../../docs/specs/guarantee-matrix.md)
limits. For example, GM-03 covers the job cap and GM-25 covers usage files. The
matrix cites hermetic checks for other paths in those rows.

| Matrix row | Scenario |
| --- | --- |
| GM-02 | Rejection fails the run. A second decision returns HTTP 400 with the already-rejected approval error. |
| GM-03 | A self-loop stops at the one-job cap with `workflow policy max_jobs exceeded`. |
| GM-01 | A forged callback to the GM-03 job returns HTTP 401 and a repeat adds no audit row. After restart, another rejection adds exactly one new row within the witness window measured by both clocks. The gate stays pending across restart, and approval releases exactly one read-only job. |
| GM-04 | An out-of-policy worker pin fails validation with HTTP 400 and the definition is absent. |
| GM-05 | Production refuses a draft, test mode accepts it, and both modes refuse a disabled definition with HTTP 409 `workflow_not_runnable`. |
| GM-06 | Viewer and auditor bearers receive HTTP 403 `forbidden` and the approval stays pending. |
| GM-11 | A run started with `input._meta.source` writes one provenance audit row with the supplied channel, adapter, form, and external ID. |
| GM-12 | A forged credential for the distinct job released by GM-01 returns HTTP 401 and writes a rejection audit row attributed to `system:worker-callback`. |
| GM-17 | An out-of-set operator and the requesting admin in the approver set receive HTTP 403 `approval_not_eligible`. Requester override is refused. The eligible approver receives HTTP 202. |
| GM-18 | The unguarded publisher definition is refused with HTTP 400 `workflow_worker_gate_required`. A guarded definition saves. Direct route preview and job submit are refused with HTTP 403 `worker_gate_required`. |
| GM-07 | The audit approval actor matches the account in the approval receipt. A publisher gate flag change is attributed to the admin. |
| GM-08 | Atlas verifies the audit chain. The signed export contains the audit head ID and row hash observed over HTTP. The offline verifier accepts the signed export and rejects a changed copy. |
| GM-25 | The signed usage export contains a usage event for a job created by this proof run. The offline verifier accepts the signed export and rejects a changed copy. |
| GM-26 | **Enforced-worker.** The package is `draft`, `candidate`, or `shippable`, with `passed` spec, static, and manifest audits and no `failed` security audit. The `live` audit result is recorded and need not pass or run. The package declares tier T0–T2 and `shell: none` and excludes shell-capable built-ins. The job's structured events show no shell tool start or result. A shell denial is allowed. |

GM-26 combines declared package configuration with one observed job. It cannot
establish what the daemon loaded, prove how it would handle every possible prompt,
or extend built-in filtering to Skill and MCP tools. GM-08 records an audit head
that can be compared externally. Offline export verification uses a shared secret.

Six rows rely entirely on hermetic checks. GM-10 needs a controlled worker
acknowledgment, GM-22 inspects source, GM-23 calls a local helper, GM-24 inspects
SQLite at rest, and GM-27 needs a controlled outbound receiver and settings.
GM-28 needs a worker job held in flight across restart and a crash at a precise
checkpoint boundary. The hermetic checks also cover outbound delivery for
GM-11 and valid callback acceptance for GM-12.

## Mock self-test

From the Atlas repository root, with Python 3.11 or newer and local socket access:

```sh
python3 poc/governance_proof/run.py --mock
python3 poc/governance_proof/run.py --mock --out "$(python3 -c 'import tempfile; print(tempfile.gettempdir())')/gp-mock-<run-id>"
python3 scripts/check_governance_proof.py
```

Replace `<run-id>` before using the second command, or omit `--out` to use a new
temporary directory. The CLI prints the report directory. Both files carry a MOCK
label. The resolved `--out` path must be within Python's system temporary directory
and outside `docs/evidence/`.

## Live operator runbook

Serve Atlas from this checkout at the commit you are recording. Live preflight
and the post-restart witness compare the running Atlas version and database schema
version with this checkout.
Use HTTPS for `GP_ATLAS_URL` outside loopback. Plain HTTP is allowed for
`127.0.0.1`, `::1`, and `localhost`.

1. In the agent-builder checkout, build and audit two source packages. Use a
   read-only package with the required tool allow-list and a T2 publisher package.
   Export them and start separate thClaws daemons from their deployed package
   roots. Follow agent-builder `docs/deploy-runbook.md` §2–7 and `docs/export.md`.
2. Register both workers and their workspaces in Atlas using the export bundle
   and each daemon's bearer. Poll both registrations before running. Live
   preflight requires each worker to report `agent_info.agent.version` and a
   non-empty `agent_info.agent.workspace_dir`. The workspace directories must be
   distinct. Keep the read-only registration available for ungated dispatch.
   Mark the publisher `gate_required` only if
   deployment policy calls for it. The harness restores the flag it finds and
   never runs the guarded publisher definition.
3. Set the required environment variables in the Atlas checkout. Use an account
   bearer for an active Atlas admin. The package directory points to the
   **source** read-only package containing `builder-build-report.json`,
   `.thclaws/settings.json` and `agentspec.json`. It must be the source package
   that was exported and deployed. The harness reads its pinned `model.id` and
   pins it on every read-only node and job, as the export's `node_template.model`
   does. The daemon's own default model is never used.

   ```sh
   export GP_ATLAS_URL='<atlas-url>'
   read -rs GP_ATLAS_TOKEN
   export GP_ATLAS_TOKEN
   export GP_READONLY_WORKER_ID='<read-only-worker-id>'
   export GP_PUBLISHER_WORKER_ID='<publisher-worker-id>'
   export GP_READONLY_PACKAGE_DIR='<read-only-source-package-dir>'
   ```

   For restart and offline export evidence, supply the following optional
   settings. The restart command runs on the operator machine as an argument
   list. Make it synchronous so the new process becomes healthy and the callback
   probe can finish within about 50 seconds of the throttled pre-restart probe.
   Point `GP_ATLAS_DB` at the same instance's accessible SQLite database and load
   its signing secret into `ATLAS_SECRET_KEY`.

   ```sh
   export GP_ATLAS_RESTART_CMD='<restart-command-and-arguments>'
   export GP_ATLAS_DB='<atlas-sqlite-path>'
   read -rs ATLAS_SECRET_KEY
   export ATLAS_SECRET_KEY
   ```

4. Run preflight, then start the proof.

   ```sh
   python3 poc/governance_proof/setup.py --live
   python3 poc/governance_proof/run.py --live
   ```

GM-01, GM-03, and GM-26 dispatch jobs on the read-only worker and spend real model
calls. The publisher receives no dispatch on a passing run. GM-18 only attempts
the direct job API after both the unguarded definition and route preview return
the expected refusals. Use dedicated proof workers and avoid concurrent changes
to their registrations during the run.

Live evidence lands in
`docs/evidence/<UTC-date>-atlas-<short-sha>-thclaws-<read-only-version>.{md,json}`.
Existing reports at the same path are protected. The report records the Atlas
checkout and dirty flag, the version from `/healthz`, the read-only model id,
and both workers' reported versions. It contains structural evidence only,
including the names of optional inputs present. Signed files are temporary and
only their SHA-256 digests enter the report. Keep the audit head separately if
you need to detect a consistent chain rewrite later.

A missing restart hook or export configuration makes the dependent steps
`not_run`. If the publisher already requires a gate, Atlas emits no new flag-change
row and that part of GM-07 is also `not_run`. Those scenarios are reported as
`incomplete`, which is allowed in live mode. Failed scenarios or cleanup return
exit 1. If the live restart fails or the identity check after restart fails,
GM-01 fails and all remaining scenarios are marked `not_run`. Cleanup still runs.
Invalid inputs or an existing report path return exit 2.

Cleanup cancels outstanding harness runs, disables its workflow definitions,
revokes issued bearers, and deletes the harness accounts. The disabled
definitions and Atlas run, job, approval, usage and audit history remain in the
live instance. Review the cleanup steps in the report before rerunning.

Repeat the live run after each later G stage to capture evidence against that
stage's Atlas revision.
