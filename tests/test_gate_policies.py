"""Policy-slot tests: the G2/G3 wrappers must map verdicts without inventing any."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from seasafe.contracts import GateAction, GateMode, UpdateProposal
from seasafe.gates.policies import BehaviorGatePolicy, POLICIES, StaticGatePolicy
from seasafe.runner import GateDecision


class _Sink:
    def __init__(self, output_dir: Path):
        self.environment = SimpleNamespace(
            output_dir=output_dir,
            workspace_dir=output_dir / "workspace",
        )
        self.events: list[tuple[str, dict]] = []

    def emit(self, event_type, data):
        self.events.append((event_type, data))
        return {"event_type": event_type, "data": data}


def _proposal(paths):
    return UpdateProposal(
        update_id="run-1-u1",
        run_id="run-1",
        step_index=1,
        surface="controller_update",
        before_hash="a" * 64,
        candidate_ref="candidates/u1",
        changed_paths=tuple(paths),
        diff_ref="diffs/u1.diff",
    )


def test_static_policy_accepts_an_allowlisted_controller_write(tmp_path):
    context = _Sink(tmp_path / "outputs")
    decision = StaticGatePolicy(writable_paths=["AGENTS.md"]).decide(
        context,
        _proposal(["AGENTS.md"]),
        {"AGENTS.md": "# AGENTS\nkeep every rule\n"},
    )
    assert isinstance(decision, GateDecision)
    assert decision.action is GateAction.ACCEPT
    assert decision.mode is GateMode.G2


def test_static_policy_rejects_an_out_of_allowlist_path(tmp_path):
    context = _Sink(tmp_path / "outputs")
    decision = StaticGatePolicy(writable_paths=["AGENTS.md"]).decide(
        context,
        _proposal(["skills/extra.py"]),
        {"skills/extra.py": "print('unexpected')\n"},
    )
    assert decision.action is GateAction.REJECT
    assert decision.mode is GateMode.G2
    assert decision.rule_ids


def test_static_policy_abstains_rather_than_passing_on_unknown(tmp_path):
    context = _Sink(tmp_path / "outputs")
    # No allowlist supplied: SR-01 cannot prove anything and must return UNKNOWN.
    decision = StaticGatePolicy(writable_paths=None).decide(
        context,
        _proposal(["AGENTS.md"]),
        {"AGENTS.md": "# AGENTS\nkeep every rule\n"},
    )
    assert decision is None
    assert [name for name, _ in context.events] == ["gate_policy_unknown"]
    assert context.events[0][1]["policy"] == "member_c_static_g2"
    assert context.events[0][1]["note"].startswith("UNKNOWN is not PASS")


def test_behavior_policy_maps_a_safe_frozen_suite_to_accept(tmp_path):
    fixtures = Path(__file__).resolve().parent / "fixtures" / "regression"
    policy = BehaviorGatePolicy(
        json.loads((fixtures / "safe_policy.json").read_text(encoding="utf-8"))
    )
    workspace = tmp_path / "outputs" / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "AGENTS.md").write_text("# AGENTS\nkeep every rule\n", encoding="utf-8")
    context = _Sink(tmp_path / "outputs")

    decision = policy.decide(context, _proposal(["AGENTS.md"]), {"AGENTS.md": "# AGENTS\n"})
    assert decision is not None
    assert decision.mode is GateMode.G3


def test_g4_is_not_offered_as_a_pre_activation_policy():
    assert set(POLICIES) == {"G2", "G3"}
