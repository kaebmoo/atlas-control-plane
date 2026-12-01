from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .db import Database


class WorkerGateRequired(Exception):
    def __init__(self, worker_id: str, *, prior_attempt_ids: tuple[str, ...] = (), prior_job_ids: tuple[str, ...] = ()):
        self.worker_id = worker_id
        self.prior_attempt_ids = prior_attempt_ids
        self.prior_job_ids = prior_job_ids
        self.code = "worker_gate_required_recovery_replay" if prior_attempt_ids else "worker_gate_required"
        self.payload = {"error": "worker_gate_required", "worker_id": worker_id}
        super().__init__(self.code)


@dataclass(frozen=True)
class RouteDecision:
    worker: dict[str, Any]
    workspace: dict[str, Any] | None
    reason: str
    thclaws_session_id: str | None = None


class Router:
    def __init__(self, db: Database):
        self.db = db

    def resolve(self, payload: dict[str, Any]) -> RouteDecision:
        workers = self.db.list_workers()
        workspaces = self.db.list_workspaces()
        requested_workspace_id = payload.get("workspace_id")
        requested_worker_id = payload.get("worker_id")
        conversation_id = payload.get("conversation_id")
        raw_allowed_worker_ids = payload.get("allowed_worker_ids")
        if raw_allowed_worker_ids is not None and (
            not isinstance(raw_allowed_worker_ids, list)
            or not all(isinstance(worker_id, str) and worker_id for worker_id in raw_allowed_worker_ids)
        ):
            raise ValueError("allowed_worker_ids must be a list of ids")
        allowed_worker_ids = set(raw_allowed_worker_ids or [])
        raw_allowed_workspace_ids = payload.get("allowed_workspace_ids")
        if raw_allowed_workspace_ids is not None and (
            not isinstance(raw_allowed_workspace_ids, list)
            or not all(isinstance(workspace_id, str) and workspace_id for workspace_id in raw_allowed_workspace_ids)
        ):
            raise ValueError("allowed_workspace_ids must be a list of ids")
        allowed_workspace_ids = set(raw_allowed_workspace_ids or [])
        if requested_worker_id and allowed_worker_ids and requested_worker_id not in allowed_worker_ids:
            raise ValueError(f"Worker is not allowed by policy: {requested_worker_id}")
        if requested_workspace_id and allowed_workspace_ids and requested_workspace_id not in allowed_workspace_ids:
            raise ValueError(f"Workspace is not allowed by policy: {requested_workspace_id}")
        if allowed_worker_ids:
            workers = [worker for worker in workers if worker["id"] in allowed_worker_ids]
        if allowed_workspace_ids:
            workspaces = [workspace for workspace in workspaces if workspace["id"] in allowed_workspace_ids]
            workspace_worker_ids = {workspace["worker_id"] for workspace in workspaces}
            if requested_worker_id and requested_worker_id not in workspace_worker_ids:
                raise ValueError(f"Worker has no workspace allowed by policy: {requested_worker_id}")
            workers = [worker for worker in workers if worker["id"] in workspace_worker_ids]
        if not workers:
            raise ValueError("No workers registered")

        if requested_workspace_id:
            workspace = self._workspace_by_id(workspaces, requested_workspace_id)
            if not workspace:
                raise ValueError(f"Unknown workspace_id: {requested_workspace_id}")
            worker = self._worker_by_id(workers, workspace["worker_id"])
            if not worker:
                raise ValueError(f"Workspace worker is missing: {workspace['worker_id']}")
            return RouteDecision(worker=worker, workspace=workspace, reason="explicit workspace")

        if requested_worker_id:
            worker = self._worker_by_id(workers, requested_worker_id)
            if not worker:
                raise ValueError(f"Unknown worker_id: {requested_worker_id}")
            workspace = self._best_workspace_for_worker(workspaces, worker["id"], payload)
            return RouteDecision(worker=worker, workspace=workspace, reason="explicit worker")

        if conversation_id:
            binding = self.db.find_session_binding(conversation_id)
            if binding:
                worker = self._worker_by_id(workers, binding["worker_id"])
                workspace = self._workspace_by_id(workspaces, binding.get("workspace_id") or "")
                if worker:
                    return RouteDecision(
                        worker=worker,
                        workspace=workspace,
                        reason="existing conversation session binding",
                        thclaws_session_id=binding.get("thclaws_session_id"),
                    )

        ranked = self._rank_candidates(workers, workspaces, payload)
        if not ranked:
            raise ValueError("No routeable worker/workspace candidates")
        score, reason, worker, workspace = ranked[0]
        # T4 advisory tie-break: among candidates sharing the TOP score, prefer a worker the
        # `busy` probe reports free (False) over unknown (None) over busy (True). PURE secondary
        # key — it only reorders within an exact score tie, so when `busy` is null everywhere
        # (sync disabled / no probe / probe error) the winner is byte-identical to score-only
        # routing. `max` returns the FIRST candidate at the best busy-rank, preserving today's
        # order on a rank tie; the reason only changes when the tie-break actually moves the pick.
        tied = [candidate for candidate in ranked if candidate[0] == score]
        if len(tied) > 1:
            best = max(tied, key=lambda candidate: _busy_rank(candidate[2]))
            if best[2]["id"] != worker["id"]:
                score, reason, worker, workspace = best
                reason = f"{reason}, advisory: less busy"
        return RouteDecision(worker=worker, workspace=workspace, reason=f"{reason} (score {score})")

    def _rank_candidates(
        self,
        workers: list[dict[str, Any]],
        workspaces: list[dict[str, Any]],
        payload: dict[str, Any],
    ) -> list[tuple[int, str, dict[str, Any], dict[str, Any] | None]]:
        workspace_key = (payload.get("workspace_key") or "").lower()
        company = (payload.get("company") or "").lower()
        prompt = (payload.get("prompt") or "").lower()
        requested_role = (payload.get("role") or "").lower()
        requested_tags = set(_normalize_tags(payload.get("tags") or []))

        candidates: list[tuple[int, str, dict[str, Any], dict[str, Any] | None]] = []
        for worker in workers:
            worker_tags = set(_normalize_tags(worker.get("tags") or []))
            role = str(worker.get("role") or "").lower()
            if requested_role and requested_role not in worker_tags | {role}:
                continue
            worker_workspaces = [workspace for workspace in workspaces if workspace["worker_id"] == worker["id"]]
            if not worker_workspaces:
                worker_workspaces = [None]
            for workspace in worker_workspaces:
                score = 0
                reasons: list[str] = []
                status = worker.get("status")
                if status in {"online", "healthy"}:
                    score += 30
                    reasons.append("online worker")
                elif status == "unknown":
                    score += 5
                    reasons.append("unknown worker")
                else:
                    score -= 50
                    reasons.append("offline worker")

                workspace_tags = set(_normalize_tags((workspace or {}).get("tags") or []))
                all_tags = worker_tags | workspace_tags
                tag_hits = requested_tags & all_tags
                if tag_hits:
                    score += 10 * len(tag_hits)
                    reasons.append(f"tag match: {', '.join(sorted(tag_hits))}")

                if workspace:
                    if workspace_key and workspace_key == str(workspace.get("workspace_key", "")).lower():
                        score += 45
                        reasons.append("workspace key match")
                    if company and company == str(workspace.get("company", "")).lower():
                        score += 35
                        reasons.append("company match")
                    text_blob = " ".join(
                        [
                            str(workspace.get("workspace_key", "")),
                            str(workspace.get("company", "")),
                            " ".join(workspace_tags),
                        ]
                    ).lower()
                    if prompt and any(part and part in prompt for part in text_blob.split()):
                        score += 5
                        reasons.append("prompt hints")

                if requested_role:
                    score += 50
                    reasons.append("role match")
                if role and role in prompt:
                    score += 15
                    reasons.append("role hint")

                skill_bonus, skill_reason = _skill_hint_bonus(worker, prompt)
                if skill_bonus and skill_reason:
                    score += skill_bonus
                    reasons.append(skill_reason)

                reason = ", ".join(reasons) if reasons else "fallback"
                candidates.append((score, reason, worker, workspace))
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates

    @staticmethod
    def _worker_by_id(workers: list[dict[str, Any]], worker_id: str) -> dict[str, Any] | None:
        return next((worker for worker in workers if worker["id"] == worker_id), None)

    @staticmethod
    def _workspace_by_id(workspaces: list[dict[str, Any]], workspace_id: str) -> dict[str, Any] | None:
        return next((workspace for workspace in workspaces if workspace["id"] == workspace_id), None)

    @staticmethod
    def _best_workspace_for_worker(workspaces: list[dict[str, Any]], worker_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        owned = [workspace for workspace in workspaces if workspace["worker_id"] == worker_id]
        if not owned:
            return None
        workspace_key = payload.get("workspace_key")
        company = payload.get("company")
        if workspace_key:
            match = next((workspace for workspace in owned if workspace["workspace_key"] == workspace_key), None)
            if match:
                return match
        if company:
            match = next((workspace for workspace in owned if workspace["company"] == company), None)
            if match:
                return match
        return owned[0]


# Advisory skill-hint weight — strictly below the smallest tag/role weight (tag +10) AND below
# the prompt-hint weight (+5), so a skill hint can only break a tie among otherwise-equal
# candidates, never overturn a tag/role/prompt decision. Guarded on skill data being present,
# so workers (and existing routing fixtures) without a daemon skill list are unaffected.
_SKILL_HINT_BONUS = 2


def _busy_rank(worker: dict[str, Any]) -> int:
    """Advisory ordering key: not-busy (2) > unknown (1) > busy (0). `busy` lives in the
    poll-owned agent_info blob and is only present once the worker's sync_mode is enabled;
    absent/None ranks as unknown so it never beats a definitely-free worker or loses to nothing."""
    info = worker.get("agent_info")
    busy = info.get("busy") if isinstance(info, dict) else None
    if busy is False:
        return 2
    if busy is True:
        return 0
    return 1


def _skill_hint_bonus(worker: dict[str, Any], prompt: str) -> tuple[int, str | None]:
    """Advisory: a small bonus when a daemon-scoped skill's `when_to_use` shares a word with the
    prompt. Daemon-scoped (not per-workspace), so this is a hint only — operator tags/roles stay
    the routing contract. Returns (0, None) unless the worker actually publishes matching skills."""
    if not prompt:
        return 0, None
    info = worker.get("agent_info")
    agent = info.get("agent") if isinstance(info, dict) else None
    skills = agent.get("skills") if isinstance(agent, dict) else None
    if not isinstance(skills, list):
        return 0, None
    prompt_words = {word for word in prompt.split() if len(word) > 3}
    if not prompt_words:
        return 0, None
    for skill in skills:
        if not isinstance(skill, dict):
            continue
        when = str(skill.get("when_to_use") or "").lower()
        if when and any(word in when for word in prompt_words):
            return _SKILL_HINT_BONUS, f"skill hint: {skill.get('name') or 'skill'}"
    return 0, None


def _normalize_tags(tags: Any) -> list[str]:
    if isinstance(tags, str):
        tags = tags.split(",")
    if not isinstance(tags, list):
        return []
    return [str(tag).strip().lower() for tag in tags if str(tag).strip()]
