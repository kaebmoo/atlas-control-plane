"""G4 / ADR 0004: protected worker admission, authoring, recovery and audit."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import sqlite3
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, suppress
from copy import deepcopy
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.app import AtlasHttpServer, AtlasRuntime, _builder_context, _public_worker
from atlas.config import Config
from atlas.db import Database, MIGRATIONS, RUN_TERMINAL_STATES, encode_json, now_iso
from atlas.jobs import TERMINAL_STATES, _handoff_child_id
from check_lib import request_json

WORKERS = "/api/workers"
JOBS = "/api/jobs"
PREVIEW = "/api/routes/resolve"
FLOWS = "/api/workflows"
RUNS = "/api/workflow-runs"
TRIGGERS = "/api/workflow-triggers"
DENIED = "worker.gate_required_denied"
CHANGED = "worker.gate_required_changed"
REPLAY = "worker_gate_required_recovery_replay"
VISITS = "_gate_required_visits"
RUN_PATHS = {"/agent/run", "/v1/agent/run", "/agent/run/async", "/v1/agent/run/async"}
MANAGER_STOP = {"stop": True, "reason": "complete", "next": []}
OVERRIDE = {"override": True, "reason": "Independent review"}


def wait(predicate, label):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        if value := predicate():
            return value
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {label}")


class Reply:
    def __init__(self, *, text="finished", session=None, hold=False, status=200, truncated=False):
        self.text = text
        self.session = session
        self.status = status
        self.truncated = truncated
        self.entered = threading.Event()
        self.release = threading.Event()
        if not hold:
            self.release.set()

    def wait(self):
        assert self.entered.wait(4), "mock worker did not receive the expected request"


class MockWorker(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), WorkerHandler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.records = []
        self.prompts = []
        self.callbacks = {}
        self.webhooks = []
        self.inputs = []
        self.replies = deque()
        self.pushes = deque()
        self.lock = threading.Lock()

    def plan(self, *, push=False, **options):
        reply = Reply(**options)
        (self.pushes if push else self.replies).append(reply)
        return reply

    def effects(self):
        with self.lock:
            return [record for record in self.records
                    if record[0] == "POST" and record[1] in RUN_PATHS | {"/v1/inputs"}]


class WorkerHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, status, payload):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def do_GET(self):
        with self.server.lock:
            self.server.records.append(("GET", self.path))
        self.respond(200, {
            "/healthz": {"ok": True, "gate_required": False},
            "/v1/agent/info": {"version": "0.85.0", "gate_required": True},
            "/v1/models": {"data": []},
            "/workspace/sync/stat": {"busy": False},
        }.get(self.path, {}))

    def do_POST(self):
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with server.lock:
            server.records.append(("POST", self.path))
            if self.path in RUN_PATHS:
                server.prompts.append(body["prompt"])
                reply = server.replies.popleft() if server.replies else Reply()
            elif self.path == "/v1/inputs":
                server.inputs.append(body)
                reply = server.pushes.popleft() if server.pushes else Reply()
            elif self.path == "/completion":
                server.webhooks.append(body)
                reply = Reply(status=204)
            else:
                reply = Reply(status=404)
            callback = body.get("x_callback")
            if callback:
                server.callbacks[callback["run_id"]] = callback
        if self.path in RUN_PATHS and not callback and reply.status == 200:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            reply.entered.set()
            if reply.release.wait(5):
                frames = []
                if reply.session:
                    frames.append(f'event: session\ndata: {json.dumps({"id": reply.session})}\n\n')
                frames.append(f'event: text\ndata: {json.dumps({"text": reply.text})}\n\n')
                if not reply.truncated:
                    frames.append("data: [DONE]\n\n")
                with suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write("".join(frames).encode())
            return
        reply.entered.set()
        if not reply.release.wait(5):
            self.respond(504, {"error": "mock hold expired"})
        elif reply.status != 200:
            self.respond(reply.status, {"error": reply.text} if reply.status != 204 else b"")
        elif callback:
            session = reply.session or body.get("session_id") or callback["run_id"]
            self.respond(202, {"run_id": callback["run_id"], "session_id": session, "status": "accepted"})
        elif self.path == "/v1/inputs":
            written = []
            for entry in body["files"]:
                data = base64.b64decode(entry["content_base64"])
                written.append({"path": entry["path"], "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            self.respond(200, {"workspace_dir": body.get("workspace_dir") or "", "written": written})


def serve(stack, server):
    stack.callback(server.server_close)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    stack.callback(server.shutdown)
    return server


def edge(source, target, condition=None, **options):
    return {"from": source, "to": target, **({"condition": condition} if condition else {}), **options}


def bound(node, count):
    return {"type": "max_iterations_below", "node": node, "max": count}


def selection(target):
    return {"type": "manager_selected", "target": target}


def graph(start, nodes, *edges):
    return {"start": start, "nodes": nodes, "edges": list(edges)}


def worker(key, worker_id=None, **fields):
    return {"id": key, "type": "worker", "prompt": key, **({"worker_id": worker_id} if worker_id else {}), **fields}


def join(key, mode="all", **fields):
    return {"id": key, "type": "join", "mode": mode, **fields}


def gate(key="G", **fields):
    return {"id": key, "type": "human_gate", "reason": "Review the work",
            "approvers": {"roles": ["approver", "admin"], "exclude_requester": True}, **fields}


def guarded(target, **fields):
    return graph("G", [gate(), worker("W", target, **fields)], edge("G", "W"))


def pack(definition, *triggers):
    return {"schema_version": 1, "version": "1", "name": "G4 pack", "workflows": [definition],
            "triggers": list(triggers)}


def assert_public(value):
    if isinstance(value, dict):
        assert VISITS not in value, f"private visits leaked in {list(value)}"
        for child in value.values():
            assert_public(child)
    elif isinstance(value, list):
        for child in value:
            assert_public(child)


class Fixture:
    def __init__(self, stack, root):
        self.root = root
        self.normal = serve(stack, MockWorker())
        self.protected = serve(stack, MockWorker())
        self.config = Config(
            host="127.0.0.1", port=0, db_path=root / "atlas.sqlite", api_token=None,
            request_timeout_seconds=1.5, enable_loopback_without_token=False,
            secret_key=secrets.token_urlsafe(32), upload_dir=root / "uploads",
            callback_timeout_seconds=30, outbound_allowlist=("127.0.0.1",),
        )
        self.runtime = AtlasRuntime(self.config)
        stack.callback(self.close)
        self.server = serve(stack, AtlasHttpServer(("127.0.0.1", 0), self.runtime))
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.configure_runtime()
        self.accounts, self.tokens = {}, {}
        for role in ("admin", "operator", "approver", "viewer", "auditor"):
            account = self.db.create_user(f"g4-{role}", secrets.token_urlsafe(24), role)
            _, token = self.db.create_api_token(account["id"], "G4 fixture")
            self.accounts[role], self.tokens[role] = account, token
        self.n = self.register(self.normal, "Z normal", status="unknown", tags=["shared"])
        self.p = self.register(self.protected, "A protected", status="online", tags=["shared", "privileged"])
        self.ws = self.api("POST", "/api/workspaces", {
            "worker_id": self.p, "workspace_key": "protected", "workspace_dir": str(root / "target"),
        }, status=201)["workspace"]["id"]

    @property
    def db(self):
        return self.runtime.db

    def configure_runtime(self):
        self.runtime.jobs.public_base_url = self.base
        self.runtime.jobs.max_stream_seconds = 4
        self.runtime.workflows.poll_interval_seconds = 0.02
        self.runtime.workflows.max_wait_seconds = 4

    def close(self):
        self.runtime.close()

    def idle(self):
        wait(lambda: not self.runtime.workflows._threads and not self.runtime.jobs._threads, "Atlas threads to unwind")

    def restart(self):
        self.idle()
        self.close()
        self.runtime = AtlasRuntime(self.config)
        self.configure_runtime()
        self.server.runtime = self.runtime

    def api(self, method, path, body=None, *, role="admin", status=200):
        actual, result, _ = request_json(self.base, method, path, body, self.tokens.get(role))
        assert actual == status, (method, path, actual, status, result)
        assert_public(result)
        return result

    def raw(self, method, path, body, *, status, role="admin", **headers):
        address = urlsplit(self.base)
        with closing(HTTPConnection(address.hostname, address.port, timeout=5)) as conn:
            conn.request(method, path, body, {"Authorization": f"Bearer {self.tokens[role]}", **headers})
            with conn.getresponse() as response:
                result = json.loads(response.read())
                assert response.status == status, (method, path, response.status, status, result)
                return result

    def register(self, mock, name, **fields):
        return self.api("POST", WORKERS, {"name": name, "base_url": mock.url,
                                        "role": "fixture", **fields}, status=201)["worker"]["id"]

    def set_flag(self, value=True, target=None):
        target = target or self.p
        row = self.api("POST", f"{WORKERS}/{target}/gate-required", {"gate_required": value})["worker"]
        assert row["gate_required"] is value, row
        return row

    def audit(self, action, target=None):
        return [row for row in reversed(self.db.list_audit(1000))
                if row["action"] == action and (target is None or row["resource_id"] == target)]

    def assert_audit(self, row, detail, actor=None):
        assert row["resource_type"] == "worker" and row["details"] == detail, row
        assert row["row_hash"] and row["prev_hash"], row
        if actor:
            assert row["actor"] == self.accounts[actor]["username"], row

    @contextmanager
    def denied(self, source, *, target=None, actor=None, **details):
        target = target or self.p
        before = len(self.audit(DENIED, target))
        mock = self.protected if target == self.p else self.normal
        effects = mock.effects()
        yield
        rows = self.audit(DENIED, target)
        assert len(rows) == before + 1, (source, rows[before:])
        self.assert_audit(rows[-1], {"source": source, **details}, actor)
        assert mock.effects() == effects, mock.effects()[len(effects):]

    def save(self, authored, *, policy=None, status="active"):
        return self.api("POST", FLOWS, {"name": "G4 fixture", "status": status,
                                       "graph": authored, "policy": policy or {}}, status=201)["workflow"]

    def invalid(self, authored, reason, *, policy=None, method="POST", path=FLOWS,
                status="draft", node="W", target=None):
        detail = self.api(method, path, {"name": "G4 invalid", "status": status,
                                        "graph": authored, "policy": policy or {}}, status=400)
        assert detail == pin_error(target or self.p, node, reason), detail

    def start(self, definition, **fields):
        return self.api("POST", RUNS, {"workflow_definition_id": definition["id"], **fields}, status=202)["run"]

    def run_state(self, run, state):
        return wait(lambda: (row if (row := self.db.get_workflow_run(run["id"]))["state"] == state else None),
                    f"{run['id']} to become {state}")

    def attempts(self, run, node):
        return sorted((row for row in self.db.list_workflow_nodes(run["id"]) if row["node_key"] == node),
                      key=lambda row: row["attempt"])

    def approval(self, run, node="G"):
        self.run_state(run, "waiting_for_human")
        wait(lambda: run["id"] not in self.runtime.workflows._threads, "gate runner exit")
        approvals = self.db.list_approvals(run_id=run["id"], state="pending")
        assert len(approvals) == 1 and approvals[0]["node_key"] == node, approvals
        return approvals[0]

    def decide(self, approval, action="approve", body=None, *, role="approver", status=None):
        return self.api("POST", f"/api/approvals/{approval['id']}/{action}", body, role=role,
                        status=status if status is not None else (200 if action == "reject" else 202))

    def job(self, **fields):
        return self.api("POST", JOBS, {"prompt": "job", **fields}, status=202)["job"]

    def job_done(self, job, state="succeeded"):
        job_id = job["id"]
        row = wait(lambda: (item if (item := self.db.get_job(job_id))["state"] in TERMINAL_STATES else None),
                   f"job {job_id} terminal")
        assert row["state"] == state, row
        return row

    def callback(self, mock, job):
        job_id = job["id"]
        envelope = wait(lambda: mock.callbacks.get(job_id), f"callback ACK for {job_id}")
        wait(lambda: job_id not in self.runtime.jobs._threads, f"callback dispatch {job_id} to unwind")
        path = urlsplit(envelope["url"]).path
        status, result, _ = request_json(self.base, "POST", path, {
            "run_id": job_id, "status": "succeeded", "summary": "callback finished", "finish_reason": "stop",
        }, envelope["api_key"])
        assert status == 200, result
        return result

    def upload(self, run):
        return self.raw("POST", f"{RUNS}/{run['id']}/files?key=fixture.txt", b"reviewed file",
                        status=201, **{"Content-Type": "text/plain", "X-Filename": "fixture.txt"})

    def workflow_denial(self, run, node, code="worker_gate_required"):
        terminal = wait(
            lambda: (row if (row := self.db.get_workflow_run(run["id"]))["state"] in RUN_TERMINAL_STATES else None),
            f"{run['id']} to become terminal",
        )
        assert terminal["state"] == "failed", terminal
        attempts = self.attempts(run, node)
        assert attempts, terminal["error"]
        row = attempts[-1]
        assert row["state"] == "failed" and row["error"] == code, row


def refusal(target):
    return {"error": "worker_gate_required", "worker_id": target}


def pin_error(target, node, reason):
    return {"error": "workflow_worker_gate_required", "worker_id": target, "node_key": node, "reason": reason}


def resume(f, run, *, retry=False, status=202):
    return f.api("POST", f"{RUNS}/{run['id']}/resume", {"retry_interrupted": True} if retry else {},
                 status=status)


@contextmanager
def delay_dispatch(f, matches):
    """Keep a real job thread queued, preserving its request actor through the delay."""
    jobs = f.runtime.jobs
    dispatch = jobs._dispatch_job
    queued = deque()
    released = threading.Event()

    def delay(job_id):
        if matches(f.db.get_job(job_id)):
            queued.append(job_id)
            assert released.wait(4), "test did not release queued job"
        return dispatch(job_id)

    with patch.object(jobs, "_dispatch_job", side_effect=delay):
        try:
            yield queued, released
        finally:
            released.set()


def check_route_refusals(f):
    f.protected.plan(session="route-session")
    bound_job = f.job(worker_id=f.p)
    f.job_done(bound_job)
    f.idle()
    session = {"conversation_id": bound_job["conversation_id"]}
    ranked = {"role": "fixture", "tags": ["shared", "privileged"]}
    routes = ({"worker_id": f.p}, {"workspace_id": f.ws}, ranked, session)
    for route in routes:
        result = f.api("POST", PREVIEW, route)
        assert result["worker"]["id"] == f.p, result
    assert f.api("POST", PREVIEW, {**ranked, "allowed_worker_ids": [f.n]})["worker"]["id"] == f.n
    assert f.api("POST", PREVIEW, session)["thclaws_session_id"] == "route-session"
    f.set_flag()
    before = (f.db.list_jobs(), f.db.list_conversations(), f.normal.effects(), f.protected.effects())
    for index, route in enumerate(routes):
        with f.denied("job", actor="operator"):
            assert f.api("POST", JOBS, {"prompt": "route", **route}, role="operator", status=403) == refusal(f.p)
        if index == 0:
            with f.denied("route_preview", actor="operator"):
                assert f.api("POST", PREVIEW, route, role="operator", status=403) == refusal(f.p)
        else:
            assert f.api("POST", PREVIEW, route, status=403) == refusal(f.p)
    with f.denied("handoff", actor="admin"):
        assert f.api("POST", JOBS, {"prompt": "handoff", "worker_id": f.n, "handoff": {
            "enabled": True, "workspace_id": f.ws,
        }}, status=403) == refusal(f.p)
    forged = {"prompt": "forged", "worker_id": f.p, "gate_source": "workflow", "gate_context": {
        "run_id": "forged", "node_key": "W", "worker_id": f.p, "workspace_id": f.ws, "verify": True,
    }, "run_id": "forged", "node_key": "W", "workflow_node_id": "forged", "parent_job_id": bound_job["id"]}
    with f.denied("job", actor="admin"):
        assert f.api("POST", JOBS, forged, status=403) == refusal(f.p)
    assert (f.db.list_jobs(), f.db.list_conversations(), f.normal.effects(), f.protected.effects()) == before

    definition = f.save(graph("W", [worker("W", role="fixture")]))
    with patch.object(f.runtime.workflows, "_start_background"):
        run = f.start(definition)
    with f.denied("workflow", actor="admin", run_id=run["id"], node_key="W"):
        with f.db.as_actor(f.accounts["admin"]["username"]):
            f.runtime.workflows._start_background(run["id"], definition["graph"], definition["policy"], {})
        f.workflow_denial(run, "W")
    assert f.normal.effects() == before[2]

    f.set_flag(False)
    held = f.normal.plan(hold=True)
    parent = f.job(worker_id=f.n, handoff={"enabled": True, "worker_id": f.p})
    try:
        held.wait()
        f.set_flag()
        with f.denied("handoff", actor="admin"):
            held.release.set()
            f.job_done(parent)
            row = wait(lambda: (item if (item := f.db.get_job(parent["id"]))["handoff_error"] else None), "late handoff failure")
            assert row["handoff_error"] == "worker_gate_required" and row["handoff_job_id"] is None, row
            assert f.db.get_job(_handoff_child_id(parent["id"])) is None
    finally:
        held.release.set()

    f.set_flag(False)
    parent = f.job(worker_id=f.n, execution="callback", handoff={"enabled": True, "worker_id": f.p})
    f.callback(f.normal, parent)
    child_id = _handoff_child_id(parent["id"])
    f.job_done({"id": child_id})
    f.idle()
    # Simulate loss of the parent link after the child row was committed.
    with f.db.connect() as conn:
        conn.execute("UPDATE jobs SET handoff_job_id = NULL WHERE id = ?", (parent["id"],))
    f.set_flag()
    before = f.protected.effects(), len(f.audit(DENIED)), len(f.db.list_jobs())
    f.callback(f.normal, parent)
    assert f.db.get_job(parent["id"])["handoff_job_id"] == child_id
    assert (f.protected.effects(), len(f.audit(DENIED)), len(f.db.list_jobs())) == before

    # A real child is still a handoff at outbound admission. A public parent ID cannot
    # confer that provenance or write a handoff error on an unrelated parent.
    for private_child in (True, False):
        f.set_flag(False)
        with delay_dispatch(f, lambda job: job["worker_id"] == f.p) as (queued, release):
            if private_child:
                parent = f.job(worker_id=f.n, handoff={"enabled": True, "worker_id": f.p})
                parent_id = parent["id"]
                target_id = _handoff_child_id(parent_id)
                wait(lambda parent_id=parent_id, target_id=target_id:
                     f.db.get_job(parent_id)["handoff_job_id"] == target_id, "handoff link")
            else:
                parent = bound_job
                target_id = f.job(worker_id=f.p, parent_job_id=parent["id"])["id"]
            wait(lambda: queued, "child dispatch to queue")
            assert list(queued) == [target_id]
            f.set_flag()
            with f.denied("handoff" if private_child else "job", actor="admin"):
                release.set()
                assert f.job_done({"id": target_id}, "failed")["error"] == "worker_gate_required"
            row = f.job_done(parent)
            assert row["handoff_error"] == ("worker_gate_required" if private_child else None), row


def check_graph_rules(f):
    p, n = f.p, f.n
    g, g1, g2 = gate(), gate("G1"), gate("G2")
    w, a, b, c = worker("W", p), worker("A", n), worker("B", n), worker("C", n)
    j = join("J")
    m = worker("M", n, type="manager", schema="manager_decision_v1")
    skipped = {"type": "artifact_equals", "artifact": "absent", "value": "present"}
    back = edge("W", "G", bound("W", 1))
    branches = [edge("G", "A"), edge("G", "B"), edge("A", "W"), edge("B", "C"), edge("C", "W")]
    split = graph("G", [g, a, b, c, w], *branches, back)
    acyclic = graph("G", [g, a, b, c, w], *branches)
    merged = graph("G", [g, a, b, c, j, w], *[item for item in branches if item["to"] != "W"],
                   edge("A", "J"), edge("C", "J"), edge("J", "W"), back)
    unconditional = graph("G", [g, a, b, c, w], *branches, edge("W", "G"))
    repeat = graph("G", [g, a, w], edge("G", "A"), edge("A", "W"), edge("A", "A", bound("A", 2)), back)

    controls = (
        (split, {}, ["A", "B", "W", "C", "W"], False),
        (acyclic, {}, ["A", "B", "W", "C"], False),
        (merged, {}, ["A", "B", "C", "W"], False),
        (unconditional, {"max_iterations": 8}, ["A", "B", "W", "C"], True),
        (repeat, {}, ["A", "W", "A", "W"], False),
    )
    for authored, policy, trace, parks_again in controls:
        before = len(f.normal.effects()) + len(f.protected.effects())
        run = f.start(f.save(authored, policy=policy))
        f.decide(f.approval(run))
        if parks_again:
            f.approval(run)
            f.api("POST", f"{RUNS}/{run['id']}/cancel")
        else:
            f.run_state(run, "succeeded")
        f.idle()
        jobs = {(node["node_key"], node["attempt"]) for node in f.db.list_workflow_nodes(run["id"]) if node["job_id"]}
        events = f.db.list_workflow_events(run["id"])
        actual = [event["node_key"] for event in events if event["event_type"] == "node_started"
                  and (event["node_key"], event["payload"]["attempt"]) in jobs]
        assert actual == trace, (trace, actual)
        assert len(f.normal.effects()) + len(f.protected.effects()) == before + len(trace)

    f.set_flag()
    effects = f.protected.effects()
    for authored, policy, _, _ in controls:
        f.invalid(authored, "invalid_predecessor", policy=policy)
    f.invalid(graph("W", [w, g], edge("G", "W")), "node_is_start")
    f.invalid(graph("G", [g, w]), "missing_incoming_edges")
    f.invalid(graph("J", [j, g, w], edge("J", "W"), edge("G", "J")), "guard_join_is_start")
    f.invalid(graph("G", [g, j, w], edge("J", "W")), "guard_join_missing_incoming_edges")
    f.invalid(graph("G", [g, w], edge("G", "W"), edge("W", "W", bound("W", 2))), "invalid_predecessor")
    f.invalid(graph("G", [g, j, w], edge("G", "J"), edge("J", "J", bound("J", 2)),
                    edge("J", "W")), "invalid_predecessor")
    f.invalid(graph("G", [g, j, w], edge("G", "J"), edge("J", "W"), edge("G", "W")), "invalid_predecessor")
    f.invalid(graph("G", [g, j, join("K"), w], edge("G", "J"), edge("G", "K"),
                    edge("J", "W"), edge("K", "W")), "invalid_predecessor")
    f.invalid(graph("G", [g, a, j, w], edge("G", "A"), edge("A", "J"), edge("J", "W")), "invalid_predecessor")
    f.invalid(graph("G", [g, a, j, w], edge("G", "A"), edge("G", "J"), edge("A", "J"),
                    edge("J", "W")), "invalid_predecessor")
    f.invalid(graph("G", [g, j, w], edge("G", "J"), edge("J", "W"), edge("J", "W")), "invalid_predecessor")
    f.save(graph("G", [g, {"id": "J", "type": "join"}, w], edge("G", "J"), edge("J", "W")))
    for mode in (join("J", "any"), join("J", "quorum", quorum=2)):
        f.invalid(graph("G1", [g1, g2, mode, w], edge("G1", "G2"), edge("G1", "J"),
                        edge("G2", "J"), edge("J", "W")), "invalid_predecessor")
    f.invalid(graph("G", [g, a, w], edge("G", "A"), edge("G", "W"), edge("A", "W", skipped)),
              "invalid_predecessor")
    f.invalid(graph("G", [g, m, w], edge("G", "M"), edge("M", "W", selection("W"))), "invalid_predecessor")
    f.invalid(graph("G", [g, a, w], edge("G", "A"), edge("A", "W"), back), "invalid_predecessor")
    # Multiple problems select the reason in ADR order.
    legacy = {key: value for key, value in g.items() if key != "approvers"}
    f.invalid(graph("W", [legacy, a, w], edge("G", "W"), edge("A", "W")), "node_is_start")
    f.invalid(graph("G", [legacy, j, w], edge("J", "W"), edge("G", "W")), "invalid_predecessor")
    f.invalid(graph("J", [legacy, j, w], edge("J", "W"), edge("G", "J")), "guard_join_is_start")
    assert f.protected.effects() == effects

    repaired = graph("G", [g, a, b, c, j, gate("Final"), w],
                     *[item for item in branches if item["to"] != "W"], edge("A", "J"), edge("C", "J"),
                     edge("J", "Final"), edge("Final", "W"))
    run = f.start(f.save(repaired))
    f.decide(f.approval(run))
    final = f.approval(run, "Final")
    assert f.protected.effects() == effects
    f.decide(final)
    f.run_state(run, "succeeded")
    assert len(f.protected.effects()) == len(effects) + 1

    fan = graph("G", [g, worker("W1", p), worker("W2", p)], edge("G", "W1"), edge("G", "W1"), edge("G", "W2"))
    run = f.start(f.save(fan))
    with patch.object(f.runtime.workflows, "_spawn_thread") as spawn:
        f.decide(f.approval(run))
        spawn.assert_called_once()
        assert f.db.get_workflow_run(run["id"])["current_nodes"] == ["W1", "W2"]
    f.runtime.workflows._spawn_thread(*spawn.call_args.args)
    f.run_state(run, "succeeded")
    assert f.protected.prompts[-2:] == ["W1", "W2"]

    chooser = gate(choices=[{"id": "release", "label": "Release"}, {"id": "skip", "label": "Skip"}])
    choices = graph("G", [chooser, w], edge("G", "W", {"type": "human_selected", "choice": "release"}))
    definition = f.save(choices)
    for action, body, terminal, jobs in (("choose", {"choice": "release"}, "succeeded", 1),
                                         ("choose", {"choice": "skip"}, "succeeded", 0),
                                         ("reject", None, "failed", 0)):
        effects = len(f.protected.effects())
        run = f.start(definition)
        f.decide(f.approval(run), action, body)
        f.run_state(run, terminal)
        assert len(f.protected.effects()) == effects + jobs

    # One join arrival is intentionally repeated. On each cycle, the next visit needs both gates.
    loop = graph("G1", [g1, g2, j, w], edge("G1", "G2"), edge("G1", "J"), edge("G1", "J"),
                 edge("G2", "J"), edge("J", "W"), edge("W", "G1", bound("W", 2)))
    run = f.start(f.save(loop))
    for completed in (0, 1):
        first = f.approval(run, "G1")
        count = len(f.protected.effects())
        f.decide(first)
        second = f.approval(run, "G2")
        assert len(f.attempts(run, "W")) == completed
        assert len(f.protected.effects()) == count
        state = f.db.get_workflow_run(run["id"])["counters"]["join_states"]["J"]
        assert state["completed_upstreams"] == ["G1"], state
        f.decide(second)
    f.run_state(run, "succeeded")
    events = f.db.list_workflow_events(run["id"])
    assert [event["payload"]["join"]["completed_upstreams"] for event in events
            if event["event_type"] == "node_succeeded" and event["node_key"] == "J"] == [["G1", "G2"]] * 2
    assert len(f.attempts(run, "W")) == 2

    # A skipped input never counts as a join arrival.
    conditional_join = graph("G1", [g1, g2, j, w], edge("G1", "G2"), edge("G1", "J", skipped),
                             edge("G2", "J"), edge("J", "W"))
    run = f.start(f.save(conditional_join))
    f.decide(f.approval(run, "G1"))
    f.decide(f.approval(run, "G2"))
    f.run_state(run, "succeeded")
    assert not f.attempts(run, "W")


def draft(authored):
    return {"name": "G4 builder draft", "description": "", "graph": authored, "policy": {},
            "triggers": [], "explanation": "A workflow draft.", "warnings": []}


def update_run_seed(f, run, *, snapshot, requester):
    with f.db.connect() as conn:
        conn.execute("UPDATE workflow_runs SET graph_snapshot = ?, created_by = ? WHERE id = ?",
                     (None if snapshot is None else encode_json(snapshot), requester, run["id"]))


def check_entry_points(f):
    unguarded = graph("W", [worker("W", f.p)])
    workspace_pin = graph("W", [worker("W", workspace_id=f.ws)])
    stale = f.save(unguarded, status="draft")
    pinned = f.save(guarded(f.p))
    f.set_flag()
    expected = pin_error(f.p, "W", "node_is_start")
    for status in ("draft", "active"):
        for authored in (unguarded, workspace_pin):
            f.invalid(authored, "node_is_start", status=status)
    assert f.api("PUT", f"{FLOWS}/{stale['id']}", {"status": "active"}, status=400) == expected
    assert f.api("POST", f"{FLOWS}/{stale['id']}/validate", {}, status=400) == expected
    before = f.db.list_workflow_definitions()
    assert f.api("POST", "/api/packs/import", pack({"name": "Invalid pack", "graph": workspace_pin}),
                 status=400) == expected
    assert f.db.list_workflow_definitions() == before
    f.save(graph("G", [gate(), worker("W", workspace_id=f.ws)], edge("G", "W")))

    f.api("POST", WORKERS, {"id": f.n, "name": "Z normal", "base_url": f.normal.url,
                           "role": "workflow_builder", "tags": ["fixture"]}, status=201)
    catalog = _builder_context(f.runtime)
    assert "gate_required_rules" in catalog
    for authoring_path, payload, model_calls in (
        (f"{FLOWS}/draft", {"plain_language_prompt": "Create a workflow"}, 2),
        (f"{FLOWS}/{stale['id']}/repair", {}, 1),
    ):
        effects = f.protected.effects()
        before = len(f.normal.prompts)
        for _ in range(model_calls):
            f.normal.plan(text=json.dumps(draft(workspace_pin)))
        assert f.api("POST", authoring_path, payload, status=400) == expected
        assert len(f.normal.prompts) == before + model_calls and f.protected.effects() == effects
    before = len(f.normal.prompts)
    repaired = f.api("POST", f"{FLOWS}/{pinned['id']}/repair", {})["draft"]
    assert repaired["graph"] == pinned["graph"] and len(f.normal.prompts) == before

    manager = worker("M", f.n, type="manager", schema="manager_decision_v1")
    dynamic = graph("M", [manager, worker("W", role="fixture", tags=["privileged"])],
                    edge("M", "W", selection("W")))
    f.normal.plan(text=json.dumps({"stop": False, "reason": "select", "next": [{"node": "W", "input_artifacts": [], "instructions": "Proceed"}]}))
    with patch.object(f.runtime.workflows, "_start_background"):
        run = f.start(f.save(dynamic))
    with f.denied("workflow", run_id=run["id"], node_key="W"):
        f.runtime.workflows._start_background(run["id"], dynamic, {}, {})
        f.workflow_denial(run, "W")
    manager_then_gate = graph("M", [manager, gate(), worker("W", f.p)],
                              edge("M", "G", selection("G")), edge("G", "W"))
    f.normal.plan(text=json.dumps({"stop": False, "reason": "request review",
                                  "next": [{"node": "G", "input_artifacts": [], "instructions": "Review"}]}))
    run = f.start(f.save(manager_then_gate))
    approval = f.approval(run)
    effects = len(f.protected.effects())
    f.decide(approval)
    f.run_state(run, "succeeded")
    assert len(f.protected.effects()) == effects + 1

    automatic_manager = graph("M", [worker("M", type="manager", role="fixture", tags=["privileged"])])
    run = f.start(f.save(automatic_manager), hold=True)
    with f.denied("workflow", actor="admin", run_id=run["id"], node_key="M"):
        resume(f, run)
        f.workflow_denial(run, "M")
    manager["worker_id"] = f.p
    f.invalid(graph("M", [manager]), "node_is_start", node="M")
    definition = f.save(graph("G", [gate(), manager], edge("G", "M")))
    run = f.start(definition)
    f.protected.plan(text=json.dumps(MANAGER_STOP))
    effects = len(f.protected.effects())
    f.decide(f.approval(run))
    f.run_state(run, "succeeded")
    assert len(f.protected.effects()) == effects + 1 and f.attempts(run, "M")[0]["job_id"]

    # The running definition can be edited to a structurally different, valid live graph.
    run = f.start(pinned)
    approval = f.approval(run)
    f.api("PUT", f"{FLOWS}/{pinned['id']}", {"graph": graph("W", [worker("W", f.n)])})
    effects = len(f.protected.effects())
    f.decide(approval)
    f.run_state(run, "succeeded")
    assert len(f.protected.effects()) == effects + 1 and f.protected.prompts[-1] == "W"

    definition = f.save(guarded(f.p))
    for scenario in ("missing snapshot", "pre-G1 requester"):
        run = f.start(definition, hold=True)
        authored = definition["graph"]
        # For a pre-G1 run take a legacy approval first, then restore fields that would
        # have been inert on the old engine. The absent requester stamp remains authoritative.
        requester = f.accounts["admin"]["id"]
        if scenario == "pre-G1 requester":
            legacy = deepcopy(authored)
            del legacy["nodes"][0]["approvers"]
            update_run_seed(f, run, snapshot=legacy, requester=None)
        else:
            update_run_seed(f, run, snapshot=None, requester=requester)
            # A row may carry historical fields, but a saved boolean is no grant.
            f.db.update_workflow_run(run["id"], counters={**run["counters"], "gate_required": True})
        f.api("POST", f"{RUNS}/{run['id']}/resume", status=202)
        approval = f.approval(run)
        if scenario == "pre-G1 requester":
            assert f.db.get_approval(approval["id"], private=True)["eligible_user_ids"] is None
            update_run_seed(f, run, snapshot=authored, requester=None)
        with f.denied("workflow", run_id=run["id"], node_key="W"):
            f.decide(approval, role="operator" if scenario == "pre-G1 requester" else "approver")
            f.workflow_denial(run, "W")


def check_guard_qualification(f):
    f.set_flag()
    normal_start = graph("W", [worker("W", f.p)])
    f.invalid(normal_start, "node_is_start", policy={"requires_human_after_iterations": 1})
    iteration = graph("A", [worker("A", f.n), worker("W", role="fixture")], edge("A", "W"))
    run = f.start(f.save(iteration, policy={"requires_human_after_iterations": 1}))
    approval = f.approval(run, "W")
    assert approval["approval_key"] == "policy:requires_human_after_iterations"
    with f.denied("workflow", run_id=run["id"], node_key="W"):
        f.decide(approval, role="operator")
        f.workflow_denial(run, "W")
    for selectors in (None, {"roles": ["approver"]}, {"roles": ["approver"], "exclude_requester": False}):
        authored = guarded(f.p)
        if selectors is None:
            del authored["nodes"][0]["approvers"]
        else:
            authored["nodes"][0]["approvers"] = selectors
        f.invalid(authored, "guard_gate_requires_approvers_and_exclusion")
    authored = guarded(f.p)
    authored["nodes"][0]["approvers"] = {
        "users": [f.accounts["approver"]["username"], f.accounts["admin"]["username"],
                  f.accounts["operator"]["username"]], "exclude_requester": True,
    }
    definition = f.save(authored)
    f.save(guarded(f.p))  # Role selectors are accepted as well.
    run = f.start(definition)
    approval = f.approval(run)
    before = f.protected.effects()
    for body in (None, OVERRIDE):
        assert f.decide(approval, body=body, role="admin", status=403) == {"error": "approval_not_eligible"}
    assert f.protected.effects() == before
    f.decide(approval)
    f.run_state(run, "succeeded")

    specs = {"manual": {}, "webhook": {}, "schedule": {"interval_minutes": 5}, "artifact_created": {}}
    triggers = {kind: f.api("POST", TRIGGERS, {"workflow_definition_id": definition["id"], "type": kind,
                                              "config": config}, role="operator", status=201)["trigger"]
                for kind, config in specs.items()}
    imported = f.api("POST", "/api/packs/import", pack({"name": "Guarded import", "graph": authored},
                     {"name": "Packed trigger", "type": "manual"}), role="operator", status=201)
    creator = f.accounts["operator"]
    requester = f.accounts["admin"]

    def check_fired(run, trigger, excluded):
        receipt = {"id": trigger["id"], "created_by": creator["id"], "created_by_username": creator["username"]}
        assert run["trigger"] == receipt, run
        assert f.api("GET", f"{RUNS}/{run['id']}", role="viewer")["run"]["trigger"] == receipt
        approval = f.approval(run)
        saved = f.db.get_approval(approval["id"], private=True)
        assert saved["excluded_requester_id"] == excluded, saved
        assert creator["id"] in saved["eligible_user_ids"]
        assert (requester["id"] in saved["eligible_user_ids"]) == (excluded is None)
        stamp = f.db.get_workflow_run(run["id"], private=True)["created_by"]
        assert stamp == (excluded or "system:trigger")
        return approval

    for trigger in (triggers["manual"], triggers["webhook"], triggers["schedule"], imported["triggers"][0]):
        fired = f.api("POST", f"{TRIGGERS}/{trigger['id']}/fire", {
            "created_by": creator["id"], "_identity": creator, "payload": {},
        }, status=202)["run"]
        approval = check_fired(fired, trigger, requester["id"])
        before = f.protected.effects()
        for body in (None, OVERRIDE):
            assert f.decide(approval, body=body, role="admin", status=403) == {"error": "approval_not_eligible"}
        assert f.protected.effects() == before
        f.decide(approval, role="operator")
        f.run_state(fired, "succeeded")
    scheduled = triggers["schedule"]
    f.db.update_workflow_trigger(scheduled["id"], {"next_fire_at": "2000-01-01T00:00:00Z"})
    f.runtime.triggers.scheduler_tick()
    event = next(item for item in f.db.list_workflow_trigger_events(scheduled["id"]) if item["state"] == "started")
    run = f.db.get_workflow_run(event["run_id"])
    f.decide(check_fired(run, scheduled, None), role="admin")
    f.run_state(run, "succeeded")
    internal, = f.runtime.triggers.fire_internal("artifact_created", {"artifact_id": "fixture"}, "g4-internal")
    run = internal["run"]
    f.decide(check_fired(run, triggers["artifact_created"], None), role="operator")
    f.run_state(run, "succeeded")


def check_flag_timing(f):
    stale_graph = graph("W", [worker("W", f.p)])
    policy = {"max_jobs": 3, "stop_on_first_failure": True}
    stale = f.save(stale_graph, policy=policy)
    path = f"{FLOWS}/{stale['id']}"
    f.protected.plan(session="lease-session")
    anchor = f.job(worker_id=f.p)
    f.job_done(anchor)
    f.idle()
    binding = {"conversation_id": anchor["conversation_id"]}
    owner = f.job(**binding, execution="callback")
    wait(lambda: owner["id"] not in f.runtime.jobs._threads, "lease owner ACK")
    assert f.db.get_job(owner["id"])["state"] == "running"
    waiters = [f.job(**binding, execution=execution) for execution in ("stream", "callback")]
    for job in waiters:
        wait(lambda job_id=job["id"]: any(e["event_type"] == "session_lease_waiting"
                                         for e in f.db.get_job_events_after(job_id, 0)), "lease wait")
    with patch.object(f.runtime.jobs, "_start_thread") as start:
        queued = f.job(worker_id=f.p)
        start.assert_called_once_with(queued["id"])
    stream = f.protected.plan(hold=True)
    active = f.job(worker_id=f.p)
    try:
        stream.wait()
        before = f.protected.effects()
        denied = len(f.audit(DENIED, f.p))
        f.set_flag()
        f.callback(f.protected, owner)
        f.job_done(owner)
    finally:
        stream.release.set()
    f.job_done(active)
    with f.db.as_actor(f.accounts["admin"]["username"]):
        f.runtime.jobs._start_thread(queued["id"])
    for job in [*waiters, queued]:
        assert f.job_done(job, "failed")["error"] == "worker_gate_required"
    f.idle()
    assert f.protected.effects() == before
    rows = f.audit(DENIED, f.p)[denied:]
    assert len(rows) == 3
    for row in rows:
        f.assert_audit(row, {"source": "job"}, "admin")
    with f.denied("job"):
        assert f.api("POST", JOBS, {"prompt": "new", "worker_id": f.p}, status=403) == refusal(f.p)
    f.restart()
    assert f.api("GET", f"{WORKERS}/{f.p}")["worker"]["gate_required"] is True
    with f.denied("job"):
        assert f.api("POST", JOBS, {"prompt": "after restart", "worker_id": f.p}, status=403) == refusal(f.p)

    reordered_graph = dict(reversed(list(stale_graph.items())))
    reordered_graph["nodes"] = [dict(reversed(list(stale_graph["nodes"][0].items())))]
    reordered_policy = dict(reversed(list(policy.items())))
    f.api("PUT", path, {"name": "Edited", "graph": reordered_graph, "policy": reordered_policy})
    expected = pin_error(f.p, "W", "node_is_start")
    assert f.api("PUT", path, {"graph": graph("W", [worker("W", f.p, prompt="changed")])}, status=400) == expected
    assert f.api("PUT", path, {"policy": {**policy, "max_jobs": 4}}, status=400) == expected
    f.api("PUT", path, {"status": "disabled", "graph": reordered_graph, "policy": reordered_policy})
    assert f.api("PUT", path, {"status": "active"}, status=400) == expected

    # A concurrent write after the handler's read must leave omitted fields inherited from
    # the actual stored row. Leave the conditional version contract intact.
    ordinary = f.save(graph("W", [worker("W", f.n)]))
    ordinary_path = f"{FLOWS}/{ordinary['id']}"
    update = f.db.update_workflow_definition
    new_graph = graph("V", [worker("V", f.n)])

    def interleave(definition_id, payload, **kwargs):
        if payload.get("name") in ("last writer", "stale writer"):
            update(definition_id, {"graph": new_graph, "version": 2})
        return update(definition_id, payload, **kwargs)

    with patch.object(f.db, "update_workflow_definition", side_effect=interleave):
        row = f.api("PUT", ordinary_path, {"name": "last writer"})["workflow"]
        assert row["graph"] == new_graph and row["name"] == "last writer"
        assert f.api("PUT", ordinary_path, {"name": "stale writer", "expected_version": 1}, status=409) == {
            "error": "workflow version conflict; refresh and merge before saving",
        }

    replacing = f.save(guarded(f.p), status="draft")

    def replace_before_activation(definition_id, payload, **kwargs):
        update(definition_id, {"graph": stale_graph})
        return update(definition_id, payload, **kwargs)

    with patch.object(f.db, "update_workflow_definition", side_effect=replace_before_activation):
        assert f.api("PUT", f"{FLOWS}/{replacing['id']}", {"status": "active"}, status=400) == expected

    f.set_flag(False)
    no_policy = f.save(stale_graph)
    policy_race = f.save(stale_graph, policy=policy)
    f.set_flag()
    no_policy_path = f"{FLOWS}/{no_policy['id']}"
    f.api("PUT", no_policy_path, {"policy": None})

    def demote_before_activation(definition_id, payload, **kwargs):
        update(definition_id, {"status": "disabled"})
        return update(definition_id, payload, **kwargs)

    with patch.object(f.db, "update_workflow_definition", side_effect=demote_before_activation):
        assert f.api("PUT", no_policy_path, {"status": "active"}, status=400) == expected
    assert f.db.get_workflow_definition(no_policy["id"])["status"] == "disabled"

    def replace_before_resubmitting_graph(definition_id, payload, **kwargs):
        update(definition_id, {"graph": new_graph})
        return update(definition_id, payload, **kwargs)

    with patch.object(f.db, "update_workflow_definition", side_effect=replace_before_resubmitting_graph):
        assert f.api("PUT", no_policy_path, {"graph": stale_graph}, status=400) == expected
    assert f.db.get_workflow_definition(no_policy["id"])["graph"] == new_graph

    concurrent_policy = {**policy, "max_jobs": 5}

    def policy_before_metadata_put(definition_id, payload, **kwargs):
        update(definition_id, {"policy": concurrent_policy})
        return update(definition_id, payload, **kwargs)

    with patch.object(f.db, "update_workflow_definition", side_effect=policy_before_metadata_put):
        row = f.api("PUT", f"{FLOWS}/{policy_race['id']}", {"name": "Metadata edit"})["workflow"]
    assert row["name"] == "Metadata edit" and row["policy"] == concurrent_policy, row
    assert row["graph"] == stale_graph and row["status"] == "active", row

    def delete_before_put(definition_id, payload, **kwargs):
        assert f.db.delete_workflow_definition(definition_id)
        return update(definition_id, payload, **kwargs)

    with patch.object(f.db, "update_workflow_definition", side_effect=delete_before_put):
        assert f.api("PUT", ordinary_path, {"graph": graph("G", [gate(collect_files=["*.txt"])])}) == {
            "workflow": None,
            "warnings": ["workflow node G collect_files is ignored because only worker or manager nodes run jobs"],
        }

    f.set_flag(False)
    handoff = graph("G", [gate(), worker("W", f.p)], edge("G", "W", push_files=["fixture.txt"]))
    # G is legacy to ensure the admission would fail once the flag is set.
    del handoff["nodes"][0]["approvers"]
    definition = f.save(handoff, policy={"file_handoff": True})
    run = f.start(definition)
    approval = f.approval(run)
    f.upload(run)
    push = f.protected.plan(push=True, hold=True)
    before = f.protected.effects()
    try:
        f.decide(approval, role="operator")
        push.wait()
        assert f.protected.effects() == [*before, ("POST", "/v1/inputs")]
        f.set_flag()
        with f.denied("workflow", run_id=run["id"], node_key="W"):
            push.release.set()
            f.workflow_denial(run, "W")
        assert f.attempts(run, "W")[0]["job_id"] is None
        assert f.protected.inputs[-1]["files"][0]["path"] == f"inputs/incoming/{run['id']}/W/fixture.txt"
    finally:
        push.release.set()

    # A marked admission with push intent must fail before the first network side effect.
    run = f.start(definition)
    f.upload(run)
    with f.denied("workflow", run_id=run["id"], node_key="W"):
        f.decide(f.approval(run), role="operator")
        f.workflow_denial(run, "W")


def queue_after_approval(f, definition, node="W", *, upload=False):
    run = f.start(definition)
    approval = f.approval(run)
    if upload:
        f.upload(run)
    # Halt the engine immediately after the decision has durably released the queue.
    with patch.object(f.runtime.workflows, "_spawn_thread") as spawn:
        f.decide(approval)
        spawn.assert_called_once()
    assert f.db.get_workflow_run(run["id"])["current_nodes"] == [node]
    assert not f.attempts(run, node)
    return run, approval


def check_never_dispatched_recovery(f):
    f.set_flag()
    for node_type, initially_paused in (("worker", False), ("manager", False), ("worker", True), ("manager", True)):
        authored = guarded(f.p, type=node_type)
        if node_type == "worker" and initially_paused:
            authored["edges"].append(edge("W", "G", bound("W", 2)))
        definition = f.save(authored)
        run, approval = queue_after_approval(f, definition)
        if initially_paused:
            f.api("POST", f"{RUNS}/{run['id']}/pause")
        effects = f.protected.effects()
        for _ in range(2):
            f.restart()
            f.run_state(run, "paused" if initially_paused else "recovery_required")
            assert f.protected.effects() == effects and not f.attempts(run, "W")
        if not initially_paused:
            assert resume(f, run, status=400) == {"error": "workflow run requires explicit retry_interrupted authorization"}
        if node_type == "manager":
            f.protected.plan(text=json.dumps(MANAGER_STOP))
        resume(f, run, retry=not initially_paused)
        if node_type == "worker" and initially_paused:
            second = f.approval(run)
            assert second["id"] != approval["id"]
            assert len(f.attempts(run, "W")) == 1 and len(f.protected.effects()) == len(effects) + 1
            f.decide(second)
            expected = 2
        else:
            expected = 1
        f.run_state(run, "succeeded")
        assert len(f.attempts(run, "W")) == expected
        assert len(f.protected.effects()) == len(effects) + expected
        assert f.db.get_approval(approval["id"])["state"] == "approved"
    assert not f.audit(DENIED)


def cut_after_attempt(f, run, job_state):
    row = f.db.get_workflow_run(run["id"])
    counters = row["counters"]
    counters.setdefault("node_counts", {})["W"] = 1
    attempt = f.db.start_workflow_worker_visit({
        "run_id": run["id"], "node_key": "W", "attempt": 1, "started_at": now_iso(),
    }, row["current_nodes"], counters)
    job_id = None
    if job_state:
        pending = job_state == "callback_pending"
        job = f.db.create_job({"worker_id": f.p, "prompt": "pre-crash turn",
                               "state": "running" if pending else "succeeded",
                               "execution": "callback" if pending else "stream"})
        job_id = job["id"]
        if pending:
            f.db.update_job(job_id, callback_deadline_at="2099-01-01T00:00:00Z")
        else:
            f.db.update_job(job_id, finished_at=now_iso())
        f.db.update_workflow_node(attempt["id"], job_id=job_id)
    visit = f.db.get_workflow_run(run["id"], private=True)["counters"][VISITS]["W"]
    assert visit["attempt_ids"] == [attempt["id"]]
    return attempt["id"], job_id


def replay_audit(run, attempt_id, job_id):
    return {"run_id": run["id"], "node_key": "W", "reason": "recovery_replay",
            "prior_attempt_ids": [attempt_id], **({"prior_job_ids": [job_id]} if job_id else {})}


def strip_visit_map(f, run):
    counters = f.db.get_workflow_run(run["id"], private=True)["counters"]
    del counters[VISITS]
    write_run_counters(f, run, counters)


def write_run_counters(f, run, counters):
    with f.db.connect() as conn:
        conn.execute("UPDATE workflow_runs SET counters = ? WHERE id = ?", (encode_json(counters), run["id"]))


def check_dispatched_replay(f):
    f.set_flag()
    for node_type, job_state in (("worker", None), ("worker", "callback_pending"), ("manager", "succeeded")):
        authored = guarded(f.p, type=node_type)
        if job_state == "callback_pending":
            authored["nodes"][1]["execution"] = "callback"
        authored["edges"][0]["push_files"] = ["fixture.txt"]
        run, _ = queue_after_approval(f, f.save(authored, policy={"file_handoff": True}), upload=True)
        attempt_id, job_id = cut_after_attempt(f, run, job_state)
        f.api("POST", f"{RUNS}/{run['id']}/pause")
        effects = f.protected.effects()
        f.restart()
        f.run_state(run, "recovery_required")
        assert f.db.get_workflow_node(attempt_id)["state"] == "interrupted"
        if job_state == "callback_pending":
            assert f.db.get_job(job_id)["state"] == "running"
        assert resume(f, run, status=400) == {"error": "workflow run requires explicit retry_interrupted authorization"}
        assert f.protected.effects() == effects

        # Cut a second time after authorization durably requeues but before the new attempt.
        with patch.object(f.runtime.workflows, "_spawn_thread") as spawn:
            resume(f, run, retry=True)
            spawn.assert_called_once()
        assert f.db.get_workflow_run(run["id"], private=True)["counters"][VISITS]["W"]["attempt_ids"] == [attempt_id]
        f.restart()
        f.run_state(run, "recovery_required")
        assert f.protected.effects() == effects
        with f.denied("workflow", **replay_audit(run, attempt_id, job_id)):
            resume(f, run, retry=True)
            f.workflow_denial(run, "W", REPLAY)
        assert f.attempts(run, "W")[-1]["job_id"] is None

    # The ordinary recovery path remains available to an unmarked worker.
    f.set_flag(False)
    definition = f.save(guarded(f.p))
    run, _ = queue_after_approval(f, definition)
    cut_after_attempt(f, run, None)
    f.restart()
    f.run_state(run, "recovery_required")
    effects = len(f.protected.effects())
    resume(f, run, retry=True)
    f.run_state(run, "succeeded")
    assert len(f.protected.effects()) == effects + 1

    # Resume a pre-G4 visit directly so the prior attempt is still running at admission.
    run, _ = queue_after_approval(f, definition)
    attempt_id, job_id = cut_after_attempt(f, run, None)
    strip_visit_map(f, run)
    f.api("POST", f"{RUNS}/{run['id']}/pause")
    assert f.db.get_workflow_node(attempt_id)["state"] == "running"
    assert VISITS not in f.db.get_workflow_run(run["id"], private=True)["counters"]
    f.set_flag()
    with f.denied("workflow", **replay_audit(run, attempt_id, job_id)):
        resume(f, run)
        f.workflow_denial(run, "W", REPLAY)
    f.set_flag(False)

    # Reconciliation of a pre-G4 row leaves an interrupted attempt without a visit map.
    run, _ = queue_after_approval(f, definition)
    attempt_id, job_id = cut_after_attempt(f, run, None)
    strip_visit_map(f, run)
    f.restart()
    f.run_state(run, "recovery_required")
    assert f.db.get_workflow_node(attempt_id)["state"] == "interrupted"
    assert VISITS not in f.db.get_workflow_run(run["id"], private=True)["counters"]
    f.set_flag()
    with f.denied("workflow", **replay_audit(run, attempt_id, job_id)):
        resume(f, run, retry=True)
        f.workflow_denial(run, "W", REPLAY)
    f.set_flag(False)

    # An open prior visit with no retry marker is allowed through submit while unmarked.
    # Once marked, outbound admission must use persisted evidence, not retry provenance.
    run, _ = queue_after_approval(f, definition)
    attempt_id, job_id = cut_after_attempt(f, run, None)
    f.db.update_workflow_node(attempt_id, state="failed", error="previous turn failed")
    f.api("POST", f"{RUNS}/{run['id']}/pause")
    assert "recovery" not in f.db.get_workflow_run(run["id"])["counters"]
    with patch.object(f.runtime.jobs, "_start_thread") as start:
        resume(f, run)
        wait(lambda: start.call_args, "outbound queued")
        queued_id, = start.call_args.args
    assert f.db.get_job(queued_id)["state"] == "queued"
    f.set_flag()
    with f.denied("workflow", **replay_audit(run, attempt_id, job_id)):
        f.runtime.jobs._start_thread(queued_id)
        f.workflow_denial(run, "W", REPLAY)
    assert f.job_done({"id": queued_id}, "failed")["error"] == REPLAY

    # Exercise the submit boundary independently (no push intent, no outbound job).
    run, _ = queue_after_approval(f, definition)
    attempt_id, job_id = cut_after_attempt(f, run, None)
    f.db.update_workflow_node(attempt_id, state="failed", error="previous turn failed")
    f.api("POST", f"{RUNS}/{run['id']}/pause")
    before = len(f.db.list_jobs())
    with f.denied("workflow", **replay_audit(run, attempt_id, job_id)):
        resume(f, run)
        f.workflow_denial(run, "W", REPLAY)
    assert len(f.db.list_jobs()) == before


def check_paused_failure_replay(f):
    for marked, timeout, pre_g4 in ((True, False, False), (True, True, False),
                                   (False, False, False), (False, False, True)):
        f.set_flag(marked)
        definition = f.save(guarded(f.p), policy={"stop_on_first_failure": True})
        run = f.start(definition)
        approval = f.approval(run)
        reply = f.protected.plan(hold=True, truncated=True)
        f.runtime.jobs.max_stream_seconds = 0.8 if timeout else 4
        before = len(f.protected.effects())
        try:
            f.decide(approval)
            reply.wait()
            f.api("POST", f"{RUNS}/{run['id']}/pause")
            if not timeout:
                reply.release.set()
            f.idle()
            prior, = f.attempts(run, "W")
            assert prior["state"] == "failed"
            failed_job = f.job_done({"id": prior["job_id"]}, "failed")
            if timeout:
                assert "deadline" in failed_job["error"], failed_job
            else:
                assert failed_job["error"] == "worker stream ended without a terminal [DONE] frame", failed_job
            paused = f.run_state(run, "paused")
            assert paused["current_nodes"] == ["W"] and "recovery" not in paused["counters"]
            assert len(f.protected.effects()) == before + 1
        finally:
            reply.release.set()
            f.runtime.jobs.max_stream_seconds = 4
        if pre_g4:
            strip_visit_map(f, run)
            f.set_flag()
        if marked or pre_g4:
            with f.denied("workflow", **replay_audit(run, prior["id"], prior["job_id"])):
                resume(f, run)
                f.workflow_denial(run, "W", REPLAY)
        else:
            resume(f, run)
            f.run_state(run, "succeeded")
            assert len(f.protected.effects()) == before + 2
            assert len(f.attempts(run, "W")) == 2

    f.set_flag()
    definition = f.save(guarded(f.p, execution="callback"), policy={"stop_on_first_failure": True})
    run = f.start(definition)
    approval = f.approval(run)
    jobs = f.runtime.jobs
    # Sweep explicitly so the short deadline cannot race the pause.
    jobs.stop_callback_reaper()
    before = len(f.protected.effects())
    reply = f.protected.plan()
    with patch.object(jobs, "callback_timeout_seconds", 1), patch.object(jobs, "callback_reap_grace_seconds", 0):
        f.decide(approval)
        reply.wait()
        prior, = f.attempts(run, "W")
        job_id = prior["job_id"]
        wait(lambda: job_id not in jobs._threads, "callback dispatch to unwind")
        pending = f.db.get_job(job_id)
        assert pending["state"] == "running" and pending["callback_deadline_at"], pending
        f.api("POST", f"{RUNS}/{run['id']}/pause")
        assert wait(jobs.reap_callback_jobs, "callback deadline sweep") == 1
        assert f.job_done({"id": job_id}, "failed")["error"] == (
            f"no worker callback before deadline {pending['callback_deadline_at']}"
        )
        f.idle()
    prior, = f.attempts(run, "W")
    assert prior["state"] == "failed" and f.run_state(run, "paused")["current_nodes"] == ["W"]
    assert len(f.protected.effects()) == before + 1
    with f.denied("workflow", **replay_audit(run, prior["id"], job_id)):
        resume(f, run)
        f.workflow_denial(run, "W", REPLAY)

    # A separate successful branch returns to G after W's failure was checkpointed.
    f.set_flag(False)
    authored = graph("G", [gate(), worker("W", f.p), worker("A", f.n)],
                     edge("G", "W"), edge("G", "A"), edge("A", "G", bound("A", 2)))
    run = f.start(f.save(authored, policy={"stop_on_first_failure": False}))
    first = f.approval(run)
    f.protected.plan(truncated=True)
    f.decide(first)
    second = f.approval(run)
    assert second["id"] != first["id"]
    prior, = f.attempts(run, "W")
    assert prior["state"] == "failed" and prior["job_id"]
    assert f.run_state(run, "waiting_for_human")["counters"]["failed_nodes"] == [
        {"node": "W", "error": prior["error"]},
    ]
    strip_visit_map(f, run)
    f.set_flag()
    before = f.protected.effects()
    f.decide(second)
    terminal = f.run_state(run, "failed")
    assert terminal["error"] == "workflow nodes failed: W", terminal
    prior, revisit = f.attempts(run, "W")
    assert revisit["attempt"] == 2 and revisit["state"] == "succeeded" and revisit["job_id"], revisit
    assert len(f.protected.effects()) == len(before) + 1


def check_worker_gate_context(f):
    f.set_flag()
    workspace_a = f.db.get_workspace(f.ws)
    f.api("DELETE", f"/api/workspaces/{f.ws}")
    router = f.runtime.jobs.router
    resolve = router.resolve

    def check_workspace_change(prepared_id, replacement):
        run = f.start(f.save(guarded(f.p, workspace_id=prepared_id)))
        approval = f.approval(run)

        def resolve_at_submit(payload):
            assert (payload["worker_id"], payload.get("workspace_id")) == (f.p, prepared_id), payload
            destination = f.db.upsert_workspace(replacement)
            assert destination["id"] != prepared_id, destination
            # The prepared payload pins A, so inject the switch at submit's route lookup.
            if prepared_id is not None:
                payload = {**payload, "workspace_id": destination["id"]}
            decision = resolve(payload)
            assert (decision.worker["id"], decision.workspace["id"]) == (f.p, destination["id"]), decision
            return decision

        with patch.object(router, "resolve", side_effect=resolve_at_submit):
            with f.denied("workflow", run_id=run["id"], node_key="W"):
                f.decide(approval)
                f.workflow_denial(run, "W")
        assert f.attempts(run, "W")[-1]["job_id"] is None

    check_workspace_change(None, workspace_a)
    check_workspace_change(f.ws, {"worker_id": f.p, "workspace_key": "replacement",
                                  "workspace_dir": str(f.root / "replacement")})

    workspace = f.db.upsert_workspace({"worker_id": f.n, "workspace_key": "reassigned",
                                       "workspace_dir": str(f.root / "reassigned")})
    run = f.start(f.save(guarded(None, workspace_id=workspace["id"])))
    approval = f.approval(run)
    runner = f.runtime.workflows
    prepare = runner._prepare_worker_node_payload

    def reassign_workspace(*args, **kwargs):
        payload = prepare(*args, **kwargs)
        assert (payload["worker_id"], payload["workspace_id"]) == (f.n, workspace["id"]), payload
        updated = f.db.upsert_workspace({**workspace, "worker_id": f.p})
        assert (updated["worker_id"], updated["id"]) == (f.p, workspace["id"]), updated
        return payload

    with patch.object(runner, "_prepare_worker_node_payload", side_effect=reassign_workspace):
        with f.denied("workflow", run_id=run["id"], node_key="W"):
            f.decide(approval)
            f.workflow_denial(run, "W")
    assert f.attempts(run, "W")[-1]["job_id"] is None

    run = f.start(f.save(guarded(f.p)))
    approval = f.approval(run)

    def remove_current_attempt(*args, **kwargs):
        payload = prepare(*args, **kwargs)
        counters = f.db.get_workflow_run(run["id"], private=True)["counters"]
        attempt, = f.attempts(run, "W")
        attempts = counters[VISITS]["W"]["attempt_ids"]
        assert attempts == [attempt["id"]], attempts
        # Keep a valid list so only the current-attempt membership check can deny it.
        attempts.clear()
        write_run_counters(f, run, counters)
        return payload

    with patch.object(runner, "_prepare_worker_node_payload", side_effect=remove_current_attempt):
        with f.denied("workflow", run_id=run["id"], node_key="W"):
            f.decide(approval)
            f.workflow_denial(run, "W")
    assert f.attempts(run, "W")[-1]["job_id"] is None


def check_smoke_paths(f):
    baseline = len(f.protected.effects())
    f.job_done(f.job(worker_id=f.p))
    f.set_flag()
    with f.denied("job", actor="admin"):
        assert f.api("POST", JOBS, {"prompt": "smoke", "worker_id": f.p}, status=403) == refusal(f.p)
    for execution in ("stream", "callback"):
        run = f.start(f.save(guarded(f.p, execution=execution)))
        f.decide(f.approval(run))
        if execution == "callback":
            job_id = wait(lambda run=run: next((node["job_id"] for node in f.attempts(run, "W") if node["job_id"]), None),
                          "guarded callback job link")
            f.callback(f.protected, {"id": job_id})
        f.run_state(run, "succeeded")
    assert len(f.protected.effects()) == baseline + 3
    f.set_flag(False)
    enable, clear = f.audit(CHANGED, f.p)
    f.assert_audit(enable, {"old": False, "new": True}, "admin")
    f.assert_audit(clear, {"old": True, "new": False}, "admin")
    assert len(f.protected.effects()) == baseline + 3
    f.job_done(f.job(worker_id=f.p))
    assert len(f.protected.effects()) == baseline + 4


def builder_roles(f, *, protected="workflow_builder", normal="workflow_builder"):
    for worker_id, mock, name, role in ((f.p, f.protected, "A protected", protected),
                                       (f.n, f.normal, "Z normal", normal)):
        f.api("POST", WORKERS, {"id": worker_id, "name": name, "base_url": mock.url,
                               "role": role, "tags": ["fixture"]}, status=201)


def check_builder(f):
    builder_roles(f)
    valid = guarded(f.n)
    unresolved = graph("W", [worker("W", role="fixture")])
    definition = f.save(valid)
    path = f"{FLOWS}/{definition['id']}"
    malformed = {"graph": {"start": "missing", "nodes": []}}
    draft_request = {"plain_language_prompt": "Create a workflow"}
    requests = (
        (f"{FLOWS}/draft", draft_request),
        (f"{path}/suggest-triggers", {}),
        (f"{path}/explain", {}),
        (f"{FLOWS}/suggest-workers", {"graph": unresolved}),
        (f"{path}/repair", malformed),
    )
    f.set_flag()
    all_jobs = f.db.list_jobs()
    normal_effects = f.normal.effects()
    for route, body in requests:
        with f.denied("builder", actor="admin"):
            assert f.api("POST", route, body, status=403) == refusal(f.p)
    assert f.db.list_jobs() == all_jobs and f.normal.effects() == normal_effects

    with ThreadPoolExecutor(max_workers=1) as executor:
        for route, body in requests:
            f.set_flag(False)
            with delay_dispatch(f, lambda job: job["worker_id"] == f.p) as (queued, released):
                before = len(f.db.list_jobs())
                future = executor.submit(f.api, "POST", route, body, status=403)
                wait(lambda: queued, "builder dispatch queue")
                assert len(queued) == 1 and f.db.get_job(queued[0])["state"] == "queued"
                f.set_flag()
                with f.denied("builder", actor="admin"):
                    released.set()
                    assert future.result(timeout=5) == refusal(f.p)
                assert len(queued) == 1 and len(f.db.list_jobs()) == before + 1
                assert f.job_done({"id": queued[0]}, "failed")["error"] == "worker_gate_required"
                assert f.normal.effects() == normal_effects

    effects = f.protected.effects()
    assert f.api("POST", f"{path}/repair", {})["draft"]["graph"] == valid
    assert f.api("POST", f"{FLOWS}/suggest-workers", {"graph": valid}) == {"suggestions": []}
    assert f.protected.effects() == effects and f.normal.effects() == normal_effects

    builder_roles(f, protected="fixture", normal="fixture")
    assert f.api("POST", f"{path}/explain", {})["explanation"]
    assert f.api("POST", f"{FLOWS}/suggest-workers", {"graph": unresolved})["suggestions"]
    missing = "No workflow_builder worker configured; add a worker with role or tag workflow_builder"
    for route, body in ((f"{FLOWS}/draft", draft_request), (f"{path}/suggest-triggers", {}), (f"{path}/repair", malformed)):
        assert f.api("POST", route, body, status=400) == {"error": missing}
    assert f.protected.effects() == effects and f.normal.effects() == normal_effects

    builder_roles(f, protected="fixture")
    unguarded = graph("W", [worker("W", f.p)])
    f.normal.plan(text=json.dumps(draft(unguarded)))
    f.normal.plan(text=json.dumps(draft(valid)))
    fixed = f.api("POST", f"{FLOWS}/draft", draft_request, status=201)["draft"]
    assert fixed["graph"] == valid and any("workflow_worker_gate_required" in text for text in fixed["warnings"])
    assert len(f.normal.effects()) == len(normal_effects) + 2
    f.normal.plan(text=json.dumps(draft(valid)))
    assert f.api("POST", f"{path}/repair", malformed)["draft"]["graph"] == valid
    before = len(f.audit(DENIED))
    f.normal.plan(status=400, text="worker_gate_required")
    result = f.api("POST", f"{path}/explain", {}, status=400)
    assert set(result) == {"error"} and "worker_gate_required" in result["error"], result
    assert len(f.normal.effects()) == len(normal_effects) + 4
    assert len(f.audit(DENIED)) == before and f.protected.effects() == effects


def check_worker_shape(f):
    for value in (False, True):
        changed = f.set_flag(value)
        path = f"{WORKERS}/{f.p}"

        def matching(result):
            if "worker" in result:
                return result["worker"]
            return next(item for item in result["workers"] if item["id"] == f.p)

        rows = [
            changed,
            matching(f.api("GET", WORKERS)),
            matching(f.api("GET", path, role="viewer")),
            matching(f.api("POST", WORKERS, {"id": f.p, "name": "A protected", "base_url": f.protected.url,
                                            "gate_required": not value}, status=201)),
            matching(f.api("POST", f"{path}/poll")),
            matching(f.api("POST", f"{WORKERS}/poll")),
            matching(f.api("POST", f"{path}/sync-mode", {"sync_mode": "tunnel"})),
        ]
        assert all(row["gate_required"] is value for row in rows), rows
        if value:
            with f.denied("route_preview"):
                assert f.api("POST", PREVIEW, {"worker_id": f.p}, status=403) == refusal(f.p)
        else:
            assert f.api("POST", PREVIEW, {"worker_id": f.p})["worker"]["gate_required"] is False

    old_stamp = "2000-01-01T00:00:00Z"
    with f.db.connect() as conn:
        conn.execute("UPDATE workers SET updated_at=? WHERE id=?", (old_stamp, f.p))
    changed, = f.audit(CHANGED, f.p)
    f.assert_audit(changed, {"old": False, "new": True}, "admin")
    assert f.set_flag()["updated_at"] == old_stamp
    assert f.audit(CHANGED, f.p) == [changed]

    setter = f"{WORKERS}/{f.p}/gate-required"
    for body in ({}, {"gate_required": True, "extra": False}, {"gate_required": 1},
                 {"gate_required": "true"}, {"gate_required": None}, [], [True]):
        assert f.api("POST", setter, body, status=400) == {"error": "invalid_gate_required"}
    for raw in (b"{", b"null", b'{"gate_required":false,"gate_required":true}'):
        assert f.raw("POST", setter, raw, status=400) == {"error": "invalid_gate_required"}
    assert f.raw("POST", f"{WORKERS}/missing/gate-required", b"{", status=404) == {"error": "not found"}
    for role in ("operator", "viewer", "auditor", "approver"):
        assert f.api("POST", setter, {"gate_required": False}, role=role, status=403) == {"error": "forbidden"}
    assert f.api("POST", setter, {"gate_required": False}, role=None, status=401) == {"error": "unauthorized"}
    assert f.audit(CHANGED, f.p) == [changed]

    original = f.db._append_audit

    def fail_audit(conn, action, *args, **kwargs):
        if action in {CHANGED, "worker.delete"}:
            raise RuntimeError("injected audit failure")
        return original(conn, action, *args, **kwargs)

    with patch.object(f.db, "_append_audit", side_effect=fail_audit):
        assert f.api("POST", setter, {"gate_required": False}, status=500) == {"error": "injected audit failure"}
        assert f.api("DELETE", f"{WORKERS}/{f.p}", status=500) == {"error": "injected audit failure"}
    assert f.db.worker_gate_required(f.p) and f.db.get_worker(f.p)["updated_at"] == old_stamp
    assert not f.audit("worker.delete", f.p) and f.audit(CHANGED, f.p) == [changed]

    for value in (True, False):
        assert f.api("DELETE", f"{WORKERS}/{f.p}") == {"deleted": True}
        f.assert_audit(f.audit("worker.delete", f.p)[-1], {"gate_required": value}, "admin")
        created = f.api("POST", WORKERS, {"id": f.p, "name": "A protected", "base_url": f.protected.url,
                                        "gate_required": True}, status=201)["worker"]
        assert created["id"] == f.p and created["gate_required"] is False
    assert len(f.audit("worker.delete", f.p)) == 2
    f.job_done(f.job(worker_id=f.p))
    f.set_flag()
    assert f.api("DELETE", f"{WORKERS}/{f.p}", status=400) == {
        "error": "worker has 1 job(s) in history; deletion is blocked to preserve the audit trail",
    }
    assert len(f.audit("worker.delete", f.p)) == 2 and f.db.worker_gate_required(f.p)

    path = f.root / "legacy.sqlite"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        for version, migration in enumerate(MIGRATIONS[:19], 1):
            if callable(migration):
                migration(conn)
            else:
                conn.executescript(migration)
            conn.execute("INSERT INTO schema_version VALUES (?, ?)", (version, old_stamp))
        assert "gate_required" not in {row["name"] for row in conn.execute("PRAGMA table_info(workers)")}
        conn.execute("INSERT INTO workers(id, name, base_url, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                     ("legacy", "Legacy worker", f.normal.url, old_stamp, old_stamp))
    migrated = Database(path)
    old = migrated.get_worker("legacy")
    assert old["gate_required"] == 0 and _public_worker(old)["gate_required"] is False
    assert migrated.verify_audit_chain()["ok"]


def fill_preview_window(f, target, expiry):
    limiter = f.runtime.jobs
    with limiter._preview_denials_lock:
        table = limiter._preview_denials
        assert list(table) == [target], table
        table.update({f"synthetic-{index}": expiry for index in range(1023)})
        return dict(table)


def check_preview_dedup(f):
    for target in (f.p, f.n):
        f.set_flag(target=target)
    clock = SimpleNamespace(now=100.0)
    effects = f.protected.effects(), f.normal.effects()

    def preview(case):
        target, role = case
        return f.api("POST", PREVIEW, {"worker_id": target}, role=role, status=403)

    requests = [(target, role) for target in (f.p, f.n) for role in ("admin", "operator")] * 4
    with patch("atlas.jobs.time", SimpleNamespace(monotonic=lambda: clock.now)):
        with ThreadPoolExecutor(max_workers=6) as executor:
            assert list(executor.map(preview, requests)) == [refusal(target) for target, _ in requests]
        for target in (f.p, f.n):
            row, = f.audit(DENIED, target)
            f.assert_audit(row, {"source": "route_preview"})
        clock.now = 159.99
        assert preview((f.p, "admin")) == refusal(f.p)
        assert len(f.audit(DENIED, f.p)) == 1
        clock.now = 160.0
        with f.denied("route_preview", actor="operator"):
            assert preview((f.p, "operator")) == refusal(f.p)
        full = fill_preview_window(f, f.p, clock.now + 60)
        assert len(full) == 1024
        for target in (f.n, f.p, f.n):
            assert preview((target, "admin")) == refusal(target)
            assert f.runtime.jobs._preview_denials == full
        assert len(f.audit(DENIED, f.n)) == 1 and len(f.audit(DENIED, f.p)) == 2
        f.restart()
        assert not f.runtime.jobs._preview_denials
        with f.denied("route_preview", actor="admin"):
            assert preview((f.p, "admin")) == refusal(f.p)
    assert (f.protected.effects(), f.normal.effects()) == effects


def check_non_preview_audit(f):
    f.set_flag()
    with f.denied("route_preview"):
        assert f.api("POST", PREVIEW, {"worker_id": f.p}, status=403) == refusal(f.p)
    table = fill_preview_window(f, f.p, time.monotonic() + 60)
    f.set_flag(target=f.n)
    assert f.api("POST", PREVIEW, {"worker_id": f.n}, status=403) == refusal(f.n)
    assert not f.audit(DENIED, f.n)
    for target in (f.p, f.n):
        for _ in range(2):
            with f.denied("job", target=target, actor="operator"):
                assert f.api("POST", JOBS, {"prompt": "repeat", "worker_id": target},
                             role="operator", status=403) == refusal(target)
    f.set_flag(False, f.n)
    definition = f.save(graph("W", [worker("W", role="fixture", tags=["privileged"])]))
    for _ in range(2):
        run = f.start(definition, hold=True)
        with f.denied("workflow", actor="admin", run_id=run["id"], node_key="W"):
            resume(f, run)
            f.workflow_denial(run, "W")
    builder_roles(f, normal="fixture")
    for _ in range(2):
        with f.denied("handoff"):
            assert f.api("POST", JOBS, {"worker_id": f.n, "prompt": "handoff", "handoff": {
                "worker_id": f.p, "enabled": True,
            }}, status=403) == refusal(f.p)
        with f.denied("builder"):
            assert f.api("POST", f"{FLOWS}/draft", {"plain_language_prompt": "Create workflow"},
                         status=403) == refusal(f.p)
    assert f.runtime.jobs._preview_denials == table
    assert not f.db.list_jobs() and not f.normal.effects()


def check_public_projection(f):
    ordinary = f.save(graph("W", [worker("W", f.n)]))
    trigger = f.api("POST", TRIGGERS, {"workflow_definition_id": ordinary["id"], "type": "manual"},
                    status=201)["trigger"]
    start_background = f.runtime.workflows._start_background
    for via_trigger in (False, True):
        reply = f.normal.plan(hold=True)

        def wait_for_private_visit(run_id, authored, policy, inputs, reply=reply):
            start_background(run_id, authored, policy, inputs)
            reply.wait()
            assert f.db.get_workflow_run(run_id, private=True)["counters"][VISITS]["W"]["attempt_ids"]

        try:
            with patch.object(f.runtime.workflows, "_start_background", side_effect=wait_for_private_visit):
                if via_trigger:
                    run = f.api("POST", f"{TRIGGERS}/{trigger['id']}/fire", {}, status=202)["run"]
                else:
                    run = f.start(ordinary)
            assert run["state"] == "running"
        finally:
            reply.release.set()
        f.run_state(run, "succeeded")

    f.set_flag()
    definition = f.save(guarded(f.p))
    callback_url = f.normal.url + "/completion"
    for cancel in (True, False):
        run = f.start(definition, input={"_meta": {"reply": {"mode": "webhook", "callback_url": callback_url}}})
        approval = f.approval(run)
        reply = f.protected.plan(hold=True)
        try:
            f.decide(approval)
            reply.wait()
            private = f.db.get_workflow_run(run["id"], private=True)
            visit = private["counters"][VISITS]["W"]
            attempt_id, = visit["attempt_ids"]
            assert attempt_id == f.attempts(run, "W")[0]["id"] and visit["visit_id"]
            # Even the exact approved, in-flight tuple is not accepted as public authority.
            guessed = {"run_id": run["id"], "node_key": "W", "workflow_node_id": attempt_id,
                       "worker_id": f.p, "workspace_id": f.ws}
            with f.denied("job", actor="operator"):
                assert f.api("POST", JOBS, {"prompt": "reuse", **guessed, "gate_context": guessed},
                             role="operator", status=403) == refusal(f.p)
            result = f.api("GET", RUNS, role="viewer")
            assert any(row["id"] == run["id"] for row in result["runs"])
            f.api("GET", f"{RUNS}/{run['id']}", role="viewer")
            f.api("GET", f"{RUNS}/{run['id']}/events", role="viewer")
            f.api("POST", f"{RUNS}/{run['id']}/pause")
            resume(f, run)
            if cancel:
                f.api("POST", f"{RUNS}/{run['id']}/cancel")
        finally:
            reply.release.set()
        f.run_state(run, "cancelled" if cancel else "succeeded")
        if not cancel:
            posted = wait(lambda run_id=run["id"]: [body for body in f.normal.webhooks if body.get("run_id") == run_id],
                          "completion webhook")
            assert len(posted) == 1
            assert_public(posted[0])
        assert_public(f.db.list_workflow_events(run["id"]))
    f.api("GET", "/api/audit?limit=500", role="auditor")
    assert_public([row["details"] for row in f.db.list_audit(1000)])


@contextmanager
def checked_case(name):
    with TemporaryDirectory(prefix="atlas-g4-") as tmp, ExitStack() as stack:
        fixture = Fixture(stack, Path(tmp))
        yield fixture
        fixture.idle()
        assert fixture.db.verify_audit_chain()["ok"], name
    print(f"  {name} ok", flush=True)


def main():
    with checked_case("check_route_refusals") as f:
        check_route_refusals(f)
    with checked_case("check_graph_rules") as f:
        check_graph_rules(f)
    with checked_case("check_entry_points") as f:
        check_entry_points(f)
    with checked_case("check_guard_qualification") as f:
        check_guard_qualification(f)
    with checked_case("check_flag_timing") as f:
        check_flag_timing(f)
    with checked_case("check_never_dispatched_recovery") as f:
        check_never_dispatched_recovery(f)
    with checked_case("check_dispatched_replay") as f:
        check_dispatched_replay(f)
    with checked_case("check_paused_failure_replay") as f:
        check_paused_failure_replay(f)
    with checked_case("check_worker_gate_context") as f:
        check_worker_gate_context(f)
    with checked_case("check_smoke_paths") as f:
        check_smoke_paths(f)
    with checked_case("check_builder") as f:
        check_builder(f)
    with checked_case("check_worker_shape") as f:
        check_worker_shape(f)
    with checked_case("check_preview_dedup") as f:
        check_preview_dedup(f)
    with checked_case("check_non_preview_audit") as f:
        check_non_preview_audit(f)
    with checked_case("check_public_projection") as f:
        check_public_projection(f)
    print("gate-required check ok")


if __name__ == "__main__":
    main()
