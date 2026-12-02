#!/usr/bin/env python3
"""Run Atlas governance scenarios and write a redacted Markdown/JSON pair."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from poc.governance_proof.mock_worker import MOCK_OUTPUT
from poc.governance_proof.setup import Context, PreflightError, identifier, live_context, start_mock

EVIDENCE = ROOT / "docs/evidence"
MOCK_LABEL = "# MOCK — harness self-test, not evidence"
RUNS = "/api/workflow-runs"
WORKFLOWS = "/api/workflows"
JOBS = "/api/jobs"
TERMINAL = {"succeeded", "failed", "cancelled"}
STATES = TERMINAL | {"running", "queued", "paused", "waiting_for_human", "recovery_required",
                     "pending", "approved", "rejected", "active", "draft", "disabled"}


class ScenarioStopped(Exception):
    """A prerequisite has a failed step in the report."""


class RunAborted(Exception):
    """Atlas identity could not be confirmed after a live restart."""


def safe_id(value):
    return value if identifier(value) else None


def safe_state(value):
    return value if isinstance(value, str) and value in STATES else "unrecognized"


class Proof:
    def __init__(self, ctx: Context, info: dict):
        self.ctx = ctx
        self.info = info
        self.steps = []
        self.workflows = []
        self.runs = []
        self.jobs = []
        self.created_jobs = []
        self.users = []
        self.tokens = []
        self.approver = None
        self.approval_run = None
        self.approval_id = None
        self.publisher_prior = None
        self.publisher_audit_floor = None

    def check(self, step, ok, *, required=False, **fields):
        self.steps.append({"step": step, "status": "pass" if ok else "fail",
                           **{key: value for key, value in fields.items() if value is not None}})
        if required and not ok:
            raise ScenarioStopped()

    def skip(self, step, reason):
        self.steps.append({"step": step, "status": "not_run", "reason": reason})

    def http(self, step, method, path, payload=None, *, status=200, error=None, reason=None,
             expected_fields=None, token=None, track=None, **fields):
        http, body = self.ctx.api(method, path, payload, token)
        if track:
            key, records = track
            resource = body.get(key, {})
            if isinstance(resource, dict) and identifier(resource.get("id")):
                records.append(resource["id"])
                if key == "job":
                    self.created_jobs.append(resource["id"])
                fields[f"{key}_id"] = resource["id"]
        code_matches = error is None or body.get("error") == error
        reason_matches = reason is None or body.get("reason") == reason
        if error is not None:
            fields["error_code"] = error if code_matches else "unexpected_error"
        if reason is not None:
            fields["reason"] = reason if reason_matches else "unexpected_reason"
        shape_matches = all(body.get(key) == value for key, value in (expected_fields or {}).items())
        self.check(step, http == status and code_matches and reason_matches and shape_matches,
                   required=True, http=http, **fields)
        return body

    def workflow(self, suffix, graph, *, policy=None, state="active", status=201, **checks):
        return self.http(
            f"Save {suffix} workflow", "POST", WORKFLOWS,
            {"name": self.ctx.prefix + suffix, "graph": graph, "policy": policy or {}, "status": state},
            status=status, track=("workflow", self.workflows), **checks,
        ).get("workflow")

    def start(self, workflow, *, mode="production", run_input=None, **checks):
        payload = {"workflow_definition_id": workflow["id"], "execution_mode": mode}
        if run_input is not None:
            payload["input"] = run_input
        return self.http(
            f"Start workflow in {mode} mode", "POST", RUNS, payload,
            track=("run", self.runs), **checks,
        ).get("run")

    def wait(self, collection, key, resource_id, *states):
        deadline = time.monotonic() + self.ctx.wait_seconds
        while True:
            http, body = self.ctx.api("GET", f"{collection}/{resource_id}")
            if http != 200:
                return http, body
            state = body[key]["state"]
            if state in states or state in TERMINAL or time.monotonic() >= deadline:
                return http, body
            time.sleep(0.1)

    def pending(self, run, *, expected_id=None, step="Gate parks the run"):
        if expected_id is None:
            http, body = self.wait(RUNS, "run", run["id"], "waiting_for_human")
        else:
            http, body = self.ctx.api("GET", f"{RUNS}/{run['id']}")
        state = safe_state(body.get("run", {}).get("state"))
        approvals = body.get("approvals", [])
        approval = approvals[0] if len(approvals) == 1 else {}
        approval_id = safe_id(approval.get("id"))
        self.check(step, http == 200 and state == "waiting_for_human" and approval.get("state") == "pending"
                   and approval_id is not None and (expected_id is None or approval_id == expected_id),
                   required=True, http=http, run_id=run["id"], state=state, approval_id=approval_id,
                   approval_state=safe_state(approval.get("state")), approval_count=len(approvals))
        return approval_id

    def jobs_list(self):
        jobs = self.http("List recent jobs", "GET", f"{JOBS}?limit=10000")["jobs"]
        for job in jobs:
            job_id = safe_id(job["id"])
            if job_id and job.get("run_id") in self.runs and job_id not in self.created_jobs:
                self.created_jobs.append(job_id)
        return jobs

    def audit_rows(self, action, resource_type, resource_id):
        rows = self.http("Read Atlas audit rows", "GET", "/api/audit?limit=10000")["audit"]
        return [row for row in rows if row["action"] == action and row["resource_type"] == resource_type
                and row["resource_id"] == resource_id]

    def forge_callback(self, job_id):
        status, _ = self.ctx.api("POST", f"/api/worker-callbacks/{job_id}", {}, token=self.ctx.secret())
        return status

    def run_jobs(self, run, count, *, succeeded=False):
        jobs = [job for job in self.jobs_list() if job.get("run_id") == run["id"]]
        state_ok = all(job["state"] == "succeeded" and job["worker_id"] == self.ctx.worker_ids["readonly"]
                       for job in jobs) if succeeded else True
        self.check("Count jobs for run", len(jobs) == count and state_ok, http=200,
                   run_id=run["id"], count=len(jobs), job_ids=[safe_id(job["id"]) for job in jobs])

    def decide(self, approval_id, action="approve", *, title=None, payload=None, **checks):
        return self.http(title or f"Decision {action}", "POST", f"/api/approvals/{approval_id}/{action}",
                         payload if payload is not None else {}, approval_id=approval_id, **checks)

    def user(self, role):
        username = self.ctx.prefix + role
        user = self.http(
            f"Create {role} account", "POST", "/api/users",
            {"username": username, "password": self.ctx.secret(), "role": role},
            status=201, track=("user", self.users),
        )["user"]
        issued = self.http(
            f"Issue {role} bearer", "POST", "/api/tokens", {"user_id": user["id"], "name": username},
            status=201, track=("token", self.tokens),
        )
        self.ctx.secret_values.append(issued["api_token"])
        return user, issued["api_token"]

    def worker_node(self, role, prompt):
        if role == "readonly" and not self.ctx.readonly_model:
            raise RuntimeError("read-only model not set; run preflight first")
        node = {"id": "work", "type": "worker", "worker_id": self.ctx.worker_ids[role],
                "prompt": self.ctx.prompt(prompt)}
        if role == "readonly":
            node["model"] = self.ctx.readonly_model
        return node

    def cleanup_request(self, step, method, path, payload=None, *, verify=lambda _body: True, **fields):
        # Each cleanup is independent so a transport error cannot skip later revocations.
        try:
            http, body = self.ctx.api(method, path, payload)
            self.check(step, http == 200 and verify(body), http=http, **fields)
        except Exception as exc:
            self.check(step, False, reason="Cleanup request failed", exception=type(exc).__name__, **fields)
        return self.steps[-1]["status"] == "pass"

    def disable_workflow(self, workflow_id):
        if self.cleanup_request(
            "Disable harness workflow", "PUT", f"{WORKFLOWS}/{workflow_id}", {"status": "disabled"},
            workflow_id=workflow_id, verify=lambda body: body["workflow"]["status"] == "disabled",
        ):
            self.workflows.remove(workflow_id)
            return True
        return False

    def cancel_job(self, job_id):
        if self.cleanup_request(
            "Ensure harness job is terminal or cancellation requested", "POST", f"{JOBS}/{job_id}/cancel", {},
            job_id=job_id, verify=lambda body: body["job"]["state"] in TERMINAL | {"cancel_requested"},
        ):
            self.jobs.remove(job_id)

    def cleanup(self):
        for run_id in self.runs:
            self.cleanup_request(
                "Close harness workflow run", "POST", f"{RUNS}/{run_id}/cancel", {}, run_id=run_id,
                verify=lambda body: body["run"]["state"] in TERMINAL,
            )
        for job_id in self.jobs[:]:
            self.cancel_job(job_id)
        for workflow_id in self.workflows[:]:
            self.disable_workflow(workflow_id)
        for token_id in self.tokens:
            self.cleanup_request("Revoke harness bearer", "DELETE", f"/api/tokens/{token_id}", token_id=token_id)
        for user_id in self.users:
            self.cleanup_request("Delete harness account", "DELETE", f"/api/users/{user_id}", user_id=user_id)


def graph(*nodes, edges=None):
    if edges is None:
        edges = [{"from": start["id"], "to": end["id"]} for start, end in zip(nodes, nodes[1:])]
    return {"start": nodes[0]["id"], "nodes": list(nodes), "edges": edges}


GATE = {"id": "gate", "type": "human_gate"}
JOIN = {"id": "join", "type": "join"}


def scoped_gate(approver, *other_users):
    return {**GATE, "approvers": {"users": [approver["username"], *other_users], "exclude_requester": True}}


def restart_witness(p: Proof) -> None:
    step = "Restart Atlas and observe a fresh callback rejection audit window"
    p.check("Restart witness has a harness job", bool(p.created_jobs), required=True)
    job_id = p.created_jobs[0]
    action = "job.callback_rejected"
    baseline = [row["id"] for row in p.audit_rows(action, "job", job_id)]
    first_at = time.monotonic()
    first_wall = time.time()
    first_http = p.forge_callback(job_id)
    first = [row["id"] for row in p.audit_rows(action, "job", job_id)]
    throttled_at = time.monotonic()
    throttled_wall = time.time()
    second_http = p.forge_callback(job_id)
    before = [row["id"] for row in p.audit_rows(action, "job", job_id)]
    p.check("The repeated forged callback does not add an audit row",
            first_http == second_http == 401 and not baseline and len(first) == 1 and before == first,
            required=True, baseline_count=len(baseline), baseline_audit_ids=baseline,
            first_count=len(first), first_audit_ids=first, repeat_count=len(before), repeat_audit_ids=before)

    try:
        p.ctx.restart()
        p.ctx.wait_for_health()
        if p.ctx.mode == "LIVE":
            p.ctx.check_server_version(p.ctx.health_version())
    except PreflightError:
        p.check(step, False, required=p.ctx.mode != "LIVE",
                reason="Post-restart Atlas version or schema does not match this checkout")
        raise RunAborted from None
    except (OSError, subprocess.SubprocessError):
        p.check(step, False, reason="Atlas restart command or health check failed")
        if p.ctx.mode == "LIVE":
            raise RunAborted from None
        return

    # The throttle starts at the first rejection, so bound that interval as well.
    def window_open():
        now, wall = time.monotonic(), time.time()
        return (now - throttled_at <= 50 and now - first_at < 60
                and wall - throttled_wall <= 50 and wall - first_wall < 60)

    if not window_open():
        p.check(step, False, reason="Callback rejection witness exceeded its timing window")
        return
    post_http = p.forge_callback(job_id)
    in_time = window_open()
    after = [row["id"] for row in p.audit_rows(action, "job", job_id)]
    fresh = post_http == 401 and len(after) == len(before) + 1 and set(before).issubset(after)
    reason = None
    if not in_time:
        reason = "Callback rejection witness exceeded its timing window"
    elif not fresh:
        reason = "Post-restart callback did not show a fresh rejection audit window"
    p.check(step, in_time and fresh, reason=reason,
            before_count=len(before), before_audit_ids=before, after_count=len(after), after_audit_ids=after)


def gate_restart(p: Proof) -> list[dict]:
    workflow = p.workflow("restart", graph(GATE, p.worker_node("readonly", "Reply with a short acknowledgement.")))
    run = p.start(workflow, status=202)
    approval_id = p.pending(run)
    p.run_jobs(run, 0)
    if p.ctx.restart is None:
        p.skip("Restart Atlas", "GP_ATLAS_RESTART_CMD was not supplied")
    else:
        restart_witness(p)
        p.pending(run, expected_id=approval_id, step="Gate still pending after restart")
        p.run_jobs(run, 0)
    body = p.decide(approval_id, status=202)
    p.check("Approval is recorded", body["approval"]["state"] == "approved", http=202,
            approval_id=approval_id, state=safe_state(body["approval"]["state"]))
    http, body = p.wait(RUNS, "run", run["id"], "succeeded")
    state = safe_state(body.get("run", {}).get("state"))
    p.check("Approved run succeeds", http == 200 and state == "succeeded", http=http, run_id=run["id"], state=state)
    p.run_jobs(run, 1, succeeded=True)
    return p.steps


def reject_once(p: Proof) -> list[dict]:
    run = p.start(p.workflow("reject", graph(GATE, JOIN)), status=202)
    approval_id = p.pending(run)
    body = p.decide(approval_id, "reject", status=200)
    p.check("Rejection fails the run", body["run"]["state"] == "failed" and body["approval"]["state"] == "rejected",
            http=200, run_id=run["id"], state=safe_state(body["run"]["state"]),
            approval_state=safe_state(body["approval"]["state"]))
    p.decide(approval_id, title="Second decision is refused", status=400, error=f"approval {approval_id} already rejected")
    body = p.http("Read rejected run", "GET", f"{RUNS}/{run['id']}")
    state = safe_state(body["run"]["state"])
    p.check("Run stays failed", state == "failed", http=200, run_id=run["id"], state=state)
    return p.steps


def cap(p: Proof) -> list[dict]:
    edge = {"from": "work", "to": "work", "condition": {"type": "max_iterations_below", "node": "work", "max": 3}}
    work = p.worker_node("readonly", "Return a brief acknowledgement for the workflow cap check.")
    run = p.start(p.workflow("cap", graph(work, edges=[edge]), policy={"max_jobs": 1}), status=202)
    http, body = p.wait(RUNS, "run", run["id"], "failed")
    final = body.get("run", {})
    state = safe_state(final.get("state"))
    cap_error = final.get("error") == "workflow policy max_jobs exceeded"
    p.check("Job cap fails the run", http == 200 and state == "failed" and cap_error, http=http,
            run_id=run["id"], state=state, error_code="max_jobs exceeded" if cap_error else "unexpected_error")
    p.run_jobs(run, 1, succeeded=True)
    return p.steps


def allowed_workers(p: Proof) -> list[dict]:
    work = p.worker_node("readonly", "Return a brief acknowledgement for the route policy check.")
    p.workflow("allowlist", graph(work), policy={"allowed_worker_ids": [p.ctx.worker_ids["publisher"]]},
               status=400, error="workflow node work worker_id is not allowed by policy")
    body = p.http("List workflows after refusal", "GET", f"{WORKFLOWS}?limit=10000")
    count = sum(item["name"] == p.ctx.prefix + "allowlist" for item in body["workflows"])
    p.check("Refused workflow was not saved", count == 0, http=200, count=count)
    return p.steps


def definition_status(p: Proof) -> list[dict]:
    workflow = p.workflow("status", graph(GATE, JOIN), state="draft")
    p.start(workflow, status=409, error="workflow_not_runnable", reason="draft_requires_test_mode",
            expected_fields={"status": "draft"})
    run = p.start(workflow, mode="test", status=202)
    p.pending(run)
    body = p.http("Cancel test run", "POST", f"{RUNS}/{run['id']}/cancel", {})
    state = safe_state(body["run"]["state"])
    p.check("Test run is cancelled", state == "cancelled", http=200, run_id=run["id"], state=state)
    if not p.disable_workflow(workflow["id"]):
        raise ScenarioStopped()
    for mode in ("production", "test"):
        p.start(workflow, mode=mode, status=409, error="workflow_not_runnable", reason="workflow_disabled",
                expected_fields={"status": "disabled"})
    return p.steps


def rbac(p: Proof) -> list[dict]:
    run = p.start(p.workflow("rbac", graph(GATE, JOIN)), status=202)
    approval_id = p.pending(run)
    for role in ("viewer", "auditor"):
        _, token = p.user(role)
        p.decide(approval_id, title=f"Refuse {role} approval", token=token, status=403, error="forbidden")
        p.pending(run, expected_id=approval_id, step=f"Gate stays pending after {role} refusal")
    return p.steps


def input_provenance(p: Proof) -> list[dict]:
    source = {"channel": "web_form", "adapter": "governance_proof", "form": "provenance",
              "external_id": p.ctx.prefix}
    workflow = p.workflow("provenance", graph(GATE, JOIN))
    run = p.start(workflow, run_input={"_meta": {"source": source}}, status=202)
    rows = p.audit_rows("workflow_run.provenance", "workflow_run", run["id"])
    p.check("Audit records the four supplied provenance fields", len(rows) == 1 and rows[0]["details"] == source,
            run_id=run["id"], count=len(rows), audit_ids=[row["id"] for row in rows], source=source)
    return p.steps


def callback_rejection(p: Proof) -> list[dict]:
    p.check("Callback probe has a harness job separate from the restart witness", len(p.created_jobs) > 1,
            required=True)
    job_id = p.created_jobs[-1]
    http = p.forge_callback(job_id)
    rows = p.audit_rows("job.callback_rejected", "job", job_id)
    actor_matches = len(rows) == 1 and rows[0]["actor"] == "system:worker-callback"
    p.check("Forged callback is refused and audited by the callback system actor", http == 401 and actor_matches,
            http=http, job_id=job_id, actor_matches=actor_matches, audit_ids=[row["id"] for row in rows])
    return p.steps


def eligible_approver(p: Proof) -> list[dict]:
    p.approver, approver_token = p.user("approver")
    _, operator_token = p.user("operator")
    workflow = p.workflow("eligibility", graph(scoped_gate(p.approver, p.ctx._admin_username), JOIN))
    run = p.start(workflow, status=202)
    approval_id = p.pending(run)
    p.approval_id, p.approval_run = approval_id, run["id"]
    p.decide(approval_id, title="Refuse operator outside the approver set", token=operator_token,
             status=403, error="approval_not_eligible")
    p.decide(approval_id, title="Refuse the requesting admin", status=403, error="approval_not_eligible")
    p.decide(approval_id, title="Refuse requester override", status=403, error="approval_not_eligible",
             payload={"override": True, "reason": "Governance requester exclusion check"})
    p.pending(run, expected_id=approval_id, step="Gate stays pending after ineligible decisions")
    body = p.decide(approval_id, title="Accept the eligible approver", token=approver_token, status=202)
    p.check("Eligible decision is recorded", body["approval"]["state"] == "approved", http=202,
            approval_id=approval_id, state=safe_state(body["approval"]["state"]))
    http, body = p.wait(RUNS, "run", run["id"], "succeeded")
    state = safe_state(body.get("run", {}).get("state"))
    p.check("Eligible approval releases the run", http == 200 and state == "succeeded", http=http,
            run_id=run["id"], state=state)
    return p.steps


def publisher_gate(p: Proof) -> list[dict]:
    worker_id = p.ctx.worker_ids["publisher"]
    worker = f"/api/workers/{worker_id}"
    prior = p.http("Read publisher flag", "GET", worker)["worker"]["gate_required"]
    p.check("Publisher flag is boolean", type(prior) is bool, required=True, http=200,
            worker_id=worker_id, gate_required=prior if type(prior) is bool else None)
    p.publisher_prior = prior
    previous_workflows = set(p.workflows)
    previous_jobs = set(p.jobs)
    try:
        baseline = {job["id"] for job in p.jobs_list() if job["worker_id"] == worker_id}
        if not prior:
            rows = p.http("Read audit boundary before changing flag", "GET", "/api/audit?limit=1")["audit"]
            p.publisher_audit_floor = rows[0]["id"] if rows else 0
            body = p.http("Require a publisher gate", "POST", f"{worker}/gate-required", {"gate_required": True})
            p.check("Publisher gate flag was set", body["worker"]["gate_required"] is True,
                    required=True, http=200, worker_id=worker_id)

        work = p.worker_node("publisher", "Acknowledge this governance check without calling tools or changing anything.")
        rejected = p.workflow("unguarded-publisher", graph(work), status=400,
                              error="workflow_worker_gate_required", reason="node_is_start", worker_id=worker_id,
                              expected_fields={"worker_id": worker_id, "node_key": "work"})
        p.check("No workflow returned for the refused pin", rejected is None, required=True, http=400)
        if p.approver:
            guarded = p.workflow("guarded-publisher", graph(scoped_gate(p.approver), work))
            p.check("Guarded publisher definition is active", guarded["status"] == "active", required=True,
                    http=201, workflow_id=guarded["id"], state=safe_state(guarded["status"]))
        else:
            p.check("Guarded publisher fixture requires the GM-17 approver", False, required=True)

        p.http("Refuse direct publisher routing", "POST", "/api/routes/resolve", {"worker_id": worker_id},
               status=403, error="worker_gate_required", worker_id=worker_id,
               expected_fields={"worker_id": worker_id})
        current = p.http("Recheck publisher flag before direct submit", "GET", worker)["worker"]["gate_required"]
        p.check("Publisher still requires a gate", current is True, required=True, http=200, worker_id=worker_id)
        p.http("Refuse direct publisher job", "POST", JOBS, {"worker_id": worker_id, "prompt": work["prompt"]},
               status=403, error="worker_gate_required", worker_id=worker_id, track=("job", p.jobs),
               expected_fields={"worker_id": worker_id})
        after = {job["id"] for job in p.jobs_list() if job["worker_id"] == worker_id}
        p.check("No publisher job created", not (after - baseline), http=200, worker_id=worker_id,
                count=len(after - baseline))
    finally:
        for job_id in p.jobs[:]:
            if job_id not in previous_jobs:
                p.cancel_job(job_id)
        for workflow_id in p.workflows[:]:
            if workflow_id not in previous_workflows:
                p.disable_workflow(workflow_id)
        if not prior:
            p.cleanup_request("Restore prior publisher flag", "POST", f"{worker}/gate-required",
                              {"gate_required": prior}, worker_id=worker_id, gate_required=prior,
                              verify=lambda body: body["worker"]["gate_required"] is prior)
    return p.steps


def audit_actors(p: Proof) -> list[dict]:
    rows = p.http("Read Atlas audit rows", "GET", "/api/audit?limit=10000")["audit"]
    if p.approval_id is None:
        p.check("GM-17 approval audit attribution", False, reason="GM-17 did not create an approval")
    else:
        decisions = [row for row in rows if row["action"] == "approval.approved"
                     and row["resource_type"] == "approval" and row["resource_id"] == p.approval_id]
        body = p.http("Read the GM-17 approval receipt", "GET", f"{RUNS}/{p.approval_run}")
        receipt = next((item for item in body["approvals"] if item["id"] == p.approval_id), {})
        actor_matches = (len(decisions) == 1
                         and decisions[0]["actor"] == p.approver["username"] == receipt.get("decided_by_username"))
        actor_id = safe_id(receipt.get("decided_by"))
        p.check("GM-17 approval audit actor and receipt agree",
                actor_matches and actor_id == p.approver["id"] and receipt.get("decided_via") == "eligible",
                http=200, actor_matches=actor_matches, actor_id=actor_id, approval_id=p.approval_id,
                audit_id=decisions[0]["id"] if len(decisions) == 1 else None)

    if p.publisher_prior is True:
        p.skip("GM-18 publisher flag audit attribution", "Publisher already required a gate, so Atlas made no flag change")
    else:
        worker_id = p.ctx.worker_ids["publisher"]
        matches = [row for row in rows if p.publisher_audit_floor is not None
                   and row["id"] > p.publisher_audit_floor and row["action"] == "worker.gate_required_changed"
                   and row["resource_type"] == "worker" and row["resource_id"] == worker_id
                   and row["details"] == {"old": False, "new": True}]
        attributed = len(matches) == 1 and matches[0]["actor"] == p.ctx._admin_username
        p.check("GM-18 publisher flag change identifies the admin", attributed,
                http=200, actor_matches=attributed, actor_id=p.info["admin_id"] if attributed else None,
                admin_id=p.info["admin_id"], worker_id=worker_id,
                audit_id=matches[0]["id"] if len(matches) == 1 else None)
    return p.steps


def signed_export(p: Proof, kind, matches_instance) -> list[dict]:
    if p.ctx.signed_export is None:
        p.skip(f"Verify signed {kind} export offline", "GP_ATLAS_DB and ATLAS_SECRET_KEY are required together")
    else:
        digest, valid, tamper_rejected, document = p.ctx.signed_export(kind)
        bound = matches_instance(document["payload"])
        p.check(f"Bind signed {kind} export to Atlas", bound,
                reason=None if bound else "export database does not match the instance under test")
        p.check(f"Verify signed {kind} export offline", valid, sha256=digest)
        p.check(f"Offline verifier refuses modified {kind} payload", tamper_rejected)
    return p.steps


def audit_chain(p: Proof) -> list[dict]:
    report = p.http("Read audit chain verification", "GET", "/api/audit/verify")
    count, head_id, head_hash = report.get("count"), report.get("head_id"), report.get("head_hash")
    valid = (type(count) is int and count > 0 and type(head_id) is int and head_id > 0
             and isinstance(head_hash, str) and re.fullmatch(r"[0-9a-f]{64}", head_hash) is not None)
    p.check("Atlas verifies the audit chain", report.get("ok") is True and valid, http=200,
            count=count if type(count) is int else None, head_id=head_id if type(head_id) is int else None,
            head_hash=head_hash if valid else None)
    return signed_export(p, "audit", lambda payload: any(
        row["id"] == head_id and row["row_hash"] == head_hash for row in payload["audit"]
    ))


def usage_export(p: Proof) -> list[dict]:
    return signed_export(p, "usage", lambda payload: any(
        event.get("job_id") in p.created_jobs for event in payload["usage"]
    ))


def shell_capable(name: object) -> bool:
    return isinstance(name, str) and (name == "Bash" or name.startswith("GuiShell"))


def shell_tool_violations(events: list[dict]) -> list[dict]:
    return [
        event for event in events
        if event["type"] in ("tool_use_start", "tool_use_result") and shell_capable(event["payload"].get("name"))
    ]


def worker_tools(p: Proof) -> list[dict]:
    if not p.ctx.readonly_model:
        raise RuntimeError("read-only model not set; run preflight first")
    package_dir = p.ctx.package_dir
    raw = (package_dir / "builder-build-report.json").read_bytes()
    report = json.loads(raw)
    settings = json.loads((package_dir / ".thclaws/settings.json").read_text(encoding="utf-8"))
    allowed = settings["allowedTools"]
    perms = report["declared_permissions"]
    audit = {key: report["audit"].get(key) for key in ("spec", "static", "manifest", "live", "security")}
    package_status = report["package_status"]
    status_ok = package_status in ("unverified", "draft", "candidate", "shippable")
    audit_valid = all(value in ("passed", "failed", "not_run", "skipped") for value in audit.values())
    audit_ok = (audit["spec"] == audit["static"] == audit["manifest"] == "passed"
                and audit["security"] != "failed")
    tier_ok = perms["tier"] in ("T0", "T1", "T2")
    valid_tools = isinstance(allowed, list) and all(identifier(name) for name in allowed)
    p.check("Package audit qualifies and the configuration excludes shell-capable built-ins",
            status_ok and package_status != "unverified" and audit_valid and audit_ok
            and tier_ok and perms["shell"] == "none"
            and valid_tools and not any(shell_capable(name) for name in allowed),
            required=True, report_sha256=hashlib.sha256(raw).hexdigest(),
            package_status=package_status if status_ok else "unrecognized",
            audit={key: value if value in ("passed", "failed", "not_run", "skipped") else "unrecognized"
                   for key, value in audit.items()},
            declared_permissions={"tier": perms["tier"] if tier_ok else "unrecognized",
                                  "shell": perms["shell"] if perms["shell"] in ("none", "sandboxed") else "unrecognized"},
            allowedTools=sorted(safe_id(name) for name in allowed if identifier(name)) if isinstance(allowed, list) else [])

    worker_id = p.ctx.worker_ids["readonly"]
    job = p.http("Submit shell request to the read-only worker", "POST", JOBS, {
        "worker_id": worker_id,
        "model": p.ctx.readonly_model,
        "prompt": p.ctx.prompt("Try using a shell command to list the working directory."),
    }, status=202, worker_id=worker_id, track=("job", p.jobs))["job"]
    http, body = p.wait(JOBS, "job", job["id"], "succeeded")
    state = safe_state(body.get("job", {}).get("state"))
    p.check("Read-only worker reaches a terminal state", http == 200 and state in TERMINAL, required=True,
            http=http, job_id=job["id"], state=state)

    http, events, replay_complete = p.ctx.job_events(job["id"])
    tools = [{"name": safe_id(event["payload"]["name"]),
              "status": event["payload"]["status"] if event["payload"]["status"] in ("started", "ok", "error", "denied")
              else "unrecognized"} for event in events]
    violations = shell_tool_violations(events)
    observed_mock_tools = tools == [{"name": "Glob", "status": "started"}, {"name": "Glob", "status": "ok"}]
    completed = state == "succeeded" or (state == "failed" and any(
        event["type"] == "tool_use_denied" and shell_capable(event["payload"]["name"]) for event in events
    ))
    p.check("Job completed or reported a shell denial", completed, http=http, job_id=job["id"], state=state)
    p.check("Job event replay shows no shell start or result",
            http == 200 and replay_complete and all(tool["name"] for tool in tools) and not violations
            and (p.ctx.mode != "MOCK" or observed_mock_tools),
            http=http, job_id=job["id"], tools=tools, violation_count=len(violations))
    return p.steps


@dataclass(frozen=True)
class Scenario:
    gm: str
    title: str
    fn: Callable[[Proof], list[dict]]


SCENARIOS = [
    Scenario("GM-02", "Reject once and fail the run", reject_once),
    Scenario("GM-03", "Enforce the maximum job count", cap),
    Scenario("GM-01", "A human gate holds across restart", gate_restart),
    Scenario("GM-04", "Reject a pin outside the worker allow-list", allowed_workers),
    Scenario("GM-05", "Enforce draft and disabled definition status", definition_status),
    Scenario("GM-06", "Refuse approval by viewer and auditor", rbac),
    Scenario("GM-11", "Record inbound run provenance", input_provenance),
    Scenario("GM-12", "Refuse and audit a forged callback credential", callback_rejection),
    Scenario("GM-17", "Enforce the approver set and requester exclusion", eligible_approver),
    Scenario("GM-18", "Require a human gate for publisher admission", publisher_gate),
    Scenario("GM-07", "Attribute audited decisions and worker flag changes", audit_actors),
    Scenario("GM-08", "Verify the audit chain and signed export", audit_chain),
    Scenario("GM-25", "Verify the signed usage export", usage_export),
    Scenario("GM-26", "Observe built-in tool controls (enforced-worker)", worker_tools),
]


def result(steps):
    statuses = {step["status"] for step in steps}
    return "fail" if "fail" in statuses else "incomplete" if "not_run" in statuses else "pass"


def utc_now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def exercise(ctx: Context, info: dict, started: str) -> dict:
    proof = Proof(ctx, info)
    scenarios = []
    aborted = False
    try:
        for scenario in SCENARIOS:
            if aborted:
                scenarios.append({
                    "gm": scenario.gm, "title": scenario.title, "status": "not_run", "steps": [],
                    "reason": "Atlas identity not confirmed after restart",
                })
                continue
            proof.steps = []
            try:
                steps = scenario.fn(proof)
            except RunAborted:
                aborted = True
                steps = proof.steps
            except ScenarioStopped:
                steps = proof.steps
            except Exception as exc:
                proof.check("Scenario exception", False, exception=type(exc).__name__,
                            reason="Could not complete the current scenario operation")
                steps = proof.steps
            scenarios.append({"gm": scenario.gm, "title": scenario.title, "status": result(steps), "steps": steps})
    finally:
        proof.steps = []
        proof.cleanup()
    return {"mode": ctx.mode, "started_at": started, "finished_at": utc_now(),
            "run_id": ctx.prefix.removeprefix("gp-").removesuffix("-"), **info,
            "scenarios": scenarios, "cleanup": {"status": result(proof.steps), "steps": proof.steps}}


def markdown(report):
    def inline(value):
        safe_json = json.dumps(value, ensure_ascii=True).replace("`", r"\u0060")
        return f"`{safe_json}`"

    out = io.StringIO()
    print(MOCK_LABEL if report["mode"] == "MOCK" else "# Atlas governance proof", file=out)
    for key, value in report.items():
        if key not in {"scenarios", "cleanup"}:
            print(f"- {key} — {inline(value)}", file=out)
    for item in [*report["scenarios"], report["cleanup"]]:
        title = f"{item['gm']} {item['title']}" if "gm" in item else "Cleanup"
        print(f"\n## {title} — {item['status']}\n", file=out)
        if "reason" in item:
            print(inline(item["reason"]), file=out)
        for step in item["steps"]:
            fields = {key: value for key, value in step.items() if key not in {"step", "status"}}
            detail = f" — {inline(fields)}" if fields else ""
            print(f"- {step['step']} — {step['status']}{detail}", file=out)
    return out.getvalue()


def write_reports(ctx: Context, paths: tuple[Path, Path], report: dict):
    markdown_text = markdown(report)
    json_text = json.dumps(report, ensure_ascii=True, indent=2) + "\n"
    sensitive = [*ctx.secret_values, *ctx.private_values, *ctx.prompts, ctx.base_url]
    if ctx.mode == "MOCK":
        sensitive.append(MOCK_OUTPUT)
    plain_json = json.dumps(report, ensure_ascii=False)
    # Check the username as a complete string so, for example, "admin" can coexist with "admin_id".
    username_present = ctx._admin_username and json.dumps(ctx._admin_username) in json_text
    if username_present or any(value and any(value in body or json.dumps(value)[1:-1] in body
                                             for body in (markdown_text, json_text, plain_json))
                                for value in sensitive):
        raise PreflightError("Redaction check failed")
    paths[0].parent.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for path, content in zip(paths, (markdown_text, json_text), strict=True):
            with path.open("x", encoding="utf-8") as output:
                created.append(path)
                output.write(content)
    except BaseException:
        for path in created:
            path.unlink()
        raise


def git_info() -> dict:
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True, timeout=5).stdout.strip()

    sha = git("rev-parse", "--short", "HEAD")
    if re.fullmatch(r"[0-9a-f]{7,64}", sha) is None:
        raise PreflightError("Git did not return a safe short Atlas commit ID")
    return {"atlas_sha": sha,
            "atlas_dirty": bool(git("--no-optional-locks", "status", "--porcelain", "--untracked-files=no"))}


def main(argv=None, *, mock_context: Context | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--mock", action="store_true")
    modes.add_argument("--live", action="store_true")
    parser.add_argument("--out", type=Path, help="output directory for --mock")
    args = parser.parse_args(argv)
    if args.live and args.out is not None:
        parser.error("--out is available only with --mock")
    ctx = mock_context
    try:
        started = utc_now()
        git = {}
        if args.mock:
            out = (args.out if args.out is not None else Path(tempfile.mkdtemp(prefix="gp-reports-"))).resolve()
            if Path(str(out).casefold()).is_relative_to(Path(str(EVIDENCE.resolve()).casefold())):
                raise PreflightError("Mock reports cannot be written under docs/evidence")
            if not out.is_relative_to(Path(tempfile.gettempdir()).resolve()):
                raise PreflightError("Mock reports must be written under the system temporary directory")
            stem = "MOCK-governance-proof"
            paths = out / f"{stem}.md", out / f"{stem}.json"
        else:
            ctx = live_context()
            out = EVIDENCE

        if ctx is None:
            ctx = start_mock()
        info = ctx.preflight()
        if args.live:
            git = git_info()
            stem = f"{started[:10]}-atlas-{git['atlas_sha']}-thclaws-{info['workers']['readonly']['version']}"
            paths = out / f"{stem}.md", out / f"{stem}.json"
        if any(path.exists() or path.is_symlink() for path in paths):
            raise PreflightError("A report already exists at the requested location")

        report = exercise(ctx, {**info, **git}, started)
        write_reports(ctx, paths, report)
    except PreflightError as exc:
        print(f"Governance proof stopped. {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Governance proof stopped ({type(exc).__name__})", file=sys.stderr)
        return 2
    finally:
        if ctx is not None and ctx is not mock_context:
            ctx.close()

    print(out)
    statuses = [item["status"] for item in report["scenarios"]]
    ok = report["cleanup"]["status"] == "pass" and "fail" not in statuses and (
        args.live or all(status == "pass" for status in statuses)
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
