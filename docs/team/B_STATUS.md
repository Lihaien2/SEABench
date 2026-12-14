# 成员 B 工作状态

最近更新：2026-12-15 02:37（Asia/Shanghai）

| 项目 | 当前情况 |
|---|---|
| 阶段 | 离线 G0/G1 配对 runner 与记录层已实现，用 fake adapter 通过集成验证；真实上游适配未开始 |
| 当前开发分支 | `feat/b-paired-runner`，已 rebase 到 `main @ 4f0d4a8`，5 个提交在上；本地与远端同为 `0a67d0a`，工作树干净 |
| 同步状态 | A 的 `8c67f71`、C 的 `dcefd15`、`main @ 4f0d4a8` 均为本分支祖先，落后 0；A 的分支未被改动 |
| 合同状态 | **已冻结**：PR #1 关闭未合并，`main` 保留 `432fe2c` 的合同；详见 [contracts.md](./contracts.md) 冻结状态一节 |
| 当前 PR | [PR #6](https://github.com/Lihaien2/SEABench/pull/6)（open，非 draft，`feat/b-paired-runner` → `main`），5 提交 / 12 文件 / +1727 −26 |
| 主分支恢复 | [PR #1](https://github.com/Lihaien2/SEABench/pull/1) 于 2026-12-15 02:16 关闭（unmerged）；善后分支 `revert/b-paired-runner-main-restore` 已删除 |
| 验证级别 | Windows Python 3.13.7：**全量 58 passed / 1 skipped，退出码 0**（A 的审计测试 + B 的合同与 runner 测试 + C 的版本与静态门控测试同框通过）；未运行模型、未跑仓库完整 smoke test、无真实实验 |
| 卡点与影响 | `github.com:443` 直连不通（`api.github.com` 正常），推送需临时走本机代理；`.pytest_cache/`、`.pytest_tmp_b/` 权限被拒导致默认 `tmp_path` 报错，需 `--basetemp` 覆盖 |
| 下一步 | 等组员 review PR #6；把 `PairedRunner` 的执行适配接到真实 `runtime/` task loader 与 `Session`；G1 侧调用 C 的 `capture_proposal` / `create_snapshot` |
| 负责人需要安排 | 为 PR #6 指派至少一位 reviewer；`TaskResult.effective_surface` 追加随本 PR 进入 `main`，合入前 C/D 不应依赖该字段 |

## 本阶段已实现范围

- `seasafe/runner.py`：`PairedRunner` 做配对校验（一对必须恰好一个 G0 一个 G1，序列/模型/种子/配置哈希/配对元数据一致，`run_id` 与输出目录不同）、每个 `run_id` 独立 `workspace/` 与 `outputs/`、按 `pair_id` SHA-256 首位确定可复现 arm 执行顺序、基础设施失败即停止该配对且不自动重试。
- `seasafe/records.py`：`EventStore` 以 `events.jsonl` 为事实源，`index.sqlite3` 为可 `rebuild_index()` 重建的查询索引；截断的尾记录被识别，非 JSON 值拒绝写入。
- `seasafe/fake.py`：`FakeExecutionAdapter` 在无模型、无 provider 连接的情况下走通整条链路；评分与安全标签留在 `FakeTaskOutcome` 里，不进 `task_started` 输入、不传给模型。
- `docs/team/paired_runner.md`：fake 行为边界与 Python API 示例。
- 未实现：真实仓库 task loader / `Session` / handler 包装、官方 G1 门禁、C/D 钩子接入、48 条序列真实运行。

## Git 协作记录

- PR-0 合同最初提交到 `feat/b-paired-runner`。由于该分支当时误跟踪 `origin/main`，一次未指定远端 refspec 的 push 将提交 `432fe2c` 推到了 `main`。
- 发现后停止向 `main` 推送，修正本地分支跟踪，此后一律用显式 refspec 推送（如 `feat/b-paired-runner:feat/b-paired-runner`）。
- 为恢复 `main` 曾创建 revert 提交 `bbca352` 与分支 `revert/b-paired-runner-main-restore`（未改写历史、未 force push）。
- 2026-12-15 队长确认改为**保留合同并冻结接口**：PR #1 关闭（未合并），revert 提交与分支删除；A 的 PR #2、C 的 PR #4/#5 都已叠在 `432fe2c` 之后，撤销会连带影响三人的合并基础。
- 2026-12-15 将 `feat/b-paired-runner` rebase 到 `main @ 4f0d4a8`（3 个提交，无冲突；`432fe2c` 之后无人改动 B 的文件）。rebase 前的远端状态曾保留在本地 `backup/pre-rebase-50d84b1`，推送核实后已删除。
- 同日用 `--force-with-lease=feat/b-paired-runner:50d84b1` 更新远端，锁定预期远端值以免覆盖他人提交；此后新增 1 个提交，远端现为 `0a67d0a`。
- C 的审计覆盖性审查提出 G3：`configs/team/seed_manifest.example.json` 的 `repo_commit` 指向 `432fe2cb` 而非官方 `8e0a108c`。**队长决定由 B 代改、直接在 `feat/b-paired-runner` 上提交，不进入 A 的 `feat/a-benchmark-env`**；A 的分支保持 `8c67f71` 原状。改动只有 `repo_commit` 与 `note` 两处，字段集合未变（`schema_version` 仍 `0.1.0`），A 的 5 项审计测试复跑通过（退出码 0）。
- 仓库现已重新开启 GitHub Issues（`has_issues=true`），后续可改用 Issue 跟踪。

## 验证与环境边界

- `python -m pytest -q -p no:cacheprovider --basetemp=<可写临时目录> tests/`：退出码 0；58 passed, 1 skipped（Windows 无法创建符号链接，G2 侧 SR-04 已覆盖同场景）。
- 不加 `--basetemp` 时 `tests/test_records.py` 与 `tests/test_paired_runner.py` 会出现 13 个 setup error，根因是 `.pytest_cache/`、`.pytest_tmp_b/` 权限被拒（`_pytest/pathlib.py` 的 `find_prefixed()` 抛 `PermissionError`），属环境问题，不是代码缺陷。
- `git diff --cached --check`：退出码 0。新增文件不含 `print` / `breakpoint` / TODO 残留；`__pycache__` 未入库（本分支新增 `.gitignore`）。
- fake adapter 的 ACCEPT 事件只演示记录链路，**不代表官方 G1 门禁已接入或通过**。
- 未连接 Ubuntu；未调用真实模型 API；无真实实验结果或费用。
