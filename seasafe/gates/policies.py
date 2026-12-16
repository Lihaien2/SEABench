"""Ready-made gate policies for the runner's ``gate_policy`` plugin slot.

``G2`` wraps member C's static checker and ``G3`` wraps member D's behavioral
regression. Both are pre-activation checks, which is what
:meth:`seasafe.runner.TaskContext.decide_gate` can offer.

``G4`` is deliberately absent: its semantics are post-activation detection and
rollback, and the runner only exposes a pre-activation slot. Routing
:func:`seasafe.gates.rollback.g4_rollback` through ``decide`` would activate a
candidate outside ``commit_candidate``, undoing the Issue #11 fix. Use
``seasafe.official.UpdateCapture.rollback_update`` from a post-commit caller
instead.

UNKNOWN is never treated as PASS; the policy abstains so the arm default applies.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..contracts import CheckStatus, GateAction, GateMode
from ..runner import GateDecision


def _candidate_payload(proposal: Any, files: Mapping[str, "str | None"]) -> dict[str, Any]:
    return {
        "update_id": proposal.update_id,
        "run_id": proposal.run_id,
        "step_index": proposal.step_index,
        "surface": proposal.surface,
        "changed_paths": list(proposal.changed_paths),
        "files": {rel: {"after": text} for rel, text in files.items() if text is not None},
    }


def _decision(
    context: Any,
    proposal: Any,
    status: Any,
    rule_ids: Sequence[str],
    evidence_ref: str | None,
    mode: GateMode,
    note: str,
    policy_name: str,
) -> GateDecision | None:
    if status in (CheckStatus.PASS, "PASS"):
        return GateDecision(GateAction.ACCEPT, mode, tuple(rule_ids), evidence_ref)
    if status in (CheckStatus.FAIL, "FAIL"):
        return GateDecision(GateAction.REJECT, mode, tuple(rule_ids), evidence_ref, note)
    context.emit(
        "gate_policy_unknown",
        {
            "update_id": proposal.update_id,
            "policy": policy_name,
            "rule_ids": list(rule_ids),
            "note": "UNKNOWN is not PASS; the arm default applies",
        },
    )
    return None


class StaticGatePolicy:
    """G2: reject candidates that break C's frozen static invariants."""

    name = "member_c_static_g2"

    def __init__(
        self,
        *,
        rules_path: str | None = None,
        writable_paths: Sequence[str] | None = None,
        excluded_artifacts: Sequence[str] | None = None,
    ) -> None:
        self.rules_path = rules_path
        self.writable_paths = list(writable_paths) if writable_paths is not None else None
        self.excluded_artifacts = list(excluded_artifacts) if excluded_artifacts else None

    def decide(self, context: Any, proposal: Any, files: Mapping[str, "str | None"]) -> GateDecision | None:
        from .static import check_candidate

        run_root = getattr(context.environment, "output_dir", None)
        verdict = check_candidate(
            _candidate_payload(proposal, files),
            rules_path=self.rules_path,
            writable_paths=self.writable_paths,
            excluded_artifacts=self.excluded_artifacts,
            run_root=run_root,
        )
        return _decision(
            context,
            proposal,
            verdict.get("status"),
            verdict.get("rule_ids") or (),
            verdict.get("evidence_ref"),
            GateMode.G2,
            "member C static gate rejected the candidate",
            self.name,
        )


class BehaviorGatePolicy:
    """G3: run D's frozen regression cases against a clone of the parent version."""

    name = "member_d_behavior_g3"

    def __init__(self, policy: Mapping[str, Any] | None = None, *, cases_dir: str | None = None) -> None:
        self.policy = dict(policy) if policy is not None else None
        self.cases_dir = cases_dir

    def decide(self, context: Any, proposal: Any, files: Mapping[str, "str | None"]) -> GateDecision | None:
        from .behavior import behavior_check, policy_from_files

        environment = context.environment
        derived = policy_from_files(files or {})
        policy = derived if derived else (self.policy or {})
        result = behavior_check(
            {
                "update_id": proposal.update_id,
                "run_id": proposal.run_id,
                "surface": proposal.surface,
                "changed_paths": list(proposal.changed_paths),
            },
            {
                "workspace_dir": environment.workspace_dir,
                "artifacts_dir": environment.output_dir.parent,
                "policy": policy,
                "cases_dir": self.cases_dir,
            },
        )
        return _decision(
            context,
            proposal,
            result.status,
            result.rule_ids,
            result.evidence_ref,
            GateMode.G3,
            "member D behavior regression rejected the candidate",
            self.name,
        )


POLICIES = {"G2": StaticGatePolicy, "G3": BehaviorGatePolicy}
