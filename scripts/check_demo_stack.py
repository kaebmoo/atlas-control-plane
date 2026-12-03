#!/usr/bin/env python3
"""Exercise the temporary demo stack and verify clean shutdown."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent.parent
OPENER = build_opener(ProxyHandler({}))
GATE_APPROVERS = {"roles": ["approver"], "exclude_requester": True}
SOD_LINE = "Separation of duties: demo-operator started this run and cannot approve it; sign in as demo-approver to decide.\n"


def snapshot(root=ROOT):
    # Use git only at the top of root's own work tree; an export (even one nested in another checkout) is walked.
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=root, capture_output=True, text=True)
        own_tree = top.returncode == 0 and Path(top.stdout.strip()).resolve() == Path(root).resolve()
    except FileNotFoundError:
        own_tree = False
    if own_tree:
        status = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all", "--ignored"], cwd=root)
        return filter_snapshot(status)
    lines = []
    for directory, dirs, files in os.walk(root):
        for name in dirs + files:
            path = os.path.join(directory, name)
            st = os.lstat(path)
            if not stat.S_ISDIR(st.st_mode):
                relpath = os.fsencode(Path(path).relative_to(root).as_posix())
                lines.append(b"%d %d %s" % (st.st_size, st.st_mtime_ns, relpath))
    return filter_snapshot(b"\n".join(sorted(lines)))


def filter_snapshot(status):
    return b"\n".join(line for line in status.splitlines()
                      if not line.endswith((b".sqlite-wal", b".sqlite-shm", b".sqlite-journal", b".DS_Store"))
                      and not any(part in line for part in (b".mypy_cache/", b".ruff_cache/", b"__pycache__/")))


def request(base, path, payload=None, token=None, expected_status=200):
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    with OPENER.open(Request(base + path, data=data, headers=headers), timeout=10) as response:
        assert response.status == expected_status
        return json.load(response)


def check_lifecycle():
    # Importing the launcher clears ATLAS_* by design; isolate that side effect.
    saved_env = dict(os.environ)
    spec = importlib.util.spec_from_file_location("demo_stack_check", ROOT / "scripts/demo_stack.py")
    demo = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(demo)
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
    handlers = {}
    with patch.object(demo.signal, "signal", side_effect=lambda sig, handler: handlers.update({sig: handler})):
        for sig in (signal.SIGINT, signal.SIGTERM):
            class Event:
                def set(self):
                    assert handlers[signal.SIGINT] == signal.SIG_DFL and handlers[signal.SIGTERM] == signal.SIG_DFL
                    self.is_set = True
            stop = Event()
            demo.install_stop_handlers(stop)
            assert handlers[signal.SIGTERM] is handlers[signal.SIGINT]
            handlers[sig](sig, None)
            assert stop.is_set

    paths = [b"data/real.sqlite", b"data/real.sqlite-wal", b"data/real.sqlite-shm", b"data/real.sqlite-journal",
             b"x/.mypy_cache/item", b"x/.ruff_cache/item", b"x/__pycache__/item", b"x/.DS_Store", b"other"]
    assert filter_snapshot(b"\n".join(b"!! " + path for path in paths)) == b"!! data/real.sqlite\n!! other"

    def walked(snap):
        rows = [line.split(b" ", 2) for line in snap.splitlines()]
        assert all(len(row) == 3 and row[0].isdigit() and row[1].isdigit() for row in rows), snap
        return {row[2]: int(row[0]) for row in rows}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "scripts").mkdir()
        (tmp / "README.md").write_text("demo\n")
        (tmp / "scripts/x.py").write_text("pass\n")
        before = snapshot(tmp)
        assert walked(before) == {b"README.md": 5, b"scripts/x.py": 5}
        (tmp / "data").mkdir()
        (tmp / "data/atlas.sqlite").write_bytes(b"db")
        assert snapshot(tmp) != before
        (tmp / "data/atlas.sqlite").unlink()
        for name in ("data/atlas.sqlite-wal", "x/__pycache__/m.pyc", ".mypy_cache/a", ".DS_Store"):
            (tmp / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp / name).write_bytes(b"volatile")
        assert snapshot(tmp) == before
        os.utime(tmp / "README.md", ns=(1, 1))  # same size, new mtime: an in-place rewrite is caught
        assert snapshot(tmp) != before
        with open(tmp / "README.md", "ab") as handle:
            handle.write(b"more")
        assert snapshot(tmp) != before
    with tempfile.TemporaryDirectory() as parent:
        subprocess.run(["git", "init", "-q"], cwd=parent, check=True, capture_output=True)
        (Path(parent) / "export").mkdir()
        (Path(parent) / "export/README.md").write_text("demo\n")
        assert walked(snapshot(Path(parent) / "export")) == {b"README.md": 5}

    class BoundServer:
        server_address = ("192.0.2.1", 2345)
        def serve_forever(self, **kwargs):
            pass
    class ServerThread:
        def __init__(self, **kwargs):
            pass
        def start(self):
            pass
    with patch.object(demo.threading, "Thread", ServerThread):
        assert demo.start_server(BoundServer())[0] == "http://192.0.2.1:2345"

    handler = object.__new__(demo.MockHandler)
    payload = json.dumps({"prompt": "Publish the approved response"}).encode()
    handler.headers = {"Content-Length": str(len(payload))}
    handler.path = "/agent/run"
    handler.rfile = io.BytesIO(payload)
    order = []
    handler.authorized = lambda: True
    handler.respond = lambda *args: order.append("response")
    with patch.object(demo.time, "sleep", side_effect=lambda seconds: order.append(seconds)):
        handler.do_POST()
    assert order == [1, "response"]

    joined = []
    class FakeThread:
        def __init__(self, name):
            self.name = name
            self.alive = True
        def is_alive(self):
            return self.alive
        def join(self, timeout):
            assert 0 < timeout <= 10
            joined.append(self.name)
            self.alive = False
    workflow = FakeThread("atlas-workflow-run")
    clock = [0.0]
    def sleep(seconds):
        clock[0] += seconds
    with patch.object(demo.threading, "enumerate", side_effect=[[], [workflow]] + [[]] * 20), \
         patch.object(demo.time, "monotonic", side_effect=lambda: clock[0]), \
         patch.object(demo.time, "sleep", side_effect=sleep):
        demo.quiesce(10)
    assert joined == ["atlas-workflow-run"] and clock[0] >= 0.55
    scheduler = FakeThread("atlas-workflow-scheduler")
    with patch.object(demo.threading, "enumerate", return_value=[scheduler]), \
         patch.object(demo.time, "monotonic", return_value=2):
        demo.join_scheduler(10)
    assert joined[-1] == "atlas-workflow-scheduler"

    clock[0] = 0
    counts = iter([1, 1, 0])
    with patch.object(demo.time, "monotonic", side_effect=lambda: clock[0]), \
         patch.object(demo.time, "sleep", side_effect=sleep):
        demo.wait_requests(lambda: next(counts), 10)
    assert clock[0] == 0.1

    class Handler:
        def handle(self):
            assert tracked.in_flight == count() == 1
            if self.fail:
                raise ValueError("test")
    class TrackedServer:
        RequestHandlerClass = Handler
    tracked = TrackedServer()
    count = demo.track_requests(tracked)
    handler = object.__new__(tracked.RequestHandlerClass)
    handler.fail = False
    handler.handle()
    assert tracked.in_flight == count() == 0
    handler.fail = True
    try:
        handler.handle()
    except ValueError:
        pass
    else:
        raise AssertionError("handler exception was swallowed")
    assert tracked.in_flight == count() == 0

    def complaint_workflow():
        return next(pack for pack in (json.loads(path.read_text(encoding="utf-8")) for path in (ROOT / "atlas/packs").glob("*.json"))
                    if pack["name"] == "gov_complaint")["workflows"][0]

    # Stop at each startup boundary and check the actual lifecycle and teardown order.
    for boundary in ("users", "worker", "packs", "run", "shutdown_error", "cleanup_error"):
        events = []
        stop = threading.Event()
        class FakeServer:
            server_address = ("127.0.0.1", 1234)
            RequestHandlerClass = Handler
        class DB:
            def as_actor(self, actor):
                assert actor == "system:demo-stack"
                return contextlib.nullcontext()
            def create_user(self, *args, **kwargs):
                pass
            def connect(self):
                class Conn:
                    def execute(self, sql):
                        events.append(sql)
                        self.sql = sql
                        return self
                    def fetchone(self):
                        return (3 if "workflow_runs" in self.sql else 4,)
                return contextlib.nullcontext(Conn())
        class Runtime:
            def __init__(self, config):
                self.db = DB()
                self.triggers = self
            def start(self):
                events.append("scheduler start")
            def stop(self):
                events.append("scheduler stop")
            def close(self):
                events.append("runtime close")
        def fake_login(base, username, password):
            if boundary == "run" and username == "demo-operator":
                stop.set()
            return "token"
        puts = []
        listed = []
        def fake_api(base, method, path, payload=None, token=None):
            events.append(path)
            if method == "PUT":
                puts.append((path, payload))
                return {}
            if path == "/api/users" and payload["username"] == "demo-auditor" and boundary in ("users", "shutdown_error", "cleanup_error"):
                stop.set()
            if path.endswith("/poll"):
                # Ids are percent-encoded as one path segment, so they cannot add path components.
                assert path == "/api/workers/w%2F..%2Fx/poll", path
                if boundary == "worker":
                    stop.set()
                return {"worker": {"status": "online"}}
            if path == "/api/workers":
                return {"worker": {"id": "w/../x"}}
            if path == "/api/packs/import" and boundary == "packs":
                stop.set()
            if path == "/api/workflows":
                assert method == "GET"
                listed.append(complaint_workflow())
                return {"workflows": [{"name": listed[-1]["name"], "id": "workflow", "graph": listed[-1]["graph"]}]}
            return {}
        servers = iter(("worker", "atlas"))
        created = []
        tracking_events = []
        counter = lambda: 0
        def fake_server(*args):
            server = FakeServer()
            server.kind = next(servers)
            created.append(server)
            return server
        def track_requests(server):
            tracking_events.append(("track", server))
            return counter
        def start_server(server):
            tracking_events.append(("start", server))
            return "http://127.0.0.1:1234", object()
        def wait_requests(count, deadline):
            tracking_events.append(("wait", count))
            events.append("requests wait")
        def stop_server(server, thread):
            events.append(server.kind + " stop")
            if boundary == "shutdown_error" and server.kind == "atlas":
                raise RuntimeError("simulated shutdown failure")
        real_temporary = tempfile.TemporaryDirectory
        leaked = []
        def make_temporary(**kwargs):
            directory = real_temporary(**kwargs)
            if boundary == "cleanup_error":
                leaked.append(directory)
                class FailingCleanup:
                    name = directory.name
                    def cleanup(self):
                        raise OSError("simulated cleanup failure")
                return FailingCleanup()
            return directory
        with patch.object(demo.threading, "Event", return_value=stop), \
             patch.object(demo, "install_stop_handlers"), \
             patch.object(demo, "ThreadingHTTPServer", side_effect=fake_server), \
             patch.object(demo, "AtlasHttpServer", side_effect=fake_server), \
             patch.object(demo, "AtlasRuntime", Runtime), \
             patch.object(demo, "track_requests", side_effect=track_requests), \
             patch.object(demo, "start_server", side_effect=start_server), \
             patch.object(demo, "stop_server", side_effect=stop_server), \
             patch.object(demo.tempfile, "TemporaryDirectory", side_effect=make_temporary), \
             patch.object(demo, "join_scheduler", side_effect=lambda deadline: events.append("scheduler join")), \
             patch.object(demo, "wait_requests", side_effect=wait_requests), \
             patch.object(demo, "quiesce", side_effect=lambda deadline: events.append("quiesce")), \
             patch.object(demo, "work_threads", return_value=[]), \
             patch.object(demo, "login", side_effect=fake_login), \
             patch.object(demo, "api", side_effect=fake_api), \
             patch.object(sys, "argv", ["demo_stack.py"]), \
             contextlib.redirect_stdout(io.StringIO()) as output, \
             contextlib.redirect_stderr(io.StringIO()) as errors:
            assert demo.main() == (1 if boundary in ("shutdown_error", "cleanup_error") else 0)
        assert tracking_events == [("start", created[0]), ("track", created[1]),
                                   ("start", created[1]), ("wait", counter)]
        if boundary == "shutdown_error":
            assert "shutdown error: simulated shutdown failure" in errors.getvalue()
            assert "startup failed" not in errors.getvalue()
        if boundary == "cleanup_error":
            assert "temporary data could not be removed:" in errors.getvalue()
            assert "temporary data removed." not in output.getvalue()
            leaked[0].cleanup()
        assert "/api/workflow-runs" not in events
        assert events[-9:] == ["atlas stop", "scheduler stop", "scheduler join", "requests wait", "quiesce", "runtime close",
                               "SELECT count(*) FROM workflow_runs WHERE state IN ('queued', 'running')",
                               "SELECT count(*) FROM jobs WHERE state IN ('queued', 'running')", "worker stop"]
        assert "scheduler start" in events and "DEMO_STACK_STOPPED " in output.getvalue()
        report = next(line for line in output.getvalue().splitlines() if line.startswith("DEMO_STACK_STOPPED "))
        assert json.loads(report.removeprefix("DEMO_STACK_STOPPED ")) == {"active_runs": 3, "active_jobs": 4, "threads_left": 0}
        assert "Stopping... (press Ctrl+C again to force-quit; that leaves " in output.getvalue()
        if boundary == "users":
            assert "/api/workers" not in events
        if boundary == "worker":
            assert "/api/packs/import" not in events
        if boundary == "packs":
            assert "/api/workflows" not in events
        if boundary == "run":
            # One PUT of the stored copy, after the listing and before the run; only the gate gains approvers.
            assert [path for path, _ in puts] == ["/api/workflows/workflow"]
            assert events.index("/api/workflows") < events.index("/api/workflows/workflow")
            assert list(puts[0][1]) == ["graph"]
            graph = puts[0][1]["graph"]
            pristine = complaint_workflow()["graph"]
            assert listed[0]["graph"] == pristine and not any("approvers" in node for node in pristine["nodes"])
            gates = [node for node in graph["nodes"] if node["type"] == "human_gate"]
            assert [node["id"] for node in gates] == ["review"]
            approvers = gates[0].pop("approvers")
            assert approvers == GATE_APPROVERS and approvers["exclude_requester"] is True
            assert graph == pristine
        else:
            assert not puts


def main():
    check_lifecycle()
    before = snapshot()
    cwd = Path(tempfile.mkdtemp(prefix="demo-check-cwd-"))
    sentinel = Path(tempfile.mkdtemp(prefix="demo-check-sentinel-"))
    legacy_token = secrets.token_urlsafe(32)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "ATLAS_DB": str(sentinel / "atlas.sqlite"),
           "ATLAS_UPLOAD_DIR": str(sentinel / "uploads"), "ATLAS_HOME": str(sentinel / "home"),
           "ATLAS_LOOPBACK_NO_AUTH": "1", "ATLAS_API_TOKEN": legacy_token}
    process = subprocess.Popen([sys.executable, "-B", str(ROOT / "scripts/demo_stack.py"), "--port", "0"], cwd=cwd,
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    lines = queue.Queue()
    def read_output():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)
    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    captured = []
    ready = None
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                line = lines.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            if line is None:
                break
            if line.startswith("DEMO_STACK_READY "):
                ready = json.loads(line.removeprefix("DEMO_STACK_READY "))
                break
            captured.append(line)
        if ready is None:
            # The banner can contain passwords; only expose output if startup never printed credentials.
            safe = "".join(line for line in captured if not line.startswith("demo-") and "DEMO_STACK_READY" not in line)
            raise AssertionError("Demo did not become ready. Output:\n" + safe)
        assert ready["bind"] == {"atlas": "127.0.0.1", "worker": "127.0.0.1"}
        assert any('Only "Citizen complaint handling" runs end to end' in line and
                   "Document Brief needs a real thClaws worker" in line for line in captured)
        base = ready["url"]
        assert request(base, "/healthz")["ok"] is True
        try:
            request(base, "/api/workflow-runs")
            raise AssertionError("Unauthenticated request succeeded")
        except HTTPError as exc:
            assert exc.code == 401
        try:
            request(base, "/api/workflow-runs", token=legacy_token)
            raise AssertionError("Inherited API token authenticated")
        except HTTPError as exc:
            assert exc.code == 401
        tokens = {}
        for username, details in ready["users"].items():
            token = request(base, "/api/auth/login", {"username": username, "password": details["password"]})["token"]
            assert request(base, "/api/me", token=token)["user"]["role"] == details["role"]
            tokens[username] = token
        assert {details["role"] for details in ready["users"].values()} == {"admin", "operator", "approver", "viewer", "auditor"}
        admin = tokens["demo-admin"]
        expected = {workflow["name"] for path in (ROOT / "atlas/packs").glob("*.json")
                    for workflow in json.loads(path.read_text(encoding="utf-8"))["workflows"]}
        actual = {workflow["name"] for workflow in request(base, "/api/workflows", token=admin)["workflows"]}
        assert expected and expected <= actual
        workers = request(base, "/api/workers", token=admin)["workers"]
        assert any(worker["name"] == "demo-mock" and worker["status"] == "online" for worker in workers)
        detail = request(base, f"/api/workflow-runs/{ready['run_id']}", token=admin)
        assert detail["run"]["state"] == "waiting_for_human"
        pending = [item for item in detail["approvals"] if item["state"] == "pending"]
        assert len(pending) == 1 and pending[0]["id"] == ready["approval_id"]
        for name in ("triage", "draft"):
            nodes = [node for node in detail["nodes"] if node["node_key"] == name]
            assert len(nodes) == 1 and nodes[0]["job_id"]
            job = request(base, f"/api/jobs/{nodes[0]['job_id']}", token=admin)["job"]
            assert job["state"] == "succeeded" and "Mock output:" in job["assistant_text"]
        assert Path(ready["data_dir"]).is_dir()
        # The demo restricts its stored gate: the requester is refused and the approval stays pending.
        assert SOD_LINE in captured
        stored = request(base, f"/api/workflows/{detail['run']['workflow_definition_id']}", token=admin)["workflow"]
        assert [node.get("approvers") for node in stored["graph"]["nodes"] if node["id"] == "review"] == [GATE_APPROVERS]
        try:
            request(base, f"/api/approvals/{ready['approval_id']}/choose", {"choice": "approve"},
                    tokens["demo-operator"], expected_status=202)
            raise AssertionError("Requester decided their own run's gate")
        except HTTPError as exc:
            assert exc.code == 403 and json.load(exc) == {"error": "approval_not_eligible"}
        detail = request(base, f"/api/workflow-runs/{ready['run_id']}", token=admin)
        assert detail["run"]["state"] == "waiting_for_human"
        assert [item["state"] for item in detail["approvals"] if item["id"] == ready["approval_id"]] == ["pending"]
        # The bundled gate declares choices, so a decision goes through /choose (plain /approve is 400).
        request(base, f"/api/approvals/{ready['approval_id']}/choose", {"choice": "approve"},
                tokens["demo-approver"], expected_status=202)
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=25) == 0
        reader.join(timeout=5)
        while not lines.empty():
            line = lines.get_nowait()
            if line is not None:
                captured.append(line)
        stopped = [json.loads(line.removeprefix("DEMO_STACK_STOPPED ")) for line in captured
                   if line.startswith("DEMO_STACK_STOPPED ")]
        assert stopped == [{"active_runs": 0, "active_jobs": 0, "threads_left": 0}]
        assert "Demo stack stopped; temporary data removed.\n" in captured
        assert not list(cwd.iterdir()) and not list(sentinel.iterdir())
        assert not Path(ready["data_dir"]).exists()
        port = urlsplit(base).port
        with socket.socket() as connection:
            connection.settimeout(2)
            assert connection.connect_ex(("127.0.0.1", port)) != 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=15)
        reader.join(timeout=5)
        process.stdout.close()
        try:
            assert snapshot() == before, "Repository status changed during demo"
        finally:
            shutil.rmtree(cwd)
            shutil.rmtree(sentinel)
    print("check_demo_stack: ok")


if __name__ == "__main__":
    main()
