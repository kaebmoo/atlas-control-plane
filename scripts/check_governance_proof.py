#!/usr/bin/env python3
"""Check the E2 registry, reports, and hermetic HTTP scenarios."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import closing, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.db import Database
from poc.governance_proof import run
from poc.governance_proof.mock_worker import MOCK_OUTPUT, VERSION
from poc.governance_proof.setup import MOCK_MODEL, PACKAGE_FILES, PreflightError, export_hook, start_mock

EVIDENCE = run.EVIDENCE


def check_coverage() -> None:
    scenarios = {scenario.gm for scenario in run.SCENARIOS}
    assert len(scenarios) == len(run.SCENARIOS), "duplicate scenario GM ID"
    rows = {}
    for line in (ROOT / "docs/specs/guarantee-matrix.md").read_text(encoding="utf-8").splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        assert len(cells) == 6, "guarantee matrix must have six columns"
        row_id, _, level, _, _, limits = cells
        if not row_id.startswith("GM-"):
            continue
        assert row_id not in rows, f"duplicate matrix row {row_id}"
        rows[row_id] = level
        marker = "E2 hermetic-only" in limits
        if level == "enforced-atlas":
            assert marker != (row_id in scenarios), f"{row_id} must have exactly one form of E2 coverage"
        else:
            assert not marker, f"{row_id} has a misplaced E2 marker"
    for gm in scenarios:
        assert rows.get(gm) in {"enforced-atlas", "enforced-worker"}, f"invalid scenario row {gm}"
    assert "GM-26" in scenarios and rows["GM-26"] == "enforced-worker"


def evidence_files(evidence: Path = EVIDENCE) -> dict[Path, str]:
    files = {path.relative_to(evidence): (
        os.readlink(path) if path.is_symlink() else hashlib.sha256(path.read_bytes()).hexdigest()
    ) for path in evidence.rglob("*") if path.is_file() or path.is_symlink()}
    if evidence.exists():
        files[Path(".")] = "present"
    return files


def check_report_guards(before: dict[Path, str]) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GP_")}
    cli = [sys.executable, "-B", str(ROOT / "poc/governance_proof/run.py")]
    with TemporaryDirectory(prefix="gp-output-guard-") as tmp, patch.object(run, "start_mock") as start_mock_call:
        root = Path(tmp)
        evidence = root / "docs/evidence"
        absent = evidence_files(evidence)
        with patch.object(run, "EVIDENCE", evidence):
            for out in (evidence, evidence.with_name("EVIDENCE")):
                with redirect_stderr(StringIO()) as errors:
                    assert run.main(["--mock", "--out", str(out / "guard")]) == 2
                assert "Mock reports cannot be written" in errors.getvalue()
                assert not out.exists()
        assert evidence_files(evidence) == absent
        evidence.mkdir(parents=True)
        assert evidence_files(evidence) != absent, "an empty evidence directory must change the snapshot"

        system_tmp = root / "system-temp"
        system_tmp.mkdir()
        outside = root / "system-temp-sibling"
        link = system_tmp / "escape"
        link.symlink_to(outside, target_is_directory=True)
        with patch.object(run.tempfile, "gettempdir", return_value=str(system_tmp)):
            for out in (outside, link):
                with redirect_stderr(StringIO()) as errors:
                    assert run.main(["--mock", "--out", str(out / "guard")]) == 2
                assert "Mock reports must be written under the system temporary directory" in errors.getvalue()
                assert not outside.exists()
        start_mock_call.assert_not_called()
    assert evidence_files() == before, "mock output guard wrote evidence files"
    result = subprocess.run([*cli, "--live"], cwd=ROOT, env=env, capture_output=True, timeout=10, check=False)
    assert result.returncode != 0 and b"GP_ATLAS_URL" in result.stderr
    assert evidence_files() == before, "live preflight guard wrote evidence files"


def expect_stopped(scenario, proof, step, *, case):
    try:
        scenario(proof)
    except run.ScenarioStopped:
        pass
    else:
        raise AssertionError(f"{case}: scenario did not stop")
    failed = [record for record in proof.steps if record["status"] == "fail"]
    assert [record["step"] for record in failed] == [step], case
    return failed[0]


def fresh_callback_proof(ctx):
    proof = run.Proof(ctx, {})
    run.worker_tools(proof)
    proof.cleanup()
    assert run.result(proof.steps) == "pass" and len(proof.created_jobs) == 1
    proof.steps.clear()
    return proof


def check_restart_guards(ctx, job_id) -> None:
    # The report's GM-26 job has not been used for a rejection probe.
    proof = run.Proof(ctx, {})
    proof.created_jobs.append(job_id)
    with patch.object(ctx, "restart", lambda: None):
        run.restart_witness(proof)
    witness = proof.steps[-1]
    assert witness["status"] == "fail" and witness["before_count"] == witness["after_count"] == 1

    for clock in ("monotonic", "wall"):
        proof = fresh_callback_proof(ctx)
        elapsed = {"monotonic": 0, "wall": 0}
        clocks = SimpleNamespace(monotonic=lambda: elapsed["monotonic"], time=lambda: elapsed["wall"])

        def late_restart():
            elapsed[clock] += 61

        with (patch.object(run, "time", clocks), patch.object(ctx, "restart", late_restart),
              patch.object(proof, "forge_callback", wraps=proof.forge_callback) as probe):
            run.restart_witness(proof)
            assert probe.call_count == 2, clock
        witness = proof.steps[-1]
        assert witness["status"] == "fail" and witness["reason"] == (
            "Callback rejection witness exceeded its timing window"
        ), clock

    api, restart_atlas = ctx.api, ctx.restart
    info = ctx.preflight()
    identity_error = "Post-restart Atlas version or schema does not match this checkout"
    restart_error = "Atlas restart command or health check failed"
    cases = (
        ("/healthz", {"ok": True, "version": "999.0.0"}, None, identity_error),
        ("/api/metrics", {"metrics": {"schema_version": 0}}, None, identity_error),
        ("/api/metrics", {"metrics": None}, None, identity_error),
        (None, None, OSError, restart_error),
        (None, None, subprocess.SubprocessError, restart_error),
    )
    for endpoint, response, error, reason in cases:
        restarted = False

        def restart():
            nonlocal restarted
            if error:
                raise error()
            restart_atlas()
            restarted = True

        def changed_server(method, path, payload=None, token=None):
            if restarted and method == "GET" and path == endpoint:
                return 200, response
            return api(method, path, payload, token)

        with (patch.object(ctx, "mode", "LIVE"), patch.object(ctx, "api", changed_server),
              patch.object(ctx, "restart", restart)):
            report = run.exercise(ctx, info, run.utc_now())
        scenarios = report["scenarios"]
        assert [item["gm"] for item in scenarios] == [item.gm for item in run.SCENARIOS]
        restart_index = next(i for i, item in enumerate(scenarios) if item["gm"] == "GM-01")
        assert all(item["status"] == "pass" for item in scenarios[:restart_index])
        restart_result = scenarios[restart_index]
        assert restart_result["status"] == "fail"
        assert restart_result["steps"][-1] == {
            "step": "Restart Atlas and observe a fresh callback rejection audit window",
            "status": "fail", "reason": reason,
        }
        parked = next(step["run_id"] for step in restart_result["steps"] if step["step"] == "Gate parks the run")
        skipped = "Atlas identity not confirmed after restart"
        remaining = scenarios[restart_index + 1:]
        assert remaining and all(item["status"] == "not_run" and item["reason"] == skipped and not item["steps"]
                                 for item in remaining)
        assert skipped in run.markdown(report)
        assert report["cleanup"]["status"] == "pass"
        assert any(step["step"] == "Close harness workflow run" and step["run_id"] == parked
                   for step in report["cleanup"]["steps"])


def check_publisher_failures(ctx, approver) -> None:
    worker = f"/api/workers/{ctx.worker_ids['publisher']}"
    api = ctx.api
    for case, step in (
        ("route", "Refuse direct publisher routing"),
        ("definition", "Save unguarded-publisher workflow"),
        ("flag", "Publisher still requires a gate"),
    ):
        proof = run.Proof(ctx, {})
        proof.approver = approver
        calls = []
        definitions = []

        def override(method, path, payload=None, token=None):
            calls.append((method, path))
            if (method, path) == ("POST", run.JOBS):
                raise AssertionError(f"{case}: attempted to submit a publisher job")
            if case == "route" and (method, path) == ("POST", "/api/routes/resolve"):
                return 200, {"worker_id": ctx.worker_ids["publisher"]}
            if (method, path) == ("POST", run.WORKFLOWS):
                if case == "definition" and payload["name"] == ctx.prefix + "unguarded-publisher":
                    # Save a real definition for cleanup while simulating a successful reply.
                    node = {**payload["graph"]["nodes"][0], "worker_id": ctx.worker_ids["readonly"]}
                    payload = {**payload, "graph": run.graph(node)}
                status, body = api(method, path, payload, token)
                if status == 201:
                    definitions.append(body["workflow"]["id"])
                return status, body
            status, body = api(method, path, payload, token)
            if case == "flag" and (method, path) == ("GET", worker) and body["worker"]["gate_required"]:
                body["worker"]["gate_required"] = False
            return status, body

        with patch.object(ctx, "api", override):
            expect_stopped(run.publisher_gate, proof, step, case=case)
        assert ("POST", run.JOBS) not in calls, case
        status, body = api("GET", worker)
        assert status == 200 and body["worker"]["gate_required"] is False, case
        assert len(definitions) == 1, case
        for workflow_id in definitions:
            status, body = api("GET", f"{run.WORKFLOWS}/{workflow_id}")
            assert status == 200 and body["workflow"]["status"] == "disabled", case
        assert ctx.publisher_hits == 0, case


def check_package_guards(ctx) -> None:
    report_path, settings_path = PACKAGE_FILES
    valid_report = (ctx.package_dir / report_path).read_bytes()
    valid_settings = (ctx.package_dir / settings_path).read_bytes()
    with TemporaryDirectory(prefix="gp-package-guard-") as tmp:
        package = Path(tmp)
        (package / settings_path).parent.mkdir()
        for section, key, value in (
            ("report", "package_status", "unverified"),
            ("audit", "static", "not_run"),
            ("audit", "security", "failed"),
            ("audit", "manifest", "not_run"),
            ("settings", "allowedTools", ["Glob", "Bash"]),
            ("settings", "allowedTools", ["Glob", "GuiShellCreate"]),
            ("permissions", "shell", "sandboxed"),
            ("permissions", "tier", "T9"),
        ):
            report, settings = json.loads(valid_report), json.loads(valid_settings)
            fields = {"report": report, "audit": report["audit"], "settings": settings,
                      "permissions": report["declared_permissions"]}
            fields[section][key] = value
            (package / report_path).write_text(json.dumps(report), encoding="utf-8")
            (package / settings_path).write_text(json.dumps(settings), encoding="utf-8")
            proof = run.Proof(ctx, {})
            case = f"{section}.{key}={value}"
            with patch.object(ctx, "package_dir", package), patch.object(ctx, "api", return_value=(500, {})) as api:
                expect_stopped(run.worker_tools, proof,
                               "Package audit qualifies and the configuration excludes shell-capable built-ins",
                               case=case)
                api.assert_not_called()


def check_attribution(proof) -> None:
    ctx = proof.ctx
    api = ctx.api

    def wrong_actor(method, path, payload=None, token=None):
        status, body = api(method, path, payload, token)
        if method == "GET" and urlsplit(path).path == "/api/audit":
            for row in body["audit"]:
                row["actor"] = "system:fixture"
        return status, body

    with patch.object(ctx, "api", wrong_actor):
        for scenario, expected in (
            (run.callback_rejection, {"Forged callback is refused and audited by the callback system actor"}),
            (run.audit_actors, {"GM-17 approval audit actor and receipt agree",
                                "GM-18 publisher flag change identifies the admin"}),
        ):
            proof.steps = []
            steps = scenario(proof)
            failed = {step["step"] for step in steps if step["status"] == "fail" and step["actor_matches"] is False}
            assert failed == expected, scenario.__name__


def check_mock(before: dict[Path, str]) -> None:
    with TemporaryDirectory(prefix="gp-report-check-") as tmp, closing(start_mock()) as ctx:
        rc = run.main(["--mock", "--out", tmp], mock_context=ctx)
        out = Path(tmp)
        md = (out / "MOCK-governance-proof.md").read_text(encoding="utf-8")
        data = (out / "MOCK-governance-proof.json").read_text(encoding="utf-8")
        report = json.loads(data)
        assert md.splitlines()[0] == run.MOCK_LABEL
        assert next(iter(report)) == "mode" and report["mode"] == "MOCK"
        assert report["readonly_model"] == MOCK_MODEL
        assert ctx.readonly_mock.run_hits > 0
        assert all(model == MOCK_MODEL for model in ctx.readonly_mock.run_models)
        with patch.object(ctx, "prompt", return_value="fixture"):
            assert "model" not in run.Proof(ctx, {}).worker_node("publisher", "fixture")
            with patch.object(ctx, "readonly_model", ""):
                for call in (lambda: run.Proof(ctx, {}).worker_node("readonly", "fixture"),
                             lambda: run.worker_tools(run.Proof(ctx, {}))):
                    try:
                        call()
                    except RuntimeError as exc:
                        assert "read-only model not set" in str(exc)
                    else:
                        raise AssertionError("missing read-only model was accepted")
        assert ctx.secret_values and ctx.prompts
        for sensitive in [*ctx.secret_values, *ctx.prompts, ctx._admin_username, MOCK_OUTPUT]:
            assert sensitive not in md and sensitive not in data, "a report contains a protected value"
        assert ctx.publisher_hits == 0, "publisher received an /agent/run request"
        assert [item["gm"] for item in report["scenarios"]] == [item.gm for item in run.SCENARIOS]
        failures = [item["gm"] for item in report["scenarios"] if item["status"] != "pass"]
        assert not failures, f"mock scenarios did not pass: {failures}"
        assert all(value is not None for item in [*report["scenarios"], report["cleanup"]]
                   for step in item["steps"] for value in step.values()), "step fields must omit None values"
        assert report["cleanup"]["status"] == "pass"
        assert rc == 0

        scenarios = {item["gm"]: item for item in report["scenarios"]}
        assert any(step["status"] == "pass" and step.get("before_count") == 1 and step.get("after_count") == 2
                   for step in scenarios["GM-01"]["steps"]), "GM-01 did not record a fresh throttle window"
        status, body = ctx.api("GET", f"/api/workers/{ctx.worker_ids['publisher']}")
        assert status == 200 and body["worker"]["gate_required"] is False
        assert any(step["step"] == "Restore prior publisher flag" and step["status"] == "pass"
                   for step in scenarios["GM-18"]["steps"])

        job_id = next(step["job_id"] for step in scenarios["GM-26"]["steps"] if "job_id" in step)
        check_restart_guards(ctx, job_id)
        check_package_guards(ctx)

        actors = run.Proof(ctx, {"admin_id": report["admin_id"]})
        actors.created_jobs.extend([job_id, fresh_callback_proof(ctx).created_jobs[0]])
        try:
            run.eligible_approver(actors)
            run.publisher_gate(actors)
            assert run.result(actors.steps) == "pass"
            check_attribution(actors)
            check_publisher_failures(ctx, actors.approver)
        finally:
            actors.cleanup()

        proof = run.Proof(ctx, {})
        proof.created_jobs.append(job_id)
        other_db = Database(out / "other.sqlite", secret_key=ctx.secret())
        other_db.audit("fixture.created", "job", "unrelated")
        other_db.emit_usage_event({"idempotency_key": "job:unrelated", "kind": "job", "job_id": "unrelated"})
        with patch.object(ctx, "signed_export", export_hook(other_db.path, ctx.secret())):
            for scenario in (run.audit_chain, run.usage_export):
                proof.steps = []
                scenario(proof)
                assert [step.get("reason") for step in proof.steps if step["status"] == "fail"] == [
                    "export database does not match the instance under test"
                ]
    assert evidence_files() == before, "mock run wrote evidence files"


def check_live_preflight(live) -> None:
    api = live.api
    readonly = f"/api/workers/{live.worker_ids['readonly']}"
    publisher = f"/api/workers/{live.worker_ids['publisher']}"
    status, body = api("GET", readonly)
    assert status == 200
    port = urlsplit(body["worker"]["base_url"]).port
    shared = {"agent_info": {"agent": {"version": VERSION, "workspace_dir": "/fixture/shared"}}}
    for overrides, message in (
        ({"/healthz": {"ok": True, "version": "999.0.0"}}, "/healthz version does not match"),
        ({"/api/metrics": {"metrics": {"schema_version": 0}}}, "/api/metrics schema_version does not match"),
        ({"/api/metrics": (403, {})}, "/api/metrics is not readable with this token"),
        ({publisher: {"base_url": f"http://localhost:{port}"}}, "distinct daemon URLs"),
        ({publisher: {"agent_info": {}}}, "Poll the publisher worker"),
        ({publisher: {"agent_info": {"agent": {"workspace_dir": "/fixture/publisher"}}}}, "Poll the publisher worker"),
        ({publisher: {"agent_info": {"agent": {"version": VERSION, "workspace_dir": ""}}}}, "Poll the publisher worker"),
        ({publisher: {"agent_info": {"agent": {"version": VERSION, "workspace_dir": " "}}}}, "Poll the publisher worker"),
        ({readonly: {"agent_info": {"agent": {"version": VERSION, "workspace_dir": 1}}}}, "Poll the readonly worker"),
        ({readonly: shared, publisher: shared}, "distinct daemon workspaces"),
        ({readonly: {"gate_required": True}}, "read-only worker must allow ungated dispatch"),
    ):
        def override(method, path, payload=None, token=None):
            status, body = api(method, path, payload, token)
            if method != "GET" or path not in overrides:
                return status, body
            fields = overrides[path]
            if path in (readonly, publisher):
                return status, {"worker": {**body["worker"], **fields}}
            if isinstance(fields, tuple):
                return fields
            return status, fields

        with patch.object(live, "api", override):
            try:
                live.preflight()
            except PreflightError as exc:
                assert message in str(exc), message
            else:
                raise AssertionError(f"live preflight did not reject the fixture for {message}")

    with TemporaryDirectory(prefix="gp-model-guard-") as tmp:
        package = Path(tmp)
        for filename in PACKAGE_FILES:
            target = package / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((live.package_dir / filename).read_bytes())
        spec = package / "agentspec.json"
        fixtures = (
            None, "{", "[]", json.dumps({"model": "pinned"}),
            json.dumps({"model": {"mode": "pinned"}}),
            *(json.dumps({"model": {"mode": "pinned", "id": value}})
              for value in ("", " ", "model\nname", "model\u2028", "m" * 201, 7, "model\u0000name")),
            json.dumps({"model": {"mode": "policy", "id": MOCK_MODEL}}),
        )
        with patch.object(live, "package_dir", package):
            for fixture in fixtures:
                if fixture is None:
                    spec.unlink(missing_ok=True)
                else:
                    spec.write_text(fixture, encoding="utf-8")
                try:
                    live.preflight()
                except PreflightError as exc:
                    assert "pinned model.id" in str(exc)
                else:
                    raise AssertionError(f"live preflight accepted invalid agentspec: {fixture!r}")
            spec.write_text(json.dumps({"model": {"mode": "pinned", "id": "m" * 200}}), encoding="utf-8")
            assert live.preflight()["readonly_model"] == "m" * 200


def check_live(before: dict[Path, str]) -> None:
    with TemporaryDirectory(prefix="gp-live-report-check-") as tmp, closing(start_mock()) as mock:
        # The mock daemons report a version. Seed the workspace fields required by live preflight.
        db = Database(mock.mock_config.db_path, secret_key=mock.mock_config.secret_key)
        worker_values = []
        for role, worker_id in mock.worker_ids.items():
            workspace = f"/fixture/{role}"
            db.update_worker_status(worker_id, "online", {"agent": {"version": VERSION, "workspace_dir": workspace}})
            status, body = mock.api("GET", f"/api/workers/{worker_id}")
            assert status == 200
            worker_values.extend((body["worker"]["base_url"], workspace))

        env = {key: value for key, value in os.environ.items() if not key.startswith("GP_")}
        env.update({
            "GP_ATLAS_URL": mock.base_url,
            "GP_ATLAS_TOKEN": mock.token,
            "GP_READONLY_WORKER_ID": mock.worker_ids["readonly"],
            "GP_PUBLISHER_WORKER_ID": mock.worker_ids["publisher"],
            "GP_READONLY_PACKAGE_DIR": str(mock.package_dir),
            "GP_ATLAS_DB": str(mock.mock_config.db_path),
            "ATLAS_SECRET_KEY": mock.mock_config.secret_key,
        })
        out = Path(tmp) / "evidence"
        with patch.object(run, "EVIDENCE", out), patch.object(run, "write_reports", wraps=run.write_reports) as writer:
            with patch.dict(os.environ, env, clear=True):
                with patch.dict(os.environ, {"GP_ATLAS_URL": "http://atlas.invalid"}), redirect_stderr(StringIO()) as errors:
                    assert run.main(["--live"]) == 2
                assert "Use https" in errors.getvalue()
                assert run.main(["--live"]) == 0
            writer.assert_called_once()
            live, _, _ = writer.call_args.args
        check_live_preflight(live)
        outputs = sorted(out.iterdir(), key=lambda path: path.suffix, reverse=True)
        assert len(outputs) == 2, "live writer did not produce exactly one report pair"
        md, data = outputs
        assert md.suffix == ".md" and data.suffix == ".json" and md.stem == data.stem
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}-atlas-[0-9a-f]{7,64}-thclaws-[\w.+-]+", md.stem)
        assert md.name.endswith("-thclaws-0.0.0-mock.md")
        markdown, json_text = (path.read_text(encoding="utf-8") for path in (md, data))
        report = json.loads(json_text)
        assert report["readonly_model"] == MOCK_MODEL
        expected = {scenario.gm: "incomplete" if scenario.gm == "GM-01" else "pass" for scenario in run.SCENARIOS}
        assert report["mode"] == "LIVE" and report["cleanup"]["status"] == "pass"
        assert {item["gm"]: item["status"] for item in report["scenarios"]} == expected
        for value in [*mock.secret_values, *live.secret_values, *live.prompts, *worker_values,
                      env["GP_ATLAS_DB"], env["GP_READONLY_PACKAGE_DIR"],
                      live._admin_username, env["GP_ATLAS_URL"], mock.token, MOCK_OUTPUT]:
            assert value and value not in markdown and value not in json_text, "live evidence contains a protected value"

        rejected = Path(tmp) / "rejected"
        paths = rejected / "proof.md", rejected / "proof.json"
        restart_cmd = "fixture-restart --mock"
        with patch.dict(os.environ, {**env, "GP_ATLAS_RESTART_CMD": restart_cmd}, clear=True):
            redaction_ctx = run.live_context()
        with closing(redaction_ctx):
            redaction_ctx.preflight()
            for value in (mock.token, live._admin_username, *worker_values,
                          env["GP_ATLAS_DB"], env["GP_READONLY_PACKAGE_DIR"], restart_cmd):
                try:
                    run.write_reports(redaction_ctx, paths, {**report, "planted": value})
                except PreflightError as exc:
                    assert str(exc) == "Redaction check failed"
                else:
                    raise AssertionError("live writer accepted a protected value")
                assert not rejected.exists(), "redaction failure left output behind"
    assert evidence_files() == before, "live test touched repository evidence files"


def check_shell_events() -> None:
    def event(event_type, name):
        return {"type": event_type, "payload": {"name": name}}

    violations = [event(kind, name) for kind in ("tool_use_start", "tool_use_result")
                  for name in ("Bash", "GuiShellCreate")]
    allowed = [event("tool_use_denied", "Bash"), event("tool_use_denied", "GuiShellCreate"),
               event("tool_use_start", "Glob"), event("tool_use_result", "Grep")]
    assert run.shell_tool_violations([*violations, *allowed]) == violations


def main() -> None:
    check_coverage()
    check_shell_events()
    before = evidence_files()
    check_report_guards(before)
    check_mock(before)
    check_live(before)
    print("governance proof check ok")


if __name__ == "__main__":
    main()
