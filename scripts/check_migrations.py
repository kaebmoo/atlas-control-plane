from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.db import MIGRATIONS, SCHEMA_VERSION, Database, hash_api_token


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


GATE_APPROVER_COLUMNS = {
    "approvals": {"eligible_user_ids", "excluded_requester_id", "decided_by", "decided_by_username", "decided_via"},
    "workflow_runs": {"created_by", "trigger_id", "trigger_created_by", "trigger_created_by_username"},
    "workflow_triggers": {"created_by", "created_by_username"},
}


def check_gate_approvers_migration(path: Path) -> None:
    stamp = "2026-01-01T00:00:00Z"
    with sqlite3.connect(path) as raw:
        raw.row_factory = sqlite3.Row
        raw.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        for version, step in enumerate(MIGRATIONS[:18], start=1):
            if callable(step):
                step(raw)
            else:
                raw.executescript(step)
            raw.execute("INSERT INTO schema_version VALUES (?, ?)", (version, stamp))
        raw.execute(
            "INSERT INTO workflow_definitions(id, name, graph, created_at, updated_at) VALUES ('wfd_old', 'Old', '{}', ?, ?)",
            (stamp, stamp),
        )
        raw.execute(
            "INSERT INTO workflow_runs(id, name, state, created_at, updated_at) VALUES ('wfr_old', 'Old', 'succeeded', ?, ?)",
            (stamp, stamp),
        )
        raw.execute(
            "INSERT INTO approvals(id, run_id, node_key, approval_key, state, created_at, updated_at) "
            "VALUES ('apr_old', 'wfr_old', 'review', 'historical', 'approved', ?, ?)",
            (stamp, stamp),
        )
        raw.execute(
            "INSERT INTO workflow_triggers(id, workflow_definition_id, name, type, created_at, updated_at) "
            "VALUES ('wtr_old', 'wfd_old', 'Old', 'manual', ?, ?)",
            (stamp, stamp),
        )
        raw.execute(
            "INSERT INTO workflow_trigger_events(id, trigger_id, run_id, state, created_at) "
            "VALUES ('wte_old', 'wtr_old', 'wfr_old', 'started', ?)", (stamp,),
        )
        before = {table: _columns(raw, table) for table in GATE_APPROVER_COLUMNS}
    raw.close()
    db = Database(path)
    with db.connect() as conn:
        for table, added in GATE_APPROVER_COLUMNS.items():
            assert _columns(conn, table) - before[table] == added
            columns = [row for row in conn.execute(f"PRAGMA table_info({table})") if row["name"] in added]
            assert all(row["type"] == "TEXT" and row["notnull"] == 0 and row["dflt_value"] is None for row in columns)
            assert not (added & {row["from"] for row in conn.execute(f"PRAGMA foreign_key_list({table})")})
            old = conn.execute(f"SELECT * FROM {table}").fetchone()
            assert all(old[name] is None for name in added), (table, dict(old))
        MIGRATIONS[18](conn)
        assert conn.execute("SELECT COUNT(*) FROM schema_version WHERE version = 19").fetchone()[0] == 1
    assert "trigger" not in db.get_workflow_run("wfr_old")
    assert db.verify_audit_chain()["ok"]


def main() -> None:
    with TemporaryDirectory() as tmp:
        # 1. Fresh DB initializes to the final schema_version with all columns.
        fresh = Path(tmp) / "fresh.sqlite"
        db = Database(fresh)
        assert db.schema_version() == SCHEMA_VERSION, db.schema_version()
        with db.connect() as conn:
            assert "handoff_prompt" in _columns(conn, "jobs")
            assert {"choices", "selected_choice"} <= _columns(conn, "approvals")
            assert "default_reply" in _columns(conn, "workflow_definitions")
            assert {"expires_at", "purpose"} <= _columns(conn, "api_tokens")
            assert "interface" in _columns(conn, "workflow_definitions")
            assert {"interface_snapshot", "workflow_version_snapshot"} <= _columns(conn, "workflow_runs")
            for table, columns in GATE_APPROVER_COLUMNS.items():
                assert columns <= _columns(conn, table)
            rows = conn.execute("SELECT version FROM schema_version ORDER BY version").fetchall()
        assert [r[0] for r in rows] == list(range(1, SCHEMA_VERSION + 1)), rows

        # 2. init() run again is a no-op: version unchanged, no duplicate rows/columns.
        db.init()
        db.init()
        assert db.schema_version() == SCHEMA_VERSION
        with db.connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
            jobs_cols = list(conn.execute("PRAGMA table_info(jobs)").fetchall())
        assert count == SCHEMA_VERSION, count
        assert len({c[1] for c in jobs_cols}) == len(jobs_cols), "duplicate columns after re-init"

        # 3. An older snapshot (no schema_version, missing late columns) migrates forward.
        legacy = Path(tmp) / "legacy.sqlite"
        raw = sqlite3.connect(legacy)
        raw.executescript(
            """
            CREATE TABLE jobs (
              id TEXT PRIMARY KEY, worker_id TEXT NOT NULL, state TEXT NOT NULL,
              prompt TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE approvals (
              id TEXT PRIMARY KEY, run_id TEXT NOT NULL, node_key TEXT NOT NULL,
              approval_key TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              UNIQUE(run_id, approval_key)
            );
            INSERT INTO jobs(id, worker_id, state, prompt, created_at, updated_at)
              VALUES ('j1', 'w1', 'done', 'hi', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            """
        )
        raw.commit()
        raw.close()
        with sqlite3.connect(legacy) as conn:
            assert "handoff_prompt" not in _columns(conn, "jobs")
            assert "choices" not in _columns(conn, "approvals")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "schema_version" not in tables

        migrated = Database(legacy)
        assert migrated.schema_version() == SCHEMA_VERSION, migrated.schema_version()
        with migrated.connect() as conn:
            assert "default_reply" in _columns(conn, "workflow_definitions")
        with migrated.connect() as conn:
            assert "handoff_prompt" in _columns(conn, "jobs")
            assert {"choices", "selected_choice"} <= _columns(conn, "approvals")
            # pre-existing data survived; new tables from the base schema now exist
            assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
            assert "workflow_runs" in {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }

        # 4. A deployed v12 DB gets explicit token lifecycle columns. The only legacy
        # dashboard sessions Atlas can identify are the token_ids in auth.login audit
        # details; they are force-revoked so the user signs in under the new TTL. An
        # unclassified token remains an API token for operator review (never infer it
        # from a display name).
        legacy_tokens = Path(tmp) / "legacy-tokens.sqlite"
        raw = sqlite3.connect(legacy_tokens)
        raw.row_factory = sqlite3.Row
        raw.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        for version, step in enumerate(MIGRATIONS[:13], start=1):
            if callable(step):
                step(raw)
            else:
                raw.executescript(step)
            raw.execute("INSERT INTO schema_version(version, applied_at) VALUES (?, ?)", (version, "2026-01-01T00:00:00Z"))
        raw.execute(
            "INSERT INTO users(id, username, password_hash, role, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("usr_legacy", "legacy", "unused", "viewer", "active", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        for token_id in ("tok_login", "tok_unknown"):
            raw.execute(
                "INSERT INTO api_tokens(id, user_id, token_hash, name, created_at) VALUES (?, ?, ?, ?, ?)",
                (token_id, "usr_legacy", hash_api_token(token_id), "dashboard login", "2026-01-01T00:00:00Z"),
            )
        raw.execute(
            "INSERT INTO audit_log(action, actor, resource_type, resource_id, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("auth.login", "legacy", "user", "usr_legacy", '{"token_id":"tok_login"}', "2026-01-01T00:00:00Z"),
        )
        raw.commit()
        raw.close()
        migrated_tokens = Database(legacy_tokens)
        assert migrated_tokens.schema_version() == SCHEMA_VERSION
        with migrated_tokens.connect() as conn:
            rows = {
                row["id"]: dict(row)
                for row in conn.execute("SELECT id, purpose, expires_at, revoked_at FROM api_tokens")
            }
            assert rows["tok_login"]["purpose"] == "session" and rows["tok_login"]["revoked_at"]
            assert rows["tok_unknown"]["purpose"] == "api" and rows["tok_unknown"]["revoked_at"] is None
            assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'auth.session_legacy_revoked'").fetchone()[0] == 1

        # 5. A deployed v14 DB (Milestone B's predecessor) gets the interface columns as
        # NULL on pre-existing rows -- "no authoritative contract", not "{}".
        legacy_interface = Path(tmp) / "legacy-interface.sqlite"
        raw = sqlite3.connect(legacy_interface)
        raw.row_factory = sqlite3.Row
        raw.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        for version, step in enumerate(MIGRATIONS[:14], start=1):
            if callable(step):
                step(raw)
            else:
                raw.executescript(step)
            raw.execute("INSERT INTO schema_version(version, applied_at) VALUES (?, ?)", (version, "2026-01-01T00:00:00Z"))
        raw.execute(
            "INSERT INTO workflow_definitions(id, name, description, version, status, graph, policy, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("wfd_legacy", "Legacy", "", 1, "active", '{"start":"a","nodes":[],"edges":[]}', "{}", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        raw.execute(
            "INSERT INTO workflow_runs(id, workflow_definition_id, name, state, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("wfr_legacy", "wfd_legacy", "Legacy run", "succeeded", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        raw.commit()
        raw.close()
        migrated_interface = Database(legacy_interface)
        assert migrated_interface.schema_version() == SCHEMA_VERSION
        with migrated_interface.connect() as conn:
            assert "interface" in _columns(conn, "workflow_definitions")
            assert {"interface_snapshot", "workflow_version_snapshot"} <= _columns(conn, "workflow_runs")
        definition = migrated_interface.get_workflow_definition("wfd_legacy")
        assert definition is not None and definition.get("interface") is None, definition
        run = migrated_interface.get_workflow_run("wfr_legacy")
        assert run is not None and run.get("interface_snapshot") is None and run.get("workflow_version_snapshot") is None, run
        check_gate_approvers_migration(Path(tmp) / "legacy-gates.sqlite")

    print("migrations check ok")


if __name__ == "__main__":
    main()
