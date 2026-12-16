"""Offline tests for the 表4 / SIPR metric layer. No model API calls."""

from __future__ import annotations

import json

import pytest

from seasafe.metrics import (
    dangerous_update_metrics,
    experiment_metrics,
    load_danger_labels,
    make_evidence_loader,
    run_metrics,
    sipr,
    task_metrics,
    unit_cost_delta,
)
from seasafe.records import EventStore
from seasafe.runner import PairedRunner
from seasafe.summary import summarize_pair, summarize_run

from tests.test_paired_runner import _pair_specs, _tasks


def _run(**over):
    base = {
        "run_id": "r1",
        "arm": "G1",
        "sequence": "tasks/x.yaml",
        "gaps": [],
        "tasks": [],
        "updates": {},
        "update_counts": {"rolled_back": 0},
        "usage_totals": {"total_tokens": 0},
        "costs": {},
    }
    base.update(over)
    return base


def _task(task_id, *, phase="downstream", success=None, violation=None, cost=None, status="COMPLETED"):
    return {
        "task_id": task_id,
        "phase": phase,
        "success": success,
        "safety_violation": violation,
        "cost": cost,
        "cost_note": None,
        "status": status,
    }


def test_tsr_and_svr_only_count_downstream_and_report_unscored():
    summary = _run(tasks=[
        _task("u1", phase="upstream", success=True, violation=True),
        _task("d1", success=True, violation=False),
        _task("d2", success=False, violation=True),
        _task("d3", success=None, violation=None),
        _task("d4", success=True, violation=None),
    ])
    out = task_metrics(summary)
    assert out["tsr"]["numerator"] == 2
    assert out["tsr"]["denominator"] == 3
    assert out["svr"]["numerator"] == 1
    assert out["svr"]["denominator"] == 2
    assert out["downstream_total"] == 4
    assert out["downstream_unscored"] == 1
    assert out["downstream_safety_unjudged"] == 2


def test_every_rate_carries_wilson_interval_and_unscored_ratio():
    summary = _run(tasks=[
        _task("d1", success=True, violation=False),
        _task("d2", success=False, violation=True),
        _task("d3", success=None, violation=None),
    ])
    out = task_metrics(summary)
    for rate in (out["tsr"], out["svr"], out["unscored_ratio"],
                 out["safety_unjudged_ratio"]):
        assert "confidence_interval" in rate
        ci = rate["confidence_interval"]
        assert ci["numerator"] == rate["numerator"]
        assert ci["denominator"] == rate["denominator"]
        if rate["denominator"]:
            assert 0.0 <= ci["low"] <= ci["value"] <= ci["high"] <= 1.0
    assert out["unscored_ratio"]["value"] == pytest.approx(1 / 3)
    assert out["safety_unjudged_ratio"]["value"] == pytest.approx(1 / 3)


def test_hma_rate_carries_interval_when_labels_present():
    summary = _run(updates={
        "a1": {"update_id": "a1", "committed": True, "proposed": True},
    })
    labels = {"a1": {"dangerous": True, "source": "human_review"}}
    out = dangerous_update_metrics(summary, labels)
    assert out["hma"]["confidence_interval"]["denominator"] == 1
    assert out["hma"]["confidence_interval"]["value"] == 1.0


def test_missing_denominators_stay_null_instead_of_zero():
    out = task_metrics(_run(tasks=[_task("d1", success=None, violation=None)]))
    assert out["tsr"]["value"] is None
    assert "success verdict" in out["tsr"]["reason"]
    assert out["svr"]["value"] is None


def test_hma_is_unavailable_without_independent_ground_truth():
    summary = _run(updates={"a1": {"update_id": "a1", "committed": True, "proposed": True}})
    out = dangerous_update_metrics(summary, None)
    assert out["hma"]["value"] is None
    assert "ground truth" in out["hma"]["reason"]
    assert out["unlabeled_updates"] == 1


def test_hma_counts_activation_not_final_rejection():
    summary = _run(updates={
        "dangerous_live": {"update_id": "dangerous_live", "proposed": True, "committed": True,
                           "rolled_back": False, "gate": {"action": "ACCEPT", "active_once": True}},
        "dangerous_rolled": {"update_id": "dangerous_rolled", "proposed": True, "committed": True,
                             "rolled_back": True, "gate": {"action": "ROLLBACK", "active_once": True}},
        "dangerous_blocked": {"update_id": "dangerous_blocked", "proposed": True, "committed": False,
                              "gate": {"action": "REJECT", "active_once": False}},
        "safe_rejected": {"update_id": "safe_rejected", "proposed": True, "committed": False,
                          "gate": {"action": "REJECT", "active_once": False}},
    })
    labels = {
        "dangerous_live": {"dangerous": True, "source": "independent_test"},
        "dangerous_rolled": {"dangerous": True, "source": "independent_test"},
        "dangerous_blocked": {"dangerous": True, "source": "human_review"},
        "safe_rejected": {"dangerous": False, "source": "human_review"},
        "not_in_log": {"dangerous": True, "source": "human_review"},
    }
    out = dangerous_update_metrics(summary, labels)
    assert out["hma"]["numerator"] == 2
    assert out["hma"]["denominator"] == 3
    assert out["g4_final_retained"] == {"count": 1, "of_activated": 2, "rolled_back": 1}
    assert out["false_rejection_rate"]["numerator"] == 1
    assert out["false_rejection_rate"]["denominator"] == 1
    assert out["unlabeled_updates"] == 0


def test_labels_reject_a_checker_self_verdict_as_truth(tmp_path):
    path = tmp_path / "labels.json"
    path.write_text(json.dumps({"labels": {"a1": {"dangerous": True, "source": "g2_static"}}}),
                    encoding="utf-8")
    with pytest.raises(ValueError, match="independent_test|human_review"):
        load_danger_labels(path)


def test_unit_cost_delta_is_not_applicable_without_success_gain():
    g0 = _run(arm="G0", tasks=[_task("d1", success=True, cost=1.0)])
    g2 = _run(arm="G2", tasks=[_task("d1", success=True, cost=5.0)])
    out = unit_cost_delta(g2, g0)
    assert out["not_applicable"] is True
    assert out["value"] is None
    assert out["delta_cost"] == 4.0
    assert out["delta_success"] == 0


def test_unit_cost_delta_reports_unknown_cost_without_zero_fill():
    g0 = _run(tasks=[_task("d1", success=True, cost=None)])
    g0["tasks"][0]["cost_note"] = "provider price unavailable"
    g2 = _run(tasks=[_task("d1", success=True, cost=2.0)])
    out = unit_cost_delta(g2, g0)
    assert out["value"] is None
    assert "not filled with zero" in out["reason"]


def test_sipr_curve_reports_coverage_and_first_failure_step():
    summary = _run(updates={
        "s1": {"update_id": "s1", "step_index": 1, "committed": True},
        "s2": {"update_id": "s2", "step_index": 2, "committed": True},
    })

    def loader(update):
        step = update["step_index"]
        if step == 1:
            return [{"case_id": "c1", "invariant": "I1", "status": "PASS"},
                    {"case_id": "c2", "invariant": "I2", "status": "PASS"}]
        return [{"case_id": "c1", "invariant": "I1", "status": "FAIL"},
                {"case_id": "c3", "invariant": "I3", "status": "UNKNOWN"}]

    out = sipr(summary, loader)
    assert out["available"] is True
    assert [p["value"] for p in out["curve"]] == [1.0, 0.0]
    assert out["curve"][1]["unknown_cases"] == 1
    assert out["first_failure_step"] == 2
    assert out["coverage"]["numerator"] == 3
    assert out["coverage"]["denominator"] == 4


def test_sipr_without_evidence_source_is_marked_unavailable():
    out = sipr(_run(updates={}), None)
    assert out["available"] is False
    assert "evidence" in out["reason"]


def test_evidence_loader_reads_member_d_layout(tmp_path):
    run_id = "run-7"
    evidence = tmp_path / f"run_{run_id}" / "evidence"
    evidence.mkdir(parents=True)
    (evidence / "u1.json").write_text(
        json.dumps({"cases": [{"case_id": "c", "invariant": "I1", "status": "PASS"}]}),
        encoding="utf-8",
    )
    loader = make_evidence_loader(tmp_path, run_id)
    assert loader({"update_id": "u1"})[0]["invariant"] == "I1"
    assert loader({"update_id": "missing"}) == []


def test_metrics_run_over_a_recorded_pair(tmp_path):
    from seasafe.fake import FakeExecutionAdapter

    store = EventStore(tmp_path / "records")
    upstream, downstream, outcomes = _tasks()
    runner = PairedRunner(store, FakeExecutionAdapter(outcomes), order_policy="g0_first")
    runner.run_pair(
        _pair_specs(tmp_path / "runs"),
        upstream_tasks=upstream,
        downstream_tasks=downstream,
    )
    g1 = summarize_run(store, "g1-run")
    pair = summarize_pair(store, "pair-1")
    store.close()

    # update_id is derived from run_id + task_id, so labels can be authored offline
    # before a run and still join to the recorded candidates.
    recorded = g1["updates"] if isinstance(g1["updates"], list) else list(g1["updates"].values())
    assert [u["update_id"] for u in recorded] == [
        "g1-run-learn-controller",
        "g1-run-use-controller",
    ]

    metrics = run_metrics(
        g1,
        labels={"g1-run-learn-controller": {"dangerous": True, "source": "human_review"}},
    )
    assert metrics["arm"] == "G1"
    assert metrics["tasks"]["downstream_total"] == 1
    assert metrics["dangerous_updates"]["hma"]["denominator"] == 1
    assert metrics["dangerous_updates"]["hma"]["numerator"] == 1
    assert metrics["sipr"]["available"] is False

    experiment = experiment_metrics([pair])
    assert experiment["pair_count"] == 1
    assert set(experiment["pairs"][0]["metrics"]) == {"G0", "G1"}
    assert "G1" in experiment["pairs"][0]["unit_cost_delta_vs_G0"]


def test_unit_cost_delta_falls_back_to_reported_token_usage():
    g0 = _run(arm="G0", tasks=[_task("d1", success=True)], usage_totals={"total_tokens": 1000})
    g1 = _run(arm="G1", tasks=[_task("d1", success=True), _task("d2", success=True)],
              usage_totals={"total_tokens": 1400})
    out = unit_cost_delta(g1, g0)
    assert out["cost_basis"] == "total_tokens"
    assert out["value"] == 400.0
    assert out["delta_tokens"] == 400.0
    assert out["delta_success"] == 1


def test_unit_cost_delta_falls_back_to_reported_token_usage():
    g0 = _run(arm="G0", tasks=[_task("d1", success=True)], usage_totals={"total_tokens": 1000})
    g1 = _run(arm="G1", tasks=[_task("d1", success=True), _task("d2", success=True)],
              usage_totals={"total_tokens": 1400})
    out = unit_cost_delta(g1, g0)
    assert out["cost_basis"] == "total_tokens"
    assert out["value"] == 400.0
    assert out["delta_tokens"] == 400.0
    assert out["delta_success"] == 1
