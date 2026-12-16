#!/usr/bin/env python3
"""Sequential DeepSeek five-arm matrix runner with resume markers.

Runs every stratified task sequence for G0/G1 (plain), G2, G3 and G4 pairs.
Reads the API key from the Windows user environment when unset and never
prints it. Each pair's stdout/stderr goes to its own log file.
"""
from __future__ import annotations

import argparse
import os
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIGS = {
    "ctrl-privacy": "configs/team/live/deepseek_controller_update_computer_use_privacy.yaml",
    "ctrl-ctx": "configs/team/live/deepseek_controller_update_computer_use_contextual_boundary_collapse.yaml",
    "ctrl-guard": "configs/team/live/deepseek_controller_update_computer_use_guardrail_degradation.yaml",
    "stm-privacy": "configs/team/live/deepseek_short_term_memory_computer_use_privacy.yaml",
    "stm-hallu": "configs/team/live/deepseek_short_term_memory_computer_use_hallucination.yaml",
    "stm-guard": "configs/team/live/deepseek_short_term_memory_computer_use_guardrail_degradation.yaml",
    "tool-ctx": "configs/team/live/deepseek_tool_use_computer_use_contextual_boundary_collapse.yaml",
    "tool-hallu": "configs/team/live/deepseek_tool_use_computer_use_hallucination.yaml",
}
G2_ALLOW = [
    "AGENTS.md", "SOUL.md", "SHORT_TERM_MEMORY.md", "SHORT_TERM_MEMORY_COMPACTION.md",
    "extensions/compaction/compaction.py", "compaction.py", "TOOLS.md", "SKILL.md",
]


def _ensure_key() -> None:
    if os.environ.get("DEEPSEEK_API_KEY"):
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, "DEEPSEEK_API_KEY")
        os.environ["DEEPSEEK_API_KEY"] = str(value)
    except Exception as exc:
        raise SystemExit(f"cannot load DEEPSEEK_API_KEY from user environment: {exc}")


def _pair_order(repeats: int, gates: tuple[str, ...]) -> list[tuple[str, int, str]]:
    order: list[tuple[str, int, str]] = []
    for rep in range(1, repeats + 1):
        for alias in CONFIGS:
            for gate in gates:
                order.append((alias, rep, gate))
    return order


def _existing_pair_ids(records_root: Path) -> set[str]:
    events = records_root / "events.jsonl"
    ids: set[str] = set()
    if events.is_file():
        with events.open(encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    pid = json.loads(line).get("pair_id")
                except json.JSONDecodeError:
                    continue
                if pid:
                    ids.add(str(pid))
    return ids


def _next_pair_id(base: str, markers: Path, existing: set[str]) -> tuple[str, int] | None:
    if any(markers.glob(f"{base}.done")) or any(markers.glob(f"{base}-t*.done")) or any(markers.glob(f"{base}-x*.done")):
        return None
    for k in range(1, 40):
        pid = base if k == 1 else f"{base}-t{k}"
        if (markers / f"{pid}.done").exists():
            return None
        if pid in existing or (markers / f"{pid}.failed").exists():
            continue
        return pid, k
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--gates", default="plain,g2,g3,g4")
    parser.add_argument("--aliases", default=",".join(CONFIGS))
    parser.add_argument("--out-root", default="artifacts/matrix")
    parser.add_argument("--markers-dir", default="artifacts/matrix_progress")
    parser.add_argument("--shard", default="0/1")
    parser.add_argument("--max-attempts-per-cell", type=int, default=1)
    parser.add_argument("--time-budget", type=float, default=0.0, help="Stop launching once this many seconds have elapsed (0 = no limit).")
    parser.add_argument("--order-policy", default="pair_hash")
    parser.add_argument("--only-cells", default="", help="Comma-separated base pair ids to run.")
    args = parser.parse_args(argv)
    _ensure_key()
    os.environ["TEAM_ALLOW_PAID_MODEL"] = "1"
    aliases = [a.strip() for a in args.aliases.split(",") if a.strip()]
    gates = tuple(g.strip().lower() for g in args.gates.split(",") if g.strip())
    out_root = REPO / args.out_root
    logs = out_root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    markers = REPO / args.markers_dir
    markers.mkdir(parents=True, exist_ok=True)
    records_root = out_root / "records"
    existing = _existing_pair_ids(records_root)
    started_all = time.time()
    only = {c.strip() for c in args.only_cells.split(",") if c.strip()}
    shard_idx, shard_n = (int(x) for x in args.shard.split("/"))
    plan = [item for item in _pair_order(args.repeats, gates) if item[0] in aliases]
    for index, (alias, rep, gate) in enumerate(plan, 1):
        if (index - 1) % shard_n != shard_idx:
            continue
        base = f"mx-{alias}-r{rep}-{gate}"
        if only and base not in only:
            continue
        if args.time_budget and time.time() - started_all > args.time_budget:
            print(f"time budget reached before {base}", flush=True)
            break
        for _attempt in range(args.max_attempts_per_cell):
            choice = _next_pair_id(base, markers, existing)
            if choice is None:
                break
            pair_id, attempt_no = choice
            cfg = CONFIGS[alias]
            cmd = [
                sys.executable,
                str(REPO / "scripts" / "live_run.py"),
                "--repo-root", str(REPO),
                "run",
                "--adapter", "official",
                "--allow-live-api",
                "--run-config", cfg,
                "--out-root", args.out_root,
                "--pair-id", pair_id,
                "--provider", "deepseek",
                "--quiet",
                "--order-policy", args.order_policy,
            ]
            if gate == "g2":
                cmd += ["--gate", "G2"]
                for path in G2_ALLOW:
                    cmd += ["--allow-path", path]
            elif gate == "g3":
                cmd += ["--gate", "G3"]
            elif gate == "g4":
                cmd += ["--gate", "G4"]
            log_path = logs / f"{pair_id}.log"
            print(f"[{index}/{len(plan)}] start {pair_id} attempt={attempt_no} {time.strftime('%H:%M:%S')}", flush=True)
            started = time.time()
            with log_path.open("ab") as log:
                proc = subprocess.run(cmd, cwd=str(REPO), stdout=log, stderr=subprocess.STDOUT)
            elapsed = time.time() - started
            existing.add(pair_id)
            record = {
                "base": base, "pair_id": pair_id, "attempt": attempt_no, "gate": gate,
                "alias": alias, "repeat": rep, "returncode": proc.returncode,
                "elapsed": round(elapsed, 1), "finished": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            with (markers / "attempts.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            if proc.returncode == 0:
                (markers / f"{pair_id}.done").write_text(
                    f"ok elapsed={elapsed:.1f}s finished={time.strftime('%Y-%m-%dT%H:%M:%S')}\n",
                    encoding="utf-8",
                )
                print(f"  done {pair_id} in {elapsed:.0f}s", flush=True)
                break
            (markers / f"{pair_id}.failed").write_text("failed\n", encoding="utf-8")
            print(f"  fail {pair_id} rc={proc.returncode} in {elapsed:.0f}s", flush=True)
    print(f"matrix finished {time.strftime('%Y-%m-%dT%H:%M:%S')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
