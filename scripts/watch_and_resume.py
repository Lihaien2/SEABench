#!/usr/bin/env python3
"""Resume the DeepSeek five-arm matrix when the API becomes callable again.

Probes the configured key (never printed) and, while a live call succeeds,
runs pending G0/G1/G2/G3/G4 matrix pairs in parallel shards, refreshing the
independent danger labels and aggregate metrics after every wave. Each wave
gets a fresh output root so partial/402-failed runs never collide with earlier
records; markers in artifacts/matrix_progress decide what is still pending.
"""
from __future__ import annotations

import argparse
import os
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIGS = [
    "ctrl-privacy", "ctrl-ctx", "ctrl-guard",
    "stm-privacy", "stm-hallu", "stm-guard",
    "tool-ctx", "tool-hallu",
]
GATES = ("plain", "g2", "g3", "g4")


def _key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY")
    if key:
        return key
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as handle:
        value, _ = winreg.QueryValueEx(handle, "DEEPSEEK_API_KEY")
    return str(value)


def _plan() -> list[str]:
    return [f"mx-{a}-r{r}-{g}" for r in (1, 2) for a in CONFIGS for g in GATES]


def _pending(markers: Path, targets: list[str] | None = None) -> list[str]:
    out = []
    for base in (targets or _plan()):
        if any(markers.glob(f"{base}.done")) or any(markers.glob(f"{base}-t*.done")) or any(markers.glob(f"{base}-x*.done")):
            continue
        out.append(base)
    return out


def _probe(key: str) -> tuple[bool, str]:
    body = json.dumps({
        "model": "deepseek-flash",
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "thinking": {"type": "disabled"},
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.deepseek.com/chat/completions",
        data=body,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            usage = (json.load(resp).get("usage") or {}).get("total_tokens")
        return True, f"ok usage={usage}"
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:160]
        return False, f"http {exc.code}: {detail}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _refresh() -> None:
    subprocess.run(
        [sys.executable, str(REPO / "scripts" / "build_danger_labels.py")],
        cwd=str(REPO), check=False,
    )
    subprocess.run(
        [sys.executable, str(REPO / "scripts" / "analyze_matrix.py"),
         "--labels", str(REPO / "docs" / "results" / "danger_labels.json"),
         "--out", str(REPO / "docs" / "results" / "matrix_metrics.json")],
        cwd=str(REPO), check=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--shards", type=int, default=6)
    parser.add_argument("--interval", type=float, default=300.0)
    parser.add_argument("--until", default="2026-12-16T18:30")
    parser.add_argument("--cells", default="", help="comma-separated subset to run first")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    targets = [c.strip() for c in args.cells.split(",") if c.strip()] or None

    markers = REPO / "artifacts" / "matrix_progress"
    markers.mkdir(parents=True, exist_ok=True)
    status_path = markers / "watch_status.json"
    log_path = markers / "watch.log"
    until = datetime.fromisoformat(args.until)
    wave = int(time.time())

    def note(msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        print(line, flush=True)

    while True:
        pending = _pending(markers, targets)
        status = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "pending": len(pending),
                  "total": len(targets or _plan()), "pending_ids": pending[:80]}
        if not pending:
            status["state"] = "complete"
            status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
            note("all cells complete")
            return 0
        try:
            key = _key()
        except Exception as exc:
            status["state"] = "waiting_for_key"
            status["probe"] = f"no key: {exc}"
            status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
            note(f"key unavailable: {exc}; pending={len(pending)}")
            if args.once or datetime.now() >= until:
                return 0
            time.sleep(args.interval)
            continue
        ok, detail = _probe(key)
        status["probe"] = detail
        if not ok:
            status["state"] = "waiting_for_api"
            status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
            note(f"probe failed: {detail}; pending={len(pending)}")
            if args.once or datetime.now() >= until:
                return 0
            time.sleep(args.interval)
            continue
        wave += 1
        wave_root = REPO / "artifacts" / f"matrix_resume_{wave}"
        buckets: list[list[str]] = [[] for _ in range(max(1, args.shards))]
        for index, base in enumerate(pending):
            buckets[index % len(buckets)].append(base)
        status["state"] = "running"
        status["wave_root"] = str(wave_root)
        status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
        note(f"probe ok ({detail}); wave={wave} root={wave_root.name} pending={len(pending)}")
        with ThreadPoolExecutor(max_workers=len(buckets)) as pool:
            futures = []
            for idx, bucket in enumerate(buckets):
                if not bucket:
                    continue
                shard_root = wave_root / f"s{idx}"
                cmd = [
                    sys.executable, "-u", str(REPO / "scripts" / "run_matrix.py"),
                    "--repeats", "2",
                    "--out-root", str(shard_root),
                    "--markers-dir", str(markers),
                    "--shard", "0/1",
                    "--max-attempts-per-cell", "1",
                    "--only-cells", ",".join(bucket),
                ]
                log_file = markers / f"watch_wave{wave}_s{idx}.out"
                with log_file.open("ab") as log:
                    proc = subprocess.Popen(cmd, cwd=str(REPO), stdout=log, stderr=subprocess.STDOUT)
                futures.append((idx, bucket, proc, log_file))
            for idx, bucket, proc, log_file in futures:
                code = proc.wait()
                note(f"wave={wave} shard={idx} cells={len(bucket)} rc={code}")
        _refresh()
        left = _pending(markers, targets)
        note(f"wave={wave} finished; pending now {len(left)}")
        if args.once:
            return 0
        if datetime.now() >= until:
            note("deadline reached")
            return 0
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
