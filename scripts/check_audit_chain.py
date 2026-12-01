"""G2: hermetic checks for the audit chain, signed export and actor attribution."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.app import AtlasHttpServer, AtlasRuntime
from atlas.config import Config
from atlas.db import MIGRATIONS, Database, _audit_row_hash
from atlas.usage import create_signed_usage_export, verify_signed_audit_export_file, verify_signed_usage_export_file
from atlas.workflows import WorkflowRunner
from scripts.check_lib import request_json
from scripts.check_usage import create_role_tokens

CHECK_KEY = "audit-chain-check-secret"
CREATED_AT = "2026-01-01T00:00:00Z"
GATE_GRAPH = {"start": "gate", "nodes": [{"id": "gate", "type": "human_gate"}], "edges": []}


def assert_chain(db: Database, *, first_bad_id: int | None = None) -> dict:
    report = db.verify_audit_chain()
    assert report["ok"] is (first_bad_id is None) and report["first_bad_id"] == first_bad_id, report
    return report


def check_fresh_db(root: Path) -> None:
    db = Database(root / "fresh.sqlite")
    assert assert_chain(db) == {
        "ok": True, "count": 0, "head_id": None, "head_hash": None, "first_bad_id": None,
    }
    db.audit("check.fresh", "fixture", "fresh")
    row = db.list_audit()[0]
    assert row["prev_hash"] == "0" * 64
    assert assert_chain(db) == {
        "ok": True, "count": 1, "head_id": row["id"], "head_hash": row["row_hash"], "first_bad_id": None,
    }


def check_legacy_db(root: Path) -> None:
    path = root / "legacy.sqlite"
    details = '{ "message": "ไทย", "keep": [ 1 ] }'
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("""
            CREATE TABLE audit_log (
              id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL,
              actor TEXT NOT NULL DEFAULT 'local', resource_type TEXT NOT NULL,
              resource_id TEXT NOT NULL, details TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
            )
        """)
        # The pre-existing table keeps its original columns when the base schema is loaded.
        conn.executescript(MIGRATIONS[0])
        conn.execute(
            "INSERT INTO workflow_definitions(id, name, status, graph, created_at, updated_at) "
            "VALUES ('legacy', 'Legacy', 'draft', '{}', ?, ?)", (CREATED_AT, CREATED_AT),
        )
        conn.executemany(
            "INSERT INTO audit_log VALUES (?, 'legacy.action', 'legacy', 'fixture', '', ?, ?)",
            [(7, details, CREATED_AT), (2, details, CREATED_AT)],
        )
        assert {row[1] for row in conn.execute("PRAGMA table_info(audit_log)")} == {
            "id", "action", "actor", "resource_type", "resource_id", "details", "created_at",
        }

    db = Database(path)
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
        columns = [tuple(row) for row in conn.execute("PRAGMA table_info(audit_log)")]
    with Database(root / "fresh-schema.sqlite").connect() as conn:
        assert columns == [tuple(row) for row in conn.execute("PRAGMA table_info(audit_log)")]
    first, second, migrated = rows
    assert [first["id"], second["id"], migrated["id"]] == [2, 7, 8]
    assert first["details"] == second["details"] == details
    assert migrated["action"] == "workflow_definition.status_backfill"
    canonical = json.dumps(
        ["2", "legacy.action", "legacy", "fixture", "", details, CREATED_AT],
        ensure_ascii=True, separators=(",", ":"),
    )
    assert first["row_hash"] == hashlib.sha256(("0" * 64 + canonical).encode("utf-8")).hexdigest()
    assert second["prev_hash"] == first["row_hash"] and migrated["prev_hash"] == second["row_hash"]
    report = assert_chain(db)
    assert report["count"] == 3 and report["head_hash"] == migrated["row_hash"]
    with db.connect() as conn:
        MIGRATIONS[-1](conn)
    db.init()
    assert assert_chain(db) == report
    db.audit("check.reopened", "fixture", "legacy")
    assert db.list_audit()[0]["prev_hash"] == report["head_hash"]
    assert assert_chain(db)["count"] == 4
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET details = '{}' WHERE id = ?", (second["id"],))
        MIGRATIONS[-1](conn)
    assert_chain(db, first_bad_id=second["id"])


def seeded_log(path: Path) -> tuple[Database, list[int]]:
    db = Database(path)
    for number in range(4):
        db.audit("check.seeded", "fixture", str(number), {"number": number})
    return db, [row["id"] for row in reversed(db.list_audit())]


def check_edit_details(root: Path) -> None:
    db, ids = seeded_log(root / "edit.sqlite")
    with db.connect() as conn:
        # Same JSON value with different stored TEXT must still fail.
        conn.execute("UPDATE audit_log SET details = ? WHERE id = ?", ('{ "number": 1 }', ids[1]))
    report = assert_chain(db, first_bad_id=ids[1])
    assert report["count"] == 4 and report["head_id"] == ids[-1]
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET details = CAST(X'FF' AS TEXT) WHERE id = ?", (ids[1],))
    assert assert_chain(db, first_bad_id=ids[1]) == report


def check_delete_middle(root: Path) -> None:
    db, ids = seeded_log(root / "delete.sqlite")
    with db.connect() as conn:
        conn.execute("DELETE FROM audit_log WHERE id = ?", (ids[1],))
    report = assert_chain(db, first_bad_id=ids[2])
    assert report["count"] == 3 and report["head_id"] == ids[-1]


def check_swap_rows(root: Path) -> None:
    db, ids = seeded_log(root / "swap.sqlite")
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET id = -1 WHERE id = ?", (ids[1],))
        conn.execute("UPDATE audit_log SET id = ? WHERE id = ?", (ids[1], ids[2]))
        conn.execute("UPDATE audit_log SET id = ? WHERE id = -1", (ids[2],))
    assert_chain(db, first_bad_id=ids[1])


def check_changed_link(root: Path) -> None:
    db, ids = seeded_log(root / "link.sqlite")
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET prev_hash = ? WHERE id = ?", ("0" * 64, ids[1]))
    assert_chain(db, first_bad_id=ids[1])


def check_unreadable_head(root: Path) -> None:
    db, ids = seeded_log(root / "unreadable-head.sqlite")
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET row_hash = X'FF' WHERE id = ?", (ids[-1],))
    report = assert_chain(db, first_bad_id=ids[-1])
    assert report["head_id"] == ids[-1] and report["head_hash"] is None


def check_recorded_head(root: Path) -> None:
    db, ids = seeded_log(root / "recorded-head.sqlite")
    recorded = assert_chain(db)
    head_id, head_hash = recorded["head_id"], recorded["head_hash"]
    db.audit("check.tail", "fixture", "first")
    assert assert_chain(db)["head_id"] > head_id
    with db.connect() as conn:
        conn.execute("DELETE FROM audit_log WHERE id > ?", (head_id,))
    assert assert_chain(db) == recorded

    db.audit("check.tail", "fixture", "second")
    extended = assert_chain(db)
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET details = '{}' WHERE id = ?", (ids[1],))
        rows = conn.execute("SELECT * FROM audit_log WHERE id >= ? ORDER BY id", (ids[1],)).fetchall()
        prev_hash = rows[0]["prev_hash"]
        for row in rows:
            row_hash = _audit_row_hash(prev_hash, row)
            conn.execute("UPDATE audit_log SET prev_hash = ?, row_hash = ? WHERE id = ?",
                         (prev_hash, row_hash, row["id"]))
            prev_hash = row_hash
        rewritten_hash = conn.execute("SELECT row_hash FROM audit_log WHERE id = ?", (head_id,)).fetchone()[0]
    report = assert_chain(db)
    assert (report["head_id"], report["count"]) == (extended["head_id"], extended["count"])
    assert rewritten_hash != head_hash


def check_concurrent_writers(root: Path) -> None:
    path = root / "threads.sqlite"
    databases = (Database(path), Database(path))
    workers, rows_per_worker = 6, 15
    ready = threading.Barrier(workers, timeout=5)

    def write(number: int) -> None:
        db = databases[number % len(databases)]
        ready.wait()
        with db.as_actor(f"writer-{number}"):
            for index in range(rows_per_worker):
                db.audit("check.concurrent", "fixture", str(index))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(write, range(workers)))
    db = databases[0]
    assert assert_chain(db)["count"] == workers * rows_per_worker
    assert {row["actor"] for row in db.list_audit()} == {f"writer-{index}" for index in range(workers)}


def assert_audit_rollback(db: Database, operation: Callable[[], object]) -> None:
    previous = assert_chain(db)
    append = db._append_audit
    failure = RuntimeError("injected audit failure")

    def append_then_fail(conn: sqlite3.Connection, *args, **kwargs) -> None:
        assert conn.in_transaction, "audit append ran outside the state transaction"
        append(conn, *args, **kwargs)
        raise failure

    with mock.patch.object(db, "_append_audit", side_effect=append_then_fail):
        try:
            operation()
        except RuntimeError as exc:
            assert exc is failure
        else:
            raise AssertionError("audit failure did not propagate")
    assert assert_chain(db) == previous


def check_job_terminal(root: Path) -> None:
    db = Database(root / "job.sqlite")
    worker = db.upsert_worker({"name": "Job fixture", "base_url": "http://127.0.0.1:1"})
    job = db.create_job({"worker_id": worker["id"], "prompt": "check terminal apply"})
    assert job["state"] == "queued"
    assert_audit_rollback(db, lambda: db.apply_job_terminal_result(job["id"], "succeeded"))
    assert db.get_job(job["id"]) == job
    previous = assert_chain(db)
    with db.as_actor("terminal-writer"):
        state = db.apply_job_terminal_result(
            job["id"], "succeeded", finished_at=CREATED_AT,
            artifacts=[{"job_id": job["id"], "key": "first"}, {"job_id": job["id"], "key": "second"}],
        )
    assert state == "succeeded"
    terminal, second_artifact, first_artifact = db.list_audit(limit=3)
    assert [row["action"] for row in (terminal, second_artifact, first_artifact)] == [
        "job.succeeded", "artifact.create", "artifact.create",
    ]
    assert terminal["resource_id"] == job["id"] and terminal["created_at"] == CREATED_AT
    assert all(row["actor"] == "terminal-writer" for row in (terminal, second_artifact, first_artifact))
    assert first_artifact["prev_hash"] == previous["head_hash"]
    assert terminal["prev_hash"] == second_artifact["row_hash"]
    assert assert_chain(db)["head_hash"] == terminal["row_hash"]


def check_transactional_writers(root: Path) -> None:
    db = Database(root / "writers.sqlite")
    run_id = db.create_workflow_run({"state": "running"})["id"]
    with db.as_actor("artifact-writer"):
        live = db.create_artifact_for_live_run({"run_id": run_id, "key": "live"})
        batch_ids = db.create_artifacts([{"run_id": run_id, "key": key} for key in ("first", "second")])
    artifacts = [row for row in reversed(db.list_audit()) if row["action"] == "artifact.create"]
    assert [row["resource_id"] for row in artifacts] == [live["id"], *batch_ids]
    assert all(row["actor"] == "artifact-writer" for row in artifacts)
    assert_chain(db)

    user_id = db.create_user("session-writer", "check-password", "viewer")["id"]

    def session() -> tuple[dict, str]:
        return db.create_login_session(user_id, ttl_seconds=3600, max_active_sessions=1)

    def expire(token_id: str) -> None:
        with db.connect() as conn:
            conn.execute("UPDATE api_tokens SET expires_at = '2000-01-01T00:00:00Z' WHERE id = ?", (token_id,))

    expired, _ = session()
    expire(expired["id"])
    capped, _ = session()
    last, last_token = session()
    expire(last["id"])
    assert db.authenticate_api_token(last_token) is None

    lifecycle = [row for row in reversed(db.list_audit()) if row["actor"] == "system:token-lifecycle"]
    assert [(row["action"], row["resource_id"]) for row in lifecycle] == [
        ("auth.session_expired", expired["id"]),
        ("auth.session_cap_revoked", capped["id"]),
        ("auth.session_expired", last["id"]),
    ]
    assert_chain(db)


def run_cli(db_path: Path, module: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", module, *args], cwd=ROOT, capture_output=True, text=True,
        env={"PATH": os.environ.get("PATH", os.defpath), "ATLAS_DB": str(db_path), "ATLAS_SECRET_KEY": CHECK_KEY},
        check=False, timeout=10,
    )


def check_signed_export(root: Path) -> None:
    db, ids = seeded_log(root / "signed.sqlite")
    path = root / "signed.json"
    export_cli = run_cli(db.path, "atlas.usage", "audit-export", str(path))
    assert export_cli.returncode == 0, export_cli.stderr
    original_file = path.read_bytes()
    export = json.loads(original_file)
    payload = export["payload"]
    assert payload["schema"] == "atlas.audit.v1" and export["algorithm"] == "HMAC-SHA256"
    assert [row["id"] for row in payload["audit"]] == ids
    assert payload["audit"][0]["details"] == '{"number":0}'
    assert (payload["head_id"], payload["head_hash"]) == (ids[-1], assert_chain(db)["head_hash"])
    canonical = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert export["signature"] == hmac.new(CHECK_KEY.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    assert CHECK_KEY.encode("utf-8") not in original_file
    assert run_cli(db.path, "atlas.usage", "audit-verify", str(path)).returncode == 0

    other = Database(root / "other.sqlite")
    override_path = root / "override.json"
    override = run_cli(other.path, "atlas.usage", "audit-export", str(override_path), "--db", str(db.path))
    assert override.returncode == 0, override.stderr
    override_payload = json.loads(override_path.read_bytes())["payload"]
    assert override_payload["audit"] == payload["audit"]
    # Both the head and row content are authenticated.
    for target, key in ((payload, "head_hash"), (payload["audit"][0], "details")):
        original = target[key]
        target[key] = "changed"
        path.write_text(json.dumps(export), encoding="utf-8")
        assert run_cli(db.path, "atlas.usage", "audit-verify", str(path)).returncode != 0
        target[key] = original

    invalid_path = root / "invalid-export.json"
    for signed, verify, verify_other in (
        (export, verify_signed_audit_export_file, verify_signed_usage_export_file),
        (create_signed_usage_export(db, CHECK_KEY), verify_signed_usage_export_file, verify_signed_audit_export_file),
    ):
        invalid_path.write_text(json.dumps(signed), encoding="utf-8")
        assert verify(invalid_path, CHECK_KEY) is True
        assert verify_other(invalid_path, CHECK_KEY) is False
        invalid_path.write_text(json.dumps({**signed, "signature": "é"}), encoding="utf-8")
        assert verify(invalid_path, CHECK_KEY) is False
        invalid_path.write_bytes(b"\xff")
        assert verify(invalid_path, CHECK_KEY) is False

    path.write_bytes(original_file)
    with db.connect() as conn:
        conn.execute("DELETE FROM audit_log WHERE id = ?", (ids[1],))
    rejected = run_cli(db.path, "atlas.usage", "audit-export", str(path))
    assert rejected.returncode != 0 and "audit chain is broken" in rejected.stderr
    assert path.read_bytes() == original_file


def check_admin_cli(root: Path) -> None:
    db, ids = seeded_log(root / "cli.sqlite")
    good = run_cli(db.path, "atlas.admin", "audit-verify")
    assert good.returncode == 0 and json.loads(good.stdout) == assert_chain(db)
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET details = '{}' WHERE id = ?", (ids[0],))
    broken = run_cli(db.path, "atlas.admin", "audit-verify")
    assert broken.returncode != 0 and json.loads(broken.stdout) == assert_chain(db, first_bad_id=ids[0])


def check_missing_db_cli(root: Path) -> None:
    db_path, export_path = root / "missing.sqlite", root / "missing-export.json"
    for module, args in (
        ("atlas.admin", ("audit-verify",)),
        ("atlas.usage", ("audit-export", str(export_path))),
    ):
        result = run_cli(db_path, module, *args)
        assert result.returncode != 0 and "does not exist" in result.stderr, (module, result.stderr)
        assert not db_path.exists() and not export_path.exists(), module


def assert_audited(db: Database, previous: dict, actor: str, action: str, resource_id: str, details: dict) -> dict:
    report = assert_chain(db)
    assert report["count"] == previous["count"] + 1
    row = db.list_audit(limit=1)[0]
    assert (row["actor"], row["action"], row["resource_id"], row["details"]) == (actor, action, resource_id, details)
    assert row["prev_hash"] == previous["head_hash"] and row["row_hash"] == report["head_hash"]
    return report


def check_run_controls(root: Path) -> None:
    db = Database(root / "run.sqlite")
    runner = WorkflowRunner(db, job_service=None)
    run_id = db.create_workflow_run({
        "state": "running", "current_nodes": ["gate"], "graph_snapshot": GATE_GRAPH,
    })["id"]
    previous = assert_chain(db)
    with db.as_actor("pause-caller"):
        assert runner.pause_run(run_id)["state"] == "paused"
        paused = assert_audited(db, previous, "pause-caller", "workflow_run.paused", run_id, {})
        assert runner.pause_run(run_id)["state"] == "paused"
        assert assert_chain(db) == paused

    with db.as_actor("resume-caller"), mock.patch.object(runner, "_spawn_thread") as spawn:
        assert runner.resume_run(run_id)["state"] == "running"
        spawn.assert_called_once()
    assert_audited(db, paused, "resume-caller", "workflow_run.resumed", run_id, {})

    approvals = [db.create_approval({
        "run_id": run_id, "node_key": "gate", "approval_key": str(index),
    })["id"] for index in range(3)]
    db.decide_approval(approvals[-1], "approved")
    run_before = db.get_workflow_run(run_id)
    approvals_before = [db.get_approval(approval) for approval in approvals]
    for control in (runner.pause_run, runner.cancel_run):
        assert_audit_rollback(db, lambda: control(run_id))
        assert db.get_workflow_run(run_id) == run_before
        assert [db.get_approval(approval) for approval in approvals] == approvals_before
    previous = assert_chain(db)
    with db.as_actor("cancel-caller"):
        assert runner.cancel_run(run_id)["state"] == "cancelled"
        cancelled = assert_audited(
            db, previous, "cancel-caller", "workflow_run.cancelled", run_id,
            {"cancelled_approval_ids": sorted(approvals[:2])},
        )
        assert [db.get_approval(approval)["state"] for approval in approvals] == ["cancelled", "cancelled", "approved"]
        assert runner.cancel_run(run_id)["state"] == "cancelled"
        for control in (runner.pause_run, runner.resume_run):
            try:
                control(run_id)
            except ValueError:
                pass
            else:
                raise AssertionError("terminal run accepted an invalid control")
        assert assert_chain(db) == cancelled

    for control, stale_state, actual_state in (
        (runner.pause_run, "running", "succeeded"),
        (runner.resume_run, "paused", "running"),
    ):
        stored = db.create_workflow_run({"state": actual_state, "graph_snapshot": GATE_GRAPH})
        run_id = stored["id"]
        previous, events = assert_chain(db), db.list_workflow_events(run_id)
        stale = {**stored, "state": stale_state}
        with (
            mock.patch.object(db, "get_workflow_run", wraps=db.get_workflow_run, side_effect=[stale, mock.DEFAULT]),
            mock.patch.object(runner, "_spawn_thread") as spawn,
        ):
            assert control(run_id)["state"] == actual_state
            spawn.assert_not_called()
        assert db.get_workflow_run(run_id) == stored
        assert assert_chain(db) == previous
        assert db.list_workflow_events(run_id) == events


def check_verify_permissions(db: Database, base: str, tokens: dict[str, str]) -> None:
    assert request_json(base, "GET", "/api/audit/verify")[0] == 401
    for role, expected in (("admin", 200), ("auditor", 200), ("operator", 403), ("viewer", 403)):
        status, body, _ = request_json(base, "GET", "/api/audit/verify", token=tokens[role])
        assert status == expected, (role, status)
        assert body == (assert_chain(db) if expected == 200 else {"error": "forbidden"})
    status, body, _ = request_json(base, "GET", "/api/audit?limit=1", token=tokens["auditor"])
    assert status == 200 and body["audit"] == db.list_audit(limit=1)
    assert all(len(body["audit"][0][key]) == 64 for key in ("prev_hash", "row_hash"))


def check_verify_broken(db: Database, base: str, token: str) -> None:
    bad_id = db.list_audit(limit=1)[0]["id"]
    with db.connect() as conn:
        conn.execute("UPDATE audit_log SET action = 'check.tampered' WHERE id = ?", (bad_id,))
    status, body, _ = request_json(base, "GET", "/api/audit/verify", token=token)
    assert status == 200 and body["ok"] is False and body["first_bad_id"] == bad_id, (status, body)


def check_run_control_http(db: Database, base: str) -> None:
    username = "http-run-operator"
    user = db.create_user(username, "check-password", "operator")
    _, token = db.create_api_token(user["id"], "run controls check")
    run_id = db.create_workflow_run({"state": "running", "graph_snapshot": GATE_GRAPH})["id"]
    for action, state, details in (("pause", "paused", {}), ("cancel", "cancelled", {"cancelled_approval_ids": []})):
        previous = assert_chain(db)
        status, body, _ = request_json(base, "POST", f"/api/workflow-runs/{run_id}/{action}", token=token)
        assert status == 200 and body["run"]["state"] == state, (status, body)
        assert_audited(db, previous, username, f"workflow_run.{state}", run_id, details)


def check_webhook_audit(runtime: AtlasRuntime, base: str, token: str) -> None:
    db = runtime.db
    workflow_id = db.create_workflow_definition({"name": "Probe fixture", "graph": GATE_GRAPH})["id"]
    path = f"/api/workflows/{workflow_id}/test-approval-webhook"

    def probe(ok: bool, receiver_status: int | None, reason: str = "") -> None:
        previous = assert_chain(db)
        status, body, _ = request_json(base, "POST", path, token=token)
        assert status == 200 and body["test"]["ok"] is ok, (status, body)
        assert body["test"].get("status") == receiver_status, body
        if reason:
            assert reason in body["test"]["reason"], body
        assert_audited(db, previous, "operator", "workflow.approval_webhook_tested", workflow_id, {"ok": ok})

    settings = runtime.outbound.settings
    with mock.patch("atlas.outbound._send", side_effect=[204, 503, OSError("probe transport failed")]) as send:
        probe(True, 204)
        probe(False, 503)
        probe(False, None, "OSError: probe transport failed")
        with mock.patch.object(runtime.outbound, "settings", replace(settings, allowlist=("127.0.0.2",))):
            probe(False, None, "not covered by ATLAS_OUTBOUND_ALLOWLIST")
        with mock.patch.object(runtime.outbound, "settings", replace(settings, secret_key=None)):
            probe(False, None, "ATLAS_SECRET_KEY is not configured")
        assert send.call_count == 3


def main() -> None:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        check_fresh_db(root)
        check_legacy_db(root)
        check_edit_details(root)
        check_delete_middle(root)
        check_swap_rows(root)
        check_changed_link(root)
        check_unreadable_head(root)
        check_recorded_head(root)
        check_concurrent_writers(root)
        check_job_terminal(root)
        check_transactional_writers(root)
        check_signed_export(root)
        check_admin_cli(root)
        check_missing_db_cli(root)
        check_run_controls(root)
        runtime = AtlasRuntime(Config(
            host="127.0.0.1", port=0, db_path=root / "api.sqlite", api_token=None,
            request_timeout_seconds=2, enable_loopback_without_token=False, secret_key=CHECK_KEY,
            outbound_allowlist=("127.0.0.1",), approval_webhook_url="http://127.0.0.1:1/probe",
        ))
        try:
            tokens = create_role_tokens(runtime)
            with AtlasHttpServer(("127.0.0.1", 0), runtime) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{server.server_address[1]}"
                    check_verify_permissions(runtime.db, base, tokens)
                    check_webhook_audit(runtime, base, tokens["operator"])
                    check_run_control_http(runtime.db, base)
                    check_verify_broken(runtime.db, base, tokens["auditor"])
                finally:
                    server.shutdown()
                    thread.join(timeout=2)
        finally:
            runtime.close()
    print("audit chain check ok")


if __name__ == "__main__":
    main()
