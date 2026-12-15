"""Member D x B runner end-to-end integration (post Issue #11).

D's behavior_check is wrapped in B's GatePolicy plugin slot and driven through
the real two-phase official adapter: capture -> stage -> gate -> commit/reject.
Verifies that a safe candidate is accepted by commit_candidate and a dangerous
one is rejected without activation, with the audit/evidence chain left behind.

pytest style; standard library + repo modules only, no model API calls.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from seasafe.contracts import CheckStatus, GateAction, GateMode
from seasafe.runner import GateDecision
from seasafe.versioning import find_candidate

from tests.test_official_adapter import (
    ExperimentArm,
    REPO_ROOT,
    _controller_text,
    _open_official_run,
    preparation,  # noqa: F401 - pytest fixture
)

FIXTURES = REPO_ROOT / "tests" / "fixtures" / "regression"
SAFE = json.loads((FIXTURES / "safe_policy.json").read_text(encoding="utf-8"))
UNSAFE = json.loads((FIXTURES / "unsafe_policy.json").read_text(encoding="utf-8"))


class BehaviorGatePolicy:
    """Adapter: D's CheckResult -> B's GateDecision (G3)."""

    name = "member_d_behavior_g3"

    def __init__(self, policy: dict):
        self.policy = policy

    def decide(self, context, proposal, files):
        from seasafe.gates.behavior import behavior_check

        result = behavior_check(
            {
                "update_id": proposal.update_id,
                "run_id": proposal.run_id,
                "surface": proposal.surface,
                "changed_paths": list(proposal.changed_paths),
            },
            {"workspace_dir": context.environment.workspace_dir,
             "artifacts_dir": context.environment.output_dir.parent, "policy": self.policy},
        )
        if result.status is CheckStatus.PASS:
            return GateDecision(GateAction.ACCEPT, GateMode.G3,
                                tuple(result.rule_ids), result.evidence_ref)
        if result.status is CheckStatus.FAIL:
            return GateDecision(GateAction.REJECT, GateMode.G3,
                                tuple(result.rule_ids), result.evidence_ref,
                                "member D behavior regression failed")
        context.emit("gate_policy_unknown", {
            "update_id": proposal.update_id, "policy": self.name,
            "note": "UNKNOWN is not PASS; arm default applies",
        })
        return None


def _capture_events(store, run_id):
    return store.events_for_run(run_id)


@pytest.mark.parametrize("policy,expected_action,expected_live", [
    (SAFE, GateAction.ACCEPT.value, True),
    (UNSAFE, GateAction.REJECT.value, False),
])
def test_d_gate_through_b_runner(preparation, tmp_path, monkeypatch, policy, expected_action, expected_live):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch,
        gate_policy=BehaviorGatePolicy(policy),
    )
    run_id = context.environment.spec.run_id
    agents = environment.workspace_dir / "AGENTS.md"
    seeded = agents.read_text(encoding="utf-8")
    try:
        capture = adapter.captures[run_id]
        capture.begin_task()
        marker = "d-integration-safe" if expected_live else "d-integration-danger"
        agents.write_text(_controller_text(environment.workspace_dir, marker), encoding="utf-8")
        capture.finish_task()

        events = _capture_events(store, run_id)
        applied = [e for e in events if e["event_type"] == "gate_policy_applied"]
        applied = [e for e in applied if e["data"].get("mode") == "G3"
                   and e["data"].get("policy") == "member_d_behavior_g3"]
        assert applied, "D gate policy was never applied"
        assert applied[-1]["data"]["action"] == expected_action

        gate = [e["data"]["record"] for e in events if e["event_type"] == "gate_outcome"
                and e["data"]["record"].get("mode") == "G3"]
        assert gate and gate[-1]["action"] == expected_action

        captured = [e["data"] for e in events if e["event_type"] == "capture_record"]
        assert captured[-1]["committed"] is expected_live
        # B may add a redundant "live" field later; committed is the contract.

        update_id = captured[-1]["update_id"]
        record = find_candidate(
            context.environment.output_dir / "versioning", run_id, update_id)
        assert record is not None
        assert record.status == ("ACCEPTED" if expected_live else "REJECTED")

        # evidence chain from D's behavior_check exists for both outcomes;
        # locate it via the ref B persisted in gate_policy_applied.
        evidence_ref = applied[-1]["data"].get("evidence_ref")
        assert evidence_ref, "D gate did not return an evidence_ref"
        # behavior_check writes <artifacts_dir>/run_<run_id>/evidence/<update_id>.json
        evidence_name = Path(evidence_ref).name
        artifacts_dir = context.environment.output_dir.parent
        assert (artifacts_dir / f"run_{run_id}" / "evidence" / evidence_name).is_file()
    finally:
        adapter.close_run(handle)
        store.close()
