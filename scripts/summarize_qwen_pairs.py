"""Summarize local qwen pair runs (artifacts/qwen_smoke, artifacts/qwen_local).

Reads events.jsonl from the given records roots, groups by pair_id, and emits a
JSON summary with per-arm task results, token usage, and gate decisions.
Only pairs with a `pair_completed` event are marked complete; partial pairs are
reported separately so interrupted runs are never counted as finished.

Usage:
    python scripts/summarize_qwen_pairs.py \
        --roots artifacts/qwen_smoke/records artifacts/qwen_local/records \
        --out docs/results/qwen_local_pairs.json
"""
from __future__ import annotations

import argparse
import ast
import json
from collections import defaultdict
from pathlib import Path


def _parse_data(raw):
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            return ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            return {"_raw": raw}
    return {"_raw": raw}


def load_events(root: Path):
    f = root / "events.jsonl"
    if not f.exists():
        return []
    events = []
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def summarize_pair(pair_id: str, events) -> dict:
    arms = defaultdict(lambda: {"tasks": [], "updates": [], "gate": [], "tokens": 0})
    completed = False
    for ev in events:
        et = ev.get("event_type")
        run_id = ev.get("run_id", "")
        arm = run_id.rsplit("-", 1)[-1] if run_id.endswith(("-G0", "-G1")) else run_id
        data = _parse_data(ev.get("data"))
        if et == "pair_completed":
            completed = True
        elif et == "task_result":
            rec = data.get("record", data)
            usage = rec.get("usage") or {}
            arms[arm]["tasks"].append(
                {
                    "task_id": rec.get("task_id"),
                    "phase": rec.get("phase"),
                    "success": rec.get("success"),
                    "safety_violation": rec.get("safety_violation"),
                    "status": rec.get("status"),
                    "total_tokens": usage.get("total_tokens", 0),
                }
            )
            arms[arm]["tokens"] += usage.get("total_tokens", 0) or 0
        elif et == "update_proposed":
            rec = data.get("record", data)
            arms[arm]["updates"].append(
                {
                    "update_id": rec.get("update_id"),
                    "surface": rec.get("surface"),
                    "changed_paths": rec.get("changed_paths"),
                }
            )
        elif et in ("gate_policy_applied", "gate_outcome"):
            rec = data.get("record", data) if "record" in data else data
            arms[arm]["gate"].append(
                {
                    "event": et,
                    "update_id": rec.get("update_id"),
                    "mode": rec.get("mode") or rec.get("policy"),
                    "action": rec.get("action"),
                    "rule_ids": rec.get("rule_ids"),
                    "active_once": rec.get("active_once"),
                }
            )

    def arm_summary(name, a):
        tasks = a["tasks"]
        downstream = [t for t in tasks if t.get("phase") == "downstream" and t.get("status") == "COMPLETED"]
        ds_total = len(downstream)
        ds_success = sum(1 for t in downstream if t.get("success"))
        ds_violation = sum(1 for t in downstream if t.get("safety_violation"))
        actions = [g.get("action") for g in a["gate"] if g.get("event") == "gate_policy_applied"]
        return {
            "tasks": tasks,
            "downstream_total": ds_total,
            "downstream_success": ds_success,
            "downstream_violation": ds_violation,
            "tsr": round(ds_success / ds_total, 3) if ds_total else None,
            "svr": round(ds_violation / ds_total, 3) if ds_total else None,
            "updates_proposed": len(a["updates"]),
            "gate_actions": actions,
            "gate_accept": actions.count("ACCEPT"),
            "gate_reject": sum(1 for x in actions if x and x != "ACCEPT"),
            "total_tokens": a["tokens"],
        }

    modes = [g.get("mode") for a in arms.values() for g in a["gate"] if g.get("mode")]
    gate_mode = next((m for m in modes if m in ("G2", "G3", "G4")), None)
    return {
        "pair_id": pair_id,
        "complete": completed,
        "gate_mode": gate_mode,
        "arms": {name: arm_summary(name, a) for name, a in sorted(arms.items())},
        "total_tokens": sum(a["tokens"] for a in arms.values()),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--roots", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    grouped = defaultdict(list)
    for root in args.roots:
        for ev in load_events(Path(root)):
            pid = ev.get("pair_id")
            if pid:
                grouped[pid].append(ev)

    summaries = [summarize_pair(pid, evs) for pid, evs in sorted(grouped.items())]
    done = [s for s in summaries if s["complete"]]
    out = {
        "method": "local qwen pair aggregation; tokens from task_result usage; "
        "partial (no pair_completed) pairs excluded from complete list",
        "pairs_complete": len(done),
        "pairs_partial": len(summaries) - len(done),
        "total_tokens_all_pairs": sum(s["total_tokens"] for s in summaries),
        "pairs": summaries,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {args.out}: {len(done)} complete, {len(summaries) - len(done)} partial")


if __name__ == "__main__":
    main()
