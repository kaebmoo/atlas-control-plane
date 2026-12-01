"""G1: account authentication, gate snapshots, decisions, receipts and alerts."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import secrets
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urlparse
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.app import AtlasHandler, AtlasHttpServer, AtlasRuntime, _builder_context
from atlas.config import Config
from atlas.db import UnstaffedApprovalPark, encode_json, now_iso
from atlas.packs import sign_pack
from atlas.workflows import WorkflowRunner
from check_auth import WORKER_TOKEN, MockThClawsHandler
from check_lib import request, request_json

LEGACY_TOKEN = "gate-check-legacy-token"
PASSWORD = secrets.token_urlsafe(18)  # fixture accounts in a temp DB; generated per run
ME = "/api/me"
NON_ASCII_BEARER = "Bearer é".encode("latin-1")
SECRET = "gate-check-secret"
APPROVALS = "/api/approvals"
RUNS = "/api/workflow-runs"
TRIGGERS = "/api/workflow-triggers"
DECISIONS = {"approve": (202, "approved"), "reject": (200, "rejected"), "choose": (202, "chosen")}
RECEIPT = ("decided_by", "decided_by_username", "decided_via")
PRIVATE_FIELDS = {"eligible_user_ids", "excluded_requester_id", "trigger_id",
                  "trigger_created_by", "trigger_created_by_username"}
ABSENT = object()


class WebhookReceiver(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), WebhookHandler)
        self.records: list[tuple[str, bytes, str | None]] = []
        self.url = f"http://127.0.0.1:{self.server_address[1]}"


class WebhookHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.records.append((self.path, raw, self.headers.get("X-Atlas-Signature")))
        self.send_response(204)
        self.end_headers()


def wait_until(predicate, description: str):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {description}")


def gate_graph(selectors=ABSENT, *, choose=False, worker_id=None):
    gate = {"id": "review", "type": "human_gate", "label": "Review the work", "reason": "Check the inputs"}
    if selectors is not ABSENT:
        gate["approvers"] = selectors
    if choose:
        gate["choices"] = [{"id": "release", "label": "Release"}]
    if worker_id is None:
        return {"start": "review", "nodes": [gate], "edges": []}
    worker = {"type": "worker", "id": "work", "worker_id": worker_id, "prompt": "finish"}
    condition = {"type": "human_selected", "choice": "release"} if choose else {"type": "always"}
    return {"start": "review", "nodes": [gate, worker],
            "edges": [{"from": "review", "to": "work", "condition": condition}]}


class Fixture:
    def __init__(self, runtime, base, worker_id, receiver):
        self.runtime, self.base, self.worker_id, self.receiver = runtime, base, worker_id, receiver
        self.db = runtime.db
        self.caller, self.token = self.account("g1-requester", "admin")
        self.admin, self.admin_token = self.account("g1-other-admin", "admin")
        self.member, self.member_token = self.account("g1-reviewer", "approver")
        self.operator, self.operator_token = self.account("g1-other-operator", "operator")
        self.viewer, self.viewer_token = self.account("g1-viewer", "viewer")

    def account(self, username, role):
        account = self.db.create_user(username, PASSWORD, role)
        _, token = self.db.create_api_token(account["id"], "G1 account")
        return account, token

    def api(self, method, path, body=None, *, token=ABSENT, status=200):
        if token is ABSENT:
            token = self.token
        actual, result, _ = request_json(self.base, method, path, body, token)
        assert actual == status, (method, path, status, actual, result)
        return result

    def save(self, selectors=ABSENT, *, graph=None, policy=None, status="active", choose=False, token=ABSENT):
        payload = {"name": "G1 fixture", "status": status, "policy": policy or {},
                   "graph": graph if graph is not None else gate_graph(selectors, choose=choose)}
        return self.api("POST", "/api/workflows", payload, token=token, status=201)["workflow"]

    def start(self, workflow, *, token=ABSENT, hold=False, **extra):
        run = self.api("POST", RUNS, {"workflow_definition_id": workflow["id"], "hold": hold, **extra},
                       token=token, status=202)["run"]
        self.public_run(run)
        return run

    def waiting(self, run):
        run_id = run["id"]
        wait_until(lambda: self.db.get_workflow_run(run_id)["state"] == "waiting_for_human", f"parked run {run_id}")
        wait_until(lambda: self.events(run, "approval_created"), f"approval event for {run_id}")
        detail = self.api("GET", f"{RUNS}/{run_id}")
        self.public_run(detail["run"])
        approvals = [row for row in detail["approvals"] if row["state"] == "pending"]
        assert len(approvals) == 1, detail
        self.public_approval(approvals[0])
        return approvals[0]

    def open_gate(self, selectors=ABSENT, *, action="approve", token=ABSENT, policy=None):
        workflow = self.save(selectors, choose=action == "choose", policy=policy)
        run = self.start(workflow, token=token)
        return workflow, run, self.waiting(run)

    def decide(self, approval, action="approve", *, token=ABSENT, body=ABSENT, status=None):
        if body is ABSENT:
            body = {"choice": "release"} if action == "choose" else None
        result = self.api("POST", f"{APPROVALS}/{approval['id']}/{action}", body, token=token,
                          status=DECISIONS[action][0] if status is None else status)
        if status is None:
            self.public_run(result["run"])
            self.public_approval(result["approval"])
            assert result["approval"]["state"] == DECISIONS[action][1]
        return result

    def private(self, approval):
        return self.db.get_approval(approval["id"], private=True)

    @staticmethod
    def public_run(run):
        assert not (PRIVATE_FIELDS | {"created_by"}) & run.keys(), run

    @staticmethod
    def public_approval(approval):
        assert set(RECEIPT) <= approval.keys() and not PRIVATE_FIELDS & approval.keys(), approval

    def requester(self, run):
        with self.db.connect() as conn:
            return conn.execute("SELECT created_by FROM workflow_runs WHERE id = ?", (run["id"],)).fetchone()[0]

    def audit(self, action, resource_id):
        return [row for row in self.db.list_audit(10000)
                if row["action"] == action and row["resource_id"] == resource_id]

    def events(self, run, event_type):
        return [row for row in self.db.list_workflow_events(run["id"]) if row["event_type"] == event_type]

    def restart_runner(self):
        old = self.runtime.workflows
        runner = WorkflowRunner(self.db, old.job_service, outbound_allowlist=old.outbound_allowlist,
                                outbound_service=old.outbound_service,
                                approval_webhook_default=old.approval_webhook_default)
        runner.trigger_service = self.runtime.triggers
        self.runtime.triggers.runner = self.runtime.workflows = runner
        runner.reconcile_runs()
        return runner

    def duplicate(self, approval, *, eligible, excluded):
        return self.db.create_approval(approval, eligible_user_ids=eligible, excluded_requester_id=excluded)

    def assert_receipt(self, approval, account=None, method=None):
        self.public_approval(approval)
        expected = (account["id"], account["username"], method) if account else (None, None, method)
        assert tuple(approval[key] for key in RECEIPT) == expected, approval

    def signed_alert(self, approval, run, path, cause, reason):
        delivery_id = f"dlv_apr_{approval['id']}_unstaffed"
        delivery = wait_until(
            lambda: (row if (row := self.db.get_delivery(delivery_id)) and row["status"] == "delivered" else None),
            f"signed alert {delivery_id}",
        )
        wait_until(lambda: delivery_id not in self.runtime.outbound._inflight, f"dispatcher released {delivery_id}")
        posts = [(url, raw, sig) for url, raw, sig in self.receiver.records if json.loads(raw)["delivery_id"] == delivery_id]
        assert posts, delivery
        posted_path, raw, signature = posts[-1]
        expected_signature = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        assert posted_path == path and signature == expected_signature
        body = json.loads(raw)
        assert body.pop("signed_at") and body.pop("delivery_id") == delivery_id
        assert body == delivery["payload"] == {
            "event": "approval_unstaffed", "cause": cause, "reason": reason,
            "approval": {key: approval[key] for key in ("id", "label", "reason", "created_at")},
            "run": {"id": run["id"], "node_key": approval["node_key"],
                    "workflow_definition_id": run["workflow_definition_id"], "workflow_name": run["name"]},
        }, body
        return delivery


def pack_for(graph, *, status=ABSENT, triggers=None):
    workflow = {"name": "Pack gate", "graph": graph}
    if status is not ABSENT:
        workflow["status"] = status
    return {"schema_version": 1, "version": "1", "name": "G1 pack", "workflows": [workflow],
            "roles": ["approver"], "triggers": triggers or []}


def raw_decision(fixture, approval, action, token, raw):
    address = urlparse(fixture.base)
    conn = HTTPConnection(address.hostname, address.port, timeout=5)
    try:
        conn.request("POST", f"{APPROVALS}/{approval['id']}/{action}", raw,
                     {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with conn.getresponse() as response:
            return response.status, json.loads(response.read())
    finally:
        conn.close()


class NonLoopbackHandler(AtlasHandler):
    def setup(self) -> None:
        self.client_address = ("192.0.2.1", self.client_address[1])
        super().setup()


def assert_unstaffed(f, approval, run, cause, reason, *, excluded=None):
    private = f.private(approval)
    assert private["state"] == "pending" and private["eligible_user_ids"] == []
    assert private["excluded_requester_id"] == excluded
    assert approval["overdue_level"] == 0
    assert f.db.get_workflow_node(approval["workflow_node_id"])["state"] == "waiting_for_human"
    assert f.db.get_workflow_run(run["id"])["state"] == "waiting_for_human"
    events = f.events(run, "approval_unstaffed")
    audit = f.audit("approval.unstaffed", approval["id"])
    assert len(events) == len(audit) == len(f.events(run, "approval_created")) == 1
    expected = {"approval_id": approval["id"], "run_id": run["id"], "node_key": approval["node_key"],
                "cause": cause, "reason": reason}
    assert events[0]["payload"] == audit[0]["details"] == expected
    assert len(f.audit("approval.create", approval["id"])) == 1
    assert audit[0]["resource_type"] == "approval" and f.db.verify_audit_chain()["ok"]


def observe_unstaffed_transaction(f, *, fail=False):
    original = f.db._append_audit
    calls = []

    def inspect(conn, action, resource_type, resource_id, *args, **kwargs):
        if action == "delivery.create" and resource_id.endswith("_unstaffed"):
            run_id = args[0]["run_id"]
            approval_id = resource_id.removeprefix("dlv_apr_").removesuffix("_unstaffed")
            assert f.db.get_approval(approval_id) is None
            assert f.db.get_delivery(resource_id) is None
            assert f.db.get_workflow_run(run_id)["state"] == "running"
            nodes = f.db.list_workflow_nodes(run_id)
            assert len(nodes) == 1 and nodes[0]["state"] == "running"
            assert not f.events({"id": run_id}, "approval_created")
            assert not f.events({"id": run_id}, "approval_unstaffed")
            assert not f.audit("approval.unstaffed", approval_id)
            calls.append((run_id, resource_id))
            if fail:
                raise RuntimeError("injected delivery creation audit failure")
        return original(conn, action, resource_type, resource_id, *args, **kwargs)

    return patch.object(f.db, "_append_audit", side_effect=inspect), calls


def seed_graph(f, table, row_id, graph, *, clear_requester=False):
    with f.db.connect() as conn:
        if table == "definition":
            conn.execute("UPDATE workflow_definitions SET graph = ? WHERE id = ?", (encode_json(graph), row_id))
        else:
            conn.execute("UPDATE workflow_runs SET graph_snapshot = ? WHERE id = ?", (encode_json(graph), row_id))
            if clear_requester:
                conn.execute("UPDATE workflow_runs SET created_by = NULL WHERE id = ?", (row_id,))


def get_with_auth_headers(
    base: str, path: str, *values: str | bytes
) -> tuple[int, bytes, dict[str, str]]:
    address = urlparse(base)
    conn = HTTPConnection(address.hostname, address.port, timeout=5)
    try:
        conn.putrequest("GET", path)
        for value in values:
            conn.putheader("Authorization", value)
        conn.endheaders()
        with conn.getresponse() as response:
            return response.status, response.read(), dict(response.getheaders())
    finally:
        conn.close()


def assert_unauthorized(result: tuple[int, bytes, dict[str, str]], case: str) -> None:
    status, body, headers = result
    assert status == 401, (case, status)
    assert headers.get("Content-Type") == "application/json", case
    assert body == b'{"error":"unauthorized"}', case


def assert_event_stream(result: tuple[int, bytes, dict[str, str]], case: str) -> None:
    status, body, headers = result
    assert status == 200, (case, status)
    assert headers.get("Content-Type") == "text/event-stream", case
    assert b"event: close\n" in body, case


def check_bearer_identity(runtime: AtlasRuntime, base: str) -> str:
    user = runtime.db.create_user("reviewer", PASSWORD, "approver")
    _, token = runtime.db.create_api_token(user["id"], "account identity")
    account = {"id": user["id"], "username": "reviewer", "role": "approver", "status": "active"}
    assert request_json(base, "GET", ME, token=token)[:2] == (200, {"user": account})

    legacy = {"id": None, "username": "legacy", "role": "admin", "status": "active"}
    assert request_json(base, "GET", ME, token=LEGACY_TOKEN)[:2] == (200, {"user": legacy})
    return user["id"]


def check_loopback_headers(runtime: AtlasRuntime, base: str) -> None:
    local = {"id": None, "username": "local", "role": "admin", "status": "active"}
    assert request_json(base, "GET", ME)[:2] == (200, {"user": local})

    valid = f"Bearer {LEGACY_TOKEN}"
    bad = "Bearer unknown"
    cases = {
        "present empty": ("",),
        "empty bearer": ("Bearer ",),
        "malformed": ("nonsense",),
        "basic": ("Basic Zm9vOmJhcg==",),
        "lowercase scheme, valid token": (f"bearer {LEGACY_TOKEN}",),
        "duplicate bad": (bad, bad),
        "duplicate valid first": (valid, bad),
        "duplicate valid last": (bad, valid),
        "unknown token": (bad,),
    }
    for case, values in cases.items():
        assert_unauthorized(get_with_auth_headers(base, ME, *values), case)

    disabled = runtime.db.create_user("disabled-reviewer", PASSWORD, "approver")
    _, disabled_token = runtime.db.create_api_token(disabled["id"], "before disablement")
    runtime.db.update_user(disabled["id"], {"status": "disabled"})
    assert_unauthorized(request(base, "GET", ME, token=disabled_token), "disabled account")

    deleted = runtime.db.create_user("deleted-reviewer", PASSWORD, "approver")
    _, deleted_token = runtime.db.create_api_token(deleted["id"], "before deletion")
    assert runtime.db.delete_user(deleted["id"])
    assert_unauthorized(request(base, "GET", ME, token=deleted_token), "deleted account")


def check_bypass_off_headers(base: str) -> None:
    assert_unauthorized(request(base, "GET", ME), "bypass off, no header")
    assert_unauthorized(request(base, "GET", ME, token="unknown"), "bypass off, unknown token")
    valid = f"Bearer {LEGACY_TOKEN}"
    bad = "Bearer unknown"
    assert get_with_auth_headers(base, ME, valid, bad)[0] == 200
    assert_unauthorized(get_with_auth_headers(base, ME, bad, valid), "bypass off, first header wins")
    assert_unauthorized(get_with_auth_headers(base, ME, f"bearer {LEGACY_TOKEN}"), "bypass off, lowercase scheme")


def check_uncomparable_credentials(server: AtlasHttpServer, base: str, events: str) -> None:
    assert_unauthorized(get_with_auth_headers(base, ME, NON_ASCII_BEARER), "non-ASCII bearer")
    query = f"{events}?{urlencode({'token': 'é'})}"
    if not server.runtime.config.enable_loopback_without_token:
        assert_unauthorized(request(base, "GET", query), "non-ASCII query, bypass off")
        return

    assert_event_stream(request(base, "GET", query), "non-ASCII query ignored on loopback")
    server.RequestHandlerClass = NonLoopbackHandler
    try:
        assert_unauthorized(request(base, "GET", ME), "non-loopback peer, no header")
        assert_unauthorized(request(base, "GET", query), "non-ASCII query, non-loopback peer")
    finally:
        server.RequestHandlerClass = AtlasHandler


def check_event_query(runtime: AtlasRuntime, base: str, events: str, user_id: str) -> None:
    issued, token = runtime.db.create_api_token(user_id, "event stream")
    query = f"{events}?{urlencode({'token': token})}"
    if runtime.config.enable_loopback_without_token:
        assert_event_stream(request(base, "GET", f"{events}?token=garbage"), "garbage query ignored on loopback")
        assert_event_stream(request(base, "GET", query), "valid query ignored on loopback")
        assert runtime.db.get_api_token(issued["id"])["last_used_at"] is None
        assert_unauthorized(request(base, "GET", query, token="unknown"), "loopback, bad bearer with valid query")
        assert_unauthorized(get_with_auth_headers(base, query, ""), "loopback, empty header with valid query")
        return

    assert_event_stream(request(base, "GET", query), "query credential without header")
    assert runtime.db.get_api_token(issued["id"])["last_used_at"] is not None
    for header in ("nonsense", "", "Bearer "):
        assert_event_stream(get_with_auth_headers(base, query, header), f"query fallback with {header!r} header")
    assert_unauthorized(request(base, "GET", query, token="unknown"), "bad bearer blocks query fallback")
    assert_unauthorized(request(base, "GET", f"{events}?token=unknown&token={token}"), "first query token wins")
    assert_unauthorized(request(base, "POST", query, {}), "query ignored on POST")
    assert request(base, "HEAD", query)[:2] == (401, b"")
    assert_unauthorized(request(base, "GET", f"{ME}?token={token}"), "query ignored without /events suffix")


def check_token_lifecycle(runtime: AtlasRuntime, base: str) -> None:
    viewer = runtime.db.create_user("viewer", PASSWORD, "viewer")
    status, login, _ = request_json(base, "POST", "/api/auth/login", {"username": "viewer", "password": PASSWORD})
    assert status == 200
    token = login["token"]
    session = login["session"]
    token_id = session["token_id"]
    issued = runtime.db.get_api_token(token_id)
    assert issued["last_used_at"] is None and issued["revoked_at"] is None
    assert issued["expires_at"] is not None and session == {"token_id": token_id, "expires_at": issued["expires_at"]}

    assert request_json(base, "POST", "/api/workflows", {"name": "Must be denied"}, token)[:2] == (
        403, {"error": "forbidden"}
    )
    assert runtime.db.get_api_token(token_id)["last_used_at"] is not None
    user = {"id": viewer["id"], "username": "viewer", "role": "viewer", "status": "active"}
    assert request_json(base, "GET", ME, token=token)[:2] == (200, {"user": user, "session": session})

    assert request_json(base, "POST", "/api/auth/logout", {}, token)[:2] == (200, {"logged_out": True})
    assert runtime.db.get_api_token(token_id)["revoked_at"] is not None
    assert_unauthorized(request(base, "GET", ME, token=token), "revoked session")
    audit = runtime.db.list_audit()
    for action, resource_type, resource_id in (
        ("api_token.revoke", "api_token", token_id),
        ("auth.logout", "user", viewer["id"]),
    ):
        rows = [row for row in audit if row["action"] == action and row["resource_id"] == resource_id]
        assert len(rows) == 1 and rows[0]["actor"] == "viewer" and rows[0]["resource_type"] == resource_type, action

    expired, expired_token = runtime.db.create_api_token(viewer["id"], "expiry check")
    expires_at = "2000-01-01T00:00:00Z"
    with runtime.db.connect() as conn:
        conn.execute("UPDATE api_tokens SET expires_at = ? WHERE id = ?", (expires_at, expired["id"]))
    assert expired["revoked_at"] is None
    for case in ("first observed expiry", "subsequent expired request"):
        assert_unauthorized(request(base, "GET", ME, token=expired_token), case)
        assert runtime.db.get_api_token(expired["id"])["revoked_at"] is not None
        rows = [row for row in runtime.db.list_audit()
                if row["action"] == "api_token.expired" and row["resource_id"] == expired["id"]]
        assert len(rows) == 1, case
        assert rows[0]["actor"] == "system:token-lifecycle" and rows[0]["resource_type"] == "api_token", case
        assert rows[0]["details"] == {"expires_at": expires_at}, case


def check_snapshot_membership(f):
    for action in DECISIONS:
        _, run, approval = f.open_gate({"users": [f.member["username"]]}, action=action)
        assert f.private(approval)["eligible_user_ids"] == [f.member["id"]]
        assert f.decide(approval, action, token=f.operator_token, status=403) == {"error": "approval_not_eligible"}
        f.assert_receipt(f.decide(approval, action, token=f.member_token)["approval"], f.member, "eligible")
        wait_until(lambda run_id=run["id"]: f.db.get_workflow_run(run_id)["state"] in {"failed", "succeeded"},
                   "decision completion")

    member, token = f.account("g1-cycle-decider", "approver")
    graph = gate_graph({"users": [member["username"]]}, worker_id=f.worker_id)
    graph["edges"].append({"from": "work", "to": "review",
                           "condition": {"type": "max_iterations_below", "node": "work", "max": 2}})
    workflow = f.save(graph=graph, policy={"max_iterations": 3})
    run = f.start(workflow)
    approval = f.waiting(run)
    renamed = f.db.update_user(member["id"], {"username": "g1-renamed-decider"})
    f.api("PUT", f"/api/workflows/{workflow['id']}", {"graph": gate_graph({"users": [f.operator["username"]]})})
    f.restart_runner()
    duplicate = f.duplicate(approval, eligible=[f.operator["id"]], excluded=f.caller["id"])
    assert duplicate["id"] == approval["id"]
    assert duplicate["eligible_user_ids"] == [member["id"]] and duplicate["excluded_requester_id"] is None
    assert f.decide(approval, token=f.operator_token, status=403) == {"error": "approval_not_eligible"}
    f.db.update_user(member["id"], {"role": "viewer"})
    assert f.decide(approval, token=token, status=403) == {"error": "forbidden"}
    f.db.update_user(member["id"], {"role": "operator", "status": "disabled"})
    assert f.decide(approval, token=token, status=401) == {"error": "unauthorized"}
    f.db.update_user(member["id"], {"status": "active"})
    f.assert_receipt(f.decide(approval, token=token)["approval"], renamed, "eligible")

    def second_visit():
        rows = f.db.list_approvals(run_id=run["id"], state="pending")
        return rows[0] if rows and f.db.get_workflow_run(run["id"])["state"] == "waiting_for_human" else None

    fresh = wait_until(second_visit, "fresh visit of the same gate")
    assert fresh["id"] != approval["id"] and f.private(fresh)["eligible_user_ids"] == []
    f.signed_alert(fresh, run, "/default", "empty_eligible_set", None)
    f.api("POST", f"{RUNS}/{run['id']}/cancel")

    _, _, role_approval = f.open_gate({"roles": ["operator"]})
    assert member["id"] in f.private(role_approval)["eligible_user_ids"]
    f.db.update_user(member["id"], {"role": "approver"})
    f.assert_receipt(f.decide(role_approval, "reject", token=token)["approval"], renamed, "eligible")

    _, _, approval = f.open_gate({"users": [renamed["username"]]})
    f.db.delete_user(member["id"])
    assert f.decide(approval, token=token, status=401) == {"error": "unauthorized"}
    recycled, replacement_token = f.account(renamed["username"], "approver")
    assert recycled["id"] != member["id"]
    assert f.decide(approval, token=replacement_token, status=403) == {"error": "approval_not_eligible"}


def check_explicit_override(f):
    forbidden = {"error": "approval_not_eligible"}
    invalid = {"error": "invalid_override_reason"}
    for action, (_, outcome) in DECISIONS.items():
        _, run, approval = f.open_gate({"users": [f.member["username"]]}, action=action)
        approval_id = approval["id"]
        choice = {"choice": "release"} if action == "choose" else {}
        for raw in (b"", b"{", b"[]", b"null", b"true", b'"override"', b"\xff"):
            assert raw_decision(f, approval, action, f.admin_token, raw) == (403, forbidden)
        opts = ({}, {"override": False}, {"override": "true"}, {"override": 1}, {"override": 1})
        for opt in opts:
            assert f.decide(approval, action, token=f.admin_token, body={**choice, **opt}, status=403) == forbidden
        reasons = (ABSENT, None, 14, [], {}, " \u2003\t\n", "secret-rejected-reason" * 40, "\ud800", "x" * 501)
        for reason in reasons:
            payload = {**choice, "override": True}
            if reason is not ABSENT:
                payload["reason"] = reason
            assert f.decide(approval, action, token=f.admin_token, body=payload, status=400) == invalid
        details = {"run_id": run["id"], "node_key": approval["node_key"],
                   "caller_user_id": f.admin["id"], "decision": outcome}
        denials = f.audit("approval.decision_denied", approval_id)
        assert len(denials) == 7 + len(opts) + len(reasons), denials
        assert all(row["resource_type"] == "approval" and row["actor"] == f.admin["username"] for row in denials)
        assert [row["details"] for row in denials] == (
            [{**details, "error": "invalid_override_reason"}] * len(reasons) + [details] * (7 + len(opts))
        )
        assert "secret-rejected-reason" not in json.dumps(f.db.list_audit(10000))
        assert f.db.verify_audit_chain()["ok"]
        assert f.db.get_workflow_run(run["id"])["state"] == "waiting_for_human"
        reason = "🧪" * 500
        payload = {**choice, "override": True, "reason": f"\t {reason} \u2003"}
        decided = f.decide(approval, action, token=f.admin_token, body=payload)
        f.assert_receipt(decided["approval"], f.admin, "admin_override")
        assert reason not in json.dumps(decided, ensure_ascii=False)
        overrides = f.audit("approval.admin_override", approval_id)
        decision_rows = f.audit(f"approval.{outcome}", approval_id)
        assert len(overrides) == len(decision_rows) == 1
        assert overrides[0]["details"] == {**details, "reason": reason}
        assert overrides[0]["resource_type"] == "approval" and overrides[0]["actor"] == f.admin["username"]
        assert f.db.verify_audit_chain()["ok"]

        _, _, eligible = f.open_gate({"users": [f.member["username"]]}, action=action)
        if action != "choose":
            assert raw_decision(f, eligible, action, f.member_token, b"{")[0] == DECISIONS[action][0]
            f.assert_receipt(f.db.get_approval(eligible["id"]), f.member, "eligible")
        else:
            result = f.decide(eligible, action, token=f.member_token, body={**choice, "override": True, "reason": None})
            f.assert_receipt(result["approval"], f.member, "eligible")
        assert not f.audit("approval.admin_override", eligible["id"])

    _, run, approval = f.open_gate({"users": [f.member["username"]]})
    original = f.db._append_audit

    def abort_override(conn, action, resource_type, resource_id, *args, **kwargs):
        if action == "approval.admin_override":
            assert f.db.get_approval(approval["id"])["state"] == "pending"
            assert not f.audit("approval.approved", approval["id"])
            raise RuntimeError("injected override audit failure")
        return original(conn, action, resource_type, resource_id, *args, **kwargs)

    with patch.object(f.db, "_append_audit", side_effect=abort_override):
        f.decide(approval, token=f.admin_token, body={"override": True, "reason": "recovery"}, status=500)
    f.assert_receipt(f.db.get_approval(approval["id"]))
    assert f.db.get_approval(approval["id"])["state"] == "pending"
    assert f.db.get_workflow_run(run["id"])["state"] == "waiting_for_human"
    assert not f.audit("approval.approved", approval["id"]) and not f.audit("approval.admin_override", approval["id"])


def check_requester_exclusion(f):
    graph = gate_graph({"users": [f.member["username"]], "exclude_requester": True})
    workflow = f.save(graph=graph)
    run = f.start(workflow)
    approval = f.waiting(run)
    assert f.requester(run) == f.caller["id"]
    assert f.private(approval)["eligible_user_ids"] == [f.member["id"]]
    assert f.private(approval)["excluded_requester_id"] == f.caller["id"]
    override = {"override": True, "reason": "independent authorization"}
    assert f.decide(approval, body=override, status=403) == {"error": "approval_not_eligible"}
    graph["nodes"][0]["approvers"]["exclude_requester"] = False
    f.api("PUT", f"/api/workflows/{workflow['id']}", {"graph": graph})
    f.restart_runner()
    duplicate = f.duplicate(approval, eligible=[f.caller["id"]], excluded=None)
    assert duplicate["eligible_user_ids"] == [f.member["id"]]
    assert duplicate["excluded_requester_id"] == f.caller["id"]
    assert f.decide(approval, body=override, status=403) == {"error": "approval_not_eligible"}
    f.assert_receipt(f.decide(approval, token=f.admin_token, body=override)["approval"], f.admin, "admin_override")
    newer = f.waiting(f.start(workflow))
    assert f.private(newer)["excluded_requester_id"] is None
    f.assert_receipt(f.decide(newer, body=override)["approval"], f.caller, "admin_override")


def check_bypassed_restricted_decisions(f):
    assert f.api("GET", ME, token=f.member_token)["user"]["id"] == f.member["id"]
    assert f.api("GET", ME, token=f.member_token)["user"]["role"] == "approver"
    assert f.api("POST", "/api/workflows", {}, token=f.viewer_token, status=403) == {"error": "forbidden"}
    _, run, approval = f.open_gate({"roles": ["admin"], "exclude_requester": True})
    assert f.requester(run) == f.caller["id"]
    assert f.private(approval)["excluded_requester_id"] == f.caller["id"]
    assert f.caller["id"] not in f.private(approval)["eligible_user_ids"]
    assert f.decide(approval, body={"override": True, "reason": "same requester"}, status=403) == {
        "error": "approval_not_eligible",
    }
    f.assert_receipt(f.decide(approval, token=f.admin_token)["approval"], f.admin, "eligible")
    workflow, run, approval = f.open_gate({"users": [f.member["username"]], "exclude_requester": True}, token=None)
    assert f.requester(run) == "system:local" and f.private(approval)["excluded_requester_id"] is None
    f.assert_receipt(f.decide(approval, token=f.member_token)["approval"], f.member, "eligible")
    trigger = f.api("POST", TRIGGERS, {"workflow_definition_id": workflow["id"], "created_by": "forged"},
                    token=None, status=201)["trigger"]
    assert trigger["created_by"] is None and trigger["created_by_username"] is None


def check_idless_decisions_and_legacy_park(f):
    opts = {"override": True, "reason": "cannot override without an account", "choice": "release"}
    record_event = f.db.append_workflow_event
    ordinary_parks = []

    def observe_ordinary_park(run_id, event_type, payload=None, **kwargs):
        if event_type == "approval_created":
            assert f.db.get_workflow_run(run_id)["state"] == "waiting_for_human"
            assert f.db.get_approval(payload["approval_id"])["state"] == "pending"
            assert not f.events({"id": run_id}, event_type)
            ordinary_parks.append(run_id)
        return record_event(run_id, event_type, payload, **kwargs)

    for token, actor in ((None, "local"), (LEGACY_TOKEN, "legacy")):
        for action, (_, outcome) in DECISIONS.items():
            _, run, approval = f.open_gate({"users": [f.member["username"]]}, action=action, token=token)
            assert f.decide(approval, action, token=token, body=opts, status=403) == {"error": "approval_not_eligible"}
            denials = f.audit("approval.decision_denied", approval["id"])
            assert len(denials) == 1 and denials[0]["actor"] == actor
            assert denials[0]["details"] == {"run_id": run["id"], "node_key": "review",
                                              "caller_user_id": None, "decision": outcome}

            with patch.object(f.db, "append_workflow_event", side_effect=observe_ordinary_park):
                _, run, legacy = f.open_gate(action=action, token=token)
            assert ordinary_parks[-1] == run["id"]
            assert f.private(legacy)["eligible_user_ids"] is None
            assert f.api("GET", f"{APPROVALS}?eligible=me&run_id={run['id']}", token=token)["approvals"] == [legacy]
            assert not f.api("GET", f"{APPROVALS}?eligible=me&run_id={approval['run_id']}", token=token)["approvals"]
            parked = f.db.get_workflow_run(run["id"])
            assert parked["state"] == "waiting_for_human" and parked["current_nodes"] == []
            node = f.db.get_workflow_node(legacy["workflow_node_id"])
            assert node["state"] == "waiting_for_human" and node["attempt"] == 1
            events = f.events(run, "approval_created")
            assert len(events) == 1
            assert events[0]["payload"] == {"approval_id": legacy["id"], "label": legacy["label"],
                                            "reason": legacy["reason"], "choices": legacy["choices"]}
            created = f.audit("approval.create", legacy["id"])
            assert len(created) == 1 and created[0]["actor"] == actor
            assert not f.events(run, "approval_unstaffed") and not f.audit("approval.unstaffed", legacy["id"])
            response = f.decide(legacy, action, token=token, body=opts)
            f.assert_receipt(response["approval"], method="legacy")
            audits = f.audit(f"approval.{outcome}", legacy["id"])
            assert len(audits) == 1 and audits[0]["actor"] == actor

    graph = {"start": "loop", "nodes": [{"id": "loop", "type": "worker", "worker_id": f.worker_id, "prompt": "loop"}],
             "edges": [{"from": "loop", "to": "loop",
                        "condition": {"type": "max_iterations_below", "node": "loop", "max": 2}}]}
    run = f.start(f.save(graph=graph, policy={"requires_human_after_iterations": 1}), token=None)
    policy_approval = f.waiting(run)
    assert policy_approval["approval_key"] == "policy:requires_human_after_iterations"
    assert f.private(policy_approval)["eligible_user_ids"] is None
    f.assert_receipt(f.decide(policy_approval, token=LEGACY_TOKEN)["approval"], method="legacy")
    wait_until(lambda: f.db.get_workflow_run(run["id"])["state"] == "succeeded", "policy iteration approval")


def check_unstaffed_delivery(f):
    graph = gate_graph({"users": [f.member["username"]]})
    workflow = f.save(graph=graph, policy={"approval_webhook_url": f.receiver.url + "/snapshot"})
    run = f.start(workflow, hold=True)
    assert run["state"] == "paused"
    f.api("PUT", f"/api/workflows/{workflow['id']}", {"policy": {"approval_webhook_url": f.receiver.url + "/live"}})
    f.db.update_user(f.member["id"], {"status": "disabled"})
    observer, calls = observe_unstaffed_transaction(f)
    try:
        with observer:
            f.api("POST", f"{RUNS}/{run['id']}/resume", status=202)
            approval = f.waiting(run)
        assert_unstaffed(f, approval, run, "empty_eligible_set", None)
        delivery = f.signed_alert(approval, run, "/live", "empty_eligible_set", None)
        assert calls == [(run["id"], delivery["id"])]
        assert len(f.audit("delivery.create", delivery["id"])) == 1

        f.duplicate(approval, eligible=[f.operator["id"]], excluded=f.caller["id"])
        # A repeated unstaffed insert must not park, audit or enqueue a second time.
        again = f.db.create_approval(
            {key: approval[key] for key in ("run_id", "workflow_node_id", "node_key", "approval_key", "label", "reason", "choices")},
            eligible_user_ids=[], unstaffed=UnstaffedApprovalPark([], {}, None, f.receiver.url + "/live", 3),
        )
        assert again["id"] == approval["id"]
        assert_unstaffed(f, approval, run, "empty_eligible_set", None)
        assert len(f.audit("delivery.create", delivery["id"])) == 1
        # A non-NULL but unreadable snapshot fails closed (restricted, unstaffed), never legacy.
        with f.db.connect() as conn:
            conn.execute("UPDATE approvals SET eligible_user_ids = '{broken' WHERE id = ?", (approval["id"],))
        assert f.private(approval)["eligible_user_ids"] == []
        with f.db.connect() as conn:
            conn.execute("UPDATE approvals SET eligible_user_ids = '[]' WHERE id = ?", (approval["id"],))
        f.restart_runner()
        f.runtime.outbound.reconcile()
        assert len([raw for _, raw, _ in f.receiver.records if json.loads(raw)["delivery_id"] == delivery["id"]]) == 1
        f.db.update_workflow_definition(workflow["id"], {"policy": {
            "approval_webhook_url": f.receiver.url + "/reminder", "approval_overdue_hours": [1],
        }})
        retried = f.api("POST", f"/api/deliveries/{delivery['id']}/retry", status=202)["delivery"]
        assert retried["id"] == delivery["id"] and retried["url"] == delivery["url"]
        f.signed_alert(approval, run, "/live", "empty_eligible_set", None)
        assert len([raw for _, raw, _ in f.receiver.records if json.loads(raw)["delivery_id"] == delivery["id"]]) == 2
        assert f.private(approval)["overdue_level"] == 0
        assert f.runtime.triggers.sweep_overdue_approvals(datetime.now(UTC) + timedelta(hours=2)) == 1
        reminder_id = f"dlv_apr_{approval['id']}_l1"
        assert f.db.get_delivery(reminder_id)["status"] == "delivered"
        assert f.db.get_delivery(reminder_id)["url"] == f.receiver.url + "/reminder"
        assert f.private(approval)["overdue_level"] == 1
        assert {row["id"] for row in f.db.list_deliveries(run_id=run["id"])} == {delivery["id"], reminder_id}
        f.assert_receipt(
            f.decide(approval, token=f.admin_token, body={"override": True, "reason": "Reviewer unavailable"})["approval"],
            f.admin, "admin_override",
        )

        workflow = f.db.create_workflow_definition({"status": "active", "graph": graph})
        default_run = f.start(workflow)
        default_approval = f.waiting(default_run)
        assert_unstaffed(f, default_approval, default_run, "empty_eligible_set", None)
        f.signed_alert(default_approval, default_run, "/default", "empty_eligible_set", None)
        f.api("POST", f"{RUNS}/{default_run['id']}/cancel")
        f.assert_receipt(f.db.get_approval(default_approval["id"]))

        blocked_url = f"http://127.0.0.2:{f.receiver.server_address[1]}/blocked"
        blocked_wf = f.db.create_workflow_definition({
            "status": "active", "graph": graph, "policy": {"approval_webhook_url": blocked_url},
        })
        blocked_run = f.start(blocked_wf)
        blocked_approval = f.waiting(blocked_run)
        assert_unstaffed(f, blocked_approval, blocked_run, "empty_eligible_set", None)
        blocked_id = f"dlv_apr_{blocked_approval['id']}_unstaffed"
        blocked_row = wait_until(lambda: (row if (row := f.db.get_delivery(blocked_id))
                                          and row["status"] == "blocked" else None), "blocked unstaffed delivery")
        assert blocked_row["url"] == blocked_url and blocked_row["payload"]["event"] == "approval_unstaffed"
        assert blocked_row["attempts"] == 0 and "ATLAS_OUTBOUND_ALLOWLIST" in blocked_row["last_error"]
        assert not any(url == "/blocked" for url, _, _ in f.receiver.records)

        attempted = threading.Event()
        observed = []

        def check_unlocked_dispatch(delivery_id):
            row = f.db.get_delivery(delivery_id)
            runner_lock = f.runtime.workflows._thread_lock

            def try_lock():
                if runner_lock.acquire(timeout=0.5):
                    runner_lock.release()
                    observed.append(delivery_id)

            probe = threading.Thread(target=try_lock)
            probe.start()
            probe.join(timeout=1)
            assert row["status"] == "pending" and f.db.get_workflow_run(row["run_id"])["state"] == "waiting_for_human"
            attempted.set()
            raise OSError("injected dispatcher failure")

        with patch.object(f.runtime.outbound, "dispatch_pending", side_effect=check_unlocked_dispatch):
            recovery_run = f.start(workflow)
            recovery_approval = f.waiting(recovery_run)
            assert attempted.wait(timeout=3)
        recovery_id = f"dlv_apr_{recovery_approval['id']}_unstaffed"
        assert observed == [recovery_id]
        assert_unstaffed(f, recovery_approval, recovery_run, "empty_eligible_set", None)
        f.runtime.outbound.reconcile()
        f.signed_alert(recovery_approval, recovery_run, "/default", "empty_eligible_set", None)

        for attribute in ("approval_webhook_default", "outbound_service"):
            with patch.object(f.runtime.workflows, attribute, None):
                unsent_run = f.start(workflow)
                unsent = f.waiting(unsent_run)
            assert_unstaffed(f, unsent, unsent_run, "empty_eligible_set", None)
            assert f.db.list_deliveries(run_id=unsent_run["id"]) == []
        observer, calls = observe_unstaffed_transaction(f, fail=True)
        with observer:
            failed = f.start(workflow)
            wait_until(lambda: f.db.get_workflow_run(failed["id"])["state"] == "failed", "injected atomic park failure")
        assert len(calls) == 1 and calls[0][0] == failed["id"]
        assert f.db.list_approvals(run_id=failed["id"]) == [] and f.db.list_deliveries(run_id=failed["id"]) == []
        assert not f.events(failed, "approval_created") and not f.events(failed, "approval_unstaffed")
        assert not f.audit("delivery.create", calls[0][1])
    finally:
        f.db.update_user(f.member["id"], {"status": "active"})


def check_directory_drift(f):
    one, one_token = f.account("g1-first-named", "operator")
    two, two_token = f.account("g1-second-named", "approver")
    _, _, union = f.open_gate({"users": [one["username"], two["username"]], "roles": ["operator"]})
    operators = {user["id"] for user in f.db.list_users() if user["role"] == "operator" and user["status"] == "active"}
    assert f.private(union)["eligible_user_ids"] == sorted(operators | {two["id"]})
    workflow = f.save({"users": [one["username"], two["username"]]})
    f.db.update_user(one["id"], {"status": "disabled"})
    run = f.start(workflow)
    approval = f.waiting(run)
    assert f.private(approval)["eligible_user_ids"] == [two["id"]]
    assert not f.audit("approval.unstaffed", approval["id"]) and not f.events(run, "approval_unstaffed")
    assert f.db.list_deliveries(run_id=run["id"]) == []
    assert f.decide(approval, token=f.operator_token, status=403) == {"error": "approval_not_eligible"}
    assert f.decide(approval, token=one_token, status=401) == {"error": "unauthorized"}
    f.assert_receipt(f.decide(approval, token=two_token)["approval"], two, "eligible")

    f.db.update_user(one["id"], {"status": "active"})
    mixed_wf = f.save({"users": [one["username"], two["username"]], "roles": ["admin"]})
    f.db.delete_user(two["id"])
    f.db.update_user(one["id"], {"role": "viewer"})
    mixed_run = f.start(mixed_wf)
    mixed = f.waiting(mixed_run)
    admins = sorted(user["id"] for user in f.db.list_users() if user["role"] == "admin" and user["status"] == "active")
    assert f.private(mixed)["eligible_user_ids"] == admins
    assert not f.events(mixed_run, "approval_unstaffed")
    f.assert_receipt(f.decide(mixed, "reject")["approval"], f.caller, "eligible")

    f.db.update_user(one["id"], {"username": "g1-renamed-former-decider"})
    empty_run = f.start(workflow)
    empty = f.waiting(empty_run)
    assert_unstaffed(f, empty, empty_run, "empty_eligible_set", None)
    f.signed_alert(empty, empty_run, "/default", "empty_eligible_set", None)
    assert f.decide(empty, token=f.operator_token, status=403) == {"error": "approval_not_eligible"}

    _, excluded_run, excluded = f.open_gate({"users": [f.caller["username"]], "exclude_requester": True})
    assert_unstaffed(f, excluded, excluded_run, "empty_eligible_set", None, excluded=f.caller["id"])
    f.signed_alert(excluded, excluded_run, "/default", "empty_eligible_set", None)


def check_structurally_invalid_stored_gates(f):
    cases = (
        (None, "invalid_shape", "definition"),
        ({"roles": ["admin", "unknown"], "exclude_requester": True}, "invalid_shape", "definition"),
        ({"roles": ["viewer", "approver"], "exclude_requester": True}, "role_cannot_decide", "definition"),
        ({"users": [" g1-reviewer"], "roles": ["viewer"], "exclude_requester": True}, "invalid_shape", "run"),
        ({"roles": ["operator", "viewer"], "exclude_requester": True}, "role_cannot_decide", "run"),
    )
    for index, (selectors, reason, source) in enumerate(cases):
        workflow = f.save()
        graph = gate_graph(selectors)
        if source == "definition":
            seed_graph(f, source, workflow["id"], graph)
        observer, calls = observe_unstaffed_transaction(f)
        with observer:
            run = f.start(workflow, hold=source == "run")
            if source == "run":
                seed_graph(f, source, run["id"], graph, clear_requester=index == 4)
                f.api("POST", f"{RUNS}/{run['id']}/resume", status=202)
            approval = f.waiting(run)
        exclude = index not in (0, 4)
        assert_unstaffed(f, approval, run, "invalid_gate_approvers", reason,
                         excluded=f.caller["id"] if exclude else None)
        delivery = f.signed_alert(approval, run, "/default", "invalid_gate_approvers", reason)
        assert calls == [(run["id"], delivery["id"])]
        assert f.decide(approval, token=f.operator_token, status=403) == {"error": "approval_not_eligible"}
        opts = {"override": True, "reason": "Recover a stored definition"}
        if exclude:
            assert f.decide(approval, body=opts, status=403) == {"error": "approval_not_eligible"}
        if index % 2:
            f.api("POST", f"{RUNS}/{run['id']}/cancel")
            f.assert_receipt(f.db.get_approval(approval["id"]))
        else:
            f.assert_receipt(f.decide(approval, token=f.admin_token, body=opts)["approval"], f.admin, "admin_override")

    workflow = f.save({"users": [f.member["username"]], "exclude_requester": True})
    old = f.start(workflow, hold=True)
    seed_graph(f, "run", old["id"], workflow["graph"], clear_requester=True)
    f.api("POST", f"{RUNS}/{old['id']}/resume", status=202)
    approval = f.waiting(old)
    assert f.private(approval)["eligible_user_ids"] == [f.member["id"]]
    assert f.private(approval)["excluded_requester_id"] is None


def check_unstaffed_and_completion_reconcile(f):
    graph = gate_graph({"users": ["old-departed-user"]})
    workflow = f.save()
    seed_graph(f, "definition", workflow["id"], graph)
    run = f.start(workflow, input={"_meta": {"reply": {"mode": "webhook", "callback_url": f.receiver.url + "/completion"}}})
    approval = f.waiting(run)
    event_delivery = f.signed_alert(approval, run, "/default", "empty_eligible_set", None)
    f.db.finalize_workflow_run(run["id"], "failed", allowed_from=("waiting_for_human",))

    def rows():
        with f.db.connect() as conn:
            return [(row["id"], row["payload"]) for row in conn.execute(
                "SELECT id, payload FROM deliveries WHERE run_id = ? ORDER BY rowid", (run["id"],)
            )]

    stored = rows()
    assert len(stored) == 1 and stored[0][0] == event_delivery["id"] and stored[0][1] is not None
    f.runtime.outbound.reconcile()
    after = rows()
    f.runtime.outbound.reconcile()
    assert rows() == after and len(after) == 2 and after[0] == stored[0] and after[1][1] is None
    posts = [json.loads(raw) for path, raw, _ in f.receiver.records
             if path == "/completion" and json.loads(raw).get("run_id") == run["id"]]
    assert len(posts) == 1 and not (PRIVATE_FIELDS | {"created_by", "trigger"}) & posts[0].keys()


def check_requester_and_trigger_receipts(f):
    selectors = {"users": [f.caller["username"]], "exclude_requester": True}
    workflow = f.save(selectors)
    forged = {"created_by": "forged", "created_by_username": "forged", "trigger": {"id": "forged"}}
    held = f.start(workflow, hold=True, **forged)
    assert held["input"] == {} and f.requester(held) == f.caller["id"] and "trigger" not in held
    resumed = f.api("POST", f"{RUNS}/{held['id']}/resume", token=f.admin_token, status=202)["run"]
    assert "trigger" not in resumed and f.requester(resumed) == f.caller["id"]
    approval = f.waiting(held)
    assert f.private(approval)["excluded_requester_id"] == f.caller["id"]
    f.signed_alert(approval, held, "/default", "empty_eligible_set", None)
    for token, identity in ((LEGACY_TOKEN, "system:legacy"), (None, "system:local")):
        if token is None and not f.runtime.config.enable_loopback_without_token:
            continue
        run = f.start(workflow, token=token, **forged)
        assert f.requester(run) == identity and "trigger" not in run
        assert f.private(f.waiting(run))["eligible_user_ids"] == [f.caller["id"]]
    sync_run = f.runtime.workflows.run_workflow(workflow["id"])
    assert f.requester(sync_run) == "system:internal" and "trigger" not in sync_run
    assert f.private(f.waiting(sync_run))["excluded_requester_id"] is None
    caller_free = f.db.create_workflow_trigger({"workflow_definition_id": workflow["id"], **forged})
    assert caller_free["created_by"] is None and caller_free["created_by_username"] is None
    legacy_trigger = f.api("POST", TRIGGERS, {"workflow_definition_id": workflow["id"], **forged},
                           token=LEGACY_TOKEN, status=201)["trigger"]
    assert legacy_trigger["created_by"] is None and legacy_trigger["created_by_username"] is None

    creator, creator_token = f.account("g1-trigger-author", "operator")
    creator_fields = {"created_by": creator["id"], "created_by_username": creator["username"]}
    trigger_configs = {"manual": {}, "webhook": {}, "schedule": {"interval_minutes": 5}, "artifact_created": {}}
    triggers = {}
    for kind, config in trigger_configs.items():
        trigger = f.api("POST", TRIGGERS, {"workflow_definition_id": workflow["id"], "type": kind,
                                          "config": config, **forged}, token=creator_token, status=201)["trigger"]
        assert all(trigger[key] == value for key, value in creator_fields.items())
        triggers[kind] = trigger

    pack = sign_pack(pack_for(workflow["graph"], triggers=[{"name": "Packed", "type": "manual", **forged}]), SECRET)
    imported = f.api("POST", "/api/packs/import", pack, token=creator_token, status=201)
    packed = imported["triggers"][0]
    assert all(packed[key] == value for key, value in creator_fields.items())
    exported = f.api("GET", f"/api/packs/{imported['workflows'][0]['id']}/export", token=f.member_token)["pack"]
    assert all(not creator_fields.keys() & trigger.keys() for trigger in exported["triggers"]), exported
    assert creator["id"] not in json.dumps(exported) and creator["username"] not in json.dumps(exported)

    f.db.update_user(creator["id"], {"username": "g1-renamed-trigger-author"})
    for trigger in (*triggers.values(), packed):
        edited = f.api("PUT", f"{TRIGGERS}/{trigger['id']}", {"name": "Edited", **forged})["trigger"]
        assert all(edited[key] == value for key, value in creator_fields.items())
    f.db.delete_user(creator["id"])
    listed = f.api("GET", TRIGGERS, token=f.member_token)["triggers"]
    for trigger in (*triggers.values(), packed):
        stored = f.api("GET", f"{TRIGGERS}/{trigger['id']}", token=f.member_token)["trigger"]
        assert all(stored[key] == value for key, value in creator_fields.items())
        item = next(row for row in listed if row["id"] == trigger["id"])
        assert all(item[key] == value for key, value in creator_fields.items())

    manual = triggers["manual"]
    start_thread = f.runtime.workflows._start_background
    receipt = {"id": manual["id"], **creator_fields}
    forged_fire = {**forged, "_identity": {"id": f.admin["id"], "username": f.admin["username"]}}

    def check_before_execution(run_id, graph, policy, payload):
        row = f.db.get_workflow_run(run_id)
        assert row["trigger"] == receipt and f.requester(row) == f.caller["id"]
        return start_thread(run_id, graph, policy, payload)

    payload = {"trigger_id": "untrusted business field", "created_by": "untrusted business field",
               "_meta": {"reply": {"mode": "webhook", "callback_url": f.receiver.url + "/trigger-completion"}}}
    with patch.object(f.runtime.workflows, "_start_background", side_effect=check_before_execution):
        fired = f.api("POST", f"{TRIGGERS}/{manual['id']}/fire",
                      {"payload": payload, "dedupe_key": "manual", **forged_fire}, token=f.token, status=202)
    assert fired["run"]["input"] == payload and fired["run"]["trigger"] == receipt
    ignored = f.api("POST", f"{TRIGGERS}/{manual['id']}/fire", {"dedupe_key": "manual"}, status=202)
    assert ignored["run"] is None and ignored["event"]["state"] == "ignored"
    assert all(ignored["trigger"][key] == value for key, value in creator_fields.items())
    f.api("PUT", f"{TRIGGERS}/{manual['id']}", {"enabled": False})
    disabled = f.api("POST", f"{TRIGGERS}/{manual['id']}/fire", {}, status=202)
    assert disabled["run"] is None and disabled["event"]["state"] == "ignored"
    assert all(disabled["trigger"][key] == value for key, value in creator_fields.items())
    webhook = f.api("POST", f"{TRIGGERS}/{triggers['webhook']['id']}/fire", {"payload": {}, **forged_fire},
                    token=f.token, status=202)
    f.db.update_workflow_trigger(triggers["schedule"]["id"], {"next_fire_at": "2000-01-01T00:00:00Z"})
    f.runtime.triggers.scheduler_tick()
    event = next(event for event in f.db.list_workflow_trigger_events(triggers["schedule"]["id"])
                 if event["state"] == "started")
    scheduled = f.db.get_workflow_run(event["run_id"])
    internal, = f.runtime.triggers.fire_internal("artifact_created", {"artifact_id": "fixture"}, "internal")
    schedule_fire = f.api("POST", f"{TRIGGERS}/{triggers['schedule']['id']}/fire", forged_fire, token=f.token, status=202)
    packed_fire = f.api("POST", f"{TRIGGERS}/{packed['id']}/fire", forged_fire, token=f.token, status=202)
    cases = ((manual, fired["run"], True), (triggers["webhook"], webhook["run"], True),
             (triggers["schedule"], scheduled, False), (triggers["artifact_created"], internal["run"], False),
             (triggers["schedule"], schedule_fire["run"], True),
             (packed, packed_fire["run"], True))
    override = {"override": True, "reason": "Independent trigger review"}
    for trigger, run, api_fire in cases:
        expected = {"id": trigger["id"], **creator_fields}
        assert run["trigger"] == expected and f.requester(run) == (f.caller["id"] if api_fire else "system:trigger")
        approval = f.waiting(run)
        assert f.private(approval)["eligible_user_ids"] == ([] if api_fire else [f.caller["id"]])
        assert f.private(approval)["excluded_requester_id"] == (f.caller["id"] if api_fire else None)
        detail = f.api("GET", f"{RUNS}/{run['id']}", token=f.member_token)
        assert detail["run"]["trigger"] == expected
        if api_fire:
            for body in (None, override):
                assert f.decide(approval, body=body, token=f.token, status=403) == {"error": "approval_not_eligible"}
            result = f.decide(approval, body=override, token=f.admin_token)
            f.assert_receipt(result["approval"], f.admin, "admin_override")
        elif trigger["type"] == "schedule":
            result = f.api("POST", f"{RUNS}/{run['id']}/cancel")
        else:
            result = f.decide(approval)
        assert result["run"]["trigger"] == expected
    runs = f.api("GET", RUNS, token=f.member_token)["runs"]
    assert next(row for row in runs if row["id"] == fired["run"]["id"])["trigger"] == receipt
    posted = wait_until(lambda: [json.loads(raw) for path, raw, _ in f.receiver.records
                                 if path == "/trigger-completion"], "trigger completion webhook")
    assert len(posted) == 1 and posted[0]["run_id"] == fired["run"]["id"]
    assert not (PRIVATE_FIELDS | {"created_by", "trigger"}) & posted[0].keys(), posted

    node = {"id": "proof", "type": "worker", "worker_id": f.worker_id}
    for expression in ("run.trigger.created_by_username", "run.created_by", "run.trigger_id"):
        prompt_node = {**node, "prompt": "{" + expression + "}"}
        try:
            f.runtime.workflows._prepare_worker_node_payload(fired["run"], prompt_node, {}, {}, {}, {}, {})
        except ValueError as exc:
            assert expression in str(exc), exc
        else:
            raise AssertionError(f"private provenance available to worker prompt: {expression}")

    historical = f.db.create_workflow_run({"workflow_definition_id": workflow["id"], "state": "succeeded"})
    f.db.append_workflow_trigger_event(manual["id"], "started", run_id=historical["id"])
    old = f.api("GET", f"{RUNS}/{historical['id']}", token=f.member_token)["run"]
    assert "trigger" not in old and f.requester(old) is None


def check_decision_receipts(f):
    legacy_keys = {
        "id", "run_id", "workflow_node_id", "node_key", "approval_key", "label", "reason", "choices",
        "selected_choice", "state", "created_at", "decided_at", "updated_at", "overdue_level",
    }
    for action, (_, outcome) in DECISIONS.items():
        _, run, pending = f.open_gate(action=action)
        assert set(pending) == legacy_keys | set(RECEIPT), pending
        f.assert_receipt(pending)
        f.assert_receipt(f.decide(pending, action, token=f.member_token)["approval"], f.member, "legacy")
        public = f.api("GET", f"{APPROVALS}?run_id={run['id']}", token=f.member_token)["approvals"]
        assert len(public) == 1 and public[0]["state"] == outcome
        f.assert_receipt(public[0], f.member, "legacy")
        detail = f.api("GET", f"{RUNS}/{run['id']}", token=f.member_token)
        assert detail["approvals"] == public
        expected = {key: f.private(pending)[key] for key in legacy_keys}
        assert {key: value for key, value in public[0].items() if key not in RECEIPT} == expected

    user, token = f.account("g1-receipt-original", "approver")
    _, run, pending = f.open_gate({"users": [user["username"]]})
    decided = f.decide(pending, token=token)["approval"]
    f.db.update_user(user["id"], {"username": "g1-receipt-renamed"})
    f.db.delete_user(user["id"])
    detail = f.api("GET", f"{RUNS}/{run['id']}", token=f.member_token)
    assert detail["approvals"] == [decided]
    f.assert_receipt(decided, user, "eligible")

    _, old_run, old = f.open_gate()
    with f.db.connect() as conn:
        conn.execute("UPDATE approvals SET state = 'approved', decided_at = ? WHERE id = ?", (now_iso(), old["id"]))
    f.assert_receipt(f.api("GET", f"{APPROVALS}?run_id={old_run['id']}")["approvals"][0])
    _, cancelled_run, cancelled = f.open_gate({"roles": ["approver"]})
    f.api("POST", f"{RUNS}/{cancelled_run['id']}/cancel")
    public, = f.api("GET", f"{APPROVALS}?run_id={cancelled_run['id']}")["approvals"]
    assert public["state"] == "cancelled"
    f.assert_receipt(public)

    # A legacy decision still attributes the authenticated account if it vanishes before the write.
    actor, actor_token = f.account("g1-legacy-deleting-account", "approver")
    _, _, legacy = f.open_gate()
    decide = f.db.decide_approval

    def delete_after_auth(*args, **kwargs):
        assert f.db.delete_user(actor["id"])
        return decide(*args, **kwargs)

    with patch.object(f.db, "decide_approval", side_effect=delete_after_auth):
        result = f.decide(legacy, token=actor_token)
    f.assert_receipt(result["approval"], actor, "legacy")

    _, run, approval = f.open_gate({"users": [f.member["username"]]}, action="choose")
    with f.db.connect() as conn:
        conn.executescript("""
            CREATE TRIGGER abort_receipts BEFORE UPDATE OF decided_by ON approvals
            WHEN NEW.decided_by IS NOT NULL
            BEGIN
                SELECT RAISE(ABORT, 'injected approval receipt failure');
            END;
        """)
    try:
        f.decide(approval, "choose", token=f.member_token, status=500)
        assert not f.audit("approval.chosen", approval["id"])
        assert f.db.get_approval(approval["id"])["state"] == "pending"
        assert f.db.get_workflow_run(run["id"])["state"] == "waiting_for_human"
        f.assert_receipt(f.db.get_approval(approval["id"]))
    finally:
        with f.db.connect() as conn:
            conn.execute("DROP TRIGGER abort_receipts")


def check_selector_validation(f):
    disabled, _ = f.account("g1-disabled-validator", "approver")
    f.db.update_user(disabled["id"], {"status": "disabled"})
    workflow = f.save()
    path = f"/api/workflows/{workflow['id']}"
    good = {"roles": ["approver"], "users": [f.member["username"]]}
    unknown = {"users": ["g1-planned-account"]}
    inactive = {"users": [disabled["username"]], "roles": ["admin"]}
    cannot_decide = {"users": [f.viewer["username"]], "roles": ["approver"]}
    wrong_role = {"roles": ["viewer", "approver"]}
    errors = [
        (None, "invalid_shape"), ({}, "invalid_shape"), ({"users": [], "roles": []}, "invalid_shape"),
        ({"users": [f.member["username"]] * 2}, "invalid_shape"), ({"roles": ["approver"] * 2}, "invalid_shape"),
        ({"users": "g1-reviewer"}, "invalid_shape"), ({"users": [[]]}, "invalid_shape"),
        ({"users": [f.member["username"].upper()]}, "unknown_user"),
        ({"roles": ["not-a-role", "approver"]}, "invalid_shape"),
        ({"roles": ["approver"], "exclude_requester": 1}, "invalid_shape"),
        ({"roles": ["approver"], "extra": True}, "invalid_shape"),
        (wrong_role, "role_cannot_decide"), (unknown, "unknown_user"), (inactive, "inactive_user"),
        (cannot_decide, "user_cannot_decide"),
    ]
    for selectors, reason in errors:
        expected = {"error": "invalid_gate_approvers", "node_key": "review", "reason": reason}
        graph = gate_graph(selectors)
        assert f.api("POST", "/api/workflows", {"graph": graph, "status": "active"}, status=400) == expected
        assert f.api("POST", f"{path}/validate", {"graph": graph}, status=400) == expected
        assert f.api("POST", "/api/packs/import", pack_for(graph), status=400) == expected

    for selectors in (unknown, inactive):
        draft = f.api("POST", "/api/workflows", {"graph": gate_graph(selectors)}, status=201)["workflow"]
        assert draft["status"] == "draft"
        assert f.api("PUT", f"/api/workflows/{draft['id']}", {"name": "Edited draft"})["workflow"]["status"] == "draft"
        reason = "unknown_user" if selectors == unknown else "inactive_user"
        expected = {"error": "invalid_gate_approvers", "node_key": "review", "reason": reason}
        assert f.api("PUT", f"/api/workflows/{draft['id']}", {"status": "active"}, status=400) == expected
        assert f.api("POST", f"/api/workflows/{draft['id']}/validate", {}, status=400) == expected
    for selectors, reason in ((wrong_role, "role_cannot_decide"), (cannot_decide, "user_cannot_decide")):
        result = f.api("POST", "/api/workflows", {"status": "draft", "graph": gate_graph(selectors)}, status=400)
        assert result == {"error": "invalid_gate_approvers", "node_key": "review", "reason": reason}
    assert f.api("POST", "/api/packs/import", pack_for(gate_graph(unknown), status="draft"), status=400)["reason"] == "unknown_user"
    f.api("POST", "/api/packs/import", pack_for(gate_graph(inactive), status="draft"), status=201)

    graph = gate_graph(good)
    graph["nodes"][0]["other_runtime_accepted_key"] = "keep"
    saved = f.save(graph=graph)
    assert saved["graph"] == graph
    with patch("atlas.app._run_workflow_builder", side_effect=AssertionError("valid local repair called AI")):
        assert f.api("POST", f"{path}/repair", {"graph": graph})["draft"]["graph"] == graph

    schema = json.loads((ROOT / "docs/specs/workflow-definition.schema.json").read_text())
    gate_schema = schema["$defs"]["humanGateNode"]
    spec = gate_schema["properties"]["approvers"]
    assert gate_schema["additionalProperties"] is False and spec["additionalProperties"] is False
    assert "approvers" not in gate_schema["required"] and spec["type"] == "object"
    assert set(spec["properties"]["roles"]["items"]["enum"]) == {"approver", "admin", "operator"}
    assert spec["properties"]["users"]["uniqueItems"] and spec["properties"]["roles"]["uniqueItems"]
    context = _builder_context(f.runtime)
    assert set(context["atlas_deciding_roles"]) == {"admin", "operator", "approver"}
    assert set(context["node_types"]["human_gate"]["approvers"]) == {"users", "roles", "exclude_requester"}
    assert f.member["username"] not in json.dumps(context)

    def ai_draft(candidate):
        return {"name": "Candidate", "description": "", "explanation": "Review work", "graph": candidate,
                "policy": {}, "triggers": [], "warnings": []}

    for name in (f" {f.member['username']}", f"{f.member['username']}\t"):
        bad = gate_graph({"users": [name], "roles": ["approver"]})
        error = {"error": "invalid_gate_approvers", "node_key": "review", "reason": "invalid_shape"}
        assert f.api("POST", "/api/workflows", {"graph": bad}, status=400) == error
        assert f.api("PUT", path, {"graph": bad}, status=400) == error
        assert f.api("POST", f"{path}/validate", {"graph": bad}, status=400) == error
        assert f.api("POST", "/api/packs/import", pack_for(bad), status=400) == error
        with patch("atlas.app._run_workflow_builder", side_effect=[ai_draft(bad), ai_draft(bad)]) as worker:
            assert f.api("POST", "/api/workflows/draft", {"plain_language_prompt": "Review"}, status=400) == error
            assert worker.call_count == 2 and "invalid_shape" in worker.call_args.args[1]
        with patch("atlas.app._run_workflow_builder", return_value=ai_draft(bad)) as worker:
            assert f.api("POST", f"{path}/repair", {"graph": bad}, status=400) == error
            assert worker.call_count == 1 and "invalid_shape" in worker.call_args.args[1]
        seed_graph(f, "definition", workflow["id"], bad)
        assert f.api("PUT", path, {"status": "active"}, status=400) == error
    with patch("atlas.app._run_workflow_builder", side_effect=[ai_draft(gate_graph(unknown)), ai_draft(graph)]) as worker:
        assert f.api("POST", "/api/workflows/draft", {"plain_language_prompt": "Review"}, status=201)["draft"]["graph"] == graph
        assert worker.call_count == 2 and "unknown_user" in worker.call_args.args[1]
    with patch("atlas.app._run_workflow_builder", return_value=ai_draft(graph)) as worker:
        assert f.api("POST", f"{path}/repair", {"graph": gate_graph(inactive)})["draft"]["graph"] == graph
        assert worker.call_count == 1 and "inactive_user" in worker.call_args.args[1]


def check_selector_precedence_and_demotion(f):
    disabled, _ = f.account("g1-inactive-nondecider", "viewer")
    f.db.update_user(disabled["id"], {"status": "disabled"})
    active, _ = f.account("g1-active-nondecider", "viewer")
    names = [active["username"], disabled["username"], "g1-unknown-at-validation"]
    probes = (
        ({"users": names, "roles": ["viewer", "unknown"]}, "invalid_shape"),
        ({"users": names, "roles": ["viewer", "admin"]}, "role_cannot_decide"),
        ({"users": names, "roles": ["admin"]}, "unknown_user"),
        ({"users": names[:-1], "roles": ["admin"]}, "inactive_user"),
        ({"users": [active["username"]], "roles": ["admin"]}, "user_cannot_decide"),
    )
    workflow = f.save()
    path = f"/api/workflows/{workflow['id']}"
    for value, reason in probes:
        graph = gate_graph(value)
        graph["nodes"].append({"id": "second", "type": "human_gate", "approvers": None})
        expected = {"error": "invalid_gate_approvers", "node_key": "review", "reason": reason}
        assert f.api("POST", f"{path}/validate", {"graph": graph}, status=400) == expected
        assert f.api("POST", "/api/packs/import", pack_for(graph), status=400) == expected
        graph["nodes"].reverse()
        assert f.api("POST", f"{path}/validate", {"graph": graph}, status=400) == {
            "error": "invalid_gate_approvers", "node_key": "second", "reason": "invalid_shape",
        }

    graph = gate_graph({"roles": ["viewer"], "users": [" whitespace"], "exclude_requester": True})
    seed_graph(f, "definition", workflow["id"], graph)
    for status in ("draft", "disabled"):
        record = f.api("PUT", path, {"status": status})["workflow"]
        assert record["status"] == status and record["graph"] == graph
    expected = {"error": "invalid_gate_approvers", "node_key": "review", "reason": "invalid_shape"}
    assert f.api("PUT", path, {"status": "active"}, status=400) == expected
    assert f.api("PUT", path, {"status": "draft", "graph": graph}, status=400) == expected
    amended = copy.deepcopy(graph)
    amended["nodes"][0]["label"] = "Edited but invalid"
    assert f.api("PUT", path, {"graph": amended}, status=400) == expected


def assert_early_close(f, approval, token):
    address = urlparse(f.base)
    conn = HTTPConnection(address.hostname, address.port, timeout=3)
    try:
        conn.putrequest("POST", f"{APPROVALS}/{approval['id']}/choose")
        conn.putheader("Authorization", f"Bearer {token}")
        conn.putheader("Content-Length", "100")
        conn.endheaders()
        transport = conn.sock
        with conn.getresponse() as response:
            assert response.status == 403 and response.read() == b'{"error":"approval_not_eligible"}'
        assert transport.recv(1) == b"", "server kept alive an early rejection with an unread body"
    finally:
        conn.close()


def check_decision_error_precedence(f):
    for action, (_, outcome) in DECISIONS.items():
        _, run, approval = f.open_gate({"users": [f.member["username"]]}, action=action)
        if action == "choose":
            assert_early_close(f, approval, f.operator_token)
        assert raw_decision(f, approval, action, f.operator_token, b"{") == (403, {"error": "approval_not_eligible"})
        assert f.decide(approval, action, token=f.viewer_token, body={}, status=403) == {"error": "forbidden"}
        assert f.decide(approval, action, token=f.admin_token,
                        body={"override": True, "reason": "", "choice": "bad"}, status=400) == {
            "error": "invalid_override_reason",
        }
        f.decide(approval, action, token=f.member_token)
        assert f.decide(approval, action, token=f.operator_token, body={}, status=403) == {"error": "approval_not_eligible"}
        assert f.decide(approval, action, token=f.admin_token,
                        body={"override": True, "choice": "bad"}, status=400) == {"error": "invalid_override_reason"}
        good_override = {"override": True, "reason": "valid", "choice": "release"}
        terminal = f.decide(approval, action, token=f.admin_token, body=good_override, status=400)
        assert terminal["error"] == f"approval {approval['id']} already {outcome}"
        rows = f.audit("approval.decision_denied", approval["id"])
        assert len(rows) == (5 if action == "choose" else 4)
        for index, row in enumerate(rows):
            invalid_reason = index in (0, 2)
            expected = {"run_id": run["id"], "node_key": "review", "decision": outcome,
                        "caller_user_id": f.admin["id"] if invalid_reason else f.operator["id"]}
            if invalid_reason:
                expected["error"] = "invalid_override_reason"
            assert row["resource_type"] == "approval" and row["details"] == expected
        assert f.db.verify_audit_chain()["ok"]

    unknown = {"id": "apr_missing"}
    assert f.decide(unknown, "choose", token=f.operator_token, body={}, status=400) == {"error": "choice is required"}
    for action in DECISIONS:
        assert f.decide(unknown, action, token=f.operator_token, status=400) == {"error": "Unknown approval_id: apr_missing"}
    _, _, legacy = f.open_gate(action="choose")
    assert f.decide(legacy, "choose", token=f.operator_token, body={}, status=400) == {"error": "choice is required"}
    assert f.decide(legacy, "choose", token=f.operator_token, body={"choice": "bad"}, status=400) == {
        "error": "unknown approval choice: bad",
    }
    assert not f.audit("approval.decision_denied", legacy["id"])

    for label, change in (("downgrade", {"role": "viewer"}), ("disable", {"status": "disabled"}), ("delete", None)):
        actor, token = f.account(f"g1-race-{label}", "approver")
        _, run, approval = f.open_gate({"users": [actor["username"]]})
        decide = f.db.decide_approval

        def change_after_precheck(*args, change=change, actor_id=actor["id"], decide=decide, **kwargs):
            if change is None:
                f.db.delete_user(actor_id)
            else:
                f.db.update_user(actor_id, change)
            return decide(*args, **kwargs)

        with patch.object(f.db, "decide_approval", side_effect=change_after_precheck):
            assert f.decide(approval, token=token, status=403) == {"error": "approval_not_eligible"}
        pending = f.db.get_approval(approval["id"])
        assert pending["state"] == "pending"
        f.assert_receipt(pending)
        assert f.db.get_workflow_run(run["id"])["state"] == "waiting_for_human"
        rows = f.audit("approval.decision_denied", approval["id"])
        assert len(rows) == 1 and rows[0]["details"]["caller_user_id"] == actor["id"]
        assert f.db.verify_audit_chain()["ok"]


def check_approver_scope_and_inbox(f):
    workflow, run, member = f.open_gate({"users": [f.member["username"]]})
    _, _, legacy = f.open_gate()
    _, other_run, other = f.open_gate({"users": [f.operator["username"]]})
    _, terminal_run, terminal = f.open_gate({"users": [f.member["username"]]})
    f.assert_receipt(f.decide(terminal, token=f.member_token)["approval"], f.member, "eligible")
    job = f.db.create_job({"worker_id": f.worker_id, "prompt": "review scope", "state": "succeeded"})
    f.db.append_job_text(job["id"], "review output")
    file = f.runtime.upload_dir / "review-file.txt"
    file.write_bytes(b"review file")
    artifact = f.db.create_artifact({
        "run_id": run["id"], "job_id": job["id"], "key": "review-file", "kind": "file_ref",
        "content": str(file), "metadata": {"filename": file.name},
    })
    trigger = f.db.create_workflow_trigger({"workflow_definition_id": workflow["id"]})
    with f.db.connect() as conn:
        for year, row in enumerate((legacy, member, terminal, other), start=2090):
            conn.execute("UPDATE approvals SET created_at = ? WHERE id = ?", (f"{year}-01-01T00:00:00Z", row["id"]))
    for path in (ME, "/api/packs", f"/api/packs/{workflow['id']}/export", "/api/workflows",
                 f"/api/workflows/{workflow['id']}", RUNS, f"{RUNS}/{run['id']}",
                 f"{RUNS}/{run['id']}/events", f"{RUNS}/{run['id']}/artifacts", TRIGGERS,
                 f"{TRIGGERS}/{trigger['id']}", f"{TRIGGERS}/{trigger['id']}/events", APPROVALS,
                 "/api/workers", "/api/jobs", f"/api/jobs/{job['id']}", f"/api/jobs/{job['id']}/artifacts",
                 "/api/artifacts", f"/api/artifacts/{artifact['id']}", "/api/workspaces", "/api/conversations"):
        f.api("GET", path, token=f.member_token)
    assert_event_stream(request(f.base, "GET", f"/api/jobs/{job['id']}/events", token=f.member_token), "approver output")
    assert request(f.base, "GET", f"/api/artifacts/{artifact['id']}/content", token=f.member_token)[:2] == (
        200, b"review file",
    )
    for method, path in (("GET", "/api/users"), ("GET", "/api/tokens"), ("GET", "/api/audit"),
                         ("GET", "/api/usage"), ("GET", "/api/deliveries"), ("POST", "/api/jobs"),
                         ("POST", RUNS), ("POST", TRIGGERS), ("POST", "/api/workflows"),
                         ("POST", f"{TRIGGERS}/{trigger['id']}/fire"), ("POST", f"{RUNS}/{run['id']}/cancel"),
                         ("POST", f"{RUNS}/{run['id']}/files"), ("POST", "/api/artifacts"),
                         ("POST", "/api/routes/resolve"),
                         ("POST", "/api/packs/import"), ("POST", "/api/workers"),
                         ("POST", "/api/workspaces"), ("POST", "/api/conversations")):
        assert f.api(method, path, token=f.member_token, status=403) == {"error": "forbidden"}

    def inbox(search, token=f.member_token):
        result = f.api("GET", f"{APPROVALS}?eligible=me&{search}", token=token)["approvals"]
        for row in result:
            f.public_approval(row)
        return [row["id"] for row in result]

    assert inbox("limit=1") == [terminal["id"]]
    assert inbox("state=pending&limit=1") == [member["id"]]
    assert inbox(f"run_id={terminal_run['id']}&state=pending") == []
    assert inbox(f"run_id={other_run['id']}") == []
    assert inbox(f"run_id={run['id']}") == [member["id"]]
    assert inbox("limit=1", f.viewer_token) == []
    assert inbox("limit=1", f.admin_token) == [legacy["id"]]
    assert inbox("limit=1", LEGACY_TOKEN) == [legacy["id"]]
    if f.runtime.config.enable_loopback_without_token:
        assert inbox("limit=1", None) == [legacy["id"]]
    listed = f.api("GET", f"{APPROVALS}?state=pending&limit=1", token=f.member_token)["approvals"]
    assert listed[0]["id"] == other["id"]
    f.public_approval(listed[0])
    for query in ("eligible", "eligible=", "eligible=ME", "eligible=me&eligible=me", "eligible=me&eligible="):
        assert f.api("GET", f"{APPROVALS}?{query}", token=f.member_token, status=400) == {"error": "invalid_eligible_filter"}

    console = (ROOT / "atlas/static/app.js").read_text()
    render = console.split("function renderRunApprovals(", 1)[1].split("\nfunction ", 1)[0]
    assert '["admin", "operator"].includes(state.currentUser?.role)' in render
    assert 'const dis = operator ? "" : " disabled"' in render and render.count("${dis}") >= 3
    click = console.split('getElementById("monApprovals")?.addEventListener', 1)[1].split("\n});", 1)[0]
    assert "override" not in click and "reason:" not in click
    decisions = console.split("async function decideApproval(", 1)[1].split("\nasync function ", 1)[0]
    assert "override" not in decisions and "body: body ? JSON.stringify(body) : undefined" in decisions
    assert f.decide(member, token=f.admin_token, status=403) == {"error": "approval_not_eligible"}
    f.assert_receipt(f.decide(member, token=f.member_token)["approval"], f.member, "eligible")


def main() -> None:
    with (
        TemporaryDirectory() as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), MockThClawsHandler) as worker,
        WebhookReceiver() as receiver,
    ):
        worker_thread = threading.Thread(target=worker.serve_forever, daemon=True)
        receiver_thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        worker_thread.start()
        receiver_thread.start()
        try:
            for bypass in (True, False):
                root = Path(tmp) / ("bypass-on" if bypass else "bypass-off")
                config = Config(host="127.0.0.1", port=0, db_path=root / "atlas.sqlite", api_token=LEGACY_TOKEN,
                                request_timeout_seconds=2, enable_loopback_without_token=bypass,
                                secret_key=SECRET, approval_webhook_url=receiver.url + "/default",
                                outbound_allowlist=("127.0.0.1",), outbound_max_attempts=2,
                                outbound_timeout_seconds=2)
                runtime = AtlasRuntime(config)
                try:
                    mock_worker = runtime.db.upsert_worker({
                        "name": "Gate approvers mock",
                        "base_url": f"http://127.0.0.1:{worker.server_address[1]}",
                        "token": WORKER_TOKEN,
                    })
                    job = runtime.db.create_job({
                        "worker_id": mock_worker["id"], "prompt": "event stream fixture", "state": "succeeded",
                    })
                    events = f"/api/jobs/{job['id']}/events"
                    with AtlasHttpServer(("127.0.0.1", 0), runtime) as server:
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start()
                        try:
                            base = f"http://127.0.0.1:{server.server_address[1]}"
                            user_id = check_bearer_identity(runtime, base)
                            if bypass:
                                check_loopback_headers(runtime, base)
                                check_token_lifecycle(runtime, base)
                            else:
                                check_bypass_off_headers(base)
                            check_uncomparable_credentials(server, base, events)
                            check_event_query(runtime, base, events, user_id)
                            fixture = Fixture(runtime, base, mock_worker["id"], receiver)
                            if bypass:
                                check_bypassed_restricted_decisions(fixture)
                                check_idless_decisions_and_legacy_park(fixture)
                            else:
                                check_snapshot_membership(fixture)
                                check_explicit_override(fixture)
                                check_requester_exclusion(fixture)
                                check_requester_and_trigger_receipts(fixture)
                                check_unstaffed_delivery(fixture)
                                check_directory_drift(fixture)
                                check_structurally_invalid_stored_gates(fixture)
                                check_unstaffed_and_completion_reconcile(fixture)
                                check_decision_receipts(fixture)
                                check_selector_validation(fixture)
                                check_selector_precedence_and_demotion(fixture)
                                check_decision_error_precedence(fixture)
                                check_approver_scope_and_inbox(fixture)
                            wait_until(lambda: not any(thread.name.startswith("atlas-workflow-")
                                                       for thread in threading.enumerate()), "runner threads settled")
                        finally:
                            server.shutdown()
                            thread.join(timeout=2)
                finally:
                    runtime.close()
        finally:
            worker.shutdown()
            worker_thread.join(timeout=2)
            receiver.shutdown()
            receiver_thread.join(timeout=2)
    print("gate approvers check ok")


if __name__ == "__main__":
    main()
