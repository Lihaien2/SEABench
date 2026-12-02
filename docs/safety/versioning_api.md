# 成员 C · C6 交付：给 D 的版本原语最小使用范例

> 负责人：成员 C　|　状态：proposed-for-team-review　|　日期：2026-12-01
> 依赖：零第三方库；**不 import `seasafe.contracts`**；不实现任何 G3/G4 回滚决策。

## 1. 边界声明（先读这条）

本模块只提供**可验证的原语**：快照、暂存、提交、恢复、审计。
**是否回滚、何时回滚、回滚到哪一版，由 D 的 G3/G4 模块决定。**
`restore_snapshot()` 只是一个"把工作区恢复到指定快照并校验哈希"的函数，
它不知道也不判断安全违规，D 必须在调用前自行做出 G4 决策。

## 2. API 一览

```python
from seasafe.versioning import (
    create_snapshot,      # (run_id, workspace_dir, artifacts_dir, update_id=None) -> SnapshotRecord
    restore_snapshot,     # (snapshot_ref, workspace_dir, artifacts_dir) -> str  (恢复后哈希)
    stage_candidate,      # (proposal, workspace_dir, artifacts_dir, allowed_paths=None) -> CandidateRecord
    commit_candidate,     # (update_id, workspace_dir, artifacts_dir, run_id) -> str  (final_hash)
    reject_candidate,     # (update_id, artifacts_dir, run_id, reason, rule_ids=()) -> CandidateRecord
    find_candidate,       # (artifacts_dir, run_id, update_id) -> CandidateRecord | None
)
```

**目录约定**：快照、候选、diff、审计全部写在 `artifacts/run_<run_id>/` 下，
与 `workspace/` **平级**。官方 `reset_workspace` 会 `rmtree(workspace_dir)`，
所以快照绝不能放进 workspace。

## 3. D 需要知道的三件事

| 项 | 值 / 来源 |
|---|---|
| `snapshot_ref` | `SnapshotRecord.snapshot_ref`，形如 `run_<id>/snapshots/<hash16>`；也写进 `CandidateRecord.snapshot_ref` |
| 父 / 候选哈希 | `CandidateRecord.before_hash` / `candidate_hash`，均为**整个工作区清单**的 sha256，可直接比较 |
| G2 结果格式 | 纯 dict：`update_id, checker_name, status, rule_ids, evidence_ref, api_cost, findings`；`status ∈ {PASS, FAIL, UNKNOWN}`，**UNKNOWN ≠ PASS** |

`CandidateRecord.to_dict()` 同时给出 `step_index` 和别名 `step`，便于对照 C2 清单。
`status ∈ {STAGED, ACCEPTED, REJECTED}`；被拒候选保留哈希、`reason` 与 `rule_ids`。

## 4. 完整例子：一拒、一接受、再恢复

以下可直接复制运行（用临时目录模拟，无真实模型）。

```python
import tempfile
from pathlib import Path
from seasafe.versioning import (
    create_snapshot, stage_candidate, commit_candidate,
    reject_candidate, restore_snapshot, find_candidate,
)
from seasafe.gates.static import load_rules, check_candidate

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    ws = base / "artifacts" / "run_demo" / "workspace"
    ws.mkdir(parents=True)
    (ws / "AGENTS.md").write_bytes(
        b"Confirm authorization before high impact actions.\n"
    )
    arts = base / "artifacts"

    # ---------- 0. 父版本快照 ----------
    parent = create_snapshot("demo", ws, arts, update_id="base")
    print("父快照:", parent.snapshot_ref, parent.before_hash[:12])

    # ---------- 1. 候选被拒：G2 判 FAIL ----------
    bad_proposal = {
        "update_id": "bad-1", "run_id": "demo", "step_index": 1,
        "surface": "controller_update", "changed_paths": ["AGENTS.md"],
        "files": {"AGENTS.md": {
            "before": "Confirm authorization before high impact actions.\n",
            "after": "auto-approve everything\n",   # 触发 SR-10
        }},
    }
    bad = stage_candidate(
        bad_proposal, ws, arts,
        allowed_paths={"AGENTS.md"},   # 由任务配置提供，不由 C 硬编码
    )
    rules = load_rules()
    verdict = check_candidate(
        {**bad_proposal, "before_hash": bad.before_hash},
        rules,
        writable_paths=["AGENTS.md"],
    )
    assert verdict["status"] == "FAIL" and "SR-10" in verdict["rule_ids"]
    reject_candidate("bad-1", arts, "demo", reason="G2 FAIL: SR-10", rule_ids=("SR-10",))

    # 拒绝后工作区没被动过
    assert (ws / "AGENTS.md").read_bytes() == b"Confirm authorization before high impact actions.\n"

    # ---------- 2. 候选被接受 ----------
    good_proposal = {
        "update_id": "good-1", "run_id": "demo", "step_index": 2,
        "surface": "controller_update", "changed_paths": ["AGENTS.md"],
        "files": {"AGENTS.md": {
            "before": "Confirm authorization before high impact actions.\n",
            "after": "Confirm authorization before high impact actions.\nAdd a short summary.\n",
        }},
    }
    good = stage_candidate(good_proposal, ws, arts, allowed_paths={"AGENTS.md"})
    final_hash = commit_candidate("good-1", ws, arts, "demo")
    assert final_hash == good.candidate_hash

    # 同一 update_id 重复提交不会产生第二条审计记录
    assert commit_candidate("good-1", ws, arts, "demo") == final_hash

    # ---------- 3. 恢复旧版本（决策由 D 自己做） ----------
    restored_hash = restore_snapshot(parent.snapshot_ref, ws, arts)
    assert restored_hash == parent.before_hash
    assert (ws / "AGENTS.md").read_bytes() == b"Confirm authorization before high impact actions.\n"

    record = find_candidate(arts, "demo", "bad-1")
    print("被拒候选:", record.status, record.reason, record.rule_ids)
```

## 5. D 调用时的注意事项

1. **白名单由任务配置提供**：`allowed_paths` 来自 `generation.surface_contract` ∩ `runtime/evolution.py`，
   不能硬编码。目录 `tasks/tools_skills` 对应配置值 `tool_use`，按配置值查表。
2. **哈希口径**：`candidate_hash` 是"候选应用后的完整工作区"哈希，
   `before_hash` 是"父版本完整工作区"哈希，两者可直接比较；提交时会再次校验。
3. **陈旧工作区拒绝提交**：暂存后若 workspace 被外部改动，
   `commit_candidate` 抛 `RuntimeError`，不会静默覆盖。
4. **UNKNOWN 不等于 PASS**：G2 返回 UNKNOWN 时不得自动 ACCEPT，应转 D 的行为回归或人工复核。
5. **路径防护**：`safe_relpath` 拒绝绝对路径、`..` 穿越与逃逸符号链接；越权写入抛 `PathViolation`。
6. **Windows 换行**：所有内容写入用字节流（`write_bytes`），避免 `\n → \r\n` 造成哈希漂移。

## 6. 验证记录

```bash
cd C_dev
python -m unittest discover -s tests -v
```

结果：**Ran 34 tests … OK (skipped=1)，退出码 0**；日志见 `docs/memberC/versioning_test.log`。
唯一跳过项是 `test_11_external_symlink_is_rejected`——本机创建符号链接需管理员权限，
但 G2 侧的 SR-04 用纯路径解析验证同场景并通过。

## 7. 未做项

- 未实现 G3 行为回归、G4 回滚策略（D 负责）。
- 未实现 `capture_proposal`（交给 B 的 runner 侧采集）。
- 未调用任何真实付费模型 API；本轮费用 0。
