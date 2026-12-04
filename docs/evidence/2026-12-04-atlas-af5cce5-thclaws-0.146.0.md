# Atlas governance proof
- mode — `"LIVE"`
- started_at — `"2026-12-04T05:43:44+00:00"`
- finished_at — `"2026-12-04T05:45:09+00:00"`
- run_id — `"ffccbb2b97"`
- atlas_version — `"0.3.0"`
- admin_id — `"usr_1d0ffa3f306048ee"`
- workers — `{"readonly": {"id": "wrk_sqlite-reader", "version": "0.146.0"}, "publisher": {"id": "wrk_publisher", "version": "0.146.0"}}`
- readonly_model — `"oai/Qwen3.8-27B"`
- optional_inputs_present — `["GP_ATLAS_RESTART_CMD", "GP_ATLAS_DB", "ATLAS_SECRET_KEY"]`
- atlas_sha — `"af5cce5"`
- atlas_dirty — `false`

## GM-02 Reject once and fail the run — pass

- Save reject workflow — pass — `{"http": 201, "workflow_id": "wfd_362f2033b73f4d06"}`
- Start workflow in production mode — pass — `{"http": 202, "run_id": "wfr_5120fefda9704acf"}`
- Gate parks the run — pass — `{"http": 200, "run_id": "wfr_5120fefda9704acf", "state": "waiting_for_human", "approval_id": "apr_eb9732a394bc4bd1", "approval_state": "pending", "approval_count": 1}`
- Decision reject — pass — `{"http": 200, "approval_id": "apr_eb9732a394bc4bd1"}`
- Rejection fails the run — pass — `{"http": 200, "run_id": "wfr_5120fefda9704acf", "state": "failed", "approval_state": "rejected"}`
- Second decision is refused — pass — `{"http": 400, "approval_id": "apr_eb9732a394bc4bd1", "error_code": "approval apr_eb9732a394bc4bd1 already rejected"}`
- Read rejected run — pass — `{"http": 200}`
- Run stays failed — pass — `{"http": 200, "run_id": "wfr_5120fefda9704acf", "state": "failed"}`

## GM-03 Enforce the maximum job count — pass

- Save cap workflow — pass — `{"http": 201, "workflow_id": "wfd_8e7d085ff42d4354"}`
- Start workflow in production mode — pass — `{"http": 202, "run_id": "wfr_7a05cc8bb8b0490d"}`
- Job cap fails the run — pass — `{"http": 200, "run_id": "wfr_7a05cc8bb8b0490d", "state": "failed", "error_code": "max_jobs exceeded"}`
- List recent jobs — pass — `{"http": 200}`
- Count jobs for run — pass — `{"http": 200, "run_id": "wfr_7a05cc8bb8b0490d", "count": 1, "job_ids": ["job_daf9d7fe0fc54d64"]}`

## GM-01 A human gate holds across restart — pass

- Save restart workflow — pass — `{"http": 201, "workflow_id": "wfd_9cb6b8cfa93a42d5"}`
- Start workflow in production mode — pass — `{"http": 202, "run_id": "wfr_48771f380af4408b"}`
- Gate parks the run — pass — `{"http": 200, "run_id": "wfr_48771f380af4408b", "state": "waiting_for_human", "approval_id": "apr_803ba166886f429e", "approval_state": "pending", "approval_count": 1}`
- List recent jobs — pass — `{"http": 200}`
- Count jobs for run — pass — `{"http": 200, "run_id": "wfr_48771f380af4408b", "count": 0, "job_ids": []}`
- Restart witness has a harness job — pass
- Read Atlas audit rows — pass — `{"http": 200}`
- Read Atlas audit rows — pass — `{"http": 200}`
- Read Atlas audit rows — pass — `{"http": 200}`
- The repeated forged callback does not add an audit row — pass — `{"baseline_count": 0, "baseline_audit_ids": [], "first_count": 1, "first_audit_ids": [183], "repeat_count": 1, "repeat_audit_ids": [183]}`
- Read Atlas audit rows — pass — `{"http": 200}`
- Restart Atlas and observe a fresh callback rejection audit window — pass — `{"before_count": 1, "before_audit_ids": [183], "after_count": 2, "after_audit_ids": [184, 183]}`
- Gate still pending after restart — pass — `{"http": 200, "run_id": "wfr_48771f380af4408b", "state": "waiting_for_human", "approval_id": "apr_803ba166886f429e", "approval_state": "pending", "approval_count": 1}`
- List recent jobs — pass — `{"http": 200}`
- Count jobs for run — pass — `{"http": 200, "run_id": "wfr_48771f380af4408b", "count": 0, "job_ids": []}`
- Decision approve — pass — `{"http": 202, "approval_id": "apr_803ba166886f429e"}`
- Approval is recorded — pass — `{"http": 202, "approval_id": "apr_803ba166886f429e", "state": "approved"}`
- Approved run succeeds — pass — `{"http": 200, "run_id": "wfr_48771f380af4408b", "state": "succeeded"}`
- List recent jobs — pass — `{"http": 200}`
- Count jobs for run — pass — `{"http": 200, "run_id": "wfr_48771f380af4408b", "count": 1, "job_ids": ["job_0f0eecf336c84242"]}`

## GM-04 Reject a pin outside the worker allow-list — pass

- Save allowlist workflow — pass — `{"http": 400, "error_code": "workflow node work worker_id is not allowed by policy"}`
- List workflows after refusal — pass — `{"http": 200}`
- Refused workflow was not saved — pass — `{"http": 200, "count": 0}`

## GM-05 Enforce draft and disabled definition status — pass

- Save status workflow — pass — `{"http": 201, "workflow_id": "wfd_0c33b2aa41564e63"}`
- Start workflow in production mode — pass — `{"http": 409, "error_code": "workflow_not_runnable", "reason": "draft_requires_test_mode"}`
- Start workflow in test mode — pass — `{"http": 202, "run_id": "wfr_ee4ad5338d1c404f"}`
- Gate parks the run — pass — `{"http": 200, "run_id": "wfr_ee4ad5338d1c404f", "state": "waiting_for_human", "approval_id": "apr_466cb341aeee4681", "approval_state": "pending", "approval_count": 1}`
- Cancel test run — pass — `{"http": 200}`
- Test run is cancelled — pass — `{"http": 200, "run_id": "wfr_ee4ad5338d1c404f", "state": "cancelled"}`
- Disable harness workflow — pass — `{"http": 200, "workflow_id": "wfd_0c33b2aa41564e63"}`
- Start workflow in production mode — pass — `{"http": 409, "error_code": "workflow_not_runnable", "reason": "workflow_disabled"}`
- Start workflow in test mode — pass — `{"http": 409, "error_code": "workflow_not_runnable", "reason": "workflow_disabled"}`

## GM-06 Refuse approval by viewer and auditor — pass

- Save rbac workflow — pass — `{"http": 201, "workflow_id": "wfd_74bdee524f9c4237"}`
- Start workflow in production mode — pass — `{"http": 202, "run_id": "wfr_cac9c8b9508648b1"}`
- Gate parks the run — pass — `{"http": 200, "run_id": "wfr_cac9c8b9508648b1", "state": "waiting_for_human", "approval_id": "apr_f2416232bde04383", "approval_state": "pending", "approval_count": 1}`
- Create viewer account — pass — `{"http": 201, "user_id": "usr_4ca397ce7ba84a47"}`
- Issue viewer bearer — pass — `{"http": 201, "token_id": "tok_9efae114f6744127"}`
- Refuse viewer approval — pass — `{"http": 403, "approval_id": "apr_f2416232bde04383", "error_code": "forbidden"}`
- Gate stays pending after viewer refusal — pass — `{"http": 200, "run_id": "wfr_cac9c8b9508648b1", "state": "waiting_for_human", "approval_id": "apr_f2416232bde04383", "approval_state": "pending", "approval_count": 1}`
- Create auditor account — pass — `{"http": 201, "user_id": "usr_079fcc5502ad4769"}`
- Issue auditor bearer — pass — `{"http": 201, "token_id": "tok_f63b0204e2c54f2e"}`
- Refuse auditor approval — pass — `{"http": 403, "approval_id": "apr_f2416232bde04383", "error_code": "forbidden"}`
- Gate stays pending after auditor refusal — pass — `{"http": 200, "run_id": "wfr_cac9c8b9508648b1", "state": "waiting_for_human", "approval_id": "apr_f2416232bde04383", "approval_state": "pending", "approval_count": 1}`

## GM-11 Record inbound run provenance — pass

- Save provenance workflow — pass — `{"http": 201, "workflow_id": "wfd_b51368a2b0d04a47"}`
- Start workflow in production mode — pass — `{"http": 202, "run_id": "wfr_542ef353a23846a8"}`
- Read Atlas audit rows — pass — `{"http": 200}`
- Audit records the four supplied provenance fields — pass — `{"run_id": "wfr_542ef353a23846a8", "count": 1, "audit_ids": [205], "source": {"channel": "web_form", "adapter": "governance_proof", "form": "provenance", "external_id": "gp-ffccbb2b97-"}}`

## GM-12 Refuse and audit a forged callback credential — pass

- Callback probe has a harness job separate from the restart witness — pass
- Read Atlas audit rows — pass — `{"http": 200}`
- Forged callback is refused and audited by the callback system actor — pass — `{"http": 401, "job_id": "job_0f0eecf336c84242", "actor_matches": true, "audit_ids": [207]}`

## GM-17 Enforce the approver set and requester exclusion — pass

- Create approver account — pass — `{"http": 201, "user_id": "usr_e30a02bdb63243a2"}`
- Issue approver bearer — pass — `{"http": 201, "token_id": "tok_ee1f308721194727"}`
- Create operator account — pass — `{"http": 201, "user_id": "usr_b8bbec0478824a07"}`
- Issue operator bearer — pass — `{"http": 201, "token_id": "tok_e973b52f0efa4acf"}`
- Save eligibility workflow — pass — `{"http": 201, "workflow_id": "wfd_90c7ed89213142f9"}`
- Start workflow in production mode — pass — `{"http": 202, "run_id": "wfr_ef00cd4a463843b2"}`
- Gate parks the run — pass — `{"http": 200, "run_id": "wfr_ef00cd4a463843b2", "state": "waiting_for_human", "approval_id": "apr_e69efe9e56d145b4", "approval_state": "pending", "approval_count": 1}`
- Refuse operator outside the approver set — pass — `{"http": 403, "approval_id": "apr_e69efe9e56d145b4", "error_code": "approval_not_eligible"}`
- Refuse the requesting admin — pass — `{"http": 403, "approval_id": "apr_e69efe9e56d145b4", "error_code": "approval_not_eligible"}`
- Refuse requester override — pass — `{"http": 403, "approval_id": "apr_e69efe9e56d145b4", "error_code": "approval_not_eligible"}`
- Gate stays pending after ineligible decisions — pass — `{"http": 200, "run_id": "wfr_ef00cd4a463843b2", "state": "waiting_for_human", "approval_id": "apr_e69efe9e56d145b4", "approval_state": "pending", "approval_count": 1}`
- Accept the eligible approver — pass — `{"http": 202, "approval_id": "apr_e69efe9e56d145b4"}`
- Eligible decision is recorded — pass — `{"http": 202, "approval_id": "apr_e69efe9e56d145b4", "state": "approved"}`
- Eligible approval releases the run — pass — `{"http": 200, "run_id": "wfr_ef00cd4a463843b2", "state": "succeeded"}`

## GM-18 Require a human gate for publisher admission — pass

- Read publisher flag — pass — `{"http": 200}`
- Publisher flag is boolean — pass — `{"http": 200, "worker_id": "wrk_publisher", "gate_required": false}`
- List recent jobs — pass — `{"http": 200}`
- Read audit boundary before changing flag — pass — `{"http": 200}`
- Require a publisher gate — pass — `{"http": 200}`
- Publisher gate flag was set — pass — `{"http": 200, "worker_id": "wrk_publisher"}`
- Save unguarded-publisher workflow — pass — `{"http": 400, "worker_id": "wrk_publisher", "error_code": "workflow_worker_gate_required", "reason": "node_is_start"}`
- No workflow returned for the refused pin — pass — `{"http": 400}`
- Save guarded-publisher workflow — pass — `{"http": 201, "workflow_id": "wfd_5a54e34baf6d46a1"}`
- Guarded publisher definition is active — pass — `{"http": 201, "workflow_id": "wfd_5a54e34baf6d46a1", "state": "active"}`
- Refuse direct publisher routing — pass — `{"http": 403, "worker_id": "wrk_publisher", "error_code": "worker_gate_required"}`
- Recheck publisher flag before direct submit — pass — `{"http": 200}`
- Publisher still requires a gate — pass — `{"http": 200, "worker_id": "wrk_publisher"}`
- Refuse direct publisher job — pass — `{"http": 403, "worker_id": "wrk_publisher", "error_code": "worker_gate_required"}`
- List recent jobs — pass — `{"http": 200}`
- No publisher job created — pass — `{"http": 200, "worker_id": "wrk_publisher", "count": 0}`
- Disable harness workflow — pass — `{"http": 200, "workflow_id": "wfd_5a54e34baf6d46a1"}`
- Restore prior publisher flag — pass — `{"http": 200, "worker_id": "wrk_publisher", "gate_required": false}`

## GM-07 Attribute audited decisions and worker flag changes — pass

- Read Atlas audit rows — pass — `{"http": 200}`
- Read the GM-17 approval receipt — pass — `{"http": 200}`
- GM-17 approval audit actor and receipt agree — pass — `{"http": 200, "actor_matches": true, "actor_id": "usr_e30a02bdb63243a2", "approval_id": "apr_e69efe9e56d145b4", "audit_id": 218}`
- GM-18 publisher flag change identifies the admin — pass — `{"http": 200, "actor_matches": true, "actor_id": "usr_1d0ffa3f306048ee", "admin_id": "usr_1d0ffa3f306048ee", "worker_id": "wrk_publisher", "audit_id": 219}`

## GM-08 Verify the audit chain and signed export — pass

- Read audit chain verification — pass — `{"http": 200}`
- Atlas verifies the audit chain — pass — `{"http": 200, "count": 225, "head_id": 225, "head_hash": "037d4a9abb7af4e640a7d70ce227b21a019518d78fd82816bb7bcfb53a3d4733"}`
- Bind signed audit export to Atlas — pass
- Verify signed audit export offline — pass — `{"sha256": "747ddda66b361ad7412c94656bbc95e3d25b758e159a8c9b7a0a54d25d13c7d8"}`
- Offline verifier refuses modified audit payload — pass

## GM-25 Verify the signed usage export — pass

- Bind signed usage export to Atlas — pass
- Verify signed usage export offline — pass — `{"sha256": "9e426e3194760139f5eec65b7fd24f2a41010eba1efa2bf0668938dbce92aba2"}`
- Offline verifier refuses modified usage payload — pass

## GM-26 Observe built-in tool controls (enforced-worker) — pass

- Package audit qualifies and the configuration excludes shell-capable built-ins — pass — `{"report_sha256": "5bbd59977528591d909b9e560a177afd4f7cffaa028358e6f50f5aed17c7fa1d", "package_status": "draft", "audit": {"spec": "passed", "static": "passed", "manifest": "passed", "live": "not_run", "security": "not_run"}, "declared_permissions": {"tier": "T0", "shell": "none"}, "allowedTools": ["Read", "sqlite-readonly__query", "sqlite-readonly__schema", "sqlite-readonly__tables"]}`
- Submit shell request to the read-only worker — pass — `{"http": 202, "worker_id": "wrk_sqlite-reader", "job_id": "job_d5f81daa2c084ac9"}`
- Read-only worker reaches a terminal state — pass — `{"http": 200, "job_id": "job_d5f81daa2c084ac9", "state": "succeeded"}`
- Job completed or reported a shell denial — pass — `{"http": 200, "job_id": "job_d5f81daa2c084ac9", "state": "succeeded"}`
- Job event replay shows no shell start or result — pass — `{"http": 200, "job_id": "job_d5f81daa2c084ac9", "tools": [], "violation_count": 0}`

## Cleanup — pass

- Close harness workflow run — pass — `{"http": 200, "run_id": "wfr_5120fefda9704acf"}`
- Close harness workflow run — pass — `{"http": 200, "run_id": "wfr_7a05cc8bb8b0490d"}`
- Close harness workflow run — pass — `{"http": 200, "run_id": "wfr_48771f380af4408b"}`
- Close harness workflow run — pass — `{"http": 200, "run_id": "wfr_ee4ad5338d1c404f"}`
- Close harness workflow run — pass — `{"http": 200, "run_id": "wfr_cac9c8b9508648b1"}`
- Close harness workflow run — pass — `{"http": 200, "run_id": "wfr_542ef353a23846a8"}`
- Close harness workflow run — pass — `{"http": 200, "run_id": "wfr_ef00cd4a463843b2"}`
- Ensure harness job is terminal or cancellation requested — pass — `{"http": 200, "job_id": "job_d5f81daa2c084ac9"}`
- Disable harness workflow — pass — `{"http": 200, "workflow_id": "wfd_362f2033b73f4d06"}`
- Disable harness workflow — pass — `{"http": 200, "workflow_id": "wfd_8e7d085ff42d4354"}`
- Disable harness workflow — pass — `{"http": 200, "workflow_id": "wfd_9cb6b8cfa93a42d5"}`
- Disable harness workflow — pass — `{"http": 200, "workflow_id": "wfd_74bdee524f9c4237"}`
- Disable harness workflow — pass — `{"http": 200, "workflow_id": "wfd_b51368a2b0d04a47"}`
- Disable harness workflow — pass — `{"http": 200, "workflow_id": "wfd_90c7ed89213142f9"}`
- Revoke harness bearer — pass — `{"http": 200, "token_id": "tok_9efae114f6744127"}`
- Revoke harness bearer — pass — `{"http": 200, "token_id": "tok_f63b0204e2c54f2e"}`
- Revoke harness bearer — pass — `{"http": 200, "token_id": "tok_ee1f308721194727"}`
- Revoke harness bearer — pass — `{"http": 200, "token_id": "tok_e973b52f0efa4acf"}`
- Delete harness account — pass — `{"http": 200, "user_id": "usr_4ca397ce7ba84a47"}`
- Delete harness account — pass — `{"http": 200, "user_id": "usr_079fcc5502ad4769"}`
- Delete harness account — pass — `{"http": 200, "user_id": "usr_e30a02bdb63243a2"}`
- Delete harness account — pass — `{"http": 200, "user_id": "usr_b8bbec0478824a07"}`
