"""E1: evidence references and an independent, HTTP-level role/route contract."""

from __future__ import annotations

import ast
import re
import shlex
import sys
import threading
import time
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.app import AtlasHttpServer, AtlasRuntime
from atlas.config import Config
from check_auth import WORKER_TOKEN, MockThClawsHandler
from check_lib import request_json

LEVELS = {"enforced-atlas", "enforced-worker", "declared", "not-guaranteed"}
JOIN_GRAPH = {"start": "done", "nodes": [{"id": "done", "type": "join", "mode": "all"}], "edges": []}
ROLES = ("admin", "operator", "viewer", "auditor", "approver")

# Expectations are hand-written product policy, independent of Atlas's permission map.
# Columns: admin, operator, viewer, auditor, approver. Each route exercises a real handler.
ROLE_ROUTES = (
    ("POST", "/api/approvals/{approval}/approve", {}, (True, True, False, False, True)),
    ("POST", "/api/approvals/{approval}/reject", {}, (True, True, False, False, True)),
    ("POST", "/api/approvals/{approval}/choose", {"choice": "yes"}, (True, True, False, False, True)),
    ("POST", "/api/jobs", {"worker_id": "{worker}", "conversation_id": "{conversation}", "prompt": "role check"}, (True, True, False, False, False)),
    ("POST", "/api/jobs/{job}/cancel", {}, (True, True, False, False, False)),
    ("POST", "/api/routes/resolve", {"worker_id": "{worker}"}, (True, True, False, False, False)),
    ("POST", "/api/workflow-runs", {"workflow_definition_id": "{workflow}", "hold": True}, (True, True, False, False, False)),
    ("POST", "/api/workflow-runs/{run}/cancel", {}, (True, True, False, False, False)),
    ("POST", "/api/artifacts", {"run_id": "{run}", "key": "role", "kind": "text", "content": "check"}, (True, True, False, False, False)),
    ("POST", "/api/workflows", {"name": "Role check", "graph": JOIN_GRAPH}, (True, True, False, False, False)),
    ("PUT", "/api/workflows/{workflow}", {"name": "Updated role check"}, (True, True, False, False, False)),
    ("GET", "/api/audit", None, (True, False, False, True, False)),
    ("GET", "/api/audit/verify", None, (True, False, False, True, False)),
    ("GET", "/api/usage", None, (True, False, False, True, False)),
    ("GET", "/api/users", None, (True, False, False, False, False)),
    ("POST", "/api/users", {"username": "created-by-{role}", "password": "check-password", "role": "viewer"}, (True, False, False, False, False)),
    ("GET", "/api/tokens", None, (True, False, False, False, False)),
    ("POST", "/api/packs/import", {"schema_version": 1, "name": "Role pack", "version": "1", "workflows": [{"name": "Packed join", "graph": JOIN_GRAPH}]}, (True, True, False, False, False)),
    ("GET", "/api/packs", None, (True, True, True, True, True)),
    ("POST", "/api/workflow-triggers", {"workflow_definition_id": "{workflow}", "type": "manual"}, (True, True, False, False, False)),
    ("POST", "/api/workflow-triggers/{trigger}/fire", {}, (True, True, False, False, False)),
    ("POST", "/api/workers", {"id": "{worker}", "name": "Registry check", "base_url": "{worker_url}"}, (True, False, False, False, False)),
    ("POST", "/api/workers/{worker}/sync-mode", {"sync_mode": "disabled"}, (True, False, False, False, False)),
    ("POST", "/api/workers/{worker}/gate-required", {"gate_required": False}, (True, False, False, False, False)),
    ("POST", "/api/workers/poll", {}, (True, True, False, False, False)),
    ("POST", "/api/workers/{worker}/poll", {}, (True, True, False, False, False)),
    ("POST", "/api/workspaces", {"worker_id": "{worker}", "workspace_key": "role-{role}", "workspace_dir": "/tmp/role-check"}, (True, True, False, False, False)),
    ("GET", "/api/deliveries", None, (True, True, False, True, False)),
    ("POST", "/api/deliveries/{delivery}/retry", {}, (True, True, False, False, False)),
    ("GET", "/api/workflows", None, (True, True, True, True, True)),
    ("GET", "/api/me", None, (True, True, True, True, True)),
    ("POST", "/api/auth/logout", {}, (True, True, True, True, True)),
)


class SessionWorkerHandler(MockThClawsHandler):
    def do_POST(self) -> None:
        assert self.headers.get("Authorization") == f"Bearer {WORKER_TOKEN}"
        assert self.path == "/agent/run"
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = (b'event: session\ndata: {"session_id":"guarantee-session"}\n\n'
                b"event: text\ndata: ok\n\nevent: done\ndata: [DONE]\n\n")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def check_matrix() -> None:
    """Every Atlas enforcement citation must name a gate-run script and real function."""
    gate = (ROOT / "scripts/gate.sh").read_text(encoding="utf-8").replace("\\\n", " ")
    run_scripts = set()
    for line in gate.splitlines():
        words = shlex.split(line, comments=True)
        if len(words) >= 2 and words[0] == "python3" and words[1].endswith(".py"):
            run_scripts.add(words[1])

    ids: set[str] = set()
    header_seen = False
    matrix = (ROOT / "docs/specs/guarantee-matrix.md").read_text(encoding="utf-8")
    for line in matrix.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            assert "GM-" not in line.split("|", 1)[0], f"unparsed guarantee row: {line}"
            continue
        cells = [cell.strip().strip("`") for cell in line.strip("|").split("|")]
        assert len(cells) == 6, f"matrix row must have six columns: {line}"
        if cells == ["Id", "Claim", "Level", "Mechanism", "Proved by", "Limits"]:
            assert not header_seen, "matrix must contain one table"
            header_seen = True
            continue
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            continue
        row_id, _claim, level, _mechanism, proof, _limits = cells
        assert re.fullmatch(r"GM-\d{2,}", row_id), f"invalid guarantee id: {row_id}"
        assert row_id not in ids, f"duplicate guarantee id: {row_id}"
        ids.add(row_id)
        assert level in LEVELS, f"{row_id}: invalid level {level!r}"
        if level != "enforced-atlas":
            continue
        for citation in proof.split(";"):
            citation = citation.strip().strip("`")
            match = re.fullmatch(r"(scripts/[a-zA-Z0-9_]+\.py)::([a-zA-Z_]\w*)", citation)
            assert match, f"{row_id}: enforced-atlas needs script::function evidence, got {citation!r}"
            script, function = match.groups()
            assert script in run_scripts, f"{row_id}: {script} is not run by scripts/gate.sh"
            tree = ast.parse((ROOT / script).read_text(encoding="utf-8"), filename=script)
            functions = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
            assert function in functions, f"{row_id}: {script} has no function {function}"
            if function != "main":
                assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == function
                           for node in ast.walk(tree)), f"{row_id}: {script} never calls {function}"
    assert header_seen, "guarantee matrix table missing"
    assert len(re.findall(r"\|\s*GM-\d+\s*\|", matrix)) == len(ids), "unparsed guarantee table cell"
    assert {f"GM-{number:02}" for number in range(1, 22)} <= ids, "a seed guarantee row is missing"


def gate_definition(runtime: AtlasRuntime, choice: bool = False) -> dict:
    node = {"id": "gate", "type": "human_gate"}
    if choice:
        node["choices"] = [{"id": "yes", "label": "Yes"}]
    return runtime.db.create_workflow_definition(
        {"name": "Permission gate", "status": "active", "graph": {"start": "gate", "nodes": [node], "edges": []}}
    )


def check_role_routes(runtime: AtlasRuntime, base: str, worker_id: str) -> None:
    """Real users and bearer authentication; denials must originate in the permission layer."""
    worker = runtime.db.get_worker(worker_id)
    assert worker
    workflow = runtime.db.create_workflow_definition({"name": "Role run", "status": "active", "graph": JOIN_GRAPH})
    gates = {False: gate_definition(runtime), True: gate_definition(runtime, choice=True)}
    assert request_json(base, "GET", "/api/me")[0] == 401
    assert request_json(base, "GET", "/api/me", token="invalid")[0] == 401
    for index, role in enumerate(ROLES):
        before = {row["id"] for row in runtime.db.list_audit(10000)}
        user = runtime.db.create_user(role, "check-password", role)
        _, token = runtime.db.create_api_token(user["id"], "guarantee check")
        status, identity, _ = request_json(base, "GET", "/api/me", token=token)
        assert status == 200 and identity["user"]["username"] == role and identity["user"]["role"] == role
        conversation = runtime.db.create_conversation({"title": f"{role} session check"})
        for method, route, template, allowed in ROLE_ROUTES:
            ids = {"worker": worker_id, "worker_url": worker["base_url"], "workflow": workflow["id"],
                   "role": role, "conversation": conversation["id"]}
            if "{job}" in route:
                ids["job"] = runtime.db.create_job({"worker_id": worker_id, "prompt": "cancel fixture"})["id"]
            if "{run}" in route or (template and "{run}" in template.values()) or "{delivery}" in route:
                run = runtime.workflows.start_workflow(workflow["id"], hold=True)
                ids["run"] = run["id"]
            if "{trigger}" in route:
                ids["trigger"] = runtime.db.create_workflow_trigger({"workflow_definition_id": workflow["id"], "type": "manual"})["id"]
            if "{delivery}" in route:
                ids["delivery"] = runtime.db.create_delivery({"run_id": run["id"], "url": "http://127.0.0.1:1/blocked"})["id"]
            if "{approval}" in route:
                waiting = runtime.workflows.run_workflow(gates[route.endswith("/choose")]["id"])
                assert waiting["state"] == "waiting_for_human"
                ids["approval"] = runtime.db.list_approvals(state="pending", run_id=waiting["id"])[0]["id"]
            path = route.format(**ids)
            payload = None if template is None else {
                key: value.format(**ids) if isinstance(value, str) else value for key, value in template.items()
            }
            # All read roles are allowed; anonymous requests supply their deny expectation.
            assert request_json(base, method, path, payload)[0] == 401, (method, route)
            status, body, _ = request_json(base, method, path, payload, token)
            context = f"{role}: {method} {route} -> {status}"
            if allowed[index]:
                assert status not in (401, 403) and status < 500, context
                assert 200 <= status < 300, context  # real fixtures should reach the handler successfully
                if role == "approver" and "{approval}" in route:
                    outcome = {"approve": "approved", "reject": "rejected", "choose": "chosen"}[route.rsplit("/", 1)[1]]
                    rows = [row for row in runtime.db.list_audit(10000)
                            if row["action"] == f"approval.{outcome}" and row["resource_id"] == ids["approval"]]
                    assert len(rows) == 1 and rows[0]["actor"] == role, (context, rows)
                if route == "/api/jobs":
                    wait_for_idle(runtime)
                    assert runtime.db.get_job(body["job"]["id"])["state"] == "succeeded"
                    for action, resource_id in (("job.succeeded", body["job"]["id"]), ("session.bind", conversation["id"])):
                        rows = [row for row in runtime.db.list_audit(10000)
                                if row["action"] == action and row["resource_id"] == resource_id]
                        assert rows and all(row["actor"] == role for row in rows), (role, action, rows)
            else:
                assert status == 403 and body == {"error": "forbidden"}, context
                if "{approval}" in route:
                    assert runtime.db.get_approval(ids["approval"])["state"] == "pending", context
        wait_for_idle(runtime)
        entries = [row for row in runtime.db.list_audit(10000) if row["id"] not in before]
        if role in ("admin", "operator"):
            for action in ("approval.approved", "approval.rejected", "approval.chosen", "job.create",
                           "job.succeeded", "session.bind", "workflow_definition.create", "workflow_definition.update",
                           "workflow_run.create", "workflow.run_created_held", "workspace.upsert"):
                assert any(row["actor"] == role and row["action"] == action for row in entries), (role, action)
        if role == "admin":
            assert any(row["actor"] == role and row["action"] == "worker.poll" for row in entries)


def wait_for_idle(runtime: AtlasRuntime) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not runtime.jobs._threads and not runtime.workflows._threads:
            return
        time.sleep(0.01)
    raise AssertionError("job/workflow threads did not finish")


def check_audit_api(runtime: AtlasRuntime, base: str) -> None:
    """Characterize representative audited API actions."""
    user = runtime.db.create_user("audit-admin", "check-password", "admin")
    _, token = runtime.db.create_api_token(user["id"], "audit check")

    def mutate(method: str, path: str, payload: dict, *actions: str) -> dict:
        before_ids = {row["id"] for row in runtime.db.list_audit(10000)}
        status, body, _ = request_json(base, method, path, payload, token)
        assert 200 <= status < 300, (method, path, status, body)
        wait_for_idle(runtime)
        rows = [row for row in runtime.db.list_audit(10000) if row["id"] not in before_ids]
        for action in actions:
            matching = [row for row in rows if row["action"] == action]
            assert matching and all(row["actor"] == user["username"] for row in matching), (path, action, matching)
        return body

    # Representative writes across the audited families, through the authenticated handler.
    created = mutate("POST", "/api/users", {"username": "audit-user", "password": "check-password"}, "user.create")["user"]
    mutate("PUT", f"/api/users/{created['id']}", {"role": "auditor"}, "user.update")
    issued = mutate("POST", "/api/tokens", {"user_id": created["id"]}, "api_token.create")["token"]
    mutate("PUT", f"/api/tokens/{issued['id']}", {"name": "renamed"}, "api_token.update")
    mutate("DELETE", f"/api/tokens/{issued['id']}", {}, "api_token.revoke")
    mutate("DELETE", f"/api/users/{created['id']}", {}, "user.delete")
    worker = mutate("POST", "/api/workers", {"name": "Audit worker", "base_url": "http://127.0.0.1:1"}, "worker.upsert")["worker"]
    runtime.db.set_worker_sync_mode(worker["id"], "tunnel")
    mutate("POST", f"/api/workers/{worker['id']}/sync-mode", {"sync_mode": "disabled"}, "worker.sync_mode_changed")
    workspace = mutate("POST", "/api/workspaces", {"worker_id": worker["id"], "workspace_key": "audit", "workspace_dir": "/tmp/audit"}, "workspace.upsert")["workspace"]
    mutate("DELETE", f"/api/workspaces/{workspace['id']}", {}, "workspace.delete")
    mutate("DELETE", f"/api/workers/{worker['id']}", {}, "worker.delete")
    cancel_worker = runtime.db.upsert_worker({"name": "Cancel fixture", "base_url": "http://127.0.0.1:2"})
    job = runtime.db.create_job({"worker_id": cancel_worker["id"], "prompt": "cancel fixture"})
    mutate("POST", f"/api/jobs/{job['id']}/cancel", {}, "job.cancel_requested")
    mutate("POST", "/api/conversations", {"title": "Audit conversation"}, "conversation.create")
    workflow = mutate("POST", "/api/workflows", {"name": "Audit workflow", "status": "active", "graph": JOIN_GRAPH}, "workflow_definition.create")["workflow"]
    run = mutate("POST", "/api/workflow-runs", {"workflow_definition_id": workflow["id"], "hold": True,
                 "input": {"_meta": {"source": {"channel": "api"}}}},
                 "workflow_run.create", "workflow_run.provenance", "workflow.run_created_held")["run"]
    gate = gate_definition(runtime)
    mutate("POST", "/api/workflow-runs", {"workflow_definition_id": gate["id"]}, "approval.create")
    mutate("POST", "/api/artifacts", {"run_id": run["id"], "key": "audit", "kind": "text", "content": "check"}, "artifact.create")
    runtime.db.update_workflow_run(run["id"], state="recovery_required", current_nodes=["done"],
                                   counters={"recovery": {"interrupted": [{"node_key": "done"}]}})
    mutate("POST", f"/api/workflow-runs/{run['id']}/resume", {"retry_interrupted": True}, "workflow.recovery_retry_authorized")
    runtime.db.update_workflow_run(run["id"], input={"_meta": {"reply": {"callback_url": "http://127.0.0.1:1/blocked"}}})
    mutate("POST", f"/api/workflow-runs/{run['id']}/deliver", {}, "delivery.create", "delivery.blocked")
    trigger = mutate("POST", "/api/workflow-triggers", {"workflow_definition_id": workflow["id"], "type": "manual"}, "workflow_trigger.create")["trigger"]
    mutate("PUT", f"/api/workflow-triggers/{trigger['id']}", {"name": "renamed"}, "workflow_trigger.update")
    mutate("DELETE", f"/api/workflow-triggers/{trigger['id']}", {}, "workflow_trigger.delete")
    mutate("PUT", f"/api/workflows/{workflow['id']}", {"status": "disabled"}, "workflow_definition.update", "workflow_definition.status_change")
    mutate("DELETE", f"/api/workflows/{workflow['id']}", {}, "workflow_definition.delete")
    before = runtime.db.list_audit(10000)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        for path in ("/api/audit", f"/api/audit/{before[0]['id']}"):
            status, _, _ = request_json(base, method, path, {}, token)
            assert status in (404, 405), (method, path, status)
    assert runtime.db.list_audit(10000) == before, "audit rewrite attempt changed the log"
    mutate("POST", "/api/auth/logout", {}, "api_token.revoke", "auth.logout")


def check_policy_caps(runtime: AtlasRuntime, worker_id: str) -> None:
    """Exercise the three count guards independently through real worker dispatches."""
    graph = {
        "start": "work",
        "nodes": [{"id": "work", "type": "worker", "worker_id": worker_id, "prompt": "cap check"}],
        "edges": [{"from": "work", "to": "work", "condition": {"type": "max_iterations_below", "node": "work", "max": 3}}],
    }
    for cap in ("max_jobs", "max_iterations", "max_attempts_per_node"):
        before = len(runtime.db.list_jobs())
        run = runtime.workflows.run_graph(graph, {cap: 1})
        assert run["state"] == "failed" and f"{cap} exceeded" in run["error"], (cap, run)
        assert len(runtime.db.list_jobs()) == before + 1, cap
    wait_for_idle(runtime)


def check_gate_restart(config: Config, worker_url: str) -> None:
    """Restart preserves the gate's dispatch barrier; approval releases exactly one job."""
    runtime = AtlasRuntime(config)
    try:
        worker = runtime.db.upsert_worker({"name": "Restart mock", "base_url": worker_url, "token": WORKER_TOKEN})
        definition = runtime.db.create_workflow_definition({"name": "Restart gate", "status": "active", "graph": {
            "start": "gate", "nodes": [{"id": "gate", "type": "human_gate"},
                                       {"id": "work", "type": "worker", "worker_id": worker["id"], "prompt": "after approval"}],
            "edges": [{"from": "gate", "to": "work"}],
        }})
        waiting = runtime.workflows.run_workflow(definition["id"])
        approval = runtime.db.list_approvals(state="pending", run_id=waiting["id"])[0]
        assert not runtime.db.list_jobs()
    finally:
        runtime.close()
    reopened = AtlasRuntime(config)
    try:
        assert reopened.db.get_workflow_run(waiting["id"])["state"] == "waiting_for_human"
        assert reopened.db.get_approval(approval["id"])["state"] == "pending"
        assert not reopened.db.list_jobs()
        reopened.workflows.approve_approval(approval["id"])
        wait_for_idle(reopened)
        jobs = reopened.db.list_jobs()
        assert len(jobs) == 1 and jobs[0]["state"] == "succeeded", jobs
        assert reopened.db.get_workflow_run(waiting["id"])["state"] == "succeeded"
    finally:
        reopened.close()


def main() -> None:
    check_matrix()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        config = Config(host="127.0.0.1", port=0, db_path=root / "atlas.sqlite", api_token=None,
                        enable_loopback_without_token=False, secret_key="guarantee-check-secret",
                        request_timeout_seconds=2, upload_dir=root / "uploads")
        worker_server = ThreadingHTTPServer(("127.0.0.1", 0), SessionWorkerHandler)
        worker_thread = threading.Thread(target=worker_server.serve_forever, daemon=True)
        worker_thread.start()
        try:
            worker_url = f"http://127.0.0.1:{worker_server.server_address[1]}"
            check_gate_restart(replace(config, db_path=root / "restart.sqlite", upload_dir=root / "restart-uploads"), worker_url)
            runtime = AtlasRuntime(config)
            try:
                worker = runtime.db.upsert_worker({"name": "Guarantee mock", "base_url": f"http://127.0.0.1:{worker_server.server_address[1]}", "token": WORKER_TOKEN})
                server = AtlasHttpServer(("127.0.0.1", 0), runtime)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{server.server_address[1]}"
                    check_role_routes(runtime, base, worker["id"])
                    check_audit_api(runtime, base)
                    check_policy_caps(runtime, worker["id"])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)
                    wait_for_idle(runtime)
            finally:
                runtime.close()
        finally:
            worker_server.shutdown()
            worker_server.server_close()
            worker_thread.join(timeout=2)
    print("guarantee matrix and role routes check ok")


if __name__ == "__main__":
    main()
