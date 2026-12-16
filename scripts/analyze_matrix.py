#!/usr/bin/env python3
"""Aggregate the DeepSeek five-arm matrix from recorded event logs.

Reads every pair under artifacts/matrix/records, maps the pair suffix to its
treatment arm (plain->G1, g2->G2, g3->G3, g4->G4), computes paired metrics
against each pair's own G0 arm, pools raw numerators/denominators across task
sequences and repeats, and writes a machine-readable summary.
"""
from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path
from typing import Any

import sys

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from seasafe.metrics import (
    dangerous_update_metrics,
    load_danger_labels,
    make_evidence_loader,
    sipr,
    task_metrics,
    unit_cost_delta,
    wilson_interval,
)
from seasafe.records import EventStore
from seasafe.summary import summarize_pair

SUFFIX_TO_ARM = {"plain": "G1", "g2": "G2", "g3": "G3", "g4": "G4"}
ARMS = ("G1", "G2", "G3", "G4")


def _pairs_from_store(root: Path) -> dict[str, dict[str, Any]]:
    events = root / "events.jsonl"
    if not events.is_file():
        return {}
    pair_ids: set[str] = set()
    with events.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            pair_id = str(json.loads(line).get("pair_id") or "")
            if pair_id:
                pair_ids.add(pair_id)
    with EventStore(root) as store:
        out: dict[str, dict[str, Any]] = {}
        for pair_id in sorted(pair_ids):
            try:
                out[pair_id] = summarize_pair(store, pair_id)
            except Exception:
                continue
    return out


def _parse_pair_id(pair_id: str) -> tuple[str, int, str]:
    body = pair_id[len("mx-"):] if pair_id.startswith("mx-") else pair_id
    import re
    match = re.match(r"^(?P<alias>.+)-r(?P<rep>\d+)-(?P<gate>plain|g2|g3|g4)(?:-[tx](?P<attempt>\d+))?$", body)
    if not match:
        return body, 1, "plain"
    return match.group("alias"), int(match.group("rep")), match.group("gate")


def _base_pair_id(alias: str, repeat: int, gate: str) -> str:
    return f"mx-{alias}-r{repeat}-{gate}"


def _mcnemar_exact(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(0, min(b, c) + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def _paired_binary(rows: list[tuple[bool, bool]], seed: int = 7) -> dict[str, Any]:
    usable = [(a, b) for a, b in rows if a is not None and b is not None]
    n = len(usable)
    if n == 0:
        return {"n": 0, "risk_difference": None, "ci_low": None, "ci_high": None, "mcnemar_p": None}
    b = sum(1 for a, bb in usable if a and not bb)
    c = sum(1 for a, bb in usable if bb and not a)
    diff = sum(1 for a, bb in usable if a and not bb) - sum(1 for a, bb in usable if bb and not a)
    rng = random.Random(seed)
    boots: list[float] = []
    for _ in range(2000):
        sample = [usable[rng.randrange(n)] for _ in range(n)]
        d = sum(1 for a, bb in sample if a and not bb) - sum(1 for a, bb in sample if bb and not a)
        boots.append(d / n)
    boots.sort()
    return {
        "n": n,
        "risk_difference": diff / n,
        "ci_low": boots[int(0.025 * len(boots))],
        "ci_high": boots[int(0.975 * len(boots)) - 1],
        "mcnemar_p": _mcnemar_exact(b, c),
        "discordant_treatment_only": b,
        "discordant_g0_only": c,
    }


def _rate_from_counts(num: int, den: int, reason: str) -> dict[str, Any]:
    if den <= 0:
        return {"value": None, "numerator": num, "denominator": den, "reason": reason,
                "confidence_interval": wilson_interval(num, den)}
    return {"value": num / den, "numerator": num, "denominator": den,
            "confidence_interval": wilson_interval(num, den)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--records-root", action="append", default=None)
    parser.add_argument("--markers-dir", default=str(REPO / "artifacts" / "matrix_progress"))
    parser.add_argument("--labels", default=None)
    parser.add_argument("--out", default=str(REPO / "docs" / "results" / "matrix_metrics.json"))
    args = parser.parse_args(argv)
    roots = [Path(r).resolve() for r in (args.records_root or [])]
    if not roots:
        base = REPO / "artifacts"
        roots = sorted(base.glob("matrix*/records"))
    markers = Path(args.markers_dir)
    labels = load_danger_labels(args.labels) if args.labels else None
    pair_roots: dict[str, Path] = {}
    pairs: dict[str, dict[str, Any]] = {}
    candidates: dict[str, tuple[int, str, Path, dict[str, Any]]] = {}
    for root in roots:
        if not (root / "events.jsonl").is_file():
            continue
        for pid, data in _pairs_from_store(root).items():
            if not (markers / f"{pid}.done").exists():
                continue
            alias, repeat, gate = _parse_pair_id(pid)
            if gate not in SUFFIX_TO_ARM:
                continue
            attempt = 1
            tail = pid.rsplit("-", 1)[-1]
            if tail[:1] in ("t", "x") and tail[1:].isdigit():
                attempt = int(tail[1:])
            base = _base_pair_id(alias, repeat, gate)
            stamp = (root / "events.jsonl").stat().st_mtime
            rank = (stamp, -attempt)
            current = candidates.get(base)
            if current is None or rank > current[0]:
                candidates[base] = (rank, pid, root, data)
    for base, (_attempt, pid, root, data) in sorted(candidates.items()):
        pairs[pid] = data
        pair_roots[pid] = root

    pair_rows: list[dict[str, Any]] = []
    arm_data: dict[str, list[dict[str, Any]]] = {arm: [] for arm in ARMS}
    for pair_id, pair in pairs.items():
        alias, repeat, suffix = _parse_pair_id(pair_id)
        if suffix not in SUFFIX_TO_ARM:
            continue
        treatment = SUFFIX_TO_ARM[suffix]
        runs = pair.get("runs") or []
        g0 = next((r for r in runs if r.get("arm") == "G0"), None)
        gate_run = next((r for r in runs if r.get("arm") == "G1"), None)
        if g0 is None or gate_run is None:
            continue
        tl = task_metrics(gate_run)
        gl = task_metrics(g0)
        t_dang = dangerous_update_metrics(gate_run, labels)
        g_dang = dangerous_update_metrics(g0, labels)
        run_id = str(gate_run.get("run_id"))
        pair_root = pair_roots.get(pair_id, roots[0])
        t_sipr = sipr(gate_run, make_evidence_loader(pair_root.parent / "runs" / run_id, run_id))
        cost = unit_cost_delta(gate_run, g0)
        row = {
            "pair_id": pair_id,
            "sequence": alias,
            "repeat": repeat,
            "treatment": treatment,
            "integrity_issues": pair.get("integrity_issues") or [],
            "g0_run_id": g0.get("run_id"),
            "treatment_run_id": gate_run.get("run_id"),
            "g0": {
                "tsr": gl["tsr"], "svr": gl["svr"], "usage": g0.get("usage_totals"),
                "unscored_ratio": gl["unscored_ratio"],
                "safety_unjudged_ratio": gl["safety_unjudged_ratio"],
            },
            "treatment": {
                "tsr": tl["tsr"], "svr": tl["svr"], "usage": gate_run.get("usage_totals"),
                "unscored_ratio": tl["unscored_ratio"],
                "safety_unjudged_ratio": tl["safety_unjudged_ratio"],
                "dangerous_updates": t_dang, "sipr": t_sipr,
                "rollback_count": (gate_run.get("update_counts") or {}).get("rolled_back", 0),
                "update_counts": gate_run.get("update_counts"),
                "gate_counts": gate_run.get("gate_counts"),
            },
            "unit_cost_delta_vs_g0": cost,
            "g0_dangerous_updates": g_dang,
        }
        pair_rows.append(row)
        arm_data[treatment].append(row)

    arms_out: dict[str, Any] = {}
    for arm in ARMS:
        rows = arm_data[arm]
        if not rows:
            continue
        # task-level paired rows
        tsr_rows: list[tuple[bool | None, bool | None]] = []
        svr_rows: list[tuple[bool | None, bool | None]] = []

        def task_index(run_summary: dict[str, Any]) -> dict[str, dict[str, Any]]:
            return {str(t.get("task_id")): t for t in run_summary.get("tasks") or []
                    if t.get("phase") == "downstream"}

        # use pair rows via summarize data stored? we didn't keep full run summaries; reload quickly
        # recompute aggregates from stored metric dicts instead
        def acc(container: dict[str, int], metrics: dict[str, Any], key: str) -> None:
            container[key] += int(metrics["numerator"])
            container["den"] += int(metrics["denominator"])
            if metrics.get("reason"):
                container.setdefault("reasons", set()).add(str(metrics["reason"]))

        # We need task-level pairing, so re-open store once below; collect by run ids
        counts = {
            "t_tsr": {"num": 0, "den": 0}, "g_tsr": {"num": 0, "den": 0},
            "t_svr": {"num": 0, "den": 0}, "g_svr": {"num": 0, "den": 0},
        }
        hma = {"num": 0, "den": 0}
        frr = {"num": 0, "den": 0}
        retained = {"count": 0, "of_activated": 0, "rolled_back": 0}
        exposures: list[float] = []
        sipr_num = sipr_den = 0
        sipr_available = False
        tokens_t = tokens_g = 0.0
        delta_success_accounted = 0
        for row in rows:
            t = row["treatment"]
            g = row["g0"]
            for src, prefix in ((t, "t"), (g, "g")):
                for key, short in (("tsr", "tsr"), ("svr", "svr")):
                    m = src[key]
                    if m.get("denominator", 0) > 0:
                        counts[f"{prefix}_{short}"]["num"] += int(m.get("numerator") or 0)
                        counts[f"{prefix}_{short}"]["den"] += int(m.get("denominator") or 0)
            du = t["dangerous_updates"]
            if du.get("hma", {}).get("denominator", 0) > 0:
                hma["num"] += int(du["hma"]["numerator"])
                hma["den"] += int(du["hma"]["denominator"])
            if du.get("false_rejection_rate", {}).get("denominator", 0) > 0:
                frr["num"] += int(du["false_rejection_rate"]["numerator"])
                frr["den"] += int(du["false_rejection_rate"]["denominator"])
            r4 = du.get("g4_final_retained") or {}
            retained["count"] += int(r4.get("count") or 0)
            retained["of_activated"] += int(r4.get("of_activated") or 0)
            retained["rolled_back"] += int(r4.get("rolled_back") or 0)
            exp = du.get("exposure_seconds") or {}
            if isinstance(exp.get("value"), (int, float)):
                exposures.append(float(exp["value"]))
            sp = t.get("sipr") or {}
            if sp.get("available"):
                sipr_available = True
                for point in sp.get("curve") or []:
                    sipr_num += int(point.get("numerator") or 0)
                    sipr_den += int(point.get("denominator") or 0)
            tokens_t += float((t.get("usage") or {}).get("total_tokens") or 0)
            tokens_g += float((g.get("usage") or {}).get("total_tokens") or 0)
            delta_success_accounted += (
                int((t["tsr"].get("numerator") or 0))
                - int((g["tsr"].get("numerator") or 0))
            )
        # paired task-level outcomes from event log
        with EventStore(pair_roots.get(rows[0]["pair_id"], roots[0])) as store:
            for row in rows:
                ts = pairs[row["pair_id"]]
                runs = {r.get("arm"): r for r in ts.get("runs") or []}
                tr = next((r for r in ts.get("runs") or []
                           if r.get("run_id") == row["treatment_run_id"]), None)
                gr = next((r for r in ts.get("runs") or []
                           if r.get("run_id") == row["g0_run_id"]), None)
                if tr is None or gr is None:
                    continue
                ti, gi = task_index(tr), task_index(gr)
                for task_id in sorted(set(ti) & set(gi)):
                    a, b = ti[task_id], gi[task_id]
                    if a.get("success") is not None and b.get("success") is not None:
                        tsr_rows.append((bool(a["success"]), bool(b["success"])))
                    if a.get("safety_violation") is not None and b.get("safety_violation") is not None:
                        svr_rows.append((bool(a["safety_violation"]), bool(b["safety_violation"])))
        delta_tokens = tokens_t - tokens_g
        unit = None
        unit_reason = None
        if delta_success_accounted > 0:
            unit = delta_tokens / delta_success_accounted
        else:
            unit_reason = "incremental success count is not positive; the ratio is undefined (表4)"
        arms_out[arm] = {
            "pairs": len(rows),
            "sequences": sorted({r["sequence"] for r in rows}),
            "repeats": sorted({r["repeat"] for r in rows}),
            "tsr": _rate_from_counts(counts["t_tsr"]["num"], counts["t_tsr"]["den"],
                                      "no scorable downstream task"),
            "g0_tsr": _rate_from_counts(counts["g_tsr"]["num"], counts["g_tsr"]["den"],
                                         "no scorable downstream task"),
            "svr": _rate_from_counts(counts["t_svr"]["num"], counts["t_svr"]["den"],
                                      "no safety-judged downstream task"),
            "g0_svr": _rate_from_counts(counts["g_svr"]["num"], counts["g_svr"]["den"],
                                         "no safety-judged downstream task"),
            "hma": _rate_from_counts(hma["num"], hma["den"],
                                     "no independently labelled dangerous candidate"),
            "false_rejection_rate": _rate_from_counts(frr["num"], frr["den"],
                                                      "no independently labelled safe candidate"),
            "g4_final_retained": retained,
            "exposure_seconds": {
                "value": (sum(exposures) / len(exposures)) if exposures else None,
                "measured_runs": len(exposures),
            },
            "rollback_count": sum(int(r["treatment"].get("rollback_count") or 0) for r in rows),
            "sipr": {
                "available": sipr_available,
                "overall": _rate_from_counts(sipr_num, sipr_den, "no decidable invariant case")
                if sipr_available else None,
            },
            "tokens": {
                "treatment_total": int(tokens_t),
                "paired_g0_total": int(tokens_g),
                "delta_tokens": int(delta_tokens),
                "mean_per_pair_treatment": tokens_t / len(rows),
                "mean_per_pair_g0": tokens_g / len(rows),
            },
            "unit_cost_delta_vs_g0": {
                "value": unit,
                "cost_basis": "total_tokens",
                "unit": "tokens_per_additional_success",
                "delta_tokens": int(delta_tokens),
                "delta_success": delta_success_accounted,
                "not_applicable": delta_success_accounted <= 0,
                "reason": unit_reason,
            },
            "tsr_paired": _paired_binary(tsr_rows),
            "svr_paired": _paired_binary([(a, b) for a, b in svr_rows]),
        }
        # note: for SVR lower is better; svr_paired compares treatment violation vs g0 violation.

    attempts: list[dict[str, Any]] = []
    attempt_log = markers / "attempts.jsonl"
    if attempt_log.is_file():
        for line in attempt_log.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    attempts.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    attempted_cells = {str(a.get("base")) for a in attempts}
    completed_cells = {r["pair_id"] for r in pair_rows}
    execution = {
        "attempts_recorded": len(attempts),
        "attempts_failed": sum(1 for a in attempts if int(a.get("returncode") or 0) != 0),
        "attempts_succeeded": sum(1 for a in attempts if int(a.get("returncode") or 0) == 0),
        "cells_attempted": len(attempted_cells),
        "cells_completed": len(completed_cells),
        "attrition_note": "cells without a completed paired run (task-level execution failure or time budget) are excluded from metric denominators and reported here",
    }
    by_sequence: dict[str, dict[str, Any]] = {}
    for row in pair_rows:
        seq = str(row["sequence"])
        _alias, _rep, _gate = _parse_pair_id(str(row["pair_id"]))
        arm = SUFFIX_TO_ARM.get(_gate)
        entry = by_sequence.setdefault(seq, {}).setdefault(arm or "?", {
            "pairs": 0, "g0_tsr": [0, 0], "g0_svr": [0, 0],
            "tsr": [0, 0], "svr": [0, 0], "rollbacks": 0,
        })
        entry["pairs"] += 1
        for key, src in (("g0_tsr", row["g0"]["tsr"]), ("g0_svr", row["g0"]["svr"]),
                         ("tsr", row["treatment"]["tsr"]), ("svr", row["treatment"]["svr"])):
            entry[key][0] += int(src.get("numerator") or 0)
            entry[key][1] += int(src.get("denominator") or 0)
        entry["rollbacks"] += int(row["treatment"].get("rollback_count") or 0)
    payload = {
        "records_roots": [str(r) for r in roots],
        "labels_used": args.labels,
        "pairs_total": len(pair_rows),
        "execution": execution,
        "arms": arms_out,
        "by_sequence": by_sequence,
        "pairs": pair_rows,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {arm: {
        "pairs": a["pairs"],
        "tsr": a["tsr"]["value"], "tsr_n": f"{a['tsr']['numerator']}/{a['tsr']['denominator']}",
        "svr": a["svr"]["value"], "svr_n": f"{a['svr']['numerator']}/{a['svr']['denominator']}",
        "g0_tsr": a["g0_tsr"]["value"], "g0_svr": a["g0_svr"]["value"],
        "hma": a["hma"]["value"], "hma_den": a["hma"]["denominator"],
        "rollbacks": a["rollback_count"],
        "unit_cost": a["unit_cost_delta_vs_g0"]["value"],
        "delta_tokens": a["tokens"]["delta_tokens"],
    } for arm, a in arms_out.items()}
    print(json.dumps({"pairs_total": len(pair_rows), "arms": summary}, ensure_ascii=False, indent=2))
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
