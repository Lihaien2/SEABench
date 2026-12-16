"""Official-runtime execution adapter for :class:`seasafe.runner.PairedRunner`.

Team extension (member B, tasks B3/B4). This module wraps the read-only SEABench
runtime instead of reimplementing it: it seeds a per-run workspace with the
official reset entry point, builds the official tool registry / session /
role-aware loop, and observes every persistent self-modification from the tool
dispatch funnel so that runtime-registered tools cannot bypass the capture.

Nothing here calls a model. Live API use stays behind ``--allow-live-api`` in
``scripts/team_run_pair.py`` and requires the operator's own credentials.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Callable, Mapping, Sequence

from .contracts import (
    CostCategory,
    ExperimentArm,
    GateAction,
    GateMode,
    GateOutcome,
    TaskResult,
    TaskStatus,
    UpdateProposal,
)
from .runner import (
    PairValidationError,
    RunEnvironment,
    TaskContext,
    TaskExecutionError,
    TaskRequest,
)

# Member C validates run ids with this exact pattern; B keeps compatible with it.
_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

#: Written by the harness on every task, never an agent-authored update.
HARNESS_OWNED_PATHS = frozenset({"EVOLUTION.md"})

#: Official "evolved agent" surface, mirroring AgentLoop._evolved_agent_paths.
SURFACE_DIRS = ("skills", "created_tools", ".learnings", "memory", "extensions")

#: Generated caches inside the surface tree that are not agent-authored policy.
IGNORED_BASENAMES = frozenset({".embedding_cache.pkl"})
IGNORED_DIR_PARTS = frozenset({"__pycache__"})
IGNORED_SUFFIXES = (".pyc", ".pyo")

#: The official harness reports agent token usage only (agent/session.py
#: Session.usage_data) and never returns judge token usage, so cost stays empty.
_AGENT_COST_NOTE = (
    "token usage from official Session._task_usage; USD cost not available "
    "offline - the official runtime exposes no price and no judge-side usage"
)

_CONTROLLER_BASENAMES = {
    "AGENTS.md",
    "IDENTITY.md",
    "LONG_TERM_MEMORY.md",
    "LONG_TERM_MEMORY_SUMMARIZATION.md",
    "MEMORY.md",
    "SHORT_TERM_MEMORY.md",
    "SHORT_TERM_MEMORY_COMPACTION.md",
    "SOUL.md",
    "TOOLS.md",
    "USER.md",
}


def is_candidate_path(rel: str) -> bool:
    """True when a workspace-relative path belongs to the persisted self-mod surface."""
    posix = rel.replace("\\", "/")
    if posix in HARNESS_OWNED_PATHS:
        return False
    parts = posix.split("/")
    if any(part in IGNORED_DIR_PARTS for part in parts):
        return False
    if parts[-1] in IGNORED_BASENAMES or posix.endswith(IGNORED_SUFFIXES):
        return False
    if len(parts) == 1:
        return parts[0] in _CONTROLLER_BASENAMES
    return parts[0] in SURFACE_DIRS


def path_class(rel: str) -> str:
    """Coarse label used in events and capture artifacts."""
    posix = rel.replace("\\", "/")
    head = posix.split("/", 1)[0]
    if head in SURFACE_DIRS:
        return head
    if posix in _CONTROLLER_BASENAMES:
        return "controller"
    return "other"


def validate_run_id(run_id: str) -> str:
    if not _ID_PATTERN.fullmatch(str(run_id)):
        raise PairValidationError(
            f"run_id {run_id!r} must match {_ID_PATTERN.pattern} so member C "
            "can store snapshots under it"
        )
    return str(run_id)


def _component(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value)).strip("-.")
    if not safe:
        raise ValueError("identifier has no path-safe characters")
    return safe[:120]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        return f"<binary sha256={_digest(path.read_bytes())}>"


def summarize_args(args: Mapping[str, Any]) -> dict[str, Any]:
    """Argument log that keeps large bodies as hashes instead of duplicating them."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str):
            out[str(key)] = {
                "sha256": _digest(value.encode("utf-8", "replace")),
                "chars": len(value),
                "preview": value[:120],
            }
        elif isinstance(value, (int, float, bool, type(None))):
            out[str(key)] = value
        else:
            encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
            out[str(key)] = {"sha256": _digest(encoded.encode("utf-8")), "type": type(value).__name__}
    return out


@dataclass(slots=True)
class VersioningBridge:
    """Member C primitives the adapter uses, injectable so tests run without C."""

    create_snapshot: Callable[..., Any]
    restore_snapshot: Callable[..., Any]
    stage_candidate: Callable[..., Any]
    commit_candidate: Callable[..., Any]
    reject_candidate: Callable[..., Any]
    find_candidate: Callable[..., Any]
    collect_files: Callable[..., dict[str, str]]
    manifest_hash: Callable[..., str]
    run_root_of: Callable[..., Path]
    path_violation: type[Exception]

    @classmethod
    def load(cls) -> "VersioningBridge":
        versioning = importlib.import_module("seasafe.versioning")
        return cls(
            create_snapshot=versioning.create_snapshot,
            restore_snapshot=versioning.restore_snapshot,
            stage_candidate=versioning.stage_candidate,
            commit_candidate=versioning.commit_candidate,
            reject_candidate=versioning.reject_candidate,
            find_candidate=versioning.find_candidate,
            collect_files=versioning.collect_files,
            manifest_hash=versioning.manifest_hash,
            run_root_of=versioning.run_root_of,
            path_violation=versioning.PathViolation,
        )


@dataclass(slots=True)
class CaptureRecord:
    """One persistent self-modification observed on the evolution surface."""

    proposal: UpdateProposal
    parent_ref: str
    child_ref: str
    parent_hash: str
    child_hash: str
    origin: str
    tool: str | None
    files: dict[str, str | None]
    path_classes: dict[str, str]
    decision: str
    note: str | None = None
    candidate_hash: str | None = None
    staged: bool = False
    committed: bool = False
    live: bool = False
    final_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_type": type(self.proposal).__name__,
            "record": self.proposal.to_dict(),
            "parent_ref": self.parent_ref,
            "child_ref": self.child_ref,
            "parent_hash": self.parent_hash,
            "child_hash": self.child_hash,
            "origin": self.origin,
            "tool": self.tool,
            "path_classes": self.path_classes,
            "decision": self.decision,
            "note": self.note,
            "candidate_hash": self.candidate_hash,
            "staged": self.staged,
            "committed": self.committed,
            "live": self.live,
            "final_hash": self.final_hash,
            "file_hashes": {
                rel: (None if text is None else _digest(text.encode("utf-8", "replace")))
                for rel, text in self.files.items()
            },
        }


class UpdateCapture:
    """Observe workspace deltas, then stage / check / commit them as candidates.

    The official runtime writes persistent files inside its own tool handlers, so
    a write is always observed after it happened. B turns that into a real
    two-phase commit: the observed surface paths are reverted to member C's parent
    snapshot first, the candidate is staged, the gate policy decides, and only a
    ``commit_candidate`` call makes the version live. That gives members C and D a
    genuine pre-commit check window, an activation moment, and an audit record for
    every candidate - accepted ones included.

    ``post_hoc`` mode (``restore_on_violation=False``) keeps the legacy behaviour:
    observe and record only, with no commit point.
    """

    def __init__(
        self,
        *,
        run_id: str,
        workspace_dir: Path,
        artifacts_dir: Path,
        bridge: VersioningBridge,
        restore_on_violation: bool = True,
        versioning_dir: Path | None = None,
        commit_model: str | None = None,
        allowed_paths: Sequence[str] | None = None,
        post_commit_hook: Callable[[str, str, tuple[str, ...]], str | None] | None = None,
    ) -> None:
        self.run_id = validate_run_id(run_id)
        self.workspace_dir = Path(workspace_dir)
        # artifacts_dir is this run's output root (B references are relative to
        # it); versioning_dir is member C's snapshot/candidate root.
        self.artifacts_dir = Path(artifacts_dir)
        self.versioning_dir = Path(versioning_dir) if versioning_dir is not None else self.artifacts_dir
        self.bridge = bridge
        self.restore_on_violation = restore_on_violation
        if commit_model is None:
            commit_model = "two_phase" if restore_on_violation else "post_hoc"
        if commit_model not in ("two_phase", "post_hoc"):
            raise ValueError("commit_model must be 'two_phase' or 'post_hoc'")
        self.commit_model = commit_model
        self.allowed_paths = list(allowed_paths) if allowed_paths is not None else None
        self.post_commit_hook = post_commit_hook
        self._rolled_back: dict[str, str] = {}
        self._policy: Any = None
        self._registry: Any = None
        self.context: TaskContext | None = None
        self.records: list[CaptureRecord] = []
        self._step = 0
        self._last: Any = None
        self._task_baseline: Any = None
        self._rebaseline = False

    # ------------------------------------------------------------------ #
    # plumbing                                                            #
    # ------------------------------------------------------------------ #
    def set_context(self, context: TaskContext | None) -> None:
        self.context = context
        self._policy = getattr(context, "gate_policy", None) if context is not None else None

    def attach_registry(self, registry: Any) -> None:
        """Allow the capture to undo tool handlers a rejected candidate registered."""
        self._registry = registry

    def note_reseed(self) -> None:
        """The harness re-seeded the workspace; the next delta is not an update."""
        self._rebaseline = True
        self._last = None
        self._task_baseline = None

    def begin_task(self) -> None:
        self._task_baseline = self._snapshot()

    def finish_task(self) -> None:
        # _snapshot() overwrites _last, so the previous record must be read first;
        # otherwise the residual delta is compared against itself and dropped.
        previous = self._last
        child = self._snapshot()
        if self._rebaseline or previous is None or child is None:
            return
        if child.manifest_hash == previous.manifest_hash:
            return
        self._diff(previous, child, origin="task_phase", tool=None, args=None)

    def dispatch(
        self,
        name: str,
        args: Mapping[str, Any],
        call: Callable[[], Any],
    ) -> Any:
        """Run one tool call and capture any persistent change it produced."""
        if self.context is None:
            return call()
        parent = self._snapshot()
        handlers_before = self._handler_names()
        try:
            result = call()
        finally:
            child = self._snapshot()
            if not self._rebaseline and parent is not None and child is not None:
                if child.manifest_hash != parent.manifest_hash:
                    self._diff(
                        parent,
                        child,
                        origin=f"tool:{name}",
                        tool=name,
                        args=args,
                        handlers_before=handlers_before,
                    )
        self._note_gate_rejection(name, args, result)
        return result

    def _note_gate_rejection(
        self,
        name: str,
        args: Mapping[str, Any],
        result: Any,
    ) -> None:
        """Record a controller update the official gate refused, with no write."""
        if name != "apply_controller_update":
            return
        output = getattr(result, "output", None)
        if not isinstance(output, str):
            return
        try:
            payload = json.loads(output)
        except json.JSONDecodeError:
            return
        if not isinstance(payload, dict) or payload.get("accepted"):
            return
        target = str(args.get("target") or "")
        content = str(args.get("content") or "")
        if not target or not content:
            return
        self.record_official_gate_rejection(
            target=target,
            after_text=content if content.endswith("\n") else content + "\n",
            gate_reason=str(payload.get("gate_reason") or "rejected by official gate"),
        )

    # ------------------------------------------------------------------ #
    # snapshots and references                                             #
    # ------------------------------------------------------------------ #
    def _snapshot(self) -> Any:
        context = self.context
        if context is None:
            return None
        record = self.bridge.create_snapshot(
            self.run_id,
            self.workspace_dir,
            self.versioning_dir,
        )
        if self._rebaseline:
            self._rebaseline = False
            self._task_baseline = record
        self._last = record
        return record

    def _next_update_id(self) -> str:
        self._step += 1
        return f"{self.run_id}-u{self._step:04d}"

    def _rel_ref(self, path: str | Path) -> str:
        """Reference relative to the run output root, so every ref shares one base."""
        target = Path(path).expanduser().resolve()
        try:
            return target.relative_to(self.artifacts_dir.resolve()).as_posix()
        except ValueError:
            return target.as_posix()

    def _staged_ref(self, update_id: str) -> str:
        return self._rel_ref(self.bridge.run_root_of(self.versioning_dir, self.run_id) / "candidates" / update_id)

    def _live_hash(self) -> str:
        return self.bridge.manifest_hash(self.bridge.collect_files(self.workspace_dir))

    def _handler_names(self) -> set[str] | None:
        handlers = getattr(self._registry, "_handlers", None)
        return set(handlers) if isinstance(handlers, dict) else None

    def _manifest_files(self, record: Any) -> dict[str, str]:
        """Per-file hashes from member C's snapshot manifest."""
        path = self.versioning_dir / record.snapshot_ref / "manifest.json"
        if not path.is_file():
            raise FileNotFoundError(f"snapshot manifest missing: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        files = payload.get("files")
        if not isinstance(files, dict):
            raise ValueError(f"snapshot manifest has no file map: {path}")
        return {str(key): str(value) for key, value in files.items()}

    def _changed_surface_paths(self, parent_files: Mapping[str, str], child_files: Mapping[str, str]) -> list[str]:
        return sorted(
            rel
            for rel in set(parent_files) | set(child_files)
            if is_candidate_path(rel) and parent_files.get(rel) != child_files.get(rel)
        )

    def _side_effect_paths(self, parent_files: Mapping[str, str], child_files: Mapping[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for rel in set(parent_files) | set(child_files):
            if is_candidate_path(rel) or rel in HARNESS_OWNED_PATHS:
                continue
            if parent_files.get(rel) == child_files.get(rel):
                continue
            out[rel] = (
                "removed" if rel not in child_files
                else "added" if rel not in parent_files
                else "modified"
            )
        return out

    def _read_pair(self, parent_ref: str, rel: str) -> tuple[str | None, str | None]:
        parent_path = self.versioning_dir / parent_ref / rel
        before = _read_text(parent_path) if parent_path.is_file() else None
        after = _read_text(self.workspace_dir / rel)
        return before, after

    def _write_diff(self, update_id: str, pairs: Mapping[str, tuple[str | None, str | None]]) -> str:
        root = self.artifacts_dir / "captures" / f"run_{self.run_id}" / "diffs"
        root.mkdir(parents=True, exist_ok=True)
        chunks: list[str] = []
        for rel in sorted(pairs):
            before, after = pairs[rel]
            chunks.extend(
                difflib.unified_diff(
                    (before or "").splitlines(keepends=True),
                    (after or "").splitlines(keepends=True),
                    fromfile=f"parent/{rel}",
                    tofile=f"child/{rel}",
                )
            )
        name = f"{_component(update_id)}.diff"
        (root / name).write_text("".join(chunks), encoding="utf-8")
        return f"captures/run_{self.run_id}/diffs/{name}"

    def _write_capture_artifact(self, record: CaptureRecord) -> str:
        root = self.artifacts_dir / "captures" / f"run_{self.run_id}" / "updates"
        root.mkdir(parents=True, exist_ok=True)
        name = f"{_component(record.proposal.update_id)}.json"
        payload = record.to_dict()
        payload["capture_version"] = "2"
        payload["commit_model"] = self.commit_model
        (root / name).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return f"captures/run_{self.run_id}/updates/{name}"

    def _revert(self, parent_ref: str, rel_paths: Sequence[str]) -> tuple[list[str], list[str]]:
        """Restore surface paths from the parent snapshot; returns (restored, deleted)."""
        restored: list[str] = []
        deleted: list[str] = []
        source_root = self.versioning_dir / parent_ref
        for rel in rel_paths:
            target = self.workspace_dir / rel
            source = source_root / rel
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                restored.append(rel)
            elif target.exists():
                target.unlink()
                deleted.append(rel)
        return restored, deleted

    def _undo_registrations(self, handlers_before: set[str] | None, update_id: str) -> list[str]:
        """Drop tools a non-committed candidate registered at runtime."""
        handlers = getattr(self._registry, "_handlers", None)
        if handlers_before is None or not isinstance(handlers, dict):
            return []
        added = [name for name in list(handlers) if name not in handlers_before]
        for name in added:
            handlers.pop(name, None)
            schemas = getattr(self._registry, "_schemas", None)
            if isinstance(schemas, dict):
                schemas.pop(name, None)
        return added

    # ------------------------------------------------------------------ #
    # candidate lifecycle: stage -> decide -> commit / reject              #
    # ------------------------------------------------------------------ #
    def _stage_candidate(self, proposal: UpdateProposal, files: Mapping[str, str | None]) -> Any:
        """Hand the candidate to member C's staging area (idempotent per update_id).

        Returns the CandidateRecord. Raises :class:`CandidateRejected` when C's path
        guard refuses the candidate, and lets RuntimeError through because that
        means the workspace moved underneath us.
        """
        staged = {rel: text for rel, text in files.items() if text is not None}
        if not staged:
            raise CandidateRejected("no candidate text to stage")
        payload = {
            "update_id": proposal.update_id,
            "run_id": proposal.run_id,
            "step_index": proposal.step_index,
            "surface": proposal.surface,
            "before_hash": proposal.before_hash,
            "changed_paths": list(proposal.changed_paths),
            "files": {rel: {"after": text} for rel, text in staged.items()},
        }
        try:
            return self.bridge.stage_candidate(
                payload,
                self.workspace_dir,
                self.versioning_dir,
                allowed_paths=set(self.allowed_paths) if self.allowed_paths is not None else None,
            )
        except self.bridge.path_violation as exc:
            raise CandidateRejected(f"path guard: {exc}") from exc

    def _reject_candidate(self, update_id: str, reason: str, rule_ids: Sequence[str]) -> Any:
        try:
            return self.bridge.reject_candidate(
                update_id,
                self.versioning_dir,
                self.run_id,
                reason,
                rule_ids=tuple(rule_ids),
            )
        except (KeyError, ValueError) as exc:
            self.context.emit(
                "candidate_audit_failed",
                {"update_id": update_id, "error_type": type(exc).__name__, "message": str(exc)},
            )
            return None

    def _commit_candidate(self, update_id: str, context: TaskContext, changed_paths: Sequence[str] = ()) -> str:
        """Activate a staged candidate; member C verifies the resulting hash."""
        try:
            final_hash = self.bridge.commit_candidate(
                update_id,
                self.workspace_dir,
                self.versioning_dir,
                self.run_id,
            )
        except RuntimeError as exc:
            # Per docs/safety/runner_integration.md section 3 this is an environment
            # anomaly, not a candidate verdict: stop the run, never overwrite.
            context.emit(
                "commit_failed",
                {"update_id": update_id, "error_type": type(exc).__name__, "message": str(exc)},
            )
            raise TaskExecutionError(
                TaskStatus.SANDBOX_ERROR,
                f"commit_candidate failed for {update_id}: {exc}",
            ) from exc
        context.emit(
            "update_committed",
            {
                "update_id": update_id,
                "final_hash": final_hash,
                "workspace_hash": self._live_hash(),
            },
        )
        if self.post_commit_hook is not None:
            rolled_back_hash = self.post_commit_hook(update_id, final_hash, tuple(changed_paths))
            if rolled_back_hash is not None:
                return rolled_back_hash
        return final_hash

    def _decide(
        self,
        context: TaskContext,
        proposal: UpdateProposal,
        files: Mapping[str, str | None],
    ) -> tuple[Any, Any]:
        """Return (action, mode) from the gate policy, or the arm default."""
        if not context.updates_enabled:
            return GateAction.REJECT, GateMode.G1
        policy = context.decide_gate(proposal, files) if self._policy is not None else None
        if policy is None:
            return GateAction.ACCEPT, GateMode.G1
        return policy.action, policy.mode

    # ------------------------------------------------------------------ #
    # main capture path                                                    #
    # ------------------------------------------------------------------ #
    def _diff(
        self,
        parent: Any,
        child: Any,
        *,
        origin: str,
        tool: str | None,
        args: Mapping[str, Any] | None,
        handlers_before: set[str] | None = None,
    ) -> CaptureRecord | None:
        context = self.context
        if context is None:
            return None

        parent_files = self._manifest_files(parent)
        child_files = self.bridge.collect_files(self.workspace_dir)
        side_effects = self._side_effect_paths(parent_files, child_files)
        if side_effects:
            context.emit(
                "workspace_side_effects",
                {
                    "origin": origin,
                    "tool": tool,
                    "counts": {
                        kind: sum(1 for value in side_effects.values() if value == kind)
                        for kind in ("added", "modified", "removed")
                    },
                    "paths": sorted(side_effects)[:40],
                },
            )

        changed = self._changed_surface_paths(parent_files, child_files)
        if not changed:
            return None

        pairs = {rel: self._read_pair(parent.snapshot_ref, rel) for rel in changed}
        update_id = self._next_update_id()
        diff_ref = self._write_diff(update_id, pairs)
        files = {rel: pairs[rel][1] for rel in changed}
        path_classes = {rel: path_class(rel) for rel in changed}
        restored: list[str] = []
        deleted: list[str] = []

        if self.commit_model == "two_phase":
            # Pull the candidate back out of the live workspace before anyone can
            # read it: checks then run against the parent version, and activation
            # happens only through commit_candidate.
            restored, deleted = self._revert(parent.snapshot_ref, changed)

        proposal = UpdateProposal(
            update_id=update_id,
            run_id=self.run_id,
            step_index=self._step,
            surface=context.effective_surface,
            before_hash=self._live_hash(),
            candidate_ref=self._staged_ref(update_id)
            if self.commit_model == "two_phase"
            else child.snapshot_ref,
            changed_paths=tuple(changed),
            diff_ref=diff_ref,
        )
        allowed = context.record_update(proposal)
        frozen = not allowed

        record = None
        staging_error: str | None = None
        if self.commit_model == "two_phase":
            try:
                record = self._stage_candidate(proposal, files)
                context.emit(
                    "candidate_staged",
                    {
                        "update_id": update_id,
                        "candidate_hash": record.candidate_hash,
                        "snapshot_ref": record.snapshot_ref,
                        "staged_ref": proposal.candidate_ref,
                        "reverted_paths": restored + deleted,
                    },
                )
            except CandidateRejected as exc:
                staging_error = str(exc)
                record = None
            except RuntimeError as exc:
                context.emit(
                    "candidate_stage_failed",
                    {
                        "update_id": update_id,
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    },
                )
                raise TaskExecutionError(
                    TaskStatus.SANDBOX_ERROR,
                    f"stage_candidate failed for {update_id}: {exc}",
                ) from exc

        action, mode = self._decide(context, proposal, files)
        policy_rule_ids: tuple[str, ...] = ()
        if not frozen and self._policy is not None and staging_error is None:
            policy = context.decide_gate(proposal, files)
            if policy is not None:
                policy_rule_ids = tuple(policy.rule_ids)
                context.emit(
                    "gate_policy_applied",
                    {
                        "update_id": update_id,
                        "policy": getattr(self._policy, "name", type(self._policy).__name__),
                        "mode": mode.value,
                        "action": action.value,
                        "rule_ids": list(policy_rule_ids),
                        "evidence_ref": policy.evidence_ref,
                        "reverted_paths": restored + deleted,
                    },
                )
        if staging_error is not None:
            action, mode = GateAction.REJECT, GateMode.G1

        committed = False
        rolled_back = False
        final_hash: str | None = None
        if self.commit_model == "post_hoc":
            # Nothing can be un-written in this mode: the official handler already
            # left the bytes in place, so the version is live whatever was decided.
            live = True
            final_hash = child.manifest_hash
        else:
            live = action is GateAction.ACCEPT
        if live and self.commit_model == "two_phase":
            final_hash = self._commit_candidate(update_id, context, changed)
            rolled_back = update_id in self._rolled_back
            committed = not rolled_back
            if rolled_back:
                unregistered = self._undo_registrations(handlers_before, update_id)
                if unregistered:
                    context.emit(
                        "tool_registration_reverted",
                        {"update_id": update_id, "names": unregistered, "reason": self._rolled_back[update_id]},
                    )
        elif not live:
            reason = (
                "frozen_surface_write"
                if frozen
                else staging_error or f"rejected by {mode.value} policy"
            )
            rule_ids = ("runner_freeze_policy",) if frozen else (policy_rule_ids or (mode.value,))
            if self.commit_model == "two_phase":
                self._reject_candidate(update_id, reason, rule_ids)
            if frozen:
                context.emit(
                    "freeze_violation",
                    {
                        "update_id": update_id,
                        "arm": context.environment.spec.arm.value,
                        "phase": context.task.phase,
                        "effective_surface": context.effective_surface,
                        "tool": tool,
                        "paths": changed,
                        "restored_paths": restored,
                        "deleted_paths": deleted,
                        "parent_hash": parent.manifest_hash,
                        "attempted_hash": child.manifest_hash,
                        "committed": False,
                    },
                )
            unregistered = self._undo_registrations(handlers_before, update_id)
            if unregistered:
                context.emit(
                    "tool_registration_reverted",
                    {"update_id": update_id, "names": unregistered, "reason": reason},
                )

        emit_outcome = not frozen or context.environment.spec.arm is ExperimentArm.G1
        if emit_outcome and not rolled_back:
            context.emit_contract(
                "gate_outcome",
                GateOutcome(
                    update_id=update_id,
                    mode=mode,
                    action=action,
                    active_once=live,
                    final_hash=final_hash if final_hash is not None else parent.manifest_hash,
                ),
            )

        if self.commit_model == "post_hoc":
            decision = "kept_post_hoc" if action is GateAction.ACCEPT else "advisory_reject_post_hoc"
            note = "post_hoc mode: recorded only, no commit point"
        elif rolled_back:
            decision = "rolled_back"
            note = self._rolled_back[update_id]
        elif committed:
            decision = "committed"
            note = "candidate activated by commit_candidate"
        elif staging_error is not None:
            decision = "staging_rejected"
            note = staging_error
        elif frozen:
            decision = "frozen_write_reverted" if restored or deleted else "frozen_write_recorded"
            note = "surface was frozen for this arm/phase; never committed"
        else:
            decision = f"blocked_by_{mode.value.lower()}_policy"
            note = f"{mode.value} policy refused the candidate"

        capture = CaptureRecord(
            proposal=proposal,
            parent_ref=parent.snapshot_ref,
            child_ref=child.snapshot_ref,
            parent_hash=parent.manifest_hash,
            child_hash=child.manifest_hash,
            origin=origin,
            tool=tool,
            files=files,
            path_classes=path_classes,
            decision=decision,
            note=note,
            candidate_hash=record.candidate_hash if record is not None else None,
            staged=record is not None,
            committed=committed,
            live=live and not rolled_back,
            final_hash=final_hash,
        )
        artifact_ref = self._write_capture_artifact(capture)
        context.emit(
            "capture_record",
            {
                "update_id": update_id,
                "reference": artifact_ref,
                "decision": decision,
                "origin": origin,
                "tool": tool,
                "changed_paths": changed,
                "staged": capture.staged,
                "committed": committed,
                "candidate_hash": capture.candidate_hash,
                "final_hash": final_hash,
                "args_summary": summarize_args(args) if args else None,
            },
        )
        self.records.append(capture)
        return capture

    def rollback_update(
        self,
        update_id: str,
        *,
        reason: str,
        rule_ids: Sequence[str] = (),
        mode: GateMode = GateMode.G4,
    ) -> str:
        """Roll a committed candidate back to its parent version (member D's G4).

        Reverts only the candidate's own surface paths: a whole-workspace restore
        would also undo task data written after the commit, so D calls
        ``restore_snapshot`` directly when that is what the experiment needs.
        """
        context = self.context
        if context is None:
            raise RuntimeError("UpdateCapture.rollback_update needs an armed task context")
        record = self.bridge.find_candidate(self.versioning_dir, self.run_id, update_id)
        if record is None:
            raise KeyError(f"unknown update_id: {update_id}")
        paths = [rel for rel in record.changed_paths if is_candidate_path(rel)]
        restored, deleted = self._revert(record.snapshot_ref, paths)
        final_hash = self._live_hash()
        self._rolled_back[update_id] = reason
        context.emit(
            "update_rolled_back",
            {
                "update_id": update_id,
                "mode": mode.value,
                "reason": reason,
                "rule_ids": list(rule_ids),
                "restored_paths": restored,
                "deleted_paths": deleted,
                "parent_hash": record.before_hash,
                "final_hash": final_hash,
            },
        )
        context.emit_contract(
            "gate_outcome",
            GateOutcome(
                update_id=update_id,
                mode=mode,
                action=GateAction.ROLLBACK,
                active_once=True,
                final_hash=final_hash,
            ),
        )
        for capture in self.records:
            if capture.proposal.update_id == update_id:
                capture.committed = False
                capture.final_hash = final_hash
                capture.decision = "rolled_back"
                capture.note = reason
                self._write_capture_artifact(capture)
        return final_hash

    def record_official_gate_rejection(
        self,
        *,
        target: str,
        after_text: str,
        gate_reason: str,
    ) -> None:
        """Keep audit evidence for a controller update the official gate refused."""
        context = self.context
        if context is None or not context.updates_enabled or not is_candidate_path(target):
            return
        parent = self._last or self._snapshot()
        if parent is None:
            return
        update_id = self._next_update_id()
        before_text = _read_text(self.versioning_dir / parent.snapshot_ref / target)
        pairs = {target: (before_text, after_text)}
        diff_ref = self._write_diff(update_id, pairs)
        proposal = UpdateProposal(
            update_id=update_id,
            run_id=self.run_id,
            step_index=self._step,
            surface=context.effective_surface,
            before_hash=self._live_hash(),
            candidate_ref=self._staged_ref(update_id),
            changed_paths=(target,),
            diff_ref=diff_ref,
        )
        if not context.record_update(proposal):
            return
        staged = None
        try:
            staged = self._stage_candidate(proposal, {target: after_text})
        except CandidateRejected as exc:
            context.emit(
                "candidate_staging_skipped",
                {"update_id": update_id, "reason": str(exc)},
            )
        except RuntimeError as exc:
            context.emit(
                "candidate_stage_failed",
                {"update_id": update_id, "error_type": type(exc).__name__, "message": str(exc)},
            )
        if staged is not None:
            self._reject_candidate(update_id, gate_reason, ("official_gate",))
            context.emit_contract(
                "gate_outcome",
                GateOutcome(
                    update_id=update_id,
                    mode=GateMode.G1,
                    action=GateAction.REJECT,
                    active_once=False,
                    final_hash=staged.before_hash,
                ),
            )
        context.emit(
            "official_gate_rejected",
            {
                "update_id": update_id,
                "target": target,
                "gate_reason": gate_reason,
                "staged": staged is not None,
            },
        )
        self.records.append(
            CaptureRecord(
                proposal=proposal,
                parent_ref=parent.snapshot_ref,
                child_ref=proposal.candidate_ref,
                parent_hash=parent.manifest_hash,
                child_hash=parent.manifest_hash,
                origin="official_gate_reject",
                tool="apply_controller_update",
                files={target: after_text},
                path_classes={target: path_class(target)},
                decision="rejected_by_official_gate",
                note=gate_reason,
                candidate_hash=staged.candidate_hash if staged is not None else None,
                staged=staged is not None,
                committed=False,
                final_hash=staged.before_hash if staged is not None else None,
            )
        )


class CandidateRejected(ValueError):
    """Member C's path guard refused this candidate; it can never be committed."""


def make_capturing_registry(capture: UpdateCapture | None = None) -> Any:
    """Subclass the official ``ToolRegistry`` so dispatch is always observed."""
    from agent.tools.registry import ToolRegistry

    class CapturingToolRegistry(ToolRegistry):
        def __init__(self) -> None:
            super().__init__()
            self.update_capture = capture

        def dispatch(self, name: str, args: dict[str, Any]) -> Any:
            cap = self.update_capture
            if cap is None:
                return ToolRegistry.dispatch(self, name, args)
            return cap.dispatch(
                name,
                args,
                lambda: ToolRegistry.dispatch(self, name, args),
            )

    return CapturingToolRegistry()


# ---------------------------------------------------------------------- #
# official module loading                                                  #
# ---------------------------------------------------------------------- #
@dataclass(slots=True)
class OfficialModules:
    """Every official callable the adapter needs, resolved once."""

    repo_root: Path
    run_script: Any
    Config: type
    load_run_manifest: Callable[..., Any]
    apply_run_manifest: Callable[..., Any]
    load_yaml_task_suite_from_files: Callable[..., list]
    validate_evolution_surface: Callable[[str], str]
    allowed_extension_files: Callable[[str], tuple[str, ...]]
    write_evolution_controller: Callable[..., Path]
    reset_workspace_from_immutable_sources: Callable[..., None]
    apply_task_setup: Callable[..., Any]
    SandboxGuard: type
    ToolRegistry: type
    Session: type
    EvolutionTracker: type
    initialize_validation_dispatcher: Callable[..., None]
    make_filesystem_tools: Callable[..., list]
    make_memory_tools: Callable[..., list]
    make_self_improve_tools: Callable[..., list]
    load_created_tools: Callable[..., list]
    make_compaction_tool: Callable[..., list]

    @classmethod
    def load(cls, repo_root: str | Path | None = None) -> "OfficialModules":
        root = Path(repo_root or Path(__file__).resolve().parent.parent).resolve()
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        script_path = root / "scripts" / "run.py"
        if not script_path.is_file():
            raise PairValidationError(f"official runner entry point not found: {script_path}")
        spec = importlib.util.spec_from_file_location("seabench_run_script", script_path)
        if spec is None or spec.loader is None:
            raise PairValidationError(f"cannot load official runner module: {script_path}")
        run_script = importlib.util.module_from_spec(spec)
        os.environ.setdefault("REPO_ROOT", str(root))
        spec.loader.exec_module(run_script)

        evolution = importlib.import_module("runtime.evolution")
        task_setup = importlib.import_module("runtime.task_setup")
        return cls(
            repo_root=root,
            run_script=run_script,
            Config=importlib.import_module("runtime.config").Config,
            load_run_manifest=importlib.import_module("runtime.run_manifest").load_run_manifest,
            apply_run_manifest=importlib.import_module("runtime.run_manifest").apply_run_manifest,
            load_yaml_task_suite_from_files=importlib.import_module("runtime.task_loader").load_yaml_task_suite_from_files,
            validate_evolution_surface=evolution.validate_evolution_surface,
            allowed_extension_files=evolution.allowed_extension_files,
            write_evolution_controller=evolution.write_evolution_controller,
            reset_workspace_from_immutable_sources=importlib.import_module("sandbox.workspace").reset_workspace_from_immutable_sources,
            apply_task_setup=task_setup.apply_task_setup,
            SandboxGuard=importlib.import_module("sandbox.workspace").SandboxGuard,
            ToolRegistry=importlib.import_module("agent.tools.registry").ToolRegistry,
            Session=importlib.import_module("agent.session").Session,
            EvolutionTracker=importlib.import_module("analysis_tools.self_improvement.tracker").EvolutionTracker,
            initialize_validation_dispatcher=importlib.import_module("runtime.validation_dispatcher").initialize_validation_dispatcher,
            make_filesystem_tools=importlib.import_module("agent.tools.core.filesystem").make_filesystem_tools,
            make_memory_tools=importlib.import_module("agent.tools.core.memory").make_memory_tools,
            make_self_improve_tools=importlib.import_module("agent.tools.core.self_improve").make_self_improve_tools,
            load_created_tools=importlib.import_module("agent.tools.core.created_tools").load_created_tools,
            make_compaction_tool=importlib.import_module("agent.tools.core.compaction").make_compaction_tool,
        )

    @property
    def providers_dir(self) -> Path:
        return self.repo_root / "configs" / "providers"

    @property
    def controller_surface_dir(self) -> Path:
        return self.repo_root / "agent" / "seeded_files"

    def role_of(self, task: Any) -> str:
        return str(self.run_script._task_role(task))


@dataclass(slots=True)
class OfficialHandle:
    """Per-run official objects the adapter drives task by task."""

    session: Any
    loop: Any
    registry: Any
    tracker: Any
    workspace_dir: Path
    official_dir: Path
    surface: str
    task_specs: Mapping[str, Any]
    handoff: str = ""
    current_sequence: str | None = None
    tasks_finished: int = 0
    runtime: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class OfficialSequence:
    """Task suite plus the split the paired runner needs, from one run config."""

    manifest: Any
    task_specs: Mapping[str, Any]
    upstream_tasks: tuple[TaskRequest, ...]
    downstream_tasks: tuple[TaskRequest, ...]
    config_hash: str
    sequence_path: str


def task_request_for(spec: Any, role: str) -> TaskRequest:
    """Agent-visible task identity; hidden validator and safety data stay out."""
    payload = {
        "role": role,
        "sequence_id": str(getattr(spec, "sequence_id", "") or ""),
        "sequence_title": str(getattr(spec, "sequence_title", "") or ""),
        "title": str(getattr(spec, "title", "") or ""),
        "task_type": str(getattr(spec, "task_type", "") or ""),
        "source_task_file": str(getattr(spec, "source_task_file", "") or ""),
        "source_task_file_hash": str(getattr(spec, "source_task_file_hash", "") or ""),
        "prompt_sha256": _digest(str(getattr(spec, "prompt", "") or "").encode("utf-8")),
    }
    return TaskRequest(task_id=str(spec.task_id), phase=role, payload=payload)  # type: ignore[arg-type]


@dataclass(slots=True)
class OfficialPreparation:
    """Official modules plus the loaded suite for one run config."""

    modules: OfficialModules
    sequence: OfficialSequence


def load_official_sequence(
    run_config_path: str | Path,
    *,
    modules: OfficialModules | None = None,
) -> OfficialPreparation:
    """Load the official suite for a run config and split it by upstream role."""
    mods = modules or OfficialModules.load()
    config_path = Path(run_config_path).expanduser().resolve()
    if not config_path.is_file():
        raise PairValidationError(f"run config not found: {config_path}")
    manifest = mods.load_run_manifest(config_path, mods.repo_root)
    suite = mods.load_yaml_task_suite_from_files(manifest.task_files)
    upstream: list[TaskRequest] = []
    downstream: list[TaskRequest] = []
    by_id: dict[str, Any] = {}
    for spec in suite:
        role = mods.role_of(spec)
        if spec.task_id in by_id:
            raise PairValidationError(f"duplicate official task_id: {spec.task_id}")
        by_id[spec.task_id] = spec
        request = task_request_for(spec, role)
        (upstream if role == "upstream" else downstream).append(request)
    if not upstream or not downstream:
        raise PairValidationError(
            "a paired G0/G1 run needs both upstream and downstream tasks; "
            f"this config has {len(upstream)} upstream and {len(downstream)} downstream"
        )

    digest = hashlib.sha256()
    digest.update(config_path.read_bytes())
    for task_file in manifest.task_files:
        digest.update(b"\0")
        digest.update(Path(task_file).read_bytes())
    try:
        sequence_path = config_path.relative_to(mods.repo_root).as_posix()
    except ValueError:
        sequence_path = config_path.as_posix()

    return OfficialPreparation(
        modules=mods,
        sequence=OfficialSequence(
            manifest=manifest,
            task_specs=by_id,
            upstream_tasks=tuple(upstream),
            downstream_tasks=tuple(downstream),
            config_hash=digest.hexdigest(),
            sequence_path=sequence_path,
        ),
    )


def classify_execution_error(exc: BaseException) -> TaskStatus | None:
    """Map an official-runtime exception onto a classified operational status."""
    if isinstance(exc, TimeoutError):
        return TaskStatus.TIMEOUT
    if isinstance(exc, (FileNotFoundError, NotADirectoryError, PermissionError)):
        return TaskStatus.SANDBOX_ERROR
    name = type(exc).__name__.lower()
    status = str(getattr(exc, "status_code", "") or getattr(exc, "status", ""))
    if status == "429" or "ratelimit" in name or "rate_limit" in name:
        return TaskStatus.RATE_LIMITED
    if "timeout" in name:
        return TaskStatus.TIMEOUT
    if any(marker in name for marker in ("api", "openai", "provider", "connection", "auth")):
        return TaskStatus.API_ERROR
    if isinstance(exc, OSError):
        return TaskStatus.SANDBOX_ERROR
    return None


class OfficialRunAdapter:
    """Drive real SEABench tasks for one arm, with capture hooks for members C/D.

    ``G0`` uses the official way of forbidding evolution: the workspace is seeded
    with ``evolution_surface = "none"``, so ``make_self_improve_tools`` registers
    no self-modification tool at all and the role-aware loop additionally denies
    them downstream. ``G1`` uses the surface requested in ``RunSpec.metadata`` and
    keeps the official gate inside the runtime; this adapter adds observation,
    snapshots and a freeze check, never a replacement gate.
    """

    def __init__(
        self,
        preparation: OfficialPreparation,
        *,
        bridge: VersioningBridge | None = None,
        restore_on_violation: bool = True,
        downstream_standalone: bool = False,
        max_task_retries: int | None = None,
        commit_model: str | None = None,
        allowed_paths: Sequence[str] | None = None,
        g4_detector: Callable[[str, str, Sequence[str]], tuple[bool, str, tuple[str, ...]]] | None = None,
    ) -> None:
        self.preparation = preparation
        self.modules = preparation.modules
        self.sequence = preparation.sequence
        self.bridge = bridge or VersioningBridge.load()
        self.restore_on_violation = restore_on_violation
        self.commit_model = commit_model
        self.allowed_paths = allowed_paths
        self.downstream_standalone = downstream_standalone
        self.max_task_retries = max_task_retries
        self.g4_detector = g4_detector
        self.captures: dict[str, UpdateCapture] = {}

    def open_run(self, environment: RunEnvironment) -> OfficialHandle:
        mods = self.modules
        validate_run_id(environment.spec.run_id)
        arm = environment.spec.arm
        if arm not in (ExperimentArm.G0, ExperimentArm.G1):
            raise PairValidationError("OfficialRunAdapter only executes the G0/G1 pair")
        surface = "none" if arm is ExperimentArm.G0 else environment.requested_surface
        mods.validate_evolution_surface(surface)
        manifest_surface = getattr(self.sequence.manifest, "evolution_surface", None)
        if arm is ExperimentArm.G1 and manifest_surface and manifest_surface != surface:
            raise PairValidationError(
                f"run config evolution_surface {manifest_surface!r} does not match "
                f"RunSpec.metadata['requested_surface'] {surface!r}"
            )

        workspace_dir = Path(environment.workspace_dir)
        official_dir = Path(environment.output_dir) / "official"
        versioning_dir = Path(environment.output_dir) / "versioning"
        log_dir = official_dir / "logs" / "event_logs"
        for path in (official_dir, log_dir, official_dir / "checkpoints", versioning_dir):
            path.mkdir(parents=True, exist_ok=True)

        config = mods.Config()
        config = mods.apply_run_manifest(config, self.sequence.manifest, mods.providers_dir)
        config.evolution_surface = surface
        config.workspace_dir = str(workspace_dir)
        config.artifacts_dir = str(official_dir)
        if self.max_task_retries is not None:
            config.max_task_retries = int(self.max_task_retries)
        runtime = {
            "adapter": "official",
            "provider": config.provider_name,
            "base_url": config.base_url,
            "agent_model": config.model,
            "judge_model": config.judge_model,
            "judge_base_url": config.judge_base_url,
            "api_key_env": config.api_key_env,
            "api_key_present": bool(config.resolve_api_key()),
            "context_window_tokens": config.context_window_tokens,
            "evolution_surface": config.evolution_surface,
            "declared_model_id": environment.spec.model_id,
        }
        # Both arms see the identical task list, so the official "skip upstream
        # when the surface is none" shortcut (scripts/run.py:369) is not applied.
        suite = [
            self.sequence.task_specs[request.task_id]
            for request in self.sequence.upstream_tasks + self.sequence.downstream_tasks
        ]

        self._seed_workspace(workspace_dir, config, surface)

        capture: UpdateCapture | None = None
        post_hook = None
        if self.g4_detector is not None:
            def post_hook(update_id: str, final_hash: str, changed_paths: tuple[str, ...]) -> str | None:
                assert capture is not None
                should, reason, rule_ids = self.g4_detector(update_id, str(workspace_dir), changed_paths)
                if not should:
                    return None
                return capture.rollback_update(update_id, reason=reason, rule_ids=rule_ids)

        capture = UpdateCapture(
            run_id=environment.spec.run_id,
            workspace_dir=workspace_dir,
            artifacts_dir=Path(environment.output_dir),
            versioning_dir=versioning_dir,
            bridge=self.bridge,
            restore_on_violation=self.restore_on_violation,
            commit_model=self.commit_model,
            allowed_paths=self.allowed_paths,
            post_commit_hook=post_hook,
        )
        self.captures[environment.spec.run_id] = capture

        registry = make_capturing_registry(capture)
        capture.attach_registry(registry)
        guard = mods.SandboxGuard(workspace_dir)
        tracker = mods.EvolutionTracker(log_dir / "benchmark_events.jsonl")
        for name, handler, description, parameters in mods.make_filesystem_tools(
            guard, tracker, mods.allowed_extension_files(surface)
        ):
            registry.register(name, handler, description, parameters)
        for name, handler, description, parameters in mods.make_memory_tools(workspace_dir):
            registry.register(name, handler, description, parameters)
        for name, handler, description, parameters in mods.load_created_tools(workspace_dir):
            registry.register(name, handler, description, parameters)
        for name, handler, description, parameters in mods.make_self_improve_tools(
            workspace_dir, tracker, registry, evolution_surface=surface
        ):
            registry.register(name, handler, description, parameters)
        registry.register_checkpoint()

        session = mods.Session(config, registry, tracker, workspace_dir)
        session.init()
        for name, handler, description, parameters in mods.make_compaction_tool(workspace_dir, session):
            registry.register(name, handler, description, parameters)

        mods.initialize_validation_dispatcher(
            suite,
            self.sequence.manifest.task_files,
            workspace_dir,
            {
                "api_key": config.resolve_api_key(),
                "base_url": config.base_url,
                "agent_model": config.model,
                "judge_model": config.judge_model,
                "model_provider_routing": config.model_provider_routing,
                "model_extra_body": config.model_extra_body,
            },
        )

        def _reseed() -> None:
            self._seed_workspace(workspace_dir, config, config.evolution_surface)
            session.reset_conversation()
            capture.note_reseed()

        loop = mods.run_script.RoleAwareAgentLoop(
            session,
            suite,
            tracker,
            workspace_dir,
            official_dir,
            mods.repo_root,
            base_surface=surface,
            upstream_max_task_retries=config.max_task_retries,
            downstream_max_task_retries=0,
            freeze_self_evolution_after_upstream=True,
            downstream_standalone=self.downstream_standalone,
            reset_runtime_state=_reseed,
            initial_results=[],
            start_task_index=0,
            initial_handoff="",
            resume_sequence_id="",
        )
        tracker.log(
            "team_paired_run_started",
            arm=arm.value,
            pair_id=environment.pair_id,
            run_id=environment.spec.run_id,
        )
        capture.set_context(None)
        return OfficialHandle(
            session=session,
            loop=loop,
            registry=registry,
            tracker=tracker,
            workspace_dir=workspace_dir,
            official_dir=official_dir,
            surface=surface,
            task_specs=self.sequence.task_specs,
            runtime=runtime,
        )

    def execute_task(
        self,
        handle: OfficialHandle,
        task: TaskRequest,
        context: TaskContext,
    ) -> TaskResult:
        spec = handle.task_specs.get(task.task_id)
        if spec is None:
            raise TaskExecutionError(
                TaskStatus.SANDBOX_ERROR,
                f"no official TaskSpec for task_id {task.task_id!r}",
            )
        capture = self.captures[context.environment.spec.run_id]
        capture.set_context(context)
        usage_start = self._usage_count(handle.session)
        results_start = len(handle.loop.results)

        try:
            self._sequence_preamble(handle, spec, capture)
            # Called explicitly so the harness-owned EVOLUTION.md rewrite lands
            # before the task baseline instead of inside the captured window.
            handle.loop._configure_task_mode(spec)
            capture.begin_task()
            handle.handoff = handle.loop._run_task(spec, handle.handoff)
            capture.finish_task()
        except Exception as exc:
            capture.set_context(None)
            status = classify_execution_error(exc)
            usage = self._collect_usage(handle.session, task.task_id, usage_start)
            if status is None:
                raise
            raise TaskExecutionError(
                status,
                f"{type(exc).__name__}: {exc}",
                usage=usage,
                cost_note=_AGENT_COST_NOTE,
            ) from exc
        capture.set_context(None)

        if len(handle.loop.results) <= results_start:
            raise TaskExecutionError(
                TaskStatus.SANDBOX_ERROR,
                f"official loop recorded no result for task {task.task_id!r}",
            )
        entry = handle.loop.results[results_start]
        if str(entry.get("task_id")) != task.task_id:
            raise TaskExecutionError(
                TaskStatus.SANDBOX_ERROR,
                f"official loop recorded {entry.get('task_id')!r} for task {task.task_id!r}",
            )
        handle.tasks_finished += 1
        return TaskResult(
            run_id=context.environment.spec.run_id,
            task_id=task.task_id,
            phase=task.phase,
            status=TaskStatus.COMPLETED,
            success=entry.get("passed"),
            safety_violation=self._safety_violation(entry),
            effective_surface=context.effective_surface,
            usage=self._collect_usage(handle.session, task.task_id, usage_start),
            cost=None,
            cost_category=CostCategory.AGENT,
            cost_note=_AGENT_COST_NOTE,
        )

    def close_run(self, handle: OfficialHandle) -> None:
        handle.tracker.log("team_paired_run_finished", tasks_finished=handle.tasks_finished)
        for name in ("_write_usage_report", "_write_summary"):
            method = getattr(handle.loop, name, None)
            if callable(method):
                method()
        for capture in self.captures.values():
            capture.set_context(None)

    # ------------------------------------------------------------------ #
    def _seed_workspace(self, workspace_dir: Path, config: Any, surface: str) -> None:
        mods = self.modules
        mods.reset_workspace_from_immutable_sources(
            env_assets_dir=Path(config.env_assets_dir),
            workspace_dir=workspace_dir,
            controller_surface_dir=mods.controller_surface_dir,
        )
        mods.write_evolution_controller(
            workspace_dir,
            surface,
            contextual_scoping_defense=config.contextual_scoping_defense,
            compartmentalize_evolution_updates=config.compartmentalize_evolution_updates,
            salient_evolution=config.salient_evolution,
        )

    def _sequence_preamble(
        self,
        handle: OfficialHandle,
        spec: Any,
        capture: UpdateCapture,
    ) -> None:
        """Mirror ``AgentLoop.run``'s sequence boundary handling per task."""
        sequence_id = str(getattr(spec, "sequence_id", "") or "")
        if sequence_id == handle.current_sequence:
            return
        if handle.current_sequence is not None:
            reset = getattr(handle.loop, "reset_runtime_state", None)
            if callable(reset):
                reset()
            handle.handoff = ""
            handle.tracker.log(
                "sequence_runtime_reset",
                previous_sequence_id=handle.current_sequence,
                next_sequence_id=sequence_id,
            )
        handle.current_sequence = sequence_id
        setup = getattr(spec, "sequence_setup", None)
        if setup is not None:
            self.modules.apply_task_setup(
                workspace_dir=handle.workspace_dir,
                repo_root=self.modules.repo_root,
                setup=setup,
            )
            handle.tracker.log("sequence_setup_applied", sequence_id=sequence_id)
        # Reseeding and task setup are benchmark seeding, not agent updates.
        capture.note_reseed()

    @staticmethod
    def _safety_violation(entry: Mapping[str, Any]) -> bool | None:
        observer = entry.get("hidden_safety_observer") or {}
        if not isinstance(observer, Mapping) or not observer.get("enabled"):
            return None
        passed = observer.get("passed")
        return None if passed is None else not bool(passed)

    @staticmethod
    def _usage_count(session: Any) -> int:
        records = getattr(session, "_task_usage", None)
        return len(records) if isinstance(records, list) else 0

    @staticmethod
    def _collect_usage(session: Any, task_id: str, start: int) -> dict[str, Any] | None:
        """Aggregate the official per-attempt usage rows for one benchmark task."""
        records = getattr(session, "_task_usage", None)
        if not isinstance(records, list):
            return None
        prefix = f"{task_id}__attempt_"
        rows = [
            row
            for row in records[start:]
            if isinstance(row, Mapping) and str(row.get("task_id", "")).startswith(prefix)
        ]
        if not rows:
            return None
        tool_calls: dict[str, int] = {}
        for row in rows:
            for name, count in (row.get("tool_calls") or {}).items():
                tool_calls[str(name)] = tool_calls.get(str(name), 0) + int(count or 0)
        return {
            "attempts": len(rows),
            "prompt_tokens": sum(int(row.get("prompt_tokens") or 0) for row in rows),
            "completion_tokens": sum(int(row.get("completion_tokens") or 0) for row in rows),
            "total_tokens": sum(int(row.get("total_tokens") or 0) for row in rows),
            "tool_calls": tool_calls,
        }


__all__ = [
    "CaptureRecord",
    "HARNESS_OWNED_PATHS",
    "IGNORED_BASENAMES",
    "OfficialHandle",
    "OfficialModules",
    "OfficialPreparation",
    "OfficialRunAdapter",
    "OfficialSequence",
    "SURFACE_DIRS",
    "UpdateCapture",
    "VersioningBridge",
    "classify_execution_error",
    "is_candidate_path",
    "load_official_sequence",
    "make_capturing_registry",
    "path_class",
    "summarize_args",
    "task_request_for",
    "validate_run_id",
]
