from __future__ import annotations

import base64
import contextvars
import fnmatch
import hashlib
import json
import logging
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

from .db import (
    APPROVAL_DECIDER_ROLES,
    GATE_REQUIRED_VISITS,
    ROLES,
    ApprovalNotEligible,
    Database,
    InvalidOverrideReason,
    UnstaffedApprovalPark,
    WorkflowCheckpointEvent,
    WorkflowVersionConflict,
    now_iso,
    resolve_in_store,
)
from .jobs import (
    CALLBACK_RETRY_ENVELOPE_SECONDS,
    JOB_EXECUTION_MODES,
    UPSTREAM_INPUT_MAX_BYTES,
    UPSTREAM_INPUT_MAX_FILES,
    _WorkerGateContext,
    _validate_collect_files,
    artifact_max_files_cap,
    check_worker_gate_required,
)
from .outbound import OutboundService, resolve_outbound_target
from .router import Router, WorkerGateRequired
from .sync_files import SyncFileError, _reject_unsafe_path
from .thclaws_client import ThClawsClient
from .usage import elapsed_seconds
from .workflow_interface import validate_run_input


WORKFLOW_EXECUTION_MODES = frozenset({"test", "production"})


class InvalidGateApprovers(ValueError):
    def __init__(self, node_key: str, reason: str):
        super().__init__(f"invalid_gate_approvers: {node_key}: {reason}")
        self.reason = reason
        self.payload = {"error": "invalid_gate_approvers", "node_key": node_key, "reason": reason}


class WorkflowWorkerGateRequired(ValueError):
    def __init__(self, worker_id: str, node_key: str, reason: str):
        super().__init__(f"workflow_worker_gate_required: {node_key} targets {worker_id}: {reason}")
        self.payload = {
            "error": "workflow_worker_gate_required", "worker_id": worker_id, "node_key": node_key, "reason": reason,
        }


def validate_gate_approvers(
    nodes: list[dict[str, Any]], directory: list[dict[str, Any]] | None = None, *,
    require_known: bool = False, require_active: bool = False,
) -> None:
    """Validate each gate in graph order. A missing directory requests structural checks only."""
    accounts = {account["username"]: account for account in directory or []}
    for node in nodes:
        if node.get("type") != "human_gate" or "approvers" not in node:
            continue
        selectors = node["approvers"]
        node_key = node["id"]
        if not isinstance(selectors, dict) or selectors.keys() - {"users", "roles", "exclude_requester"}:
            raise InvalidGateApprovers(node_key, "invalid_shape")
        users, roles = selectors.get("users", []), selectors.get("roles", [])
        if not isinstance(selectors.get("exclude_requester", False), bool) or any(
            not isinstance(values, list)
            or any(not isinstance(value, str) or not value or value != value.strip() for value in values)
            or len(values) != len(set(values))
            for values in (users, roles)
        ) or not (users or roles) or set(roles) - ROLES:
            raise InvalidGateApprovers(node_key, "invalid_shape")
        if set(roles) - APPROVAL_DECIDER_ROLES:
            raise InvalidGateApprovers(node_key, "role_cannot_decide")
        if directory is not None:
            if require_known and any(name not in accounts for name in users):
                raise InvalidGateApprovers(node_key, "unknown_user")
            resolved = [accounts[name] for name in users if name in accounts]
            if require_active and any(account["status"] != "active" for account in resolved):
                raise InvalidGateApprovers(node_key, "inactive_user")
            if any(account["role"] not in APPROVAL_DECIDER_ROLES for account in resolved):
                raise InvalidGateApprovers(node_key, "user_cannot_decide")


def approval_webhook_url(definition: dict[str, Any] | None, default: str | None) -> str | None:
    policy = (definition or {}).get("policy") or {}
    return policy.get("approval_webhook_url") or default


class WorkflowNotRunnable(ValueError):
    """The workflow's status forbids starting a run in the requested execution mode.

    Stable error contract: HTTP callers receive `payload` verbatim as a 409 body —
    `{"error": "workflow_not_runnable", "reason": ..., "status": ...}` — so clients can
    branch on `reason` without parsing prose. `str(exc)` stays informative for the
    non-HTTP paths (trigger events record it as the failure text)."""

    def __init__(self, status: str, reason: str):
        super().__init__(f"workflow_not_runnable: {reason} (status: {status})")
        self.status = status
        self.reason = reason
        self.payload = {"error": "workflow_not_runnable", "reason": reason, "status": status}


def ensure_workflow_runnable(definition: dict[str, Any], execution_mode: str) -> None:
    """The one status/mode gate for every definition-backed start path (direct API,
    trigger fire, synchronous run_workflow). draft+test is the only draft run allowed;
    active runs in both modes; disabled (or any unknown legacy status) never runs —
    fail closed, an omitted mode upstream must already have defaulted to production."""
    if execution_mode not in WORKFLOW_EXECUTION_MODES:
        raise ValueError(f"execution_mode must be one of {sorted(WORKFLOW_EXECUTION_MODES)}")
    status = definition.get("status") or "draft"
    if status == "active":
        return
    if status == "draft":
        if execution_mode == "test":
            return
        raise WorkflowNotRunnable("draft", "draft_requires_test_mode")
    if status == "disabled":
        raise WorkflowNotRunnable("disabled", "workflow_disabled")
    raise WorkflowNotRunnable(status, "status_not_runnable")


_FIELD_RE = re.compile(r"{([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)}")
_JOB_TERMINAL_STATES = {"succeeded", "failed", "cancelled"}
# Extra wait the runner grants a callback job PAST its deadline+grace, to let the reaper's
# sweep actually terminal-ize it before the runner gives up (so the runner observes the
# terminal state rather than cancelling a job the reaper is about to fail).
_CALLBACK_WAIT_SWEEP_MARGIN_SECONDS = 120


def _callback_wait_extra_seconds(callback_deadline_at: str, grace_seconds: float, now_epoch: float) -> float | None:
    """Seconds from now the workflow runner must keep waiting on a callback job: the time left
    until its deadline PLUS the grace (the reaper's retry-envelope window). Returns None when
    the deadline is unparseable or already past (nothing to extend). Pure/injectable so the
    grace term is unit-testable without minute-scale real time."""
    try:
        deadline_epoch = datetime.strptime(callback_deadline_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except (ValueError, TypeError):
        return None
    remaining = deadline_epoch - now_epoch
    if remaining <= 0:
        return None
    return remaining + grace_seconds
# Input Adapter Contract (docs/specs/input-adapter-contract.md) §3: the reserved `_meta` key
# inside run input. Every field is optional; only a malformed shape / unknown channel / an
# undeliverable callback_url rejects the run (fail closed) — a bare payload with no `_meta` is
# unaffected, matching every channel that posts to Atlas today.
_META_SOURCE_CHANNELS = frozenset({"line", "email", "web_form", "api", "schedule", "other"})
_META_REPLY_MODES = frozenset({"webhook", "none"})
_MANAGER_SCHEMA = "manager_decision_v1"
# D2b-1/F1b: the closed vocabularies, exported so ONE definition feeds both the validator and
# the AI builder context (atlas/app.py:_builder_context). They used to be inline literals here,
# hand-copied there; three of the four field-test failures in
# docs/plans/ai-draft-contract-hardening-plan.md were "a rule the validator enforces that the
# context never states", so a silently stale copy is this system's most expensive defect class.
# scripts/check_workflow_api.py asserts set equality between each context vocabulary and its
# constant — adding a type without updating the context now fails the gate, not the field test.
WORKFLOW_NODE_TYPES = frozenset({"worker", "manager", "join", "human_gate"})
WORKFLOW_CONDITION_TYPES = frozenset(
    {"always", "artifact_equals", "artifact_in", "manager_selected", "human_selected", "max_iterations_below"}
)
WORKFLOW_TRIGGER_TYPES = {"manual", "schedule", "webhook", "workflow_run_completed", "artifact_created", "worker_status_changed"}
_EVENT_TRIGGER_FILTERS = {
    "workflow_run_completed": {"source_workflow_definition_id": "workflow_definition_id", "state": "state"},
    "artifact_created": {"source_workflow_definition_id": "workflow_definition_id", "key": "key", "kind": "kind"},
    "worker_status_changed": {"worker_id": "worker_id", "status": "status"},
}
# Allowed config keys for the trigger types whose config is a CLOSED object in
# docs/specs/workflow-trigger.schema.json (additionalProperties:false) — a misspelled filter
# key (e.g. "kee" instead of "key") would otherwise be silently ignored, turning a narrow
# filter into a match-all. manual/webhook are intentionally absent: the schema declares their
# config as an open object, so arbitrary keys are valid and must NOT be rejected.
TRIGGER_CONFIG_KEYS = {
    "schedule": {"interval_minutes", "daily_time"},
    "workflow_run_completed": {"source_workflow_definition_id", "state"},
    "artifact_created": {"source_workflow_definition_id", "key", "kind"},
    "worker_status_changed": {"worker_id", "status"},
}
# Backstop against runaway event-driven automation (e.g. A->B->A completion-trigger loops).
MAX_TRIGGER_CHAIN_DEPTH = 20
LOGGER = logging.getLogger(__name__)


def _trigger_chain_blocks(target_workflow_id: Any, source_workflow_id: Any, chain: list[Any] | None) -> bool:
    """True if an event-driven trigger should be skipped to prevent runaway automation: the
    target is the source workflow (direct self-trigger), the target already appears in the
    chain of workflows that led here (a cycle such as A->B->A), or the chain is too deep."""
    chain = chain or []
    if target_workflow_id and target_workflow_id == source_workflow_id:
        return True
    if target_workflow_id and target_workflow_id in chain:
        return True
    return len(chain) >= MAX_TRIGGER_CHAIN_DEPTH


def validate_reply_config(reply: Any, outbound_allowlist: tuple[str, ...], field: str = "_meta.reply") -> None:
    """Validate the reply object shared by run input and workflow defaults."""
    if not isinstance(reply, dict):
        raise ValueError(f"{field} must be an object")
    mode = reply.get("mode") or "none"
    if mode not in _META_REPLY_MODES:
        raise ValueError(f"{field}.mode must be one of {sorted(_META_REPLY_MODES)}")
    callback_url = reply.get("callback_url")
    if callback_url is not None:
        if not isinstance(callback_url, str) or not callback_url:
            raise ValueError(f"{field}.callback_url must be a non-empty string")
        target = resolve_outbound_target(callback_url, outbound_allowlist)
        if not target.allowed:
            raise ValueError(f"{field}.callback_url is not deliverable: {target.reason}")
    elif mode == "webhook":
        raise ValueError(f"{field}.callback_url is required when mode is webhook")
    correlation_id = reply.get("correlation_id")
    if correlation_id is not None and not isinstance(correlation_id, str):
        raise ValueError(f"{field}.correlation_id must be a string")


def validate_workflow_default_reply(default_reply: Any, outbound_allowlist: tuple[str, ...]) -> None:
    if default_reply is not None:
        validate_reply_config(default_reply, outbound_allowlist, "default_reply")


def validate_run_input_envelope(input: dict[str, Any], outbound_allowlist: tuple[str, ...]) -> None:
    """IA-1: validate the reserved `_meta` object on run input, if present, on BOTH ingress
    paths (they share this one choke point: WorkflowRunner.start_workflow). `_meta` and every
    field inside it are optional; only `_meta` not being an object, an unknown source.channel,
    or a reply.callback_url that IA-1's shared allowlist check would refuse rejects the run —
    fail closed so Atlas never creates a run promising provenance or a reply it cannot honor."""
    if "_meta" not in input:
        return
    meta = input["_meta"]
    if not isinstance(meta, dict):
        raise ValueError("_meta must be an object")
    source = meta.get("source")
    if source is not None:
        if not isinstance(source, dict):
            raise ValueError("_meta.source must be an object")
        channel = source.get("channel")
        if channel is not None and channel not in _META_SOURCE_CHANNELS:
            raise ValueError(f"_meta.source.channel must be one of {sorted(_META_SOURCE_CHANNELS)}")
        for key in ("adapter", "form", "external_id", "received_at"):
            if key in source and source[key] is not None and not isinstance(source[key], str):
                raise ValueError(f"_meta.source.{key} must be a string")
    reply = meta.get("reply")
    if reply is not None:
        validate_reply_config(reply, outbound_allowlist)


def _audit_input_provenance(db: Database, run_id: str, input: dict[str, Any]) -> None:
    """IA-1 guarantee: on run start, record `_meta.source` (visibility only, no secrets — there
    are none in the envelope by design) against the resulting run_id."""
    source = (input.get("_meta") or {}).get("source")
    if not isinstance(source, dict):
        return
    db.audit(
        "workflow_run.provenance",
        "workflow_run",
        run_id,
        {key: source.get(key) for key in ("channel", "adapter", "form", "external_id")},
    )


def validate_workflow_graph(graph: dict[str, Any], policy: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(graph, dict):
        raise ValueError("workflow graph must be an object")
    if policy is not None and not isinstance(policy, dict):
        raise ValueError("workflow policy must be an object")

    nodes = graph.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("workflow graph nodes must be a non-empty list")

    node_ids = set()
    node_map = {}
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise ValueError(f"workflow node at index {index} must be an object")
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id.strip():
            raise ValueError(f"workflow node at index {index} requires a non-empty id")
        if node_id in node_ids:
            raise ValueError(f"duplicate node id: {node_id}")
        node_ids.add(node_id)
        node_map[node_id] = node
        if not isinstance(node.get("type"), str) or not node["type"].strip():
            raise ValueError(f"workflow node {node_id} requires a non-empty type")
        if node["type"] not in WORKFLOW_NODE_TYPES:
            raise ValueError(f"workflow node {node_id} uses unsupported type: {node['type']}")
        if node["type"] == "manager" and node.get("schema", _MANAGER_SCHEMA) != _MANAGER_SCHEMA:
            raise ValueError(f"workflow manager node {node_id} schema must be {_MANAGER_SCHEMA}")
        if node["type"] == "join":
            mode = node.get("mode", "all")
            if not isinstance(mode, str) or mode not in {"all", "any", "quorum"}:
                raise ValueError(f"workflow join node {node_id} mode must be all, any, or quorum")
            if mode == "quorum" and (not isinstance(node.get("quorum"), int) or node["quorum"] <= 0):
                raise ValueError(f"workflow join node {node_id} quorum must be a positive integer")
        if node["type"] == "human_gate" and "choices" in node:
            choices = node["choices"]
            if not isinstance(choices, list) or not choices:
                raise ValueError(f"workflow human_gate node {node_id} choices must be a non-empty list")
            choice_ids = []
            for choice in choices:
                if not isinstance(choice, dict) or not isinstance(choice.get("id"), str) or not choice["id"].strip():
                    raise ValueError(f"workflow human_gate node {node_id} choice requires id")
                if not isinstance(choice.get("label"), str) or not choice["label"].strip():
                    raise ValueError(f"workflow human_gate node {node_id} choice {choice['id']} requires label")
                choice_ids.append(choice["id"])
            if len(choice_ids) != len(set(choice_ids)):
                raise ValueError(f"workflow human_gate node {node_id} choice ids must be unique")
        if "budget_units" in node and (not isinstance(node["budget_units"], int) or node["budget_units"] <= 0):
            raise ValueError(f"workflow node {node_id} budget_units must be a positive integer")
        if node["type"] in {"worker", "manager"} and "execution" in node and (
            not isinstance(node["execution"], str) or node["execution"] not in JOB_EXECUTION_MODES
        ):
            # isinstance first: an unhashable value would TypeError out of the set probe (500).
            raise ValueError(f"workflow node {node_id} execution must be one of {sorted(JOB_EXECUTION_MODES)}")
        if node["type"] in {"worker", "manager"} and "collect_files" in node:
            # T5: validate the node's post-run collection list at save time (same rules AND
            # the same cap source as the job submit path), so a bad list is a save-time error,
            # not a run-time surprise.
            try:
                _validate_collect_files(node["collect_files"], artifact_max_files_cap())
            except ValueError as exc:
                raise ValueError(f"workflow node {node_id} {exc}") from exc
        if "collect_required" in node:
            # Opt-in strict collection. Only meaningful next to a collection declaration, so
            # the key without collect_files is a save-time error instead of a setting that
            # silently does nothing. Default (absent) is exactly the legacy behavior.
            if node["type"] not in {"worker", "manager"}:
                # Only worker/manager nodes ever run a job, so only they can collect. Without
                # this, a human_gate carrying collect_files + collect_required saved fine and
                # the strictness was silently ignored at runtime.
                raise ValueError(f"workflow node {node_id} collect_required is only valid on worker or manager nodes")
            if not isinstance(node["collect_required"], bool):
                raise ValueError(f"workflow node {node_id} collect_required must be a boolean")
            if not node.get("collect_files"):
                raise ValueError(f"workflow node {node_id} collect_required requires collect_files")

    start = graph.get("start")
    if not isinstance(start, str) or not start.strip():
        raise ValueError("workflow graph requires start")
    if start not in node_ids:
        raise ValueError(f"workflow graph start references missing node: {start}")

    edges = graph.get("edges", [])
    if not isinstance(edges, list):
        raise ValueError("workflow graph edges must be a list")
    for index, edge in enumerate(edges):
        _validate_edge(edge, index, node_ids)
        condition = edge.get("condition", {"type": "always"})
        if node_map[edge["from"]]["type"] == "manager" and condition.get("type") != "manager_selected":
            raise ValueError(f"workflow manager edge at index {index} requires manager_selected condition")
        if condition.get("type") == "manager_selected":
            if node_map[edge["from"]]["type"] != "manager":
                raise ValueError(f"workflow edge at index {index} manager_selected requires manager source")
            if condition.get("target") != edge["to"]:
                raise ValueError(f"workflow edge at index {index} manager_selected target must match edge target")
        if condition.get("type") == "human_selected":
            source = node_map[edge["from"]]
            if source["type"] != "human_gate":
                raise ValueError(f"workflow edge at index {index} human_selected requires human_gate source")
            choices = {choice["id"] for choice in source.get("choices") or []}
            if condition.get("choice") not in choices:
                raise ValueError(f"workflow edge at index {index} human_selected choice is not declared by source gate")
        if node_map[edge["from"]]["type"] == "human_gate" and node_map[edge["from"]].get("choices") and condition.get("type") != "human_selected":
            raise ValueError(f"workflow human_gate edge at index {index} requires human_selected condition")

    # T6: a push_files edge only makes sense with the file-handoff opt-in. Save-time guard
    # (the run loop re-checks policy.file_handoff as a second, runtime guard before any push).
    if not (policy or {}).get("file_handoff"):
        for index, edge in enumerate(edges):
            if isinstance(edge, dict) and edge.get("push_files"):
                raise ValueError(f"workflow edge at index {index} push_files requires policy.file_handoff=true")

    incoming: dict[str, set[str]] = {node_id: set() for node_id in node_ids}
    for edge in edges:
        incoming[edge["to"]].add(edge["from"])
    for node in nodes:
        if node.get("type") == "join" and node.get("mode", "all") == "quorum" and node["quorum"] > len(incoming[node["id"]]):
            raise ValueError(f"workflow join node {node['id']} quorum exceeds distinct incoming upstream count")

    if _has_cycle(node_ids, edges) and not _has_loop_guard(policy or {}, edges):
        raise ValueError("workflow graph has a cycle; policy.max_iterations or max_iterations_below is required")

    return graph


def workflow_graph_warnings(graph: dict[str, Any]) -> list[str]:
    """Return compatibility warnings for valid graphs without changing their save behavior.

    ``collect_files`` predates workflow-node collection and remains accepted on non-job nodes so
    old definitions can still be saved. It has no runtime effect there, so surface that fact to
    API callers instead of making the accepted legacy field look meaningful.
    """
    warnings = []
    for node in graph.get("nodes", []):
        if isinstance(node, dict) and "collect_files" in node and node.get("type") not in {"worker", "manager"}:
            warnings.append(
                f"workflow node {node.get('id', '<unknown>')} collect_files is ignored because only worker or manager nodes run jobs"
            )
    return warnings


# Hard safety caps for workflow policy. Shared by the workflow API and pack import so
# neither path can persist a policy the other would reject. ponytail: one source.
WORKFLOW_POLICY_LIMITS = {
    "max_jobs": 100,
    "max_iterations": 100,
    "max_attempts_per_node": 25,
    "max_minutes": 1440,
    "requires_human_after_iterations": 100,
    "max_budget_units": 1000000,
}


def validate_workflow_policy(policy: dict[str, Any] | None) -> None:
    if policy is None:
        return
    if not isinstance(policy, dict):
        raise ValueError("workflow policy must be an object")
    for key, maximum in WORKFLOW_POLICY_LIMITS.items():
        if key not in policy:
            continue
        value = policy[key]
        if not isinstance(value, int) or value <= 0 or value > maximum:
            raise ValueError(f"workflow policy {key} must be an integer between 1 and {maximum}")
    if "stop_on_first_failure" in policy and not isinstance(policy["stop_on_first_failure"], bool):
        raise ValueError("workflow policy stop_on_first_failure must be boolean")
    if "file_handoff" in policy and not isinstance(policy["file_handoff"], bool):
        # T6 opt-in for edge push_files. A bare boolean, off by default.
        raise ValueError("workflow policy file_handoff must be boolean")
    _validate_approval_sla_policy(policy)



def _validate_approval_sla_policy(policy: dict[str, Any]) -> None:
    """D2c-2: per-workflow approval SLA, overriding the ATLAS_APPROVAL_* defaults so departments
    sharing one Atlas can route their own reminders without an ops change.

    Only the SHAPE is checked here; the URL is re-checked against the operator's outbound
    allowlist at send time (resolve_outbound_target), which is what stops a workflow author
    pointing Atlas at an arbitrary host.
    """
    if "approval_webhook_url" in policy:
        url = policy["approval_webhook_url"]
        if url is not None and (not isinstance(url, str) or not url.strip()):
            raise ValueError("workflow policy approval_webhook_url must be a non-empty string or null")
    if "approval_overdue_hours" not in policy:
        return
    hours = policy["approval_overdue_hours"]
    if (
        not isinstance(hours, list)
        or not hours
        or any(isinstance(item, bool) or not isinstance(item, int) or item <= 0 for item in hours)
    ):
        raise ValueError("workflow policy approval_overdue_hours must be a non-empty list of positive integers")
    if list(hours) != sorted(set(hours)):
        # Ascending and unique, because the index into this list IS the `level` sent to the
        # receiver; out-of-order thresholds would deliver level 2 before level 1.
        raise ValueError("workflow policy approval_overdue_hours must be ascending and unique")


def _string_list(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError(f"{name} must be a list of ids")
    return value


def _worker_matches_role(worker: dict[str, Any], role: str) -> bool:
    # Both sides are stripped+lowercased: the caller normalizes the node's role the same way,
    # and the AI-draft builder context advertises available_roles stripped — an unstripped
    # comparison here would reject a role the context told the model to use (legacy rows only;
    # upsert_worker normalizes on write).
    tags = {str(tag).strip().lower() for tag in worker.get("tags") or [] if str(tag).strip()}
    return str(worker.get("role") or "").strip().lower() == role or role in tags


def validate_workflow_references(db: Any, graph: dict[str, Any], policy: dict[str, Any], allow_unresolved_roles: bool = False) -> None:
    """Validate that a graph's worker/workspace references are consistent with the instance and
    the policy. The SINGLE source of truth shared by the workflow API (atlas/app.py) and pack
    import (atlas/packs.py), so the two can't drift: existence, workspace↔worker ownership,
    node-vs-policy allow-lists, allow-list members exist, and role resolvability."""
    workers = {worker["id"]: worker for worker in db.list_workers()}
    workspaces = {workspace["id"]: workspace for workspace in db.list_workspaces()}
    allowed_worker_ids = set(_string_list(policy.get("allowed_worker_ids"), "policy.allowed_worker_ids"))
    allowed_workspace_ids = set(_string_list(policy.get("allowed_workspace_ids"), "policy.allowed_workspace_ids"))

    for worker_id in allowed_worker_ids:
        if worker_id not in workers:
            raise ValueError(f"policy allowed_worker_ids references unknown worker: {worker_id}")
    for workspace_id in allowed_workspace_ids:
        if workspace_id not in workspaces:
            raise ValueError(f"policy allowed_workspace_ids references unknown workspace: {workspace_id}")

    for node in graph.get("nodes") or []:
        node_id = node["id"]
        worker_id = node.get("worker_id")
        workspace_id = node.get("workspace_id")
        role = str(node.get("role") or "").strip().lower()

        if worker_id and worker_id not in workers:
            raise ValueError(f"workflow node {node_id} references unknown worker_id: {worker_id}")
        if worker_id and allowed_worker_ids and worker_id not in allowed_worker_ids:
            raise ValueError(f"workflow node {node_id} worker_id is not allowed by policy")

        if workspace_id:
            workspace = workspaces.get(workspace_id)
            if not workspace:
                raise ValueError(f"workflow node {node_id} references unknown workspace_id: {workspace_id}")
            if worker_id and workspace["worker_id"] != worker_id:
                raise ValueError(f"workflow node {node_id} workspace_id does not belong to worker_id")
            if allowed_workspace_ids and workspace_id not in allowed_workspace_ids:
                raise ValueError(f"workflow node {node_id} workspace_id is not allowed by policy")
            if allowed_worker_ids and workspace["worker_id"] not in allowed_worker_ids:
                raise ValueError(f"workflow node {node_id} workspace worker is not allowed by policy")

        if (
            role
            and not worker_id
            and not workspace_id
            and not allow_unresolved_roles
            and not any(_worker_matches_role(worker, role) for worker in workers.values())
        ):
            raise ValueError(f"workflow node {node_id} role has no matching worker: {role}")


def gate_required_guard_error(graph: dict[str, Any], node_key: str) -> str | None:
    """Check immediate predecessors, including conditional edges."""
    start = graph.get("start")
    if not start or not node_key:
        return "invalid_predecessor"
    if node_key == start:
        return "node_is_start"
    nodes = {node["id"]: node for node in graph.get("nodes") or []
             if isinstance(node, dict) and isinstance(node.get("id"), str)}
    edges = graph.get("edges") or []

    def incoming(key: str) -> list[dict[str, Any]]:
        predecessors = []
        for edge in edges:
            if isinstance(edge, dict) and edge.get("to") == key:
                source = edge.get("from")
                predecessors.append(nodes.get(source, {}) if isinstance(source, str) else {})
        return predecessors

    predecessors = incoming(node_key)
    if not predecessors:
        return "missing_incoming_edges"
    if any(source.get("type") != "human_gate" for source in predecessors):
        join = predecessors[0]
        if len(predecessors) != 1 or join.get("type") != "join" or join.get("mode", "all") != "all":
            return "invalid_predecessor"
        if join.get("id") == start:
            return "guard_join_is_start"
        predecessors = incoming(join["id"])
        if not predecessors:
            return "guard_join_missing_incoming_edges"
        if any(source.get("type") != "human_gate" for source in predecessors):
            return "invalid_predecessor"
    reason = "guard_gate_requires_approvers_and_exclusion"
    for gate in predecessors:
        try:
            validate_gate_approvers([gate])
        except InvalidGateApprovers:
            return reason
        if gate.get("approvers", {}).get("exclude_requester") is not True:
            return reason
    return None


def validate_gate_required_pins(db: Database, graph: dict[str, Any]) -> None:
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") not in ("worker", "manager"):
            continue
        worker_id = node.get("worker_id")
        workspace_id = node.get("workspace_id")
        if workspace_id:
            workspace = db.get_workspace(workspace_id)
            if workspace:
                worker_id = workspace["worker_id"]
        if worker_id and db.worker_gate_required(worker_id):
            node_key = node.get("id", "")
            reason = gate_required_guard_error(graph, node_key)
            if reason:
                raise WorkflowWorkerGateRequired(worker_id, node_key, reason)


def render_prompt(
    template: str,
    input: dict[str, Any] | None = None,
    artifacts: dict[str, Any] | list[dict[str, Any]] | None = None,
    run: dict[str, Any] | None = None,
    node: dict[str, Any] | None = None,
    job: dict[str, Any] | None = None,
) -> str:
    if not isinstance(template, str):
        raise ValueError("prompt template must be a string")
    context = {
        "input": _as_dict(input, "input"),
        "artifact": _artifact_map(artifacts),
        "run": _as_dict(run, "run"),
        "node": _as_dict(node, "node"),
        "job": _as_dict(job, "job"),
    }

    def replace(match: re.Match[str]) -> str:
        return _prompt_value(_resolve_path(match.group(1), context))

    return _FIELD_RE.sub(replace, template)


class WorkflowRunner:
    def __init__(
        self,
        db: Database,
        job_service: Any,
        poll_interval_seconds: float = 0.2,
        max_wait_seconds: float = 3600,
        outbound_allowlist: tuple[str, ...] = (),
        outbound_service: OutboundService | None = None,
        approval_webhook_default: str | None = None,
    ):
        self.db = db
        self.job_service = job_service
        self.poll_interval_seconds = poll_interval_seconds
        self.max_wait_seconds = max_wait_seconds
        self.outbound_allowlist = outbound_allowlist
        # OB-1: the sender for _meta.reply.webhook deliveries, subscribed to this runner's own
        # workflow_run_completed emission (see _notify_run_completed). None in test harnesses
        # that construct a bare WorkflowRunner — delivery is then simply a no-op.
        self.outbound_service = outbound_service
        self.approval_webhook_default = approval_webhook_default
        self.trigger_service: WorkflowTriggerService | None = None
        self._threads: dict[str, threading.Thread] = {}
        self._thread_lock = threading.RLock()

    def run_workflow(
        self,
        workflow_definition_id: str,
        input: dict[str, Any] | None = None,
        execution_mode: str = "production",
    ) -> dict[str, Any]:
        definition = self.db.get_workflow_definition(workflow_definition_id)
        if not definition:
            raise ValueError(f"Unknown workflow_definition_id: {workflow_definition_id}")
        ensure_workflow_runnable(definition, execution_mode)
        if input is None:
            input = {}
        if not isinstance(input, dict):
            raise ValueError("workflow input must be an object")
        input = self._with_default_reply(definition, input)
        # Definition-backed runs MUST validate interface input and carry the
        # interface/version snapshots no matter which entry point starts them —
        # otherwise this synchronous path would silently bypass the contract
        # start_workflow enforces (docs/adr/0002).
        interface = definition.get("interface")
        validate_run_input(interface, input)
        return self.run_graph(
            definition["graph"],
            definition.get("policy") or {},
            input=input,
            workflow_definition_id=workflow_definition_id,
            name=definition.get("name") or "Workflow run",
            interface=interface,
            workflow_version=definition.get("version"),
        )

    def start_workflow(
        self,
        workflow_definition_id: str,
        input: dict[str, Any] | None = None,
        expected_workflow_version: int | None = None,
        hold: bool = False,
        execution_mode: str = "production",
        *,
        identity: dict[str, Any] | None = None,
        _trigger: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # expected_workflow_version is a DIRECT-START-ONLY guard (never passed by trigger
        # fire — v1 does not add a trigger-side version pin, docs/adr/0002). Loaded and
        # compared against the SAME definition object used for graph/policy/interface/
        # snapshots below, so there is no second read and no time-of-check/time-of-use gap.
        definition = self.db.get_workflow_definition(workflow_definition_id)
        if not definition:
            raise ValueError(f"Unknown workflow_definition_id: {workflow_definition_id}")
        # Status gate first, against that SAME definition object. execution_mode defaults to
        # production so legacy callers (and trigger fire) fail closed on draft/disabled.
        ensure_workflow_runnable(definition, execution_mode)
        graph = definition["graph"]
        policy = definition.get("policy") or {}
        interface = definition.get("interface")
        if input is None:
            input = {}
        if not isinstance(input, dict):
            # Normalize only None -> {}; a falsy non-object ([], "", 0, False) must be rejected,
            # not silently coerced to an empty object.
            raise ValueError("workflow input must be an object")
        input = self._with_default_reply(definition, input)
        validate_run_input_envelope(input, self.outbound_allowlist)
        if expected_workflow_version is not None:
            if isinstance(expected_workflow_version, bool) or not isinstance(expected_workflow_version, int) or expected_workflow_version < 1:
                raise ValueError("expected_workflow_version must be a positive integer")
            if definition.get("version") != expected_workflow_version:
                raise WorkflowVersionConflict("workflow version conflict; refresh and merge before starting")
        # Effective-input size cap, business projection, and business-schema validation —
        # a no-op when the definition has no interface (exact legacy behavior).
        validate_run_input(interface, input)
        validate_workflow_graph(graph, policy)
        self._validate_callback_nodes_supported(graph)
        created_by = "system:internal"
        if identity is not None:
            created_by = identity.get("id") or f"system:{identity['username']}"
        elif _trigger is not None:
            created_by = "system:trigger"
        run = self._create_run(
            graph,
            policy,
            input,
            workflow_definition_id,
            definition.get("name") or "Workflow run",
            interface=interface,
            workflow_version=definition.get("version"),
            # A held run is born paused and NEVER executes until an explicit resume — the
            # window exists so callers can attach input files (POST /api/workflow-runs/{id}/files)
            # race-free before the first node dispatches. Born-paused (not running-then-paused)
            # so no runner thread can win a race with the state flip. With no started
            # attempt, restart reconciliation leaves it paused.
            state="paused" if hold else "running",
            created_by=created_by,
            trigger=_trigger,
        )
        _audit_input_provenance(self.db, run["id"], input)
        if hold:
            self.db.append_workflow_event(run["id"], "run_created_held")
            self.db.audit("workflow.run_created_held", "workflow_run", run["id"], {})
            return self.db.get_workflow_run(run["id"]) or run
        self._start_background(run["id"], graph, policy, input)
        return self.db.get_workflow_run(run["id"]) or run

    def _with_default_reply(self, definition: dict[str, Any], input: Any) -> Any:
        """Copy a definition default only when the caller did not supply `_meta.reply`.
        The stored default is re-validated against the CURRENT allowlist only when it is
        about to be applied: a run that supplies its own reply must not be blocked by a
        default that a later allowlist change made undeliverable."""
        default_reply = definition.get("default_reply")
        if default_reply is None:
            return input

        def apply(base: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
            validate_workflow_default_reply(default_reply, self.outbound_allowlist)
            return {**base, "_meta": {**meta, "reply": dict(default_reply)}}

        if input is None:
            return apply({}, {})
        if not isinstance(input, dict):
            return input
        if "_meta" not in input:
            return apply(input, {})
        meta = input.get("_meta")
        if isinstance(meta, dict) and "reply" not in meta:
            return apply(input, meta)
        return input

    def _validate_callback_nodes_supported(self, graph: dict[str, Any]) -> None:
        """Reject a run whose graph opts into execution:'callback' when the deployment cannot
        deliver callbacks (no public base URL / signing key) — at START time, so the caller
        gets the promised synchronous 400 instead of a run that 202s and fails later inside
        the background node submission."""
        nodes = graph.get("nodes") or []
        if not any(isinstance(node, dict) and node.get("execution") == "callback" for node in nodes):
            return
        base_url = getattr(self.job_service, "public_base_url", None)
        secret_key = getattr(self.job_service, "secret_key", None)
        if not base_url or not secret_key:
            raise ValueError(
                "workflow uses execution 'callback' nodes but async execution is not configured"
                " (ATLAS_PUBLIC_BASE_URL and ATLAS_SECRET_KEY are required)"
            )

    def _run_graph_policy(self, run: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Resolve the graph+policy a run must execute. Prefer the snapshot captured at run
        creation, so resume/recovery runs the SAME definition the run started on even after
        the live workflow_definition is edited or deleted. Fall back to the live definition
        only for legacy runs created before snapshots existed; raise if neither is available."""
        graph = run.get("graph_snapshot")
        if isinstance(graph, dict) and graph.get("nodes") is not None:
            policy = run.get("policy_snapshot")
            return graph, policy if isinstance(policy, dict) else {}
        definition = self.db.get_workflow_definition(run.get("workflow_definition_id") or "")
        if not definition:
            raise ValueError("workflow definition is unavailable; run cannot be resumed")
        return definition["graph"], definition.get("policy") or {}

    def pause_run(self, run_id: str) -> dict[str, Any]:
        with self._thread_lock:
            run = self.db.get_workflow_run(run_id)
            if not run:
                raise ValueError(f"Unknown workflow_run_id: {run_id}")
            if run["state"] == "paused":
                return run
            if run["state"] != "running":
                raise ValueError(f"workflow run {run_id} cannot be paused from {run['state']}")
            if not self.db.finalize_workflow_run(
                run_id, "paused", allowed_from=("running",), audit_action="workflow_run.paused",
            ):
                return self.db.get_workflow_run(run_id) or run
            self.db.append_workflow_event(run_id, "run_paused")
        return self.db.get_workflow_run(run_id) or run

    def resume_run(self, run_id: str, retry_interrupted: bool = False) -> dict[str, Any]:
        with self._thread_lock:
            run = self.db.get_workflow_run(run_id)
            if not run:
                raise ValueError(f"Unknown workflow_run_id: {run_id}")
            if run["state"] == "recovery_required":
                if not retry_interrupted:
                    raise ValueError("workflow run requires explicit retry_interrupted authorization")
                graph, policy = self._run_graph_policy(run)
                counters = run.get("counters") or {}
                completed = set(counters.get("completed_nodes") or [])
                recovery = counters.get("recovery") or {}
                interrupted = [item.get("node_key") for item in recovery.get("interrupted") or [] if item.get("node_key")]
                ready = []
                for node_key in [*interrupted, *(run.get("current_nodes") or [])]:
                    if node_key not in completed and node_key not in ready:
                        ready.append(node_key)
                if not ready:
                    raise ValueError("workflow run has no incomplete nodes to retry")
                recovery["retry_authorized_at"] = now_iso()
                counters["recovery"] = recovery
                self.db.update_workflow_run(run_id, state="running", current_nodes=ready, counters=counters, error=None, finished_at=None)
                self.db.append_workflow_event(run_id, "recovery_retry_authorized", {"nodes": ready})
                self.db.audit("workflow.recovery_retry_authorized", "workflow_run", run_id, {"nodes": ready})
                self._spawn_thread(run_id, graph, policy, run.get("input") or {})
                return self.db.get_workflow_run(run_id) or run
            if run["state"] != "paused":
                raise ValueError(f"workflow run {run_id} cannot be resumed from {run['state']}")
            graph, policy = self._run_graph_policy(run)
            if not self.db.finalize_workflow_run(
                run_id, "running", allowed_from=("paused",), audit_action="workflow_run.resumed",
                error=None, finished_at=None,
            ):
                return self.db.get_workflow_run(run_id) or run
            self.db.append_workflow_event(run_id, "run_resumed")
            active = self._threads.get(run_id)
            if not active or not active.is_alive():
                self._spawn_thread(run_id, graph, policy, run.get("input") or {})
        return self.db.get_workflow_run(run_id) or run

    def reconcile_runs(self) -> None:
        with self._thread_lock:
            for run in self.db.list_workflow_runs_for_reconciliation():
                paused = run["state"] == "paused"
                active = self._threads.get(run["id"])
                if active and active.is_alive():
                    continue
                try:
                    graph, policy = self._run_graph_policy(run)
                except ValueError:
                    if not paused:
                        self._mark_recovery_required(run, [], {}, "workflow definition is unavailable")
                    continue
                node_map = {node["id"]: node for node in graph["nodes"]}
                completed = set((run.get("counters") or {}).get("completed_nodes") or [])
                runtime_nodes = self.db.list_workflow_nodes(run["id"])
                interrupted = []
                node_errors = {}
                for runtime_node in runtime_nodes:
                    node = node_map.get(runtime_node["node_key"], {})
                    # Older replays could leave a running attempt behind for a completed node.
                    if (
                        runtime_node["state"] == "running"
                        and runtime_node["node_key"] not in completed
                        and node.get("type") in {"worker", "manager"}
                    ):
                        # T3: a node whose job is callback-pending is NOT lost work — the job
                        # keeps running on the remote worker and its terminal state lands on
                        # the job row (reconcile_jobs exempts it; the reaper bounds it). The
                        # RUN still follows the standing explicit-recovery rule (no engine
                        # re-attach; retry always submits a NEW job), so the recovery entry
                        # carries the flag and the operator guidance says to check the job's
                        # outcome before authorizing a duplicate-risk retry.
                        pending_job = self.db.get_job(runtime_node["job_id"]) if runtime_node.get("job_id") else None
                        callback_pending = bool(
                            pending_job
                            and (pending_job.get("execution") or "stream") == "callback"
                            and pending_job.get("callback_deadline_at")
                            and pending_job.get("state") not in _JOB_TERMINAL_STATES
                        )
                        interrupted.append(
                            {
                                "workflow_node_id": runtime_node["id"],
                                "node_key": runtime_node["node_key"],
                                "job_id": runtime_node.get("job_id"),
                                "attempt": runtime_node.get("attempt"),
                                "callback_pending": callback_pending,
                            }
                        )
                        node_errors[runtime_node["id"]] = (
                            "Atlas restarted; the node's callback job is still running on the remote worker"
                            if callback_pending
                            else "Atlas restarted during worker execution"
                        )
                if paused:
                    # A paused queue can contain work that has never started. Only a
                    # persisted attempt can turn a pause into interrupted work.
                    if interrupted:
                        self._mark_recovery_required(run, interrupted, node_errors)
                    continue
                for node_key in run.get("current_nodes") or []:
                    node = node_map.get(node_key, {})
                    if node_key in completed or node.get("type") not in {"worker", "manager"}:
                        continue
                    if not any(item["node_key"] == node_key for item in interrupted):
                        interrupted.append({"workflow_node_id": None, "node_key": node_key, "job_id": None, "attempt": None})
                if interrupted:
                    self._mark_recovery_required(run, interrupted, node_errors)
                    continue
                ready = [node for node in run.get("current_nodes") or [] if node not in completed]
                if ready:
                    self.db.append_workflow_event(run["id"], "recovery_control_plane_resumed", {"nodes": ready})
                    self.db.audit("workflow.recovery_control_plane_resumed", "workflow_run", run["id"], {"nodes": ready})
                    self._spawn_thread(run["id"], graph, policy, run.get("input") or {})
                else:
                    counters = run.get("counters") or {}
                    self._finish_run(
                        run["id"],
                        "failed" if counters.get("failed_nodes") else "succeeded",
                        counters,
                        run.get("error"),
                        allowed_from=("running", "queued"),
                    )

    def _mark_recovery_required(
        self,
        run: dict[str, Any],
        interrupted: list[dict[str, Any]],
        node_errors: dict[str, str],
        reason: str = "Atlas restarted while worker work may have been in progress",
    ) -> None:
        warning = "Retry may duplicate external worker side effects; verify the interrupted job before authorizing."
        if any(item.get("callback_pending") for item in interrupted):
            warning += (
                " One or more node jobs run in callback mode and are STILL executing remotely: their terminal"
                " result will land on the job row (or the reaper fails them at their deadline). Check the job's"
                " outcome first — authorizing retry always submits a NEW job and duplicates that work."
            )
        counters = run.get("counters") or {}
        recovery = {"interrupted": interrupted, "reason": reason, "warning": warning}
        counters["recovery"] = recovery
        self.db.mark_workflow_recovery_required(run["id"], counters, recovery, node_errors)

    def cancel_run(self, run_id: str) -> dict[str, Any]:
        with self._thread_lock:
            run = self.db.get_workflow_run(run_id)
            if not run:
                raise ValueError(f"Unknown workflow_run_id: {run_id}")
            if run["state"] in {"succeeded", "failed", "cancelled"}:
                return run
            if not self.db.finalize_workflow_run(
                run_id, "cancelled", audit_action="workflow_run.cancelled", current_nodes=[], finished_at=now_iso(),
            ):
                # The runner thread finished the run between our read and this write — respect
                # its terminal state instead of clobbering it.
                return self.db.get_workflow_run(run_id) or run
            self.db.append_workflow_event(run_id, "run_cancelled")
            self.db.append_workflow_event(run_id, "run_finished", {"state": "cancelled"})
        for node in self.db.list_workflow_nodes(run_id):
            if node["state"] in {"running", "interrupted"} and node.get("job_id"):
                self._cancel_job(node["job_id"])
        self._record_workflow_usage(run_id)
        self._notify_run_completed(run_id)
        return self.db.get_workflow_run(run_id) or run

    def _approval_override(
        self, approval_id: str, decision: str, identity: dict[str, Any],
        read_body: Callable[[], dict[str, Any]] | None,
    ) -> tuple[str | None, dict[str, Any] | None]:
        approval = self.db.get_approval(approval_id, private=True)
        if approval is None or approval["eligible_user_ids"] is None:
            return None, None
        method = self.db.approval_method(approval, identity)
        if method == "eligible":
            return None, None
        if method == "admin_override" and read_body is not None:
            try:
                body = read_body()
            except (ValueError, RecursionError):
                body = {}
            if body.get("override") is True:
                reason = body.get("reason")
                if isinstance(reason, str):
                    reason = reason.strip()
                    if 1 <= len(reason) <= 500:
                        try:
                            reason.encode("utf-8")
                        except UnicodeEncodeError:
                            pass
                        else:
                            return reason, body
                self.db.audit_approval_denial(approval, identity, decision, invalid_reason=True)
                raise InvalidOverrideReason()
        self.db.audit_approval_denial(approval, identity, decision)
        raise ApprovalNotEligible()

    def approve_approval(
        self, approval_id: str, *, identity: dict[str, Any] | None = None,
        read_body: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        reason, _ = self._approval_override(approval_id, "approved", identity or {}, read_body)
        with self._thread_lock:
            approval, run = self._pending_approval_context(approval_id)
            if approval.get("choices"):
                raise ValueError("approval requires a branch choice")
            # D2c-1: pin the counters dict onto `run` before crediting, so the credit reaches
            # whichever branch below persists it — both re-read `run.get("counters") or {}`, and
            # `or {}` would otherwise hand each of them a separate throwaway dict.
            run["counters"] = counters = run.get("counters") or {}
            _credit_human_wait(counters, approval)
            graph, policy = self._run_graph_policy(run)
            runtime_node = None
            if approval.get("workflow_node_id"):
                runtime_node = self.db.get_workflow_node(approval["workflow_node_id"])
                if not runtime_node or runtime_node["state"] != "waiting_for_human":
                    raise ValueError("approval workflow node is unavailable")
            approval = self.db.decide_approval(approval_id, "approved", identity=identity, override_reason=reason)
            self.db.append_workflow_event(
                run["id"],
                "approval_approved",
                {"approval_id": approval_id},
                node_key=approval["node_key"],
            )
            if runtime_node:
                self._continue_human_gate_decision(approval, run, graph, policy, runtime_node, None)
            else:
                counters["requires_human_after_iterations_approved"] = True
                self.db.update_workflow_run(run["id"], state="running", counters=counters, error=None, finished_at=None)
                active = self._threads.get(run["id"])
                if not active or not active.is_alive():
                    self._spawn_thread(run["id"], graph, policy, run.get("input") or {})
        return {"approval": approval, "run": self.db.get_workflow_run(run["id"]) or run}

    def choose_approval(
        self, approval_id: str, choice: str | None = None, *, identity: dict[str, Any] | None = None,
        read_body: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        reason, body = self._approval_override(approval_id, "chosen", identity or {}, read_body)
        if read_body is not None:
            choice = (read_body() if body is None else body).get("choice")
            if not isinstance(choice, str) or not choice:
                raise ValueError("choice is required")
        if choice is None:
            raise ValueError("choice is required")
        with self._thread_lock:
            approval, run = self._pending_approval_context(approval_id)
            if not approval.get("choices"):
                raise ValueError("approval does not declare branch choices")
            run["counters"] = counters = run.get("counters") or {}  # D2c-1, see approve_approval
            _credit_human_wait(counters, approval)
            graph, policy = self._run_graph_policy(run)
            runtime_node = self.db.get_workflow_node(approval.get("workflow_node_id") or "")
            if not runtime_node or runtime_node["state"] != "waiting_for_human":
                raise ValueError("approval workflow node is unavailable")
            approval = self.db.choose_approval(approval_id, choice, identity=identity, override_reason=reason)
            self.db.append_workflow_event(
                run["id"], "approval_chosen", {"approval_id": approval_id, "choice": choice}, node_key=approval["node_key"]
            )
            self._continue_human_gate_decision(approval, run, graph, policy, runtime_node, choice)
        return {"approval": approval, "run": self.db.get_workflow_run(run["id"]) or run}

    def _continue_human_gate_decision(
        self,
        approval: dict[str, Any],
        run: dict[str, Any],
        graph: dict[str, Any],
        policy: dict[str, Any],
        runtime_node: dict[str, Any],
        choice: str | None,
    ) -> None:
        node_map = {node["id"]: node for node in graph["nodes"]}
        counters = run.get("counters") or {}
        completed_nodes = counters.setdefault("completed_nodes", [])
        completed = set(completed_nodes)
        if approval["node_key"] not in completed:
            completed.add(approval["node_key"])
            completed_nodes.append(approval["node_key"])
        ready = list(run.get("current_nodes") or [])
        join_states = counters.setdefault("join_states", _initial_join_states(graph))
        artifacts = self._load_artifacts(run["id"])
        cycle_edges = _cycle_edges(graph.get("edges", []))
        for edge in _outgoing_edges(graph.get("edges", [])).get(approval["node_key"], []):
            result = _evaluate_condition(edge.get("condition", {"type": "always"}), artifacts, counters, human_choice=choice)
            event_type = "edge_taken" if result["matched"] else "condition_skipped"
            self.db.append_workflow_event(
                run["id"], event_type, {"to": edge["to"], "condition_result": result}, node_key=approval["node_key"]
            )
            if result["matched"]:
                self.db.append_workflow_edge(run["id"], edge["from"], edge["to"], result)
                if edge.get("push_files"):
                    # T9b: carry the push intent across the gate. This path schedules downstream
                    # nodes on the API thread and resumes execution on a fresh runner thread, so
                    # the intent must ride the persisted counters (written below via
                    # update_workflow_run) — an in-memory stash would be dropped silently and the
                    # downstream node would start without its files.
                    counters.setdefault("pending_pushes", {}).setdefault(edge["to"], []).append(
                        {"from": approval["node_key"], "push_files": edge["push_files"]}
                    )
                _schedule_node(edge, ready, completed, completed_nodes, node_map, join_states, cycle_edges)
        self.db.update_workflow_node(runtime_node["id"], state="succeeded", finished_at=now_iso())
        self.db.append_workflow_event(
            run["id"], "node_succeeded", {"approval_id": approval["id"], "choice": choice}, node_key=approval["node_key"]
        )
        self.db.update_workflow_run(run["id"], state="running", current_nodes=ready, counters=counters, error=None, finished_at=None)
        active = self._threads.get(run["id"])
        if not active or not active.is_alive():
            self._spawn_thread(run["id"], graph, policy, run.get("input") or {})

    def reject_approval(
        self, approval_id: str, *, identity: dict[str, Any] | None = None,
        read_body: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        reason, _ = self._approval_override(approval_id, "rejected", identity or {}, read_body)
        with self._thread_lock:
            approval, run = self._pending_approval_context(approval_id)
            approval = self.db.decide_approval(approval_id, "rejected", identity=identity, override_reason=reason)
            error = f"human approval rejected at {approval['node_key']}"
            self.db.append_workflow_event(
                run["id"],
                "approval_rejected",
                {"approval_id": approval_id, "error": error},
                node_key=approval["node_key"],
            )
            if approval.get("workflow_node_id"):
                runtime_node = self.db.get_workflow_node(approval["workflow_node_id"])
                if runtime_node:
                    self.db.update_workflow_node(runtime_node["id"], state="failed", error=error, finished_at=now_iso())
                    self.db.append_workflow_event(run["id"], "node_failed", {"error": error}, node_key=approval["node_key"])
            # Reject legitimately finalizes from waiting_for_human (the run is at a human gate).
            self._finish_run(run["id"], "failed", run.get("counters") or {}, error, allowed_from=("waiting_for_human", "running"))
        return {"approval": approval, "run": self.db.get_workflow_run(run["id"]) or run}

    def _pending_approval_context(self, approval_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        approval = self.db.get_approval(approval_id)
        if not approval:
            raise ValueError(f"Unknown approval_id: {approval_id}")
        if approval["state"] != "pending":
            raise ValueError(f"approval {approval_id} already {approval['state']}")
        run = self.db.get_workflow_run(approval["run_id"])
        if not run or run["state"] != "waiting_for_human":
            raise ValueError("approval run is not waiting_for_human")
        return approval, run

    def run_graph(
        self,
        graph: dict[str, Any],
        policy: dict[str, Any] | None = None,
        input: dict[str, Any] | None = None,
        workflow_definition_id: str | None = None,
        name: str = "Workflow run",
        interface: dict[str, Any] | None = None,
        workflow_version: int | None = None,
    ) -> dict[str, Any]:
        policy = policy or {}
        if input is None:
            input = {}
        if not isinstance(input, dict):
            raise ValueError("workflow input must be an object")
        validate_workflow_graph(graph, policy)
        run = self._create_run(
            graph, policy, input, workflow_definition_id, name,
            interface=interface, workflow_version=workflow_version,
        )
        return self._execute_run(run["id"], graph, policy, input)

    def _create_run(
        self,
        graph: dict[str, Any],
        policy: dict[str, Any],
        input: dict[str, Any],
        workflow_definition_id: str | None,
        name: str,
        interface: dict[str, Any] | None = None,
        workflow_version: int | None = None,
        state: str = "running",
        created_by: str = "system:internal",
        trigger: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.db.create_workflow_run(
            {
                "workflow_definition_id": workflow_definition_id,
                "name": name,
                "state": state,
                "input": input,
                "current_nodes": [graph["start"]],
                # Snapshot the graph+policy+interface+version this run starts on, so
                # resume/recovery/historical inspection always replay the SAME definition
                # even if the live one is edited or deleted mid-run — never a later
                # interface/version reinterpreting old input.
                "graph_snapshot": graph,
                "policy_snapshot": policy or {},
                "interface_snapshot": interface,
                "workflow_version_snapshot": workflow_version,
                "counters": {
                    "jobs_started": 0,
                    "budget_units_spent": 0,
                    "node_counts": {},
                    "completed_nodes": [],
                    "failed_nodes": [],
                    "join_states": _initial_join_states(graph),
                },
                "started_at": now_iso(),
            },
            created_by=created_by,
            trigger=trigger,
        )

    def _start_background(
        self,
        run_id: str,
        graph: dict[str, Any],
        policy: dict[str, Any],
        input: dict[str, Any],
    ) -> None:
        with self._thread_lock:
            self._spawn_thread(run_id, graph, policy, input)

    def _spawn_thread(
        self,
        run_id: str,
        graph: dict[str, Any],
        policy: dict[str, Any],
        input: dict[str, Any],
    ) -> None:
        context = contextvars.copy_context()
        thread = threading.Thread(
            target=context.run,
            args=(self._run_background, run_id, graph, policy, input),
            name=f"atlas-workflow-{run_id}",
            daemon=True,
        )
        self._threads[run_id] = thread
        thread.start()

    def _run_background(self, run_id: str, graph: dict[str, Any], policy: dict[str, Any], input: dict[str, Any]) -> None:
        try:
            self._execute_run(run_id, graph, policy, input)
        finally:
            with self._thread_lock:
                if self._threads.get(run_id) is threading.current_thread():
                    self._threads.pop(run_id, None)
                    # Resume/approve handoff race: if those paths saw this thread still alive and
                    # skipped spawning, but the run is now 'running' (resumed) as we exit, re-arm a
                    # runner so the run isn't left 'running' with no runner. A finished run is
                    # terminal here, so this only fires for that race (and converges: the re-armed
                    # runner drives the run to a terminal state).
                    run = self.db.get_workflow_run(run_id)
                    if run and run["state"] == "running":
                        self._spawn_thread(run_id, graph, policy, input)

    def _execute_run(
        self,
        run_id: str,
        graph: dict[str, Any],
        policy: dict[str, Any],
        input: dict[str, Any],
    ) -> dict[str, Any]:
        validate_workflow_graph(graph, policy)
        node_map = {node["id"]: node for node in graph["nodes"]}
        edges = graph.get("edges", [])
        outgoing = _outgoing_edges(edges)
        cycle_edges = _cycle_edges(edges)
        run = self.db.get_workflow_run(run_id)
        if not run:
            raise ValueError(f"Unknown workflow_run_id: {run_id}")
        ready = list(run.get("current_nodes") or [])
        artifacts = self._load_artifacts(run_id)
        counters = run.get("counters") or {"jobs_started": 0, "node_counts": {}}
        # T6/T9b file handoff: when an edge carrying push_files is TAKEN, stash its intent keyed
        # by the target node; the target consumes it just before its job is created. The stash
        # lives in the run's persisted counters (flushed with every counters write, e.g.
        # _wait_for_human and _reserve_and_submit_job), NOT in a per-thread local: the human-gate
        # decision path takes edges on the API thread and resumes on a FRESH runner thread, and a
        # restart mid-run re-loads counters — an in-memory-only stash was dropped silently in
        # both cases. Consumption (`pop` at dispatch) mutates this same dict, so the next
        # counters write persists the intent as consumed.
        pending_pushes: dict[str, list[dict[str, Any]]] = counters.setdefault("pending_pushes", {})
        counters.setdefault("jobs_started", 0)
        counters.setdefault("budget_units_spent", 0)
        counters.setdefault("node_counts", {})
        failed_nodes = counters.setdefault("failed_nodes", [])
        restore_completed_nodes = "completed_nodes" not in counters
        completed_nodes = counters.setdefault("completed_nodes", [])
        if restore_completed_nodes:
            for runtime_node in self.db.list_workflow_nodes(run_id):
                if runtime_node["state"] == "succeeded" and runtime_node["node_key"] not in completed_nodes:
                    completed_nodes.append(runtime_node["node_key"])
        completed = set(completed_nodes)
        join_states = counters.setdefault("join_states", {})
        for node_key, state in _initial_join_states(graph).items():
            join_states.setdefault(node_key, state)
        deadline = _workflow_deadline(run, policy)

        def schedule_outgoing(
            node_key: str, node: dict[str, Any], manager_decision: dict[str, Any] | None,
            events: list[WorkflowCheckpointEvent],
        ) -> None:
            manager_selected = set((manager_decision or {}).get("selected_nodes") or [])
            for edge in outgoing.get(node_key, []):
                condition = edge.get("condition", {"type": "always"})
                condition_result = _evaluate_condition(condition, artifacts, counters, manager_selected)
                if condition_result["matched"]:
                    events.append(WorkflowCheckpointEvent(
                        "edge_taken",
                        {"to": edge["to"], "condition_result": condition_result},
                        node_key,
                        (edge["from"], edge["to"], condition_result),
                    ))
                    if edge.get("push_files"):
                        # T6: record the push intent for the target node (executed at its run
                        # time by the run loop, gated by policy.file_handoff before any push).
                        pending_pushes.setdefault(edge["to"], []).append(
                            {"from": node_key, "push_files": edge["push_files"]}
                        )
                    _schedule_node(
                        edge,
                        ready,
                        completed,
                        completed_nodes,
                        node_map,
                        join_states,
                        cycle_edges,
                        prioritize=node.get("type") == "join",
                    )
                else:
                    if condition.get("type") == "max_iterations_below":
                        events.append(WorkflowCheckpointEvent("guard_tripped", condition_result, node_key))
                    events.append(WorkflowCheckpointEvent(
                        "condition_skipped",
                        {"to": edge["to"], "condition_result": condition_result},
                        node_key,
                    ))

        def record_join_failure(node_key: str, events: list[WorkflowCheckpointEvent]) -> None:
            for join_key, state in join_states.items():
                if state.get("mode") != "quorum" or node_key not in state.get("upstream_nodes", []):
                    continue
                failed = state.setdefault("failed_upstreams", [])
                if node_key not in failed:
                    failed.append(node_key)
                    events.append(WorkflowCheckpointEvent(
                        "join_upstream_failed", {"join": join_key, "upstream": node_key}, join_key
                    ))
                possible = len(state["upstream_nodes"]) - len(failed)
                if possible < state["quorum"] and len(state["completed_upstreams"]) < state["quorum"]:
                    state["state"] = "failed"
                    while join_key in ready:
                        ready.remove(join_key)
                    events.append(WorkflowCheckpointEvent(
                        "join_quorum_impossible",
                        {
                            "quorum": state["quorum"],
                            "completed_upstreams": list(state["completed_upstreams"]),
                            "failed_upstreams": list(failed),
                        },
                        join_key,
                    ))

        try:
            while ready:
                runtime_node = None
                run_error = None
                try:
                    unstaffed_approval_id = None
                    with self._thread_lock:
                        if self._stop_requested(run_id, ready, counters):
                            return self.db.get_workflow_run(run_id) or run
                        _check_deadline(deadline)
                        node_key = ready.pop(0)
                        if node_key in completed:
                            self.db.update_workflow_run(run_id, current_nodes=ready, counters=counters)
                            continue
                        node = node_map[node_key]
                        node_type = node.get("type")
                        if node_type in {"worker", "manager"}:
                            if _requires_human_after_iterations(policy, counters):
                                ready.insert(0, node_key)
                                approval = self.db.create_approval(
                                    {
                                        "run_id": run_id,
                                        "node_key": node_key,
                                        "approval_key": "policy:requires_human_after_iterations",
                                        "label": "Continue workflow",
                                        "reason": f"Workflow reached {counters['jobs_started']} iterations",
                                    }
                                )
                                self._wait_for_human(run_id, ready, counters, approval)
                                return self.db.get_workflow_run(run_id) or run
                            _check_limit(policy, "max_jobs", counters["jobs_started"])
                            _check_limit(policy, "max_iterations", counters["jobs_started"])
                        node_counts = counters["node_counts"]
                        node_counts[node_key] = int(node_counts.get(node_key) or 0) + 1
                        _check_limit(policy, "max_attempts_per_node", node_counts[node_key] - 1)
                        attempt = {
                            "run_id": run_id,
                            "node_key": node_key,
                            "state": "running",
                            "attempt": node_counts[node_key],
                            "input_artifacts": list(artifacts),
                            "started_at": now_iso(),
                        }
                        if node_type in {"worker", "manager"}:
                            runtime_node = self.db.start_workflow_worker_visit(attempt, [node_key, *ready], counters)
                        else:
                            self.db.update_workflow_run(run_id, current_nodes=[node_key, *ready], counters=counters)
                            runtime_node = self.db.create_workflow_node(attempt)
                        self.db.append_workflow_event(
                            run_id,
                            "node_started",
                            {"attempt": node_counts[node_key]},
                            node_key=node_key,
                        )
                        job = None
                        node_submit: dict[str, Any] | None = None
                        if node_type == "human_gate":
                            snapshots = {}
                            if "approvers" in node:
                                snapshots = self._gate_approval_snapshots(node, run, ready, counters)
                            approval = self.db.create_approval(
                                {
                                    "run_id": run_id,
                                    "workflow_node_id": runtime_node["id"],
                                    "node_key": node_key,
                                    "approval_key": f"human_gate:{node_key}:{node_counts[node_key]}",
                                    "label": node.get("label") or f"Approve {node_key}",
                                    "reason": node.get("reason") or "Workflow reached a human gate",
                                    "choices": node.get("choices") or [],
                                },
                                **snapshots,
                            )
                            if approval["eligible_user_ids"] == []:
                                unstaffed_approval_id = approval["id"]
                                if self._threads.get(run_id) is threading.current_thread():
                                    self._threads.pop(run_id, None)
                            else:
                                self.db.update_workflow_node(runtime_node["id"], state="waiting_for_human")
                                self._wait_for_human(run_id, ready, counters, approval)
                                return self.db.get_workflow_run(run_id) or run
                        if node_type in {"worker", "manager"}:
                            # Resolve the worker + build the payload (with {files_dir}) UNDER the
                            # lock (fast), but defer the network push and the submit to AFTER the
                            # lock — a blocking push held inside this shared runner lock would
                            # stall every other run's stepping and operator pause/cancel. The
                            # worker is pinned in `payload`, so push and submit hit the same one.
                            pushes = pending_pushes.pop(node_key, [])
                            do_push = bool(pushes) and bool(policy.get("file_handoff"))
                            # T9b: destinations live under thClaws's default `inputs/` jail.
                            files_dir = f"inputs/incoming/{run['id']}/{node_key}" if do_push else ""
                            payload = self._prepare_worker_node_payload(
                                run, node, input, artifacts, policy, graph, counters, files_dir=files_dir
                            )
                            node_submit = {"payload": payload, "do_push": do_push, "files_dir": files_dir, "pushes": pushes}
                    if unstaffed_approval_id is not None:
                        if self.outbound_service is not None:
                            try:
                                self.outbound_service.dispatch_pending(f"dlv_apr_{unstaffed_approval_id}_unstaffed")
                            except Exception:
                                LOGGER.exception("unstaffed delivery failed for approval %s", unstaffed_approval_id)
                        return self.db.get_workflow_run(run_id) or run
                    output_artifacts: list[str] = []
                    manager_decision = None
                    if node_submit is not None:
                        payload = node_submit["payload"]
                        gate_context = self._worker_gate_context(run_id, node_key, runtime_node["id"], payload)
                        # Outside the run lock: the bounded-but-blocking push (mirrors the
                        # unlocked _wait_for_job below), then the fast submit under the lock again.
                        if node_submit["do_push"]:
                            # Budget AND deadline gates BEFORE the push: a node that can't be
                            # afforded — or a run already past max_minutes — must not write
                            # into the target worker's workspace first. The authoritative
                            # re-checks run under the lock below; these pre-checks only front
                            # the side-effect.
                            _check_budget(policy, int(counters.get("budget_units_spent") or 0), _node_budget_units(node))
                            _check_deadline(deadline)
                            check_worker_gate_required(
                                self.db, payload["worker_id"], payload.get("workspace_id"),
                                source="workflow", context=gate_context,
                            )
                            self._push_files_to_worker(
                                run,
                                node,
                                payload["worker_id"],
                                node_submit["pushes"],
                                node_submit["files_dir"],
                                workspace_id=payload.get("workspace_id"),
                            )
                        with self._thread_lock:
                            # Re-check under the lock: the push above ran UNLOCKED for up to the
                            # collect deadline. A cancel landing in that window has already
                            # finalized the run and cancelled its EXISTING node jobs — this job
                            # doesn't exist yet, so without the re-check it would be created
                            # (and submitted to the worker) for a cancelled run, only to be
                            # reaped later by _wait_for_job. Raise _WorkflowCancelled (not a
                            # generic error) so the node lands 'cancelled' like every other
                            # cancel path, with no node_failed event. The run deadline gets the
                            # same treatment: max_minutes expiring during the push must trip
                            # HERE, before the downstream job is created and submitted.
                            if (self.db.get_workflow_run(run["id"]) or {}).get("state") == "cancelled":
                                raise _WorkflowCancelled()
                            _check_deadline(deadline)
                            job = self._reserve_and_submit_job(
                                run, node, payload, policy, counters, gate_context,
                            )
                    if job:
                        try:
                            job = self._wait_for_job(job["id"], run["id"], deadline)
                        finally:
                            take_denial = getattr(self.job_service, "take_job_gate_denial", None)
                            denial = take_denial(job["id"]) if callable(take_denial) else None
                        counters["jobs_started"] += 1
                        if denial is not None:
                            raise denial
                        if job["state"] != "succeeded":
                            raise ValueError(f"workflow node {node_key} job {job['id']} ended as {job['state']}")
                        if node.get("collect_required"):
                            self._require_collected_files(job["id"], node_key)
                        if node_type == "manager":
                            manager_decision = self._validate_manager_decision(
                                run,
                                graph,
                                node,
                                job,
                                input,
                                artifacts,
                                counters,
                                policy,
                                outgoing.get(node_key, []),
                                deadline,
                            )
                        else:
                            output_artifacts = self._store_output_artifact(run_id, node, job, artifacts)
                except _WorkflowCancelled:
                    if runtime_node:
                        self.db.update_workflow_node(runtime_node["id"], state="cancelled", finished_at=now_iso())
                    raise
                except Exception as exc:
                    if not runtime_node:
                        raise
                    error = str(exc)
                    node_fields = {"state": "failed", "error": error, "finished_at": now_iso()}
                    events = [WorkflowCheckpointEvent("node_failed", {"error": error}, node_key)]
                    record_join_failure(node_key, events)
                    if policy.get("stop_on_first_failure", True):
                        run_error = error
                        if isinstance(exc, _WorkflowGuardTripped):
                            events.append(WorkflowCheckpointEvent("guard_tripped", {"error": error}))
                    else:
                        failure = {"node": node_key, "error": error}
                        if not any(item.get("node") == node_key for item in failed_nodes):
                            failed_nodes.append(failure)
                        counters["failure_summary"] = {
                            "count": len(failed_nodes),
                            "nodes": [item["node"] for item in failed_nodes],
                        }
                        events.append(WorkflowCheckpointEvent("failure_recorded", failure, node_key))
                else:
                    node_fields = {
                        "state": "succeeded", "job_id": job["id"] if job else None,
                        "output_artifacts": output_artifacts, "finished_at": now_iso(),
                    }
                    if node_key not in completed:
                        completed.add(node_key)
                        completed_nodes.append(node_key)
                    event_payload: dict[str, Any] = {"output_artifacts": output_artifacts}
                    if job:
                        event_payload["job_id"] = job["id"]
                    if manager_decision:
                        event_payload["manager_decision"] = manager_decision
                    if node_type == "join":
                        join_states[node_key]["state"] = "succeeded"
                        # Scheduling a cycle can reset this join before the event is written.
                        event_payload["join"] = dict(join_states[node_key])
                    events = [WorkflowCheckpointEvent("node_succeeded", event_payload, node_key)]
                    schedule_outgoing(node_key, node, manager_decision, events)

                try:
                    finished = self.db.checkpoint_workflow_node(
                        run_id, runtime_node["id"], node_fields, events, ready, counters, run_error=run_error,
                    )
                except Exception as exc:
                    try:
                        self.db.update_workflow_node(
                            runtime_node["id"], state="failed", error=str(exc), finished_at=now_iso(),
                        )
                    except Exception:
                        LOGGER.exception("failed to mark workflow attempt %s failed", runtime_node["id"])
                    try:
                        self.db.append_workflow_event(run_id, "node_failed", {"error": str(exc)}, node_key=node_key)
                    except Exception:
                        LOGGER.exception("failed to append node_failed event for workflow attempt %s", runtime_node["id"])
                    # The transaction rolled back. Keep the persisted progress and count
                    # the jobs already run, without publishing the discarded queue/joins.
                    persisted = self.db.get_workflow_run(run_id) or run
                    persisted_counters = persisted.get("counters") or {}
                    persisted_counters["jobs_started"] = counters["jobs_started"]
                    self._finish_run(run_id, "failed", persisted_counters, str(exc), allowed_from=("running", "paused"))
                    return self.db.get_workflow_run(run_id) or run
                if run_error is not None:
                    if finished:
                        self._after_run_finished(run_id)
                    return self.db.get_workflow_run(run_id) or run

            if (self.db.get_workflow_run(run_id) or {}).get("state") == "cancelled":
                return self.db.get_workflow_run(run_id) or run
            if failed_nodes:
                summary = counters.get("failure_summary") or {"count": len(failed_nodes), "nodes": [item["node"] for item in failed_nodes]}
                self._finish_run(run_id, "failed", counters, f"workflow nodes failed: {', '.join(summary['nodes'])}")
            else:
                self._finish_run(run_id, "succeeded", counters)
        except _WorkflowCancelled:
            return self.db.get_workflow_run(run_id) or run
        except _WorkflowGuardTripped as exc:
            self.db.append_workflow_event(run_id, "guard_tripped", {"error": str(exc)})
            self._finish_run(run_id, "failed", counters, str(exc))
        except Exception as exc:
            if (self.db.get_workflow_run(run_id) or {}).get("state") != "cancelled":
                self._finish_run(run_id, "failed", counters, str(exc))
        return self.db.get_workflow_run(run_id) or run

    def _stop_requested(self, run_id: str, ready: list[str], counters: dict[str, Any]) -> bool:
        run = self.db.get_workflow_run(run_id)
        if not run or run["state"] == "cancelled":
            return True
        if run["state"] not in {"paused", "waiting_for_human"}:
            return False
        with self._thread_lock:
            run = self.db.get_workflow_run(run_id)
            if run and run["state"] in {"paused", "waiting_for_human"}:
                self.db.update_workflow_run(run_id, current_nodes=ready, counters=counters)
                if self._threads.get(run_id) is threading.current_thread():
                    self._threads.pop(run_id, None)
                return True
        return False

    def _gate_approval_snapshots(
        self, node: dict[str, Any], run: dict[str, Any], ready: list[str], counters: dict[str, Any],
    ) -> dict[str, Any]:
        selectors = node["approvers"]
        excluded = None
        if isinstance(selectors, dict) and selectors.get("exclude_requester") is True:
            excluded = self.db.get_run_requester_account(run["id"])
        reason = None
        eligible = []
        try:
            validate_gate_approvers([node])
        except InvalidGateApprovers as exc:
            reason = exc.reason
        else:
            names, roles = set(selectors.get("users", [])), set(selectors.get("roles", []))
            eligible = sorted({
                account["id"] for account in self.db.list_users()
                if account["status"] == "active" and account["role"] in APPROVAL_DECIDER_ROLES
                and (account["username"] in names or account["role"] in roles)
                and account["id"] != excluded
            })
        unstaffed = None
        if not eligible:
            url = None
            max_attempts = 0
            if self.outbound_service is not None:
                definition = self.db.get_workflow_definition(run.get("workflow_definition_id") or "")
                url = approval_webhook_url(definition, self.approval_webhook_default)
                max_attempts = self.outbound_service.settings.max_attempts
            unstaffed = UnstaffedApprovalPark(ready, counters, reason, url, max_attempts)
        return {"eligible_user_ids": eligible, "excluded_requester_id": excluded, "unstaffed": unstaffed}

    def _wait_for_human(
        self,
        run_id: str,
        ready: list[str],
        counters: dict[str, Any],
        approval: dict[str, Any],
    ) -> None:
        if approval.get("state") != "pending":
            raise ValueError(f"approval {approval.get('id')} already {approval.get('state')}")
        self.db.update_workflow_run(run_id, state="waiting_for_human", current_nodes=ready, counters=counters)
        self.db.append_workflow_event(
            run_id,
            "approval_created",
            {
                "approval_id": approval["id"],
                "label": approval["label"],
                "reason": approval["reason"],
                "choices": approval.get("choices") or [],
            },
            node_key=approval["node_key"],
        )
        if self._threads.get(run_id) is threading.current_thread():
            self._threads.pop(run_id, None)

    def _finish_run(
        self,
        run_id: str,
        state: str,
        counters: dict[str, Any],
        error: str | None = None,
        allowed_from: tuple[str, ...] = ("running",),
    ) -> None:
        if self.db.finish_workflow_run(run_id, state, counters, error, allowed_from):
            self._after_run_finished(run_id)

    def _after_run_finished(self, run_id: str) -> None:
        self._record_workflow_usage(run_id)
        self._notify_run_completed(run_id)

    def _record_workflow_usage(self, run_id: str) -> None:
        try:
            run = self.db.get_workflow_run(run_id)
            if not run or run.get("state") not in {"succeeded", "failed", "cancelled"}:
                return
            counters = run.get("counters") or {}
            budget_units = int(counters.get("budget_units_spent") or 0)
            jobs = int(counters.get("jobs_started") or 0)
            seconds = elapsed_seconds(run.get("started_at"), run.get("finished_at"))
            self.db.emit_usage_event(
                {
                    "idempotency_key": f"run:{run_id}",
                    "kind": "workflow_run",
                    "run_id": run_id,
                    "status": run.get("state"),
                    "units": budget_units,
                    "seconds": seconds,
                    "started_at": run.get("started_at"),
                    "finished_at": run.get("finished_at"),
                    "metadata": {
                        "workflow_definition_id": run.get("workflow_definition_id"),
                        "measures": {
                            "workflow_run_count": 1,
                            "job_count": jobs,
                            "budget_units": budget_units,
                            "wall_seconds": seconds,
                        },
                        "billable": run.get("state") == "succeeded",
                        "billing_unit": "workflow_run",
                        "byok_token_counts_billable": False,
                    },
                }
            )
        except Exception:
            LOGGER.exception("usage metering failed for workflow run %s", run_id)

    def _notify_run_completed(self, run_id: str) -> None:
        run = self.db.get_workflow_run(run_id)
        if not run:
            return
        if self.trigger_service:
            # Carry the chain of workflows that led here (from this run's input) and append
            # this workflow, so fire_internal can reject cycles like A->B->A.
            chain = list((run.get("input") or {}).get("_trigger_chain") or [])
            wf_id = run.get("workflow_definition_id")
            if wf_id and wf_id not in chain:
                chain.append(wf_id)
            self.trigger_service.fire_internal(
                "workflow_run_completed",
                {
                    "run_id": run_id,
                    "workflow_definition_id": wf_id,
                    "state": run["state"],
                    "error": run.get("error"),
                    "_trigger_chain": chain,
                },
                f"workflow_run_completed:{run_id}:{run['state']}",
            )
        # OB-1: subscribe the outbound delivery sender to this SAME completion, after the run
        # outcome is already persisted. Failure-isolated like usage metering above — a delivery
        # failure (or missing outbound_service in a test harness) never touches run state.
        if self.outbound_service:
            try:
                self.outbound_service.deliver_run_completion(run)
            except Exception:
                LOGGER.exception("outbound delivery failed for workflow run %s", run_id)

    def _validate_manager_decision(
        self,
        run: dict[str, Any],
        graph: dict[str, Any],
        manager: dict[str, Any],
        job: dict[str, Any],
        input: dict[str, Any],
        artifacts: dict[str, Any],
        counters: dict[str, Any],
        policy: dict[str, Any],
        outgoing: list[dict[str, Any]],
        deadline: datetime | None,
    ) -> dict[str, Any]:
        try:
            proposal = _parse_manager_decision(job.get("assistant_text") or "")
        except ValueError as exc:
            decision = {
                "manager": manager["id"],
                "state": "rejected",
                "reason": str(exc),
                "job_id": job["id"],
                "response": job.get("assistant_text") or "",
                "selected_nodes": [],
            }
            self._record_manager_decision(run["id"], decision, counters)
            raise ValueError(f"manager node {manager['id']} returned invalid JSON: {exc}") from exc

        node_map = {node["id"]: node for node in graph["nodes"]}
        allowed_targets = {edge["to"] for edge in outgoing}
        selected_nodes: list[str] = []
        item_results: list[dict[str, Any]] = []
        errors: list[Exception] = []
        for action in proposal["next"]:
            target = action["node"]
            try:
                if target not in node_map:
                    raise ValueError(f"target node does not exist: {target}")
                if target not in allowed_targets:
                    raise ValueError(f"manager has no outgoing edge to target: {target}")
                missing = [key for key in action["input_artifacts"] if key not in artifacts]
                if missing:
                    raise ValueError(f"required artifacts are missing for {target}: {', '.join(missing)}")
                _check_deadline(deadline)
                target_node = node_map[target]
                target_count = int((counters.get("node_counts") or {}).get(target) or 0)
                _check_limit(policy, "max_attempts_per_node", target_count)
                if target_node.get("type") in {"worker", "manager"}:
                    _check_limit(policy, "max_jobs", int(counters.get("jobs_started") or 0))
                    _check_limit(policy, "max_iterations", int(counters.get("jobs_started") or 0))
                    self._prepare_worker_node_payload(
                        run,
                        target_node,
                        input,
                        artifacts,
                        policy,
                        graph,
                        counters,
                        consume_manager_action=False,
                    )
                if target in selected_nodes:
                    item_results.append({"node": target, "accepted": False, "reason": "duplicate target ignored"})
                    continue
                selected_nodes.append(target)
                item_results.append({"node": target, "accepted": True, "reason": "accepted"})
            except ValueError as exc:
                errors.append(exc)
                item_results.append({"node": target, "accepted": False, "reason": str(exc)})

        if not errors:
            combined_budget = sum(
                _node_budget_units(node_map[target])
                for target in selected_nodes
                if node_map[target].get("type") in {"worker", "manager"}
            )
            try:
                _check_budget(policy, int(counters.get("budget_units_spent") or 0), combined_budget)
            except _WorkflowGuardTripped as exc:
                errors.append(exc)
                for item in item_results:
                    if item["accepted"]:
                        item.update(accepted=False, reason=str(exc))

        if errors:
            reason = "; ".join(str(error) for error in errors)
            for item in item_results:
                if item["accepted"]:
                    item.update(accepted=False, reason="not scheduled because another proposal item was rejected")
            decision = {
                "manager": manager["id"],
                "state": "rejected",
                "reason": reason,
                "job_id": job["id"],
                "proposal": proposal,
                "items": item_results,
                "selected_nodes": [],
            }
            self._record_manager_decision(run["id"], decision, counters)
            guard = next((error for error in errors if isinstance(error, _WorkflowGuardTripped)), None)
            if guard:
                raise guard
            raise ValueError(f"manager proposal rejected: {reason}")

        actions = counters.setdefault("manager_actions", {})
        for target in selected_nodes:
            action = next(item for item in proposal["next"] if item["node"] == target)
            if node_map[target].get("type") == "worker":
                actions[target] = action
        decision = {
            "manager": manager["id"],
            "state": "accepted",
            "reason": proposal["reason"] or ("manager requested stop" if proposal["stop"] else "proposal accepted"),
            "job_id": job["id"],
            "proposal": proposal,
            "items": item_results,
            "selected_nodes": selected_nodes,
        }
        self._record_manager_decision(run["id"], decision, counters)
        return decision

    def _record_manager_decision(self, run_id: str, decision: dict[str, Any], counters: dict[str, Any]) -> None:
        decisions = counters.setdefault("manager_decisions", [])
        decisions.append(decision)
        self.db.update_workflow_run(run_id, counters=counters)
        event_type = f"manager_proposal_{decision['state']}"
        self.db.append_workflow_event(run_id, event_type, decision, node_key=decision["manager"])
        self.db.audit(f"workflow.{event_type}", "workflow_run", run_id, decision)

    def _worker_gate_context(
        self, run_id: str, node_key: str, workflow_node_id: str, payload: dict[str, Any],
    ) -> _WorkerGateContext:
        worker_id = payload["worker_id"]

        def verify() -> bool:
            try:
                run = self.db.get_workflow_run(run_id, private=True)
                if not run or run["created_by"] is None:
                    return False
                graph = run["graph_snapshot"]
                validate_workflow_graph(graph, run.get("policy_snapshot"))
            except (ValueError, TypeError, RecursionError):
                return False
            node = next((node for node in graph["nodes"] if node["id"] == node_key), None)
            if not node or node["type"] not in {"worker", "manager"} or gate_required_guard_error(graph, node_key):
                return False
            counters = run["counters"]
            visits = counters.get(GATE_REQUIRED_VISITS) if isinstance(counters, dict) else None
            visit = visits.get(node_key) if isinstance(visits, dict) else None
            attempts = visit.get("attempt_ids") if isinstance(visit, dict) else None
            if not isinstance(attempts, list) or workflow_node_id not in attempts or not all(isinstance(attempt, str) for attempt in attempts):
                return False
            prior_attempts = tuple(attempt_id for attempt_id in attempts if attempt_id != workflow_node_id)
            if prior_attempts:
                prior_jobs = []
                for attempt_id in prior_attempts:
                    attempt = self.db.get_workflow_node(attempt_id)
                    if attempt and attempt.get("job_id"):
                        prior_jobs.append(attempt["job_id"])
                raise WorkerGateRequired(worker_id, prior_attempt_ids=prior_attempts, prior_job_ids=tuple(prior_jobs))
            return True

        return _WorkerGateContext(run_id, node_key, workflow_node_id, worker_id, payload.get("workspace_id"), verify)

    def _reserve_and_submit_job(
        self,
        run: dict[str, Any],
        node: dict[str, Any],
        payload: dict[str, Any],
        policy: dict[str, Any],
        counters: dict[str, Any],
        gate_context: _WorkerGateContext,
    ) -> dict[str, Any]:
        """Budget-check, submit the job, and record the reservation. Fast (submit only starts a
        thread), so it stays under the run lock; the slow file push happens before this, unlocked."""
        cost = _node_budget_units(node)
        _check_budget(policy, int(counters.get("budget_units_spent") or 0), cost)
        # The node→job link is written by the on_created hook, i.e. BEFORE the job service starts
        # dispatching. Linking after submit() returned was a race: a fast worker could finish and
        # collect while workflow_context_for_job still found nothing, keying that node's artifacts
        # `files.<relpath>` with a NULL run_id — invisible to the run, unmatched by push_files
        # globs, and read as "no artifacts" by collect_required.
        job = self.job_service.submit(
            payload,
            on_created=lambda created: self.db.update_workflow_node(gate_context.workflow_node_id, job_id=created["id"]),
            gate_source="workflow",
            gate_context=gate_context,
        )
        counters["budget_units_spent"] = int(counters.get("budget_units_spent") or 0) + cost
        self.db.update_workflow_run(run["id"], counters=counters)
        self.db.append_workflow_event(
            run["id"],
            "budget_reserved",
            {"job_id": job["id"], "budget_units": cost, "budget_units_spent": counters["budget_units_spent"]},
            node_key=node["id"],
        )
        return job

    def _require_collected_files(self, job_id: str, node_key: str) -> None:
        """Enforce a node's opt-in `collect_required`. Deliberately at the WORKFLOW layer: jobs.py
        keeps its guarantee that collection never changes the JOB outcome (threat model, T9a), so
        the job stays `succeeded` and only the NODE fails — the run then follows the ordinary
        node-failure rules (stop_on_first_failure / failure_summary). 256 is the T9a per-job
        artifact cap; this is an existence probe, not a listing."""
        prefix = f"files.{node_key}."
        collected = [
            artifact
            for artifact in self.db.list_artifacts(job_id=job_id, kind="file_ref", limit=256)
            if str(artifact.get("key") or "").startswith(prefix)
        ]
        if not collected:
            raise ValueError(
                f"workflow node {node_key} declared collect_files produced no artifacts "
                "(collection failed or matched nothing)"
            )

    def _push_files_to_worker(
        self,
        run: dict[str, Any],
        node: dict[str, Any],
        worker_id: str,
        pushes: list[dict[str, Any]],
        files_dir: str,
        workspace_id: str | None = None,
    ) -> None:
        """T9b: place previously-collected artifacts into the RESOLVED target worker's
        workspace via Bearer-authenticated `POST /v1/inputs`, under
        `inputs/incoming/<run_id>/<node_key>/…` — inside thClaws's default `inputs/`
        destination jail. Atlas owns every path, so a push can never clobber the worker's
        files; workspace sync, tar, 409 retries, and `sync_mode` are not used. Resolves the
        edge's `push_files` key-glob patterns against the run's `file_ref` artifacts, caps the
        batch at min(T5 sync caps, upstream 100-file / 64-MiB input limits), sends ONE request
        (upstream has no transaction or idempotency key — never batch, never blindly retry),
        and requires a written[] acknowledgment matching every sent path's exact size and
        SHA-256 before auditing `files.pushed` (before the downstream job is created). A
        missing target, cap breach, transport failure, or ack mismatch raises — the edge fails
        loudly, and any worker-side residue stays confined to this unique, undispatched
        prefix."""
        worker = self.db.get_worker(worker_id)
        if not worker:
            raise ValueError(f"file handoff target worker not found: {worker_id}")
        upload_dir = getattr(self.job_service, "upload_dir", None)
        if upload_dir is None:
            raise ValueError("file handoff requires an upload store")
        max_files = min(self.job_service.sync_max_files, UPSTREAM_INPUT_MAX_FILES)
        max_bytes = min(self.job_service.sync_max_bytes, UPSTREAM_INPUT_MAX_BYTES)

        patterns: list[str] = []
        for entry in pushes:
            patterns.extend(entry.get("push_files") or [])
        # A file_ref artifact is NOT necessarily from T9a's validated collection: POST /api/artifacts
        # lets any authenticated caller create one with an arbitrary `content` path and `relpath`.
        # So re-validate BOTH before use — the same containment `_download_artifact` enforces —
        # or a crafted artifact could exfiltrate an arbitrary host file (content="../../etc/passwd",
        # or an absolute path, which `root / content` would resolve to) or escape the additive
        # `inputs/incoming/<run>/<node>/` prefix (relpath="../evil"). Fail the edge loudly on any
        # violation.
        selected: list[tuple[str, bytes, str]] = []  # (dest path, data, sha256 of the ACTUAL bytes)
        seen_destinations: set[str] = set()
        latest_by_key: dict[str, dict[str, Any]] = {}
        total = 0
        # iter_artifacts pages by rowid keyset, so the glob resolution sees EVERY file_ref in
        # the run — no fixed window to overflow (a multi-node run can legitimately exceed any
        # constant: N nodes × the per-collection cap). The selection itself stays bounded by
        # the max_files/max_bytes caps below.
        for art in self.db.iter_artifacts(run_id=run["id"], kind="file_ref"):
            key = art.get("key") or ""
            if not any(fnmatch.fnmatch(key, pattern) for pattern in patterns):
                continue
            # iter_artifacts is insertion-ordered; overwrite so a retried node's newest
            # artifact wins, matching _load_artifacts' newest-first semantics.
            latest_by_key[key] = art
        for key, art in latest_by_key.items():
            meta = art.get("metadata") or {}
            try:
                safe_relpath = _reject_unsafe_path(str(meta.get("relpath") or key))
            except SyncFileError as exc:
                raise ValueError(f"file handoff artifact {key!r} has an unsafe relpath: {exc}") from exc
            target = resolve_in_store(upload_dir, art.get("content"))
            if target is None:
                raise ValueError(f"file handoff artifact {key!r} is outside the upload store")
            # Reject oversized stored members before materializing them in memory. The stat is
            # only an early guard; the actual byte length below remains authoritative.
            if target.stat().st_size > max_bytes:
                raise ValueError("file handoff exceeds the input caps")
            data = target.read_bytes()
            # Cap on ACTUAL bytes (a forged metadata.size can't undercount); each in-store file is
            # already bounded by the T9a collection caps, so reading one before the check is safe.
            # Pre-validating the whole batch here is load-bearing: upstream writes files one at a
            # time, so a mid-batch 413/403 would leave partial residue — Atlas must never send a
            # batch that can trip an upstream limit.
            total += len(data)
            if len(selected) + 1 > max_files or total > max_bytes:
                raise ValueError("file handoff exceeds the input caps")
            destination = f"inputs/incoming/{run['id']}/{node['id']}/{safe_relpath}"
            if destination in seen_destinations:
                raise ValueError(f"file handoff selects duplicate destination path: {destination!r}")
            seen_destinations.add(destination)
            selected.append((destination, data, hashlib.sha256(data).hexdigest()))

        if not selected:
            # A push edge that matched zero artifacts — record and continue (the downstream just
            # gets an empty inputs dir); not a failure. (files=[] would also be an upstream 400.)
            self.db.append_workflow_event(
                run["id"], "files_push_empty", {"patterns": patterns, "to": node["id"]}, node_key=node["id"]
            )
            return

        workspace = self.db.get_workspace(workspace_id) if workspace_id else None
        client = ThClawsClient(worker["base_url"], worker.get("token"), timeout=self.job_service.request_timeout_seconds)
        deadline = time.monotonic() + self.job_service.collect_deadline_seconds
        # ONE request; a failure raises and fails the edge before any audit says it succeeded.
        ack = client.post_inputs(
            [
                {"path": dest, "content_base64": base64.b64encode(data).decode("ascii")}
                for dest, data, _ in selected
            ],
            workspace.get("workspace_dir") if workspace else None,
            deadline=deadline,
        )
        # The ack is the worker's word that every byte landed: require written[] to cover the
        # EXACT sent set with matching size and SHA-256 — a missing, extra, or mismatched entry
        # means the handoff cannot be trusted and must fail BEFORE the success audit and the
        # downstream job. (Mutation target: skipping this validation goes red in the gate.)
        written = ack.get("written")
        if not isinstance(written, list):
            raise ValueError("file handoff acknowledgment has no written[] list")
        # Values are worker-controlled (validated by the exact comparison below, not by type).
        acked: dict[str, tuple[Any, Any]] = {}
        for entry in written:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                raise ValueError("file handoff acknowledgment entry is malformed")
            if entry["path"] in acked:
                raise ValueError("file handoff acknowledgment contains duplicate paths")
            acked[entry["path"]] = (entry.get("size"), entry.get("sha256"))
        expected = {dest: (len(data), sha) for dest, data, sha in selected}
        if acked != expected:
            raise ValueError(
                "file handoff acknowledgment mismatch: "
                f"sent {len(expected)} files, acked {len(acked)}, differing paths: "
                f"{sorted(set(expected) ^ set(acked))[:5] or 'size/sha mismatch'}"
            )
        detail = {
            "to_node": node["id"],
            "from_nodes": [entry.get("from") for entry in pushes],
            "target_worker_id": worker_id,
            "count": len(selected),
            "bytes": sum(len(data) for _, data, _ in selected),
            "files_dir": files_dir,
            "sha256": [sha for _, _, sha in selected],
        }
        self.db.audit("files.pushed", "workflow_run", run["id"], detail)
        self.db.append_workflow_event(
            run["id"],
            "files_pushed",
            {key: detail[key] for key in ("to_node", "from_nodes", "target_worker_id", "count", "bytes", "files_dir")},
            node_key=node["id"],
        )

    def _prepare_worker_node_payload(
        self,
        run: dict[str, Any],
        node: dict[str, Any],
        input: dict[str, Any],
        artifacts: dict[str, Any],
        policy: dict[str, Any],
        graph: dict[str, Any],
        counters: dict[str, Any],
        consume_manager_action: bool = True,
        files_dir: str = "",
    ) -> dict[str, Any]:
        if node.get("type") not in {"worker", "manager"}:
            raise ValueError(f"unsupported workflow node type: {node.get('type')}")
        run = {key: value for key, value in run.items() if key != "trigger"}
        if node.get("type") == "manager":
            prompt = _manager_prompt(graph, node, artifacts, counters, policy, input=input, run=run)
        else:
            prompt = render_prompt(node.get("prompt") or "", input=input, artifacts=artifacts, run=run, node=node, job={})
            if consume_manager_action:
                action = (counters.get("manager_actions") or {}).pop(node["id"], None)
                if action and action["instructions"].strip():
                    prompt = f"{action['instructions'].strip()}\n\n{prompt}".strip()
        # T6: {files_dir} carries no dot, so render_prompt's dotted-path regex leaves it intact;
        # substitute it here (like jobs.py::_render_handoff_prompt's {result}). Empty when no push.
        prompt = prompt.replace("{files_dir}", files_dir)
        payload: dict[str, Any] = {"prompt": prompt}
        for key in ("worker_id", "workspace_id", "workspace_key", "company", "model", "tags", "role", "execution", "collect_files"):
            if node.get(key):
                payload[key] = node[key]
        for key in ("allowed_worker_ids", "allowed_workspace_ids"):
            value = policy.get(key)
            if value is not None and (not isinstance(value, list) or not all(isinstance(item, str) and item for item in value)):
                raise ValueError(f"workflow policy {key} must be a list of ids")
            if value:
                payload[key] = value
        decision = Router(self.db).resolve(payload)
        payload["worker_id"] = decision.worker["id"]
        if decision.workspace:
            payload["workspace_id"] = decision.workspace["id"]
        return payload

    def _wait_for_job(self, job_id: str, run_id: str | None = None, deadline_at: datetime | None = None) -> dict[str, Any]:
        wait_deadline = time.monotonic() + self.max_wait_seconds
        callback_extension_applied = False
        while True:
            if run_id:
                run = self.db.get_workflow_run(run_id)
                if not run or run["state"] == "cancelled":
                    self._cancel_job(job_id)
                    raise _WorkflowCancelled()
            if deadline_at is not None and datetime.now(UTC) >= deadline_at:
                self._cancel_job(job_id)
                raise _WorkflowGuardTripped("workflow policy max_minutes exceeded")
            job = self.db.get_job(job_id)
            if job and job["state"] in _JOB_TERMINAL_STATES:
                return job
            if not callback_extension_applied and job and (job.get("execution") or "stream") == "callback" and job.get("callback_deadline_at"):
                # A callback job legitimately runs until ITS deadline AND the reaper's grace
                # (the retry envelope during which the token stays valid and a late retry can
                # still deliver). The runner must wait at least that long — otherwise it cancels
                # a healthy remote job whose valid retry is still in flight. Extend the wait to
                # the deadline + the SAME grace the reaper uses (from the job service, one source
                # of truth) + a sweep margin, so the runner never gives up before the reaper
                # would. The policy max_minutes guard above still wins (the operator's explicit
                # cap). Checked in-loop because the dispatch thread writes the deadline
                # concurrently with this wait starting.
                callback_extension_applied = True
                reap_grace = getattr(self.job_service, "callback_reap_grace_seconds", CALLBACK_RETRY_ENVELOPE_SECONDS)
                extra = _callback_wait_extra_seconds(job["callback_deadline_at"], reap_grace + _CALLBACK_WAIT_SWEEP_MARGIN_SECONDS, time.time())
                if extra is not None:
                    wait_deadline = max(wait_deadline, time.monotonic() + extra)
            if time.monotonic() >= wait_deadline:
                # The job is still running remotely; cancel it before bailing so the worker
                # isn't left executing for a result no run will ever consume (matches the
                # run-cancel and max_minutes deadline paths above).
                self._cancel_job(job_id)
                raise TimeoutError(f"workflow job timed out: {job_id}")
            time.sleep(self.poll_interval_seconds)

    def _cancel_job(self, job_id: str) -> None:
        cancel = getattr(self.job_service, "cancel", None)
        if callable(cancel):
            try:
                cancel(job_id)
            except Exception:
                pass

    def _load_artifacts(self, run_id: str) -> dict[str, Any]:
        artifacts: dict[str, Any] = {}
        for artifact in reversed(self.db.list_artifacts(run_id=run_id, limit=1000)):
            value: Any = artifact.get("content") or ""
            if artifact.get("kind") == "json":
                value = json.loads(value)
            artifacts[artifact["key"]] = value
        return artifacts

    def _store_output_artifact(self, run_id: str, node: dict[str, Any], job: dict[str, Any], artifacts: dict[str, Any]) -> list[str]:
        outputs = node.get("outputs") or []
        if not isinstance(outputs, list) or not outputs:
            return []
        key = str(outputs[0])
        content = job.get("assistant_text") or ""
        value: Any = content
        kind = "text"
        if node.get("output_format") == "json":
            value = json.loads(content)
            kind = "json"
            content = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
        artifact = self.db.create_artifact(
            {
                "run_id": run_id,
                "job_id": job["id"],
                "key": key,
                "kind": kind,
                "content": content,
                "metadata": {"node": node["id"]},
            }
        )
        artifacts[key] = value
        if self.trigger_service:
            self.trigger_service.artifact_created(artifact)
        return [artifact["id"]]


class WorkflowTriggerService:
    def __init__(
        self,
        db: Database,
        runner: WorkflowRunner,
        poll_seconds: float = 30,
        approval_webhook_url: str | None = None,
        approval_overdue_hours: tuple[int, ...] = (),
    ):
        self.db = db
        self.runner = runner
        self.runner.trigger_service = self
        self.runner.job_service.trigger_service = self
        self.poll_seconds = poll_seconds
        # D2c-2 defaults; a workflow's own policy overrides them. Both empty by default, so the
        # approval sweep is inert until an operator configures it.
        self.approval_webhook_url = approval_webhook_url
        self.approval_overdue_hours = approval_overdue_hours
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="atlas-workflow-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def scheduler_tick(self) -> None:
        now = datetime.now(UTC).replace(microsecond=0)
        for trigger in self.db.list_workflow_triggers(limit=500, enabled=True):
            if trigger.get("type") != "schedule":
                continue
            next_fire_at = trigger.get("next_fire_at") or next_fire_at_for_trigger(trigger, now)
            if not next_fire_at:
                continue
            if _parse_utc(next_fire_at) > now:
                continue
            result = self.fire_trigger(
                trigger["id"],
                payload={"trigger_id": trigger["id"], "scheduled_at": next_fire_at},
                dedupe_key=f"{trigger['id']}:{next_fire_at}",
            )
            # If the slot was already claimed — e.g. a crash after the dedupe claim but before
            # the run started and next_fire_at advanced — fire_trigger ignores it as a
            # duplicate and leaves next_fire_at pinned to this past slot, wedging the schedule
            # forever. Step it to the next future slot so the schedule keeps progressing.
            if result.get("run") is None and (result.get("event") or {}).get("state") == "ignored":
                advanced = next_fire_at_for_trigger(trigger, now)
                if advanced and _parse_utc(advanced) > now:
                    self.db.update_workflow_trigger(trigger["id"], {"next_fire_at": advanced})
        self.sweep_overdue_approvals(now)

    def sweep_overdue_approvals(self, now: datetime | None = None) -> int:
        """D2c-2: notify once per configured threshold that a human approval is still pending.

        Lives on the scheduler tick because Atlas is the only party that knows an approval's age
        and the only one that can act without a new inbound credential. Returns the number of
        notifications sent — useful to a caller's assertions, ignored by the loop.

        Config cascades: policy.approval_webhook_url / policy.approval_overdue_hours on the
        workflow definition, falling back to the ATLAS_APPROVAL_* defaults. The DEFINITION is
        read, not the run's policy_snapshot: a snapshot is right for the rules a run started
        under (graph, limits), but a wrong notification URL fixed by an operator should start
        working for runs that are already waiting, not stay broken for their lifetime.
        """
        service = self.runner.outbound_service
        if service is None:
            return 0
        now = now or datetime.now(UTC)
        sent = 0
        for approval in self.db.list_approvals(limit=500, state="pending"):
            due = self._approval_reminder_due(approval, now)
            if due is None:
                continue
            run, url, level, threshold_hours, age_hours = due
            # Claim BEFORE sending: the compare-and-set is what makes "notify once per level"
            # true even with two ticks in flight. A send that then fails is retried by the
            # delivery ledger's own bounded retry, not by re-running this sweep.
            if not self.db.claim_approval_overdue_level(approval["id"], level):
                continue
            try:
                service.deliver_approval_overdue(approval, run, url, level, threshold_hours, age_hours)
                sent += 1
            except Exception:  # noqa: BLE001 - a notification must never break the scheduler loop
                LOGGER.exception("approval overdue delivery failed for %s", approval["id"])
        return sent

    def _approval_reminder_due(
        self, approval: dict[str, Any], now: datetime
    ) -> tuple[dict[str, Any], str, int, int, float] | None:
        """The reminder this pending approval has newly become due for, or None.

        Pure lookup and arithmetic — it claims nothing and sends nothing, so the caller keeps
        the one side effect that must stay atomic (claiming the level) in a single place.
        """
        run = self.db.get_workflow_run(approval.get("run_id") or "")
        if not run:
            return None
        definition = self.db.get_workflow_definition(run.get("workflow_definition_id") or "")
        policy = (definition or {}).get("policy") or {}
        url = approval_webhook_url(definition, self.approval_webhook_url)
        thresholds = policy.get("approval_overdue_hours") or list(self.approval_overdue_hours)
        if not url or not thresholds:
            return None
        try:
            age_hours = (now - _parse_utc(approval["created_at"])).total_seconds() / 3600
        except (KeyError, ValueError):
            return None
        # Highest threshold crossed, so a restart that missed level 1 still escalates rather
        # than replaying every level in order days late.
        level = sum(1 for hours in thresholds if age_hours >= hours)
        if level <= int(approval.get("overdue_level") or 0):
            return None
        return run, str(url), level, int(thresholds[level - 1]), age_hours

    def fire_trigger(
        self, trigger_id: str, payload: dict[str, Any] | None = None, dedupe_key: str | None = None, *,
        _identity: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        trigger = self.db.get_workflow_trigger(trigger_id)
        if not trigger:
            raise ValueError(f"Unknown workflow_trigger_id: {trigger_id}")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            # Normalize only None -> {}; a falsy non-object ([], "", 0, False) must be rejected,
            # not silently coerced, at this shared service boundary.
            raise ValueError("workflow trigger payload must be an object")

        if not trigger.get("enabled"):
            # A disabled trigger must not start a run even on the direct API fire path.
            # (The scheduler and internal event fan-out already pre-filter enabled=True;
            # this guards the one path that reaches fire_trigger without that filter.)
            event = self.db.append_workflow_trigger_event(
                trigger_id, "ignored", payload=payload, dedupe_key=dedupe_key, error="trigger disabled"
            )
            return {"trigger": trigger, "event": event, "run": None}

        if dedupe_key:
            # Atomically claim the key; a concurrent fire with the same key loses the claim
            # and is ignored (closes the check-then-insert race that could start two runs).
            if not self.db.claim_trigger_dedupe(trigger_id, dedupe_key, payload):
                event = self.db.append_workflow_trigger_event(trigger_id, "ignored", payload=payload, dedupe_key=dedupe_key, error="duplicate dedupe_key")
                return {"trigger": trigger, "event": event, "run": None}
        else:
            self.db.append_workflow_trigger_event(trigger_id, "received", payload=payload, dedupe_key=dedupe_key)

        fired_at = now_iso()
        try:
            receipt = {key: trigger[key] for key in ("id", "created_by", "created_by_username")}
            run = self.runner.start_workflow(trigger["workflow_definition_id"], payload, identity=_identity, _trigger=receipt)
            event = self.db.append_workflow_trigger_event(trigger_id, "started", payload=payload, run_id=run["id"], dedupe_key=dedupe_key)
            updated = self.db.update_workflow_trigger(
                trigger_id,
                {
                    "last_fired_at": fired_at,
                    "next_fire_at": next_fire_at_for_trigger(trigger, datetime.now(UTC)) if trigger.get("type") == "schedule" else None,
                },
            )
            return {"trigger": updated or trigger, "event": event, "run": run}
        except Exception as exc:
            event = self.db.append_workflow_trigger_event(trigger_id, "failed", payload=payload, error=str(exc), dedupe_key=dedupe_key)
            updated = self.db.update_workflow_trigger(
                trigger_id,
                {
                    "last_fired_at": fired_at,
                    "next_fire_at": next_fire_at_for_trigger(trigger, datetime.now(UTC)) if trigger.get("type") == "schedule" else None,
                },
            )
            return {"trigger": updated or trigger, "event": event, "run": None}

    def artifact_created(self, artifact: dict[str, Any]) -> list[dict[str, Any]]:
        run = self.db.get_workflow_run(artifact.get("run_id") or "") or {}
        chain = list((run.get("input") or {}).get("_trigger_chain") or [])
        wf_id = run.get("workflow_definition_id")
        if wf_id and wf_id not in chain:
            chain.append(wf_id)
        return self.fire_internal(
            "artifact_created",
            {
                "artifact_id": artifact["id"],
                "run_id": artifact.get("run_id"),
                "workflow_definition_id": wf_id,
                "job_id": artifact.get("job_id"),
                "key": artifact["key"],
                "kind": artifact["kind"],
                "_trigger_chain": chain,
            },
            f"artifact_created:{artifact['id']}",
        )

    def fire_internal(self, event_type: str, payload: dict[str, Any], dedupe_key: str) -> list[dict[str, Any]]:
        results = []
        event_payload = {**payload, "event_type": event_type}
        chain = payload.get("_trigger_chain") or []
        try:
            triggers = self.db.list_workflow_triggers(limit=500, enabled=True)
            for trigger in triggers:
                if trigger.get("type") != event_type or not _event_trigger_matches(trigger, event_payload):
                    continue
                # Block direct self-triggering, longer cycles (A->B->A), and runaway depth —
                # otherwise event-driven triggers can loop forever.
                if event_type in {"workflow_run_completed", "artifact_created"} and _trigger_chain_blocks(
                    trigger["workflow_definition_id"], payload.get("workflow_definition_id"), chain
                ):
                    continue
                results.append(self.fire_trigger(trigger["id"], event_payload, dedupe_key))
        except Exception as exc:
            self.db.audit("workflow_trigger.internal_error", "workflow_trigger", event_type, {"error": str(exc)})
        return results

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_seconds):
            try:
                self.scheduler_tick()
            except Exception:
                pass


def validate_workflow_trigger_payload(payload: dict[str, Any]) -> None:
    trigger_type = payload.get("type") or "manual"
    if not isinstance(trigger_type, str) or trigger_type not in WORKFLOW_TRIGGER_TYPES:
        raise ValueError(f"unsupported workflow trigger type: {trigger_type}")
    config = payload.get("config")
    if config is not None and not isinstance(config, dict):
        raise ValueError("workflow trigger config must be an object")
    allowed = TRIGGER_CONFIG_KEYS.get(trigger_type)
    if allowed is not None:
        # Only the closed-config types are checked; manual/webhook keep an open config (see
        # the schema). A typo'd filter key must fail loudly, not silently widen the trigger to
        # match every event (mirrors additionalProperties:false in the trigger schema).
        unknown = set(config or {}) - allowed
        if unknown:
            raise ValueError(f"unknown workflow trigger config key(s) for {trigger_type}: {', '.join(sorted(unknown))}")
    if trigger_type == "schedule":
        next_fire_at_for_trigger(payload)


def next_fire_at_for_trigger(trigger: dict[str, Any], base: datetime | None = None) -> str | None:
    trigger_type = trigger.get("type") or "manual"
    if not isinstance(trigger_type, str) or trigger_type not in WORKFLOW_TRIGGER_TYPES:
        raise ValueError(f"unsupported workflow trigger type: {trigger_type}")
    if trigger_type != "schedule":
        return None

    config = trigger.get("config") or {}
    base = (base or datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
    if "interval_minutes" in config:
        try:
            minutes = float(config["interval_minutes"])
        except (TypeError, ValueError) as exc:
            raise ValueError("schedule interval_minutes must be positive") from exc
        if minutes != minutes or minutes <= 0:  # NaN != NaN; NaN would slip a plain <= 0 (compares false)
            raise ValueError("schedule interval_minutes must be positive")
        try:
            fire_at = base + timedelta(minutes=minutes)
        except OverflowError:
            # An absurd interval (e.g. 1e15 minutes) overflows timedelta/datetime; reject it as a
            # 400 rather than letting OverflowError escape the trigger-create path as a 500.
            raise ValueError("schedule interval_minutes is too large") from None
        # next_fire_at is stored/compared at 1-second resolution (_iso_utc truncates microseconds).
        # A sub-second interval leaves next_fire_at == base, so the trigger is perpetually "due" and
        # fires on the poll cadence rather than the interval — require it to advance a whole second.
        if fire_at.replace(microsecond=0) <= base:
            raise ValueError("schedule interval_minutes must be at least 1 second (1/60)")
        return _iso_utc(fire_at)

    daily_time = config.get("daily_time")
    if isinstance(daily_time, str) and re.fullmatch(r"\d{2}:\d{2}", daily_time):
        hour, minute = [int(part) for part in daily_time.split(":")]
        if hour > 23 or minute > 59:
            raise ValueError("schedule daily_time must be HH:MM")
        local_now = base.astimezone()
        candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= local_now:
            candidate += timedelta(days=1)
        return _iso_utc(candidate.astimezone(UTC))

    raise ValueError("schedule config requires interval_minutes or daily_time")


def _event_trigger_matches(trigger: dict[str, Any], payload: dict[str, Any]) -> bool:
    config = trigger.get("config") or {}
    return all(config.get(key) == payload.get(payload_key) for key, payload_key in _EVENT_TRIGGER_FILTERS[trigger["type"]].items() if key in config)


def _validate_edge(edge: Any, index: int, node_ids: set[str]) -> None:
    if not isinstance(edge, dict):
        raise ValueError(f"workflow edge at index {index} must be an object")
    from_node = edge.get("from")
    to_node = edge.get("to")
    if not isinstance(from_node, str) or from_node not in node_ids:
        raise ValueError(f"workflow edge at index {index} references missing from node: {from_node}")
    if not isinstance(to_node, str) or to_node not in node_ids:
        raise ValueError(f"workflow edge at index {index} references missing to node: {to_node}")
    push_files = edge.get("push_files")
    if push_files is not None and (
        not isinstance(push_files, list)
        or not push_files
        or not all(isinstance(pattern, str) and pattern.strip() for pattern in push_files)
    ):
        # T6: artifact-key glob patterns to push to the target worker. Shape validated here;
        # the policy.file_handoff requirement is enforced in validate_workflow_graph (has policy).
        raise ValueError(f"workflow edge at index {index} push_files must be a non-empty list of strings")
    _validate_condition(edge.get("condition", {"type": "always"}), index, node_ids)


def _validate_condition(condition: Any, edge_index: int, node_ids: set[str]) -> None:
    if not isinstance(condition, dict):
        raise ValueError(f"workflow edge at index {edge_index} condition must be an object")
    condition_type = condition.get("type")
    # F1b: gate on the exported vocabulary FIRST so WORKFLOW_CONDITION_TYPES is load-bearing
    # rather than documentation — the AI builder context is generated from it, and a set that
    # can drift from what this function accepts is exactly the defect class D2b closes. The
    # per-type branches below still validate fields, and the tail raise still catches a name
    # added to the vocabulary with no branch behind it.
    if condition_type not in WORKFLOW_CONDITION_TYPES:
        raise ValueError(f"workflow edge at index {edge_index} uses unsupported condition: {condition_type}")
    if condition_type == "always":
        return
    if condition_type == "artifact_equals":
        if not condition.get("artifact"):
            raise ValueError(f"workflow edge at index {edge_index} artifact_equals requires artifact")
        if "value" not in condition:
            raise ValueError(f"workflow edge at index {edge_index} artifact_equals requires value")
        return
    if condition_type == "artifact_in":
        if not condition.get("artifact"):
            raise ValueError(f"workflow edge at index {edge_index} artifact_in requires artifact")
        if not isinstance(condition.get("values"), list):
            raise ValueError(f"workflow edge at index {edge_index} artifact_in requires values list")
        return
    if condition_type == "manager_selected":
        if condition.get("target") not in node_ids:
            raise ValueError(f"workflow edge at index {edge_index} manager_selected references missing target")
        return
    if condition_type == "human_selected":
        if not isinstance(condition.get("choice"), str) or not condition["choice"].strip():
            raise ValueError(f"workflow edge at index {edge_index} human_selected requires choice")
        return
    if condition_type == "max_iterations_below":
        if condition.get("node") not in node_ids:
            raise ValueError(f"workflow edge at index {edge_index} max_iterations_below references missing node")
        if not isinstance(condition.get("max"), int) or condition["max"] <= 0:
            raise ValueError(f"workflow edge at index {edge_index} max_iterations_below requires positive max")
        return
    raise ValueError(f"workflow edge at index {edge_index} uses unsupported condition: {condition_type}")


def _has_cycle(node_ids: set[str], edges: list[dict[str, Any]]) -> bool:
    outgoing: dict[str, list[str]] = {node_id: [] for node_id in node_ids}
    for edge in edges:
        outgoing[edge["from"]].append(edge["to"])

    visiting = set()
    visited = set()

    def visit(node_id: str) -> bool:
        if node_id in visiting:
            return True
        if node_id in visited:
            return False
        visiting.add(node_id)
        for next_node in outgoing[node_id]:
            if visit(next_node):
                return True
        visiting.remove(node_id)
        visited.add(node_id)
        return False

    return any(visit(node_id) for node_id in node_ids)


def _outgoing_edges(edges: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    outgoing: dict[str, list[dict[str, Any]]] = {}
    for edge in edges:
        outgoing.setdefault(edge["from"], []).append(edge)
    return outgoing


def _initial_join_states(graph: dict[str, Any]) -> dict[str, dict[str, Any]]:
    incoming: dict[str, list[str]] = {}
    for edge in graph.get("edges", []):
        sources = incoming.setdefault(edge["to"], [])
        if edge["from"] not in sources:
            sources.append(edge["from"])
    states = {
        node["id"]: {
            "mode": node.get("mode") or "all",
            "state": "ready" if node["id"] == graph.get("start") else "waiting",
            "upstream_nodes": incoming.get(node["id"], []),
            "completed_upstreams": [],
        }
        for node in graph.get("nodes", [])
        if node.get("type") == "join"
    }
    for node in graph.get("nodes", []):
        if node.get("type") == "join" and node.get("mode") == "quorum":
            states[node["id"]]["quorum"] = node["quorum"]
            states[node["id"]]["failed_upstreams"] = []
    return states


def _cycle_edges(edges: list[dict[str, Any]]) -> set[tuple[str, str]]:
    # ponytail: workflow graphs are small; use SCC indexing only if this scan becomes measurable.
    outgoing = _outgoing_edges(edges)

    def reaches(start: str, target: str) -> bool:
        pending = [start]
        visited = set()
        while pending:
            node = pending.pop()
            if node == target:
                return True
            if node not in visited:
                visited.add(node)
                pending.extend(edge["to"] for edge in outgoing.get(node, []))
        return False

    return {(edge["from"], edge["to"]) for edge in edges if reaches(edge["to"], edge["from"])}


def _schedule_node(
    edge: dict[str, Any],
    ready: list[str],
    completed: set[str],
    completed_nodes: list[str],
    node_map: dict[str, dict[str, Any]],
    join_states: dict[str, dict[str, Any]],
    cycle_edges: set[tuple[str, str]],
    prioritize: bool = False,
) -> None:
    source = edge["from"]
    target = edge["to"]
    is_cycle = (source, target) in cycle_edges
    if is_cycle and target in completed:
        completed.remove(target)
        completed_nodes.remove(target)
        if target in join_states:
            join_states[target]["state"] = "waiting"
            join_states[target]["completed_upstreams"] = []
            if "failed_upstreams" in join_states[target]:
                join_states[target]["failed_upstreams"] = []

    if node_map[target].get("type") == "join":
        state = join_states[target]
        if source not in state["completed_upstreams"]:
            state["completed_upstreams"].append(source)
        satisfied = (
            bool(state["completed_upstreams"])
            if state["mode"] == "any"
            else (
                len(state["completed_upstreams"]) >= state["quorum"]
                if state["mode"] == "quorum"
                else set(state["upstream_nodes"]) <= set(state["completed_upstreams"])
            )
        )
        if target in completed or not satisfied:
            return
        state["state"] = "ready"
        prioritize = True

    if target in completed or target in ready:
        return
    if prioritize:
        ready.insert(0, target)
    else:
        ready.append(target)


def _check_limit(policy: dict[str, Any], key: str, count: int) -> None:
    value = policy.get(key)
    if isinstance(value, int) and value > 0 and count >= value:
        raise _WorkflowGuardTripped(f"workflow policy {key} exceeded")


def _node_budget_units(node: dict[str, Any]) -> int:
    if node.get("type") not in {"worker", "manager"}:
        return 0
    return int(node.get("budget_units", 1))


def _check_budget(policy: dict[str, Any], spent: int, additional: int) -> None:
    maximum = policy.get("max_budget_units")
    if isinstance(maximum, int) and maximum > 0 and spent + additional > maximum:
        raise _WorkflowGuardTripped(
            f"workflow policy max_budget_units exceeded: {spent} spent + {additional} requested > {maximum}"
        )


def _requires_human_after_iterations(policy: dict[str, Any], counters: dict[str, Any]) -> bool:
    value = policy.get("requires_human_after_iterations")
    return (
        isinstance(value, int)
        and value > 0
        and int(counters.get("jobs_started") or 0) >= value
        and not counters.get("requires_human_after_iterations_approved")
    )


def _workflow_deadline(run: dict[str, Any], policy: dict[str, Any]) -> datetime | None:
    """Wall-clock deadline for the run, MINUS the time it spent parked at a human gate.

    D2c-1: max_minutes is a runaway-AUTOMATION guard — its siblings (max_jobs, max_iterations,
    max_attempts_per_node, max_budget_units) all bound compute, and a run waiting at a
    human_gate consumes nothing. Billing human think-time to that budget silently destroyed
    every approval answered later than max_minutes (default 30 MINUTES): Atlas recorded the
    approval as approved, then failed the run on the next step, and the node that approval
    authorized never dispatched.

    Concurrent gates over-credit — two branches waiting at once contribute their waits twice
    instead of unioning them. Deliberate: the error direction is leniency, never killing a run
    early, and compute stays bounded by the other four policy keys.
    """
    max_minutes = policy.get("max_minutes")
    if not isinstance(max_minutes, (int, float)) or max_minutes <= 0:
        return None
    started_at = run.get("started_at") or run["created_at"]
    return _parse_utc(started_at) + timedelta(minutes=max_minutes, seconds=_human_wait_seconds(run))


def _human_wait_seconds(run: dict[str, Any]) -> float:
    value = (run.get("counters") or {}).get("human_wait_seconds")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return 0.0
    return float(value)


def _credit_human_wait(counters: dict[str, Any], approval: dict[str, Any]) -> None:
    """Add this approval's pending time to the run's human-wait credit (see _workflow_deadline).
    Measured from the approval row's created_at, written when the gate was reached
    (Database.create_approval), so it is exactly the interval nobody was excluding."""
    created_at = approval.get("created_at")
    if not isinstance(created_at, str) or not created_at:
        return
    try:
        waited = (datetime.now(UTC) - _parse_utc(created_at)).total_seconds()
    except ValueError:
        return
    if waited > 0:
        counters["human_wait_seconds"] = float(counters.get("human_wait_seconds") or 0.0) + waited


def _check_deadline(deadline: datetime | None) -> None:
    if deadline is not None and datetime.now(UTC) >= deadline:
        raise _WorkflowGuardTripped("workflow policy max_minutes exceeded")


def _has_loop_guard(policy: dict[str, Any], edges: list[dict[str, Any]] | None = None) -> bool:
    value = policy.get("max_iterations")
    if isinstance(value, int) and value > 0:
        return True
    return any((edge.get("condition") or {}).get("type") == "max_iterations_below" for edge in edges or [])


def _artifact_map(artifacts: dict[str, Any] | list[dict[str, Any]] | None) -> dict[str, Any]:
    if artifacts is None:
        return {}
    if isinstance(artifacts, dict):
        return artifacts
    if isinstance(artifacts, list):
        return {str(item["key"]): item.get("content", "") for item in artifacts if isinstance(item, dict) and item.get("key")}
    raise ValueError("artifacts must be an object or a list")


def _as_dict(value: dict[str, Any] | None, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{name} metadata must be an object")
    return value


def _resolve_path(name: str, context: dict[str, dict[str, Any]]) -> Any:
    parts = name.split(".")
    root = parts[0]
    if root not in context:
        raise ValueError(f"unknown prompt variable: {{{name}}}")
    value: Any = context[root]
    for part in parts[1:]:
        if not isinstance(value, dict) or part not in value:
            raise ValueError(f"missing prompt variable: {{{name}}}")
        value = value[part]
    return value


def _prompt_value(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    return str(value)


def _manager_prompt(
    graph: dict[str, Any],
    node: dict[str, Any],
    artifacts: dict[str, Any],
    counters: dict[str, Any],
    policy: dict[str, Any],
    input: dict[str, Any] | None = None,
    run: dict[str, Any] | None = None,
) -> str:
    # B-PR01 parity fix: a manager's authored prompt renders through the SAME
    # render_prompt() worker prompts use ({input.*}/{artifact.*}/{run.*}/{node.*}/
    # {job.*}, fail-closed on an unresolved placeholder) before the manager_decision_v1
    # instruction suffix + context JSON is appended. Previously this text was dropped
    # in verbatim via an f-string, so an authored {input.topic} never resolved.
    text = render_prompt(
        node.get("prompt") or "Choose the next workflow action.",
        input=input, artifacts=artifacts, run=run, node=node, job={},
    )
    context = {
        "graph": graph,
        "current_node": node,
        "artifacts": artifacts,
        "counters": counters,
        "policy": policy,
    }
    return (
        f"{text.strip()}\n\n"
        "Return JSON only using manager_decision_v1: "
        '{"stop":false,"reason":"...","next":[{"node":"target","input_artifacts":[],"instructions":"..."}]}.\n'
        f"Manager context JSON:\n{json.dumps(context, ensure_ascii=True, separators=(',', ':'))}"
    )


def _parse_manager_decision(text: str) -> dict[str, Any]:
    try:
        decision = json.loads(text.strip())
    except json.JSONDecodeError as exc:
        raise ValueError(f"response must be one JSON object: {exc.msg}") from exc
    if not isinstance(decision, dict):
        raise ValueError("response must be a JSON object")
    if not isinstance(decision.get("stop"), bool):
        raise ValueError("manager decision stop must be boolean")
    if not isinstance(decision.get("reason"), str):
        raise ValueError("manager decision reason must be a string")
    actions = decision.get("next")
    if not isinstance(actions, list):
        raise ValueError("manager decision next must be a list")
    if decision["stop"] and actions:
        raise ValueError("manager decision next must be empty when stop is true")
    if not decision["stop"] and not actions:
        raise ValueError("manager decision next must not be empty when stop is false")
    normalized = []
    for index, action in enumerate(actions):
        if not isinstance(action, dict):
            raise ValueError(f"manager decision next item {index} must be an object")
        node = action.get("node")
        if not isinstance(node, str) or not node.strip():
            raise ValueError(f"manager decision next item {index} requires node")
        input_artifacts = action.get("input_artifacts")
        if not isinstance(input_artifacts, list) or not all(isinstance(key, str) and key for key in input_artifacts):
            raise ValueError(f"manager decision next item {index} input_artifacts must be a list of keys")
        instructions = action.get("instructions")
        if not isinstance(instructions, str):
            raise ValueError(f"manager decision next item {index} instructions must be a string")
        normalized.append({"node": node, "input_artifacts": input_artifacts, "instructions": instructions})
    return {"stop": decision["stop"], "reason": decision["reason"], "next": normalized}


def _evaluate_condition(
    condition: dict[str, Any],
    artifacts: dict[str, Any],
    counters: dict[str, Any],
    manager_selected: set[str] | None = None,
    human_choice: str | None = None,
) -> dict[str, Any]:
    condition_type = condition.get("type") or "always"
    if condition_type == "always":
        return {"type": "always", "matched": True}
    if condition_type == "artifact_equals":
        actual = _artifact_condition_value(condition, artifacts)
        return {"type": condition_type, "matched": actual == condition.get("value"), "actual": actual}
    if condition_type == "artifact_in":
        actual = _artifact_condition_value(condition, artifacts)
        return {"type": condition_type, "matched": actual in condition.get("values", []), "actual": actual}
    if condition_type == "manager_selected":
        target = condition.get("target")
        return {"type": condition_type, "matched": target in (manager_selected or set()), "target": target}
    if condition_type == "human_selected":
        choice = condition.get("choice")
        return {"type": condition_type, "matched": choice == human_choice, "choice": choice}
    if condition_type == "max_iterations_below":
        count = int((counters.get("node_counts") or {}).get(condition["node"]) or 0)
        return {"type": condition_type, "matched": count < int(condition["max"]), "actual": count}
    raise ValueError(f"unsupported workflow condition: {condition_type}")


def _artifact_condition_value(condition: dict[str, Any], artifacts: dict[str, Any]) -> Any:
    value = artifacts.get(condition.get("artifact") or "")
    path = condition.get("path")
    if not path:
        return value
    for part in str(path).split("."):
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit():
            value = value[int(part)] if int(part) < len(value) else None
        else:
            return None
    return value


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


class _WorkflowCancelled(Exception):
    pass


class _WorkflowGuardTripped(ValueError):
    pass
