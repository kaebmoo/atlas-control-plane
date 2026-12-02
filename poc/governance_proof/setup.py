#!/usr/bin/env python3
"""Prepare mock Atlas or preflight an operator-supplied live instance."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from atlas import __version__
from atlas.db import SCHEMA_VERSION
from atlas.thclaws_client import iter_sse
from poc.governance_proof.mock_worker import MockWorker

REQUIRED = (
    "GP_ATLAS_URL",
    "GP_ATLAS_TOKEN",
    "GP_READONLY_WORKER_ID",
    "GP_PUBLISHER_WORKER_ID",
    "GP_READONLY_PACKAGE_DIR",
)
OPTIONAL = ("GP_ATLAS_RESTART_CMD", "GP_ATLAS_DB", "ATLAS_SECRET_KEY")
PACKAGE_FILES = ("builder-build-report.json", ".thclaws/settings.json")
TOOL_EVENTS = {"tool_use_start", "tool_use_result", "tool_use_denied"}
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
MOCK_MODEL = "mock/governance-proof"


class PreflightError(Exception):
    """An operator-facing error with a fixed, report-safe message."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Preserve both the target and the HTTP method of governance probes.
        return None


HTTP = urllib.request.build_opener(NoRedirect())


def identifier(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.@+:-]{1,160}", value) is not None


def version(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?", value, re.ASCII):
        return value if len(value) <= 80 else None
    return None


def daemon_address(base_url: str) -> tuple[str, str | None, int | None]:
    url = urlsplit(base_url)
    host = "localhost" if url.hostname in LOOPBACK_HOSTS else url.hostname
    port = url.port
    return url.scheme, host, port if port is not None else {"http": 80, "https": 443}.get(url.scheme)


class Context:
    def __init__(self, mode: str):
        self.mode = mode
        self.prefix = f"gp-{secrets.token_hex(5)}-"
        self.resources = ExitStack()
        self.base_url = ""
        self.token = ""
        self._admin_username = ""
        self.worker_ids = {}
        self.package_dir = Path()
        self.readonly_model = ""
        self.restart = None
        self.signed_export = None
        self.optional_inputs = []
        self.secret_values = []
        self.private_values = set()
        self.prompts = []
        self.publisher_mock = None
        self.readonly_mock = None
        self.wait_seconds = 8 if mode == "MOCK" else 180

    def secret(self) -> str:
        value = secrets.token_urlsafe(32)
        self.secret_values.append(value)
        return value

    def prompt(self, text: str) -> str:
        self.prompts.append(text)
        return text

    @property
    def publisher_hits(self) -> int:
        return self.publisher_mock.run_hits

    def open(self, method, path, payload=None, token=None):
        headers = {}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if path != "/healthz":
            headers["Authorization"] = f"Bearer {self.token if token is None else token}"
        body = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            return HTTP.open(req, timeout=5)
        except urllib.error.HTTPError as exc:
            return exc

    def api(self, method, path, payload=None, token=None):
        with self.open(method, path, payload, token) as response:
            raw = response.read()
            try:
                body = json.loads(raw or b"{}")
            except (ValueError, UnicodeError):
                body = {}
            return response.code, body if isinstance(body, dict) else {}

    def job_events(self, job_id: str) -> tuple[int, list[dict], bool]:
        events = []
        with self.open("GET", f"/api/jobs/{job_id}/events") as response:
            if response.code != 200:
                return response.code, events, False
            for frame in iter_sse(response, stream_deadline=time.monotonic() + 10):
                if frame.event == "close":
                    return response.code, events, True
                if frame.event in TOOL_EVENTS:
                    payload = json.loads(frame.data)
                    events.append({"type": frame.event, "payload": {
                        "name": payload.get("name"), "status": payload.get("status"),
                    }})
            return response.code, events, False

    def wait_for_health(self) -> int:
        deadline = time.monotonic() + self.wait_seconds
        while time.monotonic() < deadline:
            try:
                status, body = self.api("GET", "/healthz")
                if status == 200 and body.get("ok") is True:
                    return status
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(0.2)
        raise TimeoutError("Atlas health check timed out")

    def health_version(self) -> str:
        status, health = self.api("GET", "/healthz")
        atlas_version = version(health.get("version"))
        if status != 200 or health.get("ok") is not True or not atlas_version:
            raise PreflightError("Atlas /healthz must report a version and ok=true")
        return atlas_version

    def check_server_version(self, atlas_version: str) -> None:
        if atlas_version != __version__:
            raise PreflightError("Atlas /healthz version does not match this checkout")
        status, response = self.api("GET", "/api/metrics")
        if status != 200:
            raise PreflightError("Atlas /api/metrics is not readable with this token")
        metrics = response.get("metrics")
        schema_version = metrics.get("schema_version") if isinstance(metrics, dict) else None
        if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
            raise PreflightError("Atlas /api/metrics schema_version does not match this checkout")

    def preflight(self) -> dict:
        atlas_version = self.health_version()
        status, response = self.api("GET", "/api/me")
        admin = response.get("user", {})
        if (status != 200 or admin.get("role") != "admin" or not identifier(admin.get("id"))
                or not isinstance(admin.get("username"), str) or not admin["username"]):
            raise PreflightError("GP_ATLAS_TOKEN must be a bearer for an Atlas admin account")
        self._admin_username = admin["username"]
        if self.mode == "LIVE":
            self.check_server_version(atlas_version)

        versions = {}
        workspaces = {}
        workers = {}
        for role, worker_id in self.worker_ids.items():
            status, response = self.api("GET", f"/api/workers/{worker_id}")
            worker = response.get("worker", {})
            if status != 200 or worker.get("id") != worker_id:
                raise PreflightError(f"Atlas cannot find the {role} worker")
            workers[role] = worker
            agent_info = worker.get("agent_info")
            agent = agent_info.get("agent") if isinstance(agent_info, dict) else None
            if not isinstance(agent, dict):
                agent = {}
            versions[role] = version(agent.get("version"))
            workspace = agent.get("workspace_dir")
            workspaces[role] = workspace
            for value in (worker.get("base_url"), workspace):
                if isinstance(value, str) and value:
                    self.private_values.add(value)
            if self.mode == "LIVE" and (not versions[role] or not isinstance(workspace, str) or not workspace.strip()):
                raise PreflightError(f"Poll the {role} worker for a thClaws version and workspace directory")
        if not versions["readonly"]:
            raise PreflightError("The read-only worker has no thClaws version in Atlas. Poll it before running")
        if workers["readonly"].get("gate_required") is not False:
            raise PreflightError("The read-only worker must allow ungated dispatch")
        if daemon_address(workers["readonly"]["base_url"]) == daemon_address(workers["publisher"]["base_url"]):
            raise PreflightError("The two worker registrations must use distinct daemon URLs")
        if self.mode == "LIVE" and workspaces["readonly"] == workspaces["publisher"]:
            raise PreflightError("The two worker registrations must use distinct daemon workspaces")
        if not all((self.package_dir / filename).is_file() for filename in PACKAGE_FILES):
            raise PreflightError("GP_READONLY_PACKAGE_DIR must contain the build report and thClaws settings")
        try:
            spec = json.loads((self.package_dir / "agentspec.json").read_text(encoding="utf-8"))
            model = spec.get("model") if isinstance(spec, dict) else None
            model_id = model.get("id") if isinstance(model, dict) else None
            if (not isinstance(model, dict) or model.get("mode") != "pinned"
                    or not isinstance(model_id, str) or not model_id.strip() or len(model_id) > 200
                    or any(unicodedata.category(char) in {"Cc", "Zl", "Zp"} for char in model_id)):
                raise ValueError
        except (OSError, ValueError, UnicodeError):
            raise PreflightError("GP_READONLY_PACKAGE_DIR must contain agentspec.json with a pinned model.id") from None
        self.readonly_model = model_id
        return {
            "atlas_version": atlas_version,
            "admin_id": admin["id"],
            "workers": {role: {"id": worker_id, "version": versions[role]}
                        for role, worker_id in self.worker_ids.items()},
            "readonly_model": self.readonly_model,
            "optional_inputs_present": self.optional_inputs,
        }

    def close(self) -> None:
        self.resources.close()


def export_hook(db: Path, secret: str):
    def export(kind: str) -> tuple[str, bool, bool, dict]:
        with tempfile.TemporaryDirectory(prefix="gp-export-") as tmp:
            original = Path(tmp) / "signed.json"
            tampered = Path(tmp) / "tampered.json"
            export_cmd, verify_cmd = ("audit-export", "audit-verify") if kind == "audit" else ("export", "verify")
            env = {key: value for key, value in os.environ.items() if not key.startswith(("ATLAS_", "GP_"))}
            env["ATLAS_SECRET_KEY"] = secret

            def cli(command, *args):
                result = subprocess.run(
                    [sys.executable, "-m", "atlas.usage", command, *args], cwd=ROOT,
                    env=env, capture_output=True, timeout=20, check=False,
                )
                return result

            if cli(export_cmd, str(original), "--db", str(db)).returncode != 0:
                raise RuntimeError("Signed export command failed")
            raw = original.read_bytes()
            document = json.loads(raw)
            changed = json.loads(raw)
            changed["payload"]["generated_at"] = "2000-01-01T00:00:00Z"
            if changed == document:
                raise RuntimeError("Export tamper fixture did not change the payload")
            tampered.write_text(json.dumps(changed), encoding="utf-8")
            valid = cli(verify_cmd, str(original))
            invalid = cli(verify_cmd, str(tampered))
            expected = f"{kind} export signature is invalid\n".encode()
            return hashlib.sha256(raw).hexdigest(), valid.returncode == 0, (
                invalid.returncode == 1 and invalid.stderr == expected
            ), document

    return export


def start_mock() -> Context:
    from atlas.app import AtlasHttpServer, AtlasRuntime
    from atlas.config import Config

    ctx = Context("MOCK")

    def start_server(server, stack):
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        stack.callback(server.server_close)
        thread.start()
        stack.callback(thread.join, 2)
        stack.callback(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    try:
        root = Path(ctx.resources.enter_context(tempfile.TemporaryDirectory(prefix="gp-mock-")))
        config = Config(
            host="127.0.0.1", port=0, db_path=root / "atlas.sqlite", api_token=None,
            request_timeout_seconds=2, enable_loopback_without_token=False,
            secret_key=ctx.secret(), upload_dir=root / "uploads",
        )
        ctx.mock_config = config
        atlas_resources = ctx.resources.enter_context(ExitStack())

        def open_atlas():
            runtime = AtlasRuntime(config)
            atlas_resources.callback(runtime.close)
            ctx.base_url = start_server(AtlasHttpServer(("127.0.0.1", 0), runtime), atlas_resources)
            return runtime

        def restart():
            atlas_resources.close()
            open_atlas()

        workers = {}
        for role in ("readonly", "publisher"):
            worker = MockWorker(0, role, ctx.secret())
            base = start_server(worker, ctx.resources)
            workers[role] = {"name": ctx.prefix + role, "base_url": base, "token": worker.token}
            if role == "publisher":
                ctx.publisher_mock = worker
            else:
                ctx.readonly_mock = worker

        runtime = open_atlas()
        admin = runtime.db.create_user(ctx.prefix + "admin", ctx.secret(), "admin")
        _, ctx.token = runtime.db.create_api_token(admin["id"], ctx.prefix + "admin-token")
        ctx.secret_values.append(ctx.token)
        for role, payload in workers.items():
            worker_id = runtime.db.upsert_worker(payload)["id"]
            ctx.worker_ids[role] = worker_id
            status, body = ctx.api("POST", f"/api/workers/{worker_id}/poll", {})
            if status != 200 or body.get("worker", {}).get("status") != "online":
                raise PreflightError(f"Could not poll the {role} mock worker")

        ctx.package_dir = root / "mock-package"
        (ctx.package_dir / ".thclaws").mkdir(parents=True)
        (ctx.package_dir / PACKAGE_FILES[0]).write_text(json.dumps({
            "mode": "MOCK", "package_status": "candidate",
            "audit": {"spec": "passed", "static": "passed", "manifest": "passed",
                      "live": "not_run", "security": "passed"},
            "declared_permissions": {"tier": "T0", "shell": "none", "network": [], "write_scope": []},
        }), encoding="utf-8")
        (ctx.package_dir / PACKAGE_FILES[1]).write_text(json.dumps({"allowedTools": ["Glob"]}), encoding="utf-8")
        (ctx.package_dir / "agentspec.json").write_text(json.dumps({
            "model": {"mode": "pinned", "id": MOCK_MODEL},
        }), encoding="utf-8")
        ctx.restart = restart
        ctx.signed_export = export_hook(config.db_path, config.secret_key)
        return ctx
    except BaseException:
        ctx.close()
        raise


def live_context() -> Context:
    env = os.environ
    missing = [key for key in REQUIRED if not env.get(key, "").strip()]
    if missing:
        raise PreflightError("Set " + ", ".join(missing))
    ctx = Context("LIVE")
    ctx.base_url = env["GP_ATLAS_URL"].rstrip("/")
    url = urlsplit(ctx.base_url)
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.query or url.fragment:
        raise PreflightError("GP_ATLAS_URL must be an HTTP(S) Atlas base URL")
    if url.scheme == "http" and url.hostname not in LOOPBACK_HOSTS:
        raise PreflightError("Use https for GP_ATLAS_URL when Atlas is not on loopback")
    ctx.token = env["GP_ATLAS_TOKEN"]
    ctx.secret_values.append(ctx.token)
    readonly, publisher = env["GP_READONLY_WORKER_ID"], env["GP_PUBLISHER_WORKER_ID"]
    if (readonly == publisher or not all(identifier(value) and value not in (".", "..")
                                         for value in (readonly, publisher))):
        raise PreflightError("Set distinct valid worker IDs in GP_READONLY_WORKER_ID and GP_PUBLISHER_WORKER_ID")
    ctx.worker_ids = {"readonly": readonly, "publisher": publisher}
    ctx.package_dir = Path(env["GP_READONLY_PACKAGE_DIR"]).expanduser()
    ctx.private_values.update(env[name] for name in (
        "GP_ATLAS_DB", "GP_READONLY_PACKAGE_DIR", "GP_ATLAS_RESTART_CMD",
    ) if env.get(name))
    ctx.optional_inputs = [name for name in OPTIONAL if env.get(name)]
    if env.get("GP_ATLAS_RESTART_CMD"):
        try:
            cmd = shlex.split(env["GP_ATLAS_RESTART_CMD"])
        except ValueError:
            raise PreflightError("GP_ATLAS_RESTART_CMD must be a valid argument list") from None
        if not cmd:
            raise PreflightError("GP_ATLAS_RESTART_CMD must name a command")

        def restart():
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, check=True)

        ctx.restart = restart
    if env.get("ATLAS_SECRET_KEY"):
        ctx.secret_values.append(env["ATLAS_SECRET_KEY"])
    if env.get("GP_ATLAS_DB") and env.get("ATLAS_SECRET_KEY"):
        db = Path(env["GP_ATLAS_DB"]).expanduser().resolve()
        if not db.is_file():
            raise PreflightError("GP_ATLAS_DB must point to an existing Atlas database file")
        ctx.signed_export = export_hook(db, env["ATLAS_SECRET_KEY"])
    return ctx


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    try:
        ctx = live_context()
        info = ctx.preflight()
    except PreflightError as exc:
        print(f"Preflight failed. {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Preflight failed ({type(exc).__name__}). Check Atlas connectivity and configuration", file=sys.stderr)
        return 2
    present = ", ".join(info["optional_inputs_present"]) or "none"
    print(f"Live preflight passed. Optional inputs present: {present}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
