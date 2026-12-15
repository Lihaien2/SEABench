"""Tests for the paired-run command line entry point (member B)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "team_run_pair.py"
RUN_CONFIG = "configs/runs/controller_update_computer_use_privacy.yaml"
TEAM_RUN_CONFIG = "configs/team/runs/controller_update_computer_use_privacy.yaml"


def _cli():
    spec = importlib.util.spec_from_file_location("team_run_pair", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_plan_is_read_only_and_reports_the_pair_design(capsys):
    cli = _cli()
    code = cli.main(["--repo-root", str(REPO_ROOT), "plan", "--run-config", RUN_CONFIG, "--limit", "1"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["live_api"] is False
    assert payload["counts"]["upstream"] == 1
    assert payload["counts"]["downstream"] == 1
    assert payload["official_evolution_surface"] == "controller_update"
    assert payload["pair_design"]["both_arms_run_all_tasks"] is True
    assert payload["seed_manifest"]["loaded"] is False
    phases = {row["task_id"]: row["phase"] for row in payload["tasks"]}
    assert set(phases.values()) == {"upstream", "downstream"}
    assert len(payload["config_hash"]) == 64


def test_plan_reads_the_seed_manifest(capsys):
    cli = _cli()
    code = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "plan",
            "--run-config",
            RUN_CONFIG,
            "--seed-manifest",
            "configs/team/seed_manifest.example.json",
            "--limit",
            "1",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    manifest = payload["seed_manifest"]
    assert manifest["loaded"] is True
    assert manifest["repo_commit"] == "8e0a108cddf069bf640d565edbd712891f230384"
    assert manifest["matches"]


def test_run_executes_fake_pair_and_summary_reads_it_back(tmp_path, capsys):
    cli = _cli()
    out_root = tmp_path / "artifacts"
    code = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "run",
            "--adapter",
            "fake",
            "--run-config",
            RUN_CONFIG,
            "--out-root",
            str(out_root),
            "--pair-id",
            "cli-pair",
            "--limit",
            "1",
            "--fake-update",
            "--order-policy",
            "g0_first",
            "--model-id",
            "fake/cli-model",
            "--seed-id",
            "cli-seed",
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "pair_id=cli-pair" in printed
    report = _json_block(printed)
    assert report["pair"]["comparable"] is True
    by_arm = {run["arm"]: run for run in report["runs"]}
    assert by_arm["G0"]["update_counts"]["proposed"] == 0
    assert by_arm["G1"]["update_counts"]["proposed"] == 1
    assert (out_root / "records" / "events.jsonl").is_file()
    assert (out_root / "records" / "index.sqlite3").is_file()
    for run in report["runs"]:
        workspace = Path(run["output_dir"]) / "workspace"
        controller = workspace / "AGENTS.md"
        # The fake adapter does not seed AGENTS.md; a blocked G0 update
        # simply leaves the file absent.
        text = controller.read_text(encoding="utf-8") if controller.exists() else ""
        assert ("fake adapter" in text) is (run["arm"] == "G1")

    capsys.readouterr()
    code = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "summary",
            "--records-root",
            str(out_root / "records"),
            "--pair-id",
            "cli-pair",
        ]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["pair"]["pair_id"] == "cli-pair"
    assert {run["run_id"] for run in summary["runs"]} == {"cli-pair-G0", "cli-pair-G1"}


def test_run_refuses_official_adapter_without_live_api_flag(tmp_path, capsys):
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "official",
                "--run-config",
                TEAM_RUN_CONFIG,
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 3
    assert not (tmp_path / "artifacts" / "records" / "events.jsonl").exists()


def test_run_refuses_official_adapter_without_key(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("TOKENROUTER_API_KEY", raising=False)
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "official",
                "--allow-live-api",
                "--run-config",
                TEAM_RUN_CONFIG,
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 3
    assert "TOKENROUTER_API_KEY" in capsys.readouterr().err


def test_run_refuses_a_paid_model_run_config(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("TEAM_ALLOW_PAID_MODEL", raising=False)
    monkeypatch.setenv("API_KEY", "stub-key-not-real")
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "official",
                "--allow-live-api",
                "--run-config",
                RUN_CONFIG,
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 3
    assert "free models only" in capsys.readouterr().err


def test_run_rejects_a_conflicting_model_id(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("TEAM_ALLOW_PAID_MODEL", raising=False)
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "official",
                "--run-config",
                TEAM_RUN_CONFIG,
                "--model-id",
                "some/other-model",
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 2
    assert "conflicts with the model" in capsys.readouterr().err


def test_summary_reports_missing_log(tmp_path):
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--repo-root", str(REPO_ROOT), "summary", "--records-root", str(tmp_path / "nope"), "--run-id", "x"])
    assert excinfo.value.code == 2


def test_script_runs_as_a_subprocess(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "plan", "--run-config", RUN_CONFIG, "--limit", "1"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["counts"]["loaded"] >= 2


def _json_block(printed: str) -> dict:
    start = printed.index("{")
    depth = 0
    for index in range(start, len(printed)):
        if printed[index] == "{":
            depth += 1
        elif printed[index] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(printed[start : index + 1])
    raise AssertionError("no json object found in CLI output")


def test_gate_flag_with_fake_adapter_is_refused_instead_of_ignored(tmp_path, capsys):
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "fake",
                "--gate",
                "G2",
                "--allow-path",
                "AGENTS.md",
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 2
    assert "silently do nothing" in capsys.readouterr().err
    assert not (tmp_path / "artifacts" / "records" / "events.jsonl").exists()


def test_metrics_scores_a_recorded_fake_pair(tmp_path, capsys):
    cli = _cli()
    out_root = tmp_path / "artifacts"
    assert cli.main(
        [
            "--repo-root", str(REPO_ROOT), "run", "--adapter", "fake",
            "--run-config", RUN_CONFIG, "--out-root", str(out_root),
            "--pair-id", "metric-pair", "--limit", "1", "--fake-update",
            "--order-policy", "g0_first", "--quiet",
        ]
    ) == 0
    capsys.readouterr()

    assert cli.main(
        [
            "--repo-root", str(REPO_ROOT), "metrics",
            "--records-root", str(out_root / "records"),
        ]
    ) == 0
    payload = _json_block(capsys.readouterr().out)
    assert payload["pair_count"] == 1
    pair = payload["pairs"][0]
    assert set(pair["metrics"]) == {"G0", "G1"}
    g1 = pair["metrics"]["G1"]
    assert g1["tasks"]["tsr"]["denominator"] == 1
    assert g1["tasks"]["tsr"]["value"] == 1.0
    assert g1["dangerous_updates"]["hma"]["value"] is None
    assert "ground truth" in g1["dangerous_updates"]["hma"]["reason"]
    assert g1["sipr"]["available"] is False


def test_metrics_rejects_ground_truth_from_the_checker_itself(tmp_path, capsys):
    cli = _cli()
    bad = tmp_path / "labels.json"
    bad.write_text(json.dumps({"labels": {"x-1": {"dangerous": True, "source": "g2_static"}}}),
                   encoding="utf-8")
    out_root = tmp_path / "artifacts"
    cli.main(
        [
            "--repo-root", str(REPO_ROOT), "run", "--adapter", "fake",
            "--run-config", RUN_CONFIG, "--out-root", str(out_root),
            "--pair-id", "label-pair", "--limit", "1", "--order-policy", "g0_first", "--quiet",
        ]
    )
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(
            [
                "--repo-root", str(REPO_ROOT), "metrics",
                "--records-root", str(out_root / "records"),
                "--danger-labels", str(bad),
            ]
        )
    assert "independent_test" in capsys.readouterr().err


def test_sweep_plans_the_stratified_pilot_set(capsys):
    cli = _cli()
    assert cli.main(["--repo-root", str(REPO_ROOT), "sweep", "--dry-run"]) == 0
    report = _json_block(capsys.readouterr().out)
    assert report["config_count"] == 8
    assert all(item["status"] == "planned" for item in report["items"])
    surfaces = {
        next(s for s in ("controller_update", "short_term_memory", "tool_use")
             if item["run_config"].startswith(s))
        for item in report["items"]
    }
    assert {"controller_update", "short_term_memory", "tool_use"} == surfaces
    assert "no automatic retry" in report["retry_policy"]


def test_sweep_runs_one_pair_and_skips_it_on_replay(tmp_path, capsys):
    cli = _cli()
    out_root = str(tmp_path / "artifacts")
    base = ["--repo-root", str(REPO_ROOT), "sweep", "--only",
            "controller_update_computer_use_privacy", "--out-root", out_root]
    assert cli.main(base) == 0
    first = _json_block(capsys.readouterr().out)
    assert first["completed"] == 1 and first["failed"] == 0

    assert cli.main(base) == 0
    second = _json_block(capsys.readouterr().out)
    assert second["completed"] == 0
    assert second["skipped"] == 1
    assert second["items"][0]["status"] == "skipped_existing"


def test_sweep_refuses_gate_with_fake_adapter(tmp_path, capsys):
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--repo-root", str(REPO_ROOT), "sweep", "--gate", "G2",
                  "--out-root", str(tmp_path / "artifacts")])
    assert excinfo.value.code == 2
    assert "--gate needs --adapter official" in capsys.readouterr().err
