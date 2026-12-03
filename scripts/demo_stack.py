#!/usr/bin/env python3
"""Run a temporary Atlas demo against a scripted local worker."""
import argparse
import copy
import errno
import hmac
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

sys.dont_write_bytecode = True
for key in list(os.environ):
    if key.startswith("ATLAS_"):
        del os.environ[key]
ROOT = Path(__file__).resolve().parent.parent
OPENER = build_opener(ProxyHandler({}))
sys.path.insert(0, str(ROOT))

from atlas.app import AtlasHttpServer, AtlasRuntime
from atlas.config import Config

GATE_APPROVERS = {"roles": ["approver"], "exclude_requester": True}


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass  # quiet: the demo prints its own banner, not per-request logs

    def respond(self, status, body, content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        values = self.headers.get_all("Authorization") or []
        if len(values) == 1 and hmac.compare_digest(values[0], "Bearer " + self.server.token):
            return True
        self.respond(401, b"{}")
        return False

    def do_GET(self):
        if not self.authorized():
            return
        if self.path == "/healthz":
            body = {"ok": True}
        elif self.path == "/v1/agent/info":
            body = {"version": "demo-mock", "workspace_dir": str(self.server.workspace)}
        else:
            self.respond(404, b"{}")
            return
        self.respond(200, json.dumps(body).encode())

    def do_POST(self):
        if not self.authorized():
            return
        if self.path != "/agent/run":
            self.respond(404, b"{}")
            return
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        prompt = payload.get("prompt", "")
        responses = {
            "Classify this citizen complaint": "Mock output: Streetlight outage; public works; medium severity.",
            "Draft a polite": "Mock output: Dear citizen, thank you for reporting the outage. Public works will review it.",
            "Publish the approved response": "Mock output: The approved response has been published to the citizen.",
        }
        # Keep a job in flight when Ctrl+C follows an approval, so quiesce can be exercised.
        if "Publish the approved response" in prompt:
            time.sleep(1)
        text = next((value for key, value in responses.items() if key in prompt), "Mock output: Request received.")
        body = f'event: message\ndata: {json.dumps({"text": text})}\n\ndata: [DONE]\n\n'.encode()
        self.respond(200, body, "text/event-stream")


def start_server(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return f"http://{host}:{port}", thread


def stop_server(server, thread):
    if thread is not None:
        server.shutdown()
        thread.join()
    server.server_close()


def work_threads():
    return [thread for thread in threading.enumerate() if thread.is_alive() and
            (thread.name.startswith("atlas-job-") or
             (thread.name.startswith("atlas-workflow-") and thread.name != "atlas-workflow-scheduler"))]


def track_requests(server):
    lock = threading.Lock()
    server.in_flight = 0
    parent = server.RequestHandlerClass
    class TrackedHandler(parent):
        def handle(self):
            with lock:
                server.in_flight += 1
            try:
                super().handle()
            finally:
                with lock:
                    server.in_flight -= 1
    server.RequestHandlerClass = TrackedHandler
    def count():
        with lock:
            return server.in_flight
    return count


def join_scheduler(deadline):
    for thread in threading.enumerate():
        if thread.name == "atlas-workflow-scheduler":
            thread.join(max(0, deadline - time.monotonic()))


def wait_requests(count, deadline):
    while count() and time.monotonic() < deadline:
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))


def quiesce(deadline):
    empty_since = None
    while True:
        threads = work_threads()
        now = time.monotonic()
        remaining = deadline - now
        if remaining <= 0:
            return
        if not threads:
            if empty_since is None:
                empty_since = now
            if now - empty_since >= 0.5:
                return
            time.sleep(min(0.05, remaining))
            continue
        empty_since = None
        for thread in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            thread.join(remaining)


def api(base, method, path, payload=None, token=None):
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    try:
        with OPENER.open(Request(base + path, data=data, headers=headers, method=method), timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"{method} {path} failed (HTTP {exc.code})") from exc


def segment(value):
    """Encode one URL path segment so an id can never add path components."""
    return quote(str(value), safe="")


def login(base, username, password):
    return api(base, "POST", "/api/auth/login", {"username": username, "password": password})["token"]


def install_stop_handlers(stop):
    def request_stop(_signum, _frame):
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        stop.set()
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    stop = threading.Event()
    install_stop_handlers(stop)
    def check_stop():
        if stop.is_set():
            raise InterruptedError("Demo stopped during startup")

    temporary = None
    root = None
    worker = server = runtime = None
    worker_thread = server_thread = None
    request_count = lambda: 0
    startup_error = None
    shutdown_errors = []
    try:
        temporary = tempfile.TemporaryDirectory(prefix="atlas-demo-")
        root = Path(temporary.name)
        packs = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((ROOT / "atlas/packs").glob("*.json"))]
        roles = sorted({node["role"] for pack in packs for workflow in pack["workflows"]
                        for node in workflow["graph"]["nodes"] if node.get("role")})
        worker = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        worker.token = secrets.token_urlsafe(32)
        worker.workspace = root / "workspace"
        worker.workspace.mkdir()
        worker_url, worker_thread = start_server(worker)
        config = Config(host="127.0.0.1", port=args.port, db_path=root / "atlas.sqlite", upload_dir=root / "uploads",
                        api_token=None, enable_loopback_without_token=False, secret_key=secrets.token_urlsafe(32),
                        request_timeout_seconds=30)
        runtime = AtlasRuntime(config)
        try:
            server = AtlasHttpServer(("127.0.0.1", args.port), runtime)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise RuntimeError(f"Port {args.port} is already in use") from exc
            raise
        request_count = track_requests(server)
        base, server_thread = start_server(server)
        runtime.triggers.start()
        users = {f"demo-{role}": {"role": role, "password": secrets.token_urlsafe(12)}
                 for role in ("admin", "operator", "approver", "viewer", "auditor")}
        with runtime.db.as_actor("system:demo-stack"):
            runtime.db.create_user("demo-admin", users["demo-admin"]["password"], role="admin")
        admin = login(base, "demo-admin", users["demo-admin"]["password"])
        for username, details in users.items():
            if username != "demo-admin":
                api(base, "POST", "/api/users", {"username": username, **details}, admin)
        check_stop()
        registered = api(base, "POST", "/api/workers", {"name": "demo-mock", "base_url": worker_url,
                         "token": worker.token, "tags": roles}, admin)["worker"]
        polled = api(base, "POST", f"/api/workers/{segment(registered['id'])}/poll", {}, admin)["worker"]
        if polled["status"] != "online":
            raise RuntimeError("Mock worker did not come online")
        check_stop()
        for pack in packs:
            api(base, "POST", "/api/packs/import", pack, admin)
        check_stop()
        complaint = next(pack for pack in packs if pack["name"] == "gov_complaint")
        workflows = api(base, "GET", "/api/workflows", token=admin)["workflows"]
        workflow = next(item for item in workflows if item["name"] == complaint["workflows"][0]["name"])
        # Restrict the stored copy's gate (not the bundled pack) so the requester cannot approve it.
        graph = copy.deepcopy(workflow["graph"])
        gates = [node for node in graph["nodes"] if node.get("type") == "human_gate"]
        if not gates:
            raise RuntimeError("Demo workflow has no human gate")
        for node in gates:
            node["approvers"] = copy.deepcopy(GATE_APPROVERS)
        api(base, "PUT", f"/api/workflows/{segment(workflow['id'])}", {"graph": graph}, admin)
        operator = login(base, "demo-operator", users["demo-operator"]["password"])
        check_stop()
        run = api(base, "POST", "/api/workflow-runs", {"workflow_definition_id": workflow["id"],
                  "input": complaint["sample_input"], "execution_mode": "production"}, operator)["run"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not stop.is_set():
            detail = api(base, "GET", f"/api/workflow-runs/{segment(run['id'])}", token=operator)
            pending = [item for item in detail["approvals"] if item["state"] == "pending"]
            if detail["run"]["state"] == "waiting_for_human" and len(pending) == 1:
                break
            if detail["run"]["state"] in ("failed", "cancelled", "succeeded"):
                raise RuntimeError(f"Demo run ended in {detail['run']['state']} before its human gate")
            stop.wait(0.1)
        else:
            if stop.is_set():
                raise InterruptedError("Demo stopped during startup")
            raise RuntimeError("Demo run did not reach exactly one pending approval within 30 seconds")
        ready = {"url": base, "run_id": run["id"], "approval_id": pending[0]["id"], "data_dir": str(root), "users": users,
                 "bind": {"atlas": server.server_address[0], "worker": worker.server_address[0]}}
        print(f"Atlas demo: {base}\n\nUsername          Role       Password")
        for username, details in users.items():
            print(f"{username:<17} {details['role']:<10} {details['password']}")
        print(f"\nParked run: {run['id']}\nApproval: {pending[0]['id']}")
        print("Separation of duties: demo-operator started this run and cannot approve it; sign in as demo-approver to decide.")
        print('Only "Citizen complaint handling" runs end to end against the scripted mock worker; Document Brief needs a real thClaws worker.')
        print("Scripted mock worker; all data is temporary.\nPress Ctrl+C to stop")
        print("DEMO_STACK_READY " + json.dumps(ready), flush=True)
        stop.wait()
    except InterruptedError:
        pass
    except Exception as exc:
        startup_error = exc
    finally:
        print(f"Stopping... (press Ctrl+C again to force-quit; that leaves {root} behind)", flush=True)
        def cleanup(action):
            try:
                action()
            except Exception as exc:
                shutdown_errors.append(exc)

        if server is not None:
            cleanup(lambda: stop_server(server, server_thread))
        deadline = time.monotonic() + 10
        if runtime is not None:
            cleanup(runtime.triggers.stop)
            cleanup(lambda: join_scheduler(deadline))
            cleanup(lambda: wait_requests(request_count, deadline))
            cleanup(lambda: quiesce(deadline))
            cleanup(runtime.close)
            def report_stopped():
                with runtime.db.connect() as conn:
                    active_runs = conn.execute("SELECT count(*) FROM workflow_runs WHERE state IN ('queued', 'running')").fetchone()[0]
                    active_jobs = conn.execute("SELECT count(*) FROM jobs WHERE state IN ('queued', 'running')").fetchone()[0]
                print("DEMO_STACK_STOPPED " + json.dumps({"active_runs": active_runs, "active_jobs": active_jobs,
                                                         "threads_left": len(work_threads())}), flush=True)
            cleanup(report_stopped)
        if worker is not None:
            cleanup(lambda: stop_server(worker, worker_thread))
        if temporary is not None:
            cleanup(temporary.cleanup)

    if startup_error is not None:
        print(f"Demo stack startup failed: {startup_error}", file=sys.stderr, flush=True)
    for error in shutdown_errors:
        print(f"Demo stack shutdown error: {error}", file=sys.stderr, flush=True)
    if root is not None and root.exists():
        print(f"Demo stack stopped, but temporary data could not be removed: {root}", file=sys.stderr, flush=True)
        return 1
    print("Demo stack stopped; temporary data removed.", flush=True)
    return int(startup_error is not None or bool(shutdown_errors))


if __name__ == "__main__":
    raise SystemExit(main())
