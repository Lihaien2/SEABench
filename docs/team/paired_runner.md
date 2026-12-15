# 离线 G0/G1 配对 runner

`seasafe.runner.PairedRunner` 负责配对校验、隔离目录、顺序编排和错误记录；执行逻辑通过 `ExecutionAdapter` 注入。`FakeExecutionAdapter` 可在不加载模型、不连接 provider 的情况下验证这条链路。

## 当前 fake 行为

- 一对必须恰好包含一个 G0 和一个 G1；两份 `RunSpec` 的序列、模型、种子、配置哈希及配对元数据必须一致，`run_id` 和输出目录必须不同。
- runner 对 G0 与 G1 都执行传入的完整上游任务和下游任务。G0 上游的有效表面为 `none`，G1 上游使用请求表面；下游双方均冻结为 `none`。
- 默认按 `pair_id` 的 SHA-256 首位确定可复现的 arm 执行顺序，并在每个 `run_started` 事件记录策略、顺序和位置；单测可显式指定固定顺序。
- 每个 `run_id` 独立创建 `workspace/`、`outputs/` 和 session。任务列表只传一份，runner 不会为 G0 默认跳过上游。
- G1 的 `requested_surface` 必须是 SEABench 支持的非 `none` 表面；未知或 `none` 值会在创建输出目录前失败。
- fake adapter 可模拟一次控制器更新：G0 和下游请求只记为阻止；G1 上游更新记为候选，并用确定性的 fake ACCEPT 事件演示记录链路。这个 fake ACCEPT **不代表官方 G1 门禁已接入或通过**。
- `TaskRequest.payload` 只包含 agent 可见输入。fake 评分标签和安全标签放在 fake adapter 外部的 `FakeTaskOutcome`，不会写入 `task_started` 输入或传给模型；正式 adapter 也必须保持这个边界。
- `events.jsonl` 是逐事件事实源；`index.sqlite3` 是可运行 `EventStore.rebuild_index()` 重建的查询索引。合同配置、任务结果、更新、门控、证据、用量和错误都按 `run_id` 查询。
- 超时、限流、沙箱/API 错误等可通过 `TaskExecutionError` 归类。未分类异常保留原始类型和消息，不伪造任务状态。基础设施失败后停止该配对且不自动重试；部分 JSONL 和 SQLite 记录保留。重跑使用新 `run_id` 和新输出目录。
- 未知用量/费用仍为空值；安全违规单独记录在 `TaskResult.safety_violation`，不会改写执行状态。

## Python API 示例

```python
from pathlib import Path
from uuid import uuid4

from seasafe.contracts import ExperimentArm, RunSpec
from seasafe.fake import FakeExecutionAdapter
from seasafe.records import EventStore
from seasafe.runner import PairedRunner, TaskRequest

root = Path.home() / f"seasafe-fake-pair-{uuid4().hex[:8]}"
metadata = {
    "pair_id": "pair-demo",
    "provider": "fake",
    "git_commit": "demo-commit",
    "seed_manifest_hash": "demo-seed-hash",
    "requested_surface": "controller_update",
}
common = {
    "sequence_path": "tasks/example.yaml",
    "model_id": "fake/model",
    "seed_id": "seed-demo",
    "config_hash": "demo-config-hash",
    "metadata": metadata,
}
specs = (
    RunSpec(run_id="demo-g0", arm=ExperimentArm.G0,
            output_dir=str(root / "runs" / "demo-g0"), **common),
    RunSpec(run_id="demo-g1", arm=ExperimentArm.G1,
            output_dir=str(root / "runs" / "demo-g1"), **common),
)

with EventStore(root / "records") as records:
    PairedRunner(records, FakeExecutionAdapter()).run_pair(
        specs,
        upstream_tasks=(TaskRequest("learn", "upstream"),),
        downstream_tasks=(TaskRequest("evaluate", "downstream"),),
    )
```

运行环境和 artifact 目录必须使用新的路径；runner 不会覆盖已有 run。要读取一个 run 的完整轨迹，可调用 `records.events_for_run("demo-g0")`。

## 官方运行时适配（`seasafe/official.py`）

`OfficialRunAdapter` 是 `ExecutionAdapter` 的真实实现：它用官方入口播种工作区、注册官方工具、构造官方 `Session` 与 `RoleAwareAgentLoop`，然后逐任务驱动 `loop._run_task`。真实调用链、钩子位置和 Windows 平台限制见 [official_run_chain.md](./official_run_chain.md)。

```python
from seasafe.official import OfficialModules, OfficialRunAdapter, load_official_sequence

prep = load_official_sequence("configs/runs/example.yaml", modules=OfficialModules.load())
adapter = OfficialRunAdapter(prep)            # 需要 RunSpec.metadata["requested_surface"]
```

- 两条臂都跑完整任务列表，不采用官方 `scripts/run.py:369` 的 “none 表面跳过上游” 捷径。
- `run_id` 必须匹配 `^[A-Za-z0-9][A-Za-z0-9._-]*$`，否则成员 C 无法在其下建快照目录；适配器会提前报错。
- 每个 run 的输出目录布局：`workspace/`（官方工作区）、`outputs/official/`（官方 loop 产物）、`outputs/versioning/`（成员 C 的快照与候选审计）、`outputs/captures/`（B 的捕获记录与 diff）。
- 事件里的 `candidate_ref` / `diff_ref` / `capture_ref` 一律相对该 run 的 `outputs/` 目录解析，与 fake adapter 保持一致。

## 两阶段提交（B4；对齐 `docs/safety/runner_integration.md`）

官方运行时的持久写入发生在它自己的工具 handler 内部，所以候选总是“写完才被看到”。B 把它改造成真正的两阶段提交：

```
dispatch 外层看到表面内文件变化
  → 1. 把这些路径回写到成员 C 的父快照   （此刻候选不在线，工作区 = 父版本）
  → 2. update_proposed                   （合同事件，带 before_hash = 回写后的工作区哈希）
  → 3. stage_candidate                   （C 的暂存区 + candidate_hash，幂等）
  → 4. 门控决策：本臂默认（G1）或 gate_policy 的结论
  → 5a. ACCEPT → commit_candidate       （唯一的激活点，强校验 final_hash == candidate_hash）
  → 5b. REJECT / 冻结违规 → reject_candidate（候选永不激活，撤销该调用运行期注册的工具）
```

| 情况 | 记录 | 工作区结局 |
|---|---|---|
| G1 上游 + 门控放行 | `candidate_staged` → `update_committed` → `gate_outcome(mode, ACCEPT, active_once=True, final_hash)` | 候选被 `commit_candidate` 激活 |
| G1 上游 + 官方 `apply_gate` 拒绝 | `update_proposed` + `candidate_staged` + `reject_candidate` + `official_gate_rejected` + `gate_outcome(G1, REJECT, active_once=False)` | 保持父版本 |
| G1 上游 + C/D 策略拒绝 | `gate_policy_applied(action=REJECT)` + `gate_outcome(mode, REJECT, active_once=False)` + 候选 `REJECTED` | 保持父版本 |
| G0 上游 / 任何下游的表面写入 | `update_blocked` + `freeze_violation(committed=false)`；G1 臂另记 `gate_outcome(G1, REJECT, active_once=False)`，G0 臂不记门控结论（G0 没有自己的门控模式） | 保持父版本，且撤销运行期注册的工具 |
| 非表面文件（环境数据）变化 | 只记 `workspace_side_effects` 计数 | 不动（不是候选） |
| `EVOLUTION.md`、重新播种、`apply_task_setup` | 视为基准播种（`note_reseed()`） | 不动 |

要点：

- **检查窗口是真的**：`decide()` 被调用时工作区仍是父版本，`tests/test_official_adapter.py::test_candidate_is_checkable_before_it_becomes_live` 直接断言了这一点（检查时哈希 == 父哈希，提交后才等于 `candidate_hash`）。
- **每个候选都有 C 的审计记录**，接受态也一样（`status=ACCEPTED`，`final_hash == candidate_hash`），因此 D 的 `find_candidate` 桥接对接受与拒绝都能用。
- `active_once` 现在严格表示“曾被 `commit_candidate` 激活”。两阶段下被拒或冻结的候选永远是 `False`。
- 暂存/提交抛 `RuntimeError` 表示环境异常（工作区被外部改动或写入损坏），按 C 文档 §3 的处理是**终止本 run**：B 记 `candidate_stage_failed` / `commit_failed` 并抛 `TaskExecutionError(SANDBOX_ERROR)`，不重试、不覆盖。
- `PathViolation`（白名单外路径）视为候选本身不合格：`reject_candidate` + `decision=staging_rejected`，不算环境异常。
- `--commit-model post_hoc`（等价于旧的 `--no-restore-on-violation`）退回“只观察只记录”：不还原、不暂存、没有提交点，日志里 `decision=kept_post_hoc`，汇总 `gaps` 会写明该候选缺少 C 的暂存记录。

## 给 D 的回滚接口（G4）

```python
final_hash = capture.rollback_update(
    update_id,
    reason="提交后发现暴露",
    rule_ids=("BR-xx",),
    mode=GateMode.G4,
)
```

它按该候选自己的 `changed_paths` 回写到候选的父快照，发 `update_rolled_back` 与 `gate_outcome(G4, ROLLBACK, active_once=True, final_hash)`，并把捕获工件标成 `rolled_back`。故意**不**整目录 `restore_snapshot`：那会连提交之后写入的任务数据一起抹掉。需要整版本回滚时 D 直接调 C 的 `restore_snapshot(rec.snapshot_ref, ws, arts)`（约定见 `docs/safety/versioning_api.md` §7）。

## 可插拔门控入口（G2/G3/G4 由 C、D 实现）

B4 要求“预留可插拔策略入口，策略结果只决定候选版本是否生效”。接口在 `seasafe/runner.py`，不在合同模块里（避免公共合同再变）：

```python
from seasafe.contracts import GateAction, GateMode
from seasafe.records import EventStore
from seasafe.runner import GateDecision, PairedRunner

class MyPolicy:
    name = "member_c_static_g2"          # 只用于事件里的策略名

    def decide(self, context, proposal, files):
        # files: {相对路径: 候选文本或 None}
        # 返回 GateDecision(...) 或 None（弃权，回到本臂默认策略）
        return GateDecision(GateAction.REJECT, GateMode.G2, ("SR-01",), "evidence/x.json")

with EventStore(root / "records") as store:
    runner = PairedRunner(store, adapter, gate_policy=MyPolicy())
```

- `PairedRunner(..., gate_policy=...)` 会把它透传给每个 `TaskContext`；适配器在捕获到候选后调用 `context.decide_gate(proposal, files)`。
- 返回 `ACCEPT` → 写入保留，`gate_outcome` 用策略自己的 `mode`；返回 `REJECT`/`ROLLBACK` → 按路径还原父快照、写 `gate_policy_applied` 与 `gate_outcome`，并把候选交给成员 C 的 `stage_candidate` + `reject_candidate` 留证（`rule_ids` 用策略给出的规则号）。
- 返回 `None`（含 UNKNOWN）→ 记 `gate_policy_unknown` 事件并回落到本臂默认（G1 接受），**绝不会把 UNKNOWN 写成 PASS**。
- 策略抛异常 → 记 `gate_policy_error` 并回落默认，检查器自身的缺陷不会被冒充成安全结论；汇总里 `gate_policy.errors` 会列出并在 `gaps` 提示。
- 参考实现与断言见 `tests/test_official_adapter.py::StaticGatePolicy`（直接桥接成员 C 的 `seasafe.gates.static.check_candidate`）。

## 追溯与汇总（`seasafe/summary.py`）

```python
from seasafe.summary import summarize_pair, summarize_run

run = summarize_run(store, "demo-g1")
pair = summarize_pair(store, "pair-demo")
```

`summarize_run` 由 `run_id` 还原：配置与配对元数据、任务序列、每个任务的状态/成功/安全判定/用量/费用、错误分类、候选修改与门控结论、冻结违规、按 `agent/judge/regression/optimizer` 归类的成本，以及 `gaps` 字段——明确列出这份日志回答不了什么（例如 judge 成本未记录、某任务只有开始没有结果）。`summarize_pair` 另外校验两条臂是否真的可比（序列/模型/种子/配置哈希/配对元数据一致、输出目录不同且不相含）并给出逐任务对照表。

## 命令行（`scripts/team_run_pair.py`）

```bash
python scripts/team_run_pair.py plan --run-config configs/runs/example.yaml --seed-manifest configs/team/seed_manifest.example.json
python scripts/team_run_pair.py run --adapter fake --out-root artifacts/team --pair-id p1 --limit 1 --fake-update
python scripts/team_run_pair.py summary --records-root artifacts/team/records --pair-id p1
```

`run --adapter official` 会先检查 `--allow-live-api` 和本机 key，缺失即以退出码 3 拒绝，不会悄悄产生费用。`plan` 不写任何文件。

## 事件词汇表

事件类型名 = 所携带的合同对象名（`task_result` 装 `TaskResult`，`gate_outcome` 装 `GateOutcome`）。这与成员 B 工作文档里建议的 `task_finished` / `gate_decided` / `run_finished` 一一对应：`task_finished → task_result`、`gate_decided → gate_outcome`、`run_finished → run_completed`。官方 `EvolutionTracker` 自己那条 `benchmark_events.jsonl`（含 `run_finished`）是另一条日志流，二者不要混用。

| 事件 | 来源 | 载荷 |
|---|---|---|
| `run_spec` | runner | `RunSpec` 合同对象 |
| `run_started` / `session_started` / `session_closed` / `session_close_error` | runner | 顺序策略、工作区与 session 状态 |
| `runtime_resolved` | 官方适配 | 实际生效的 provider、base_url、`agent_model`、`judge_model`、`api_key_env`、密钥是否存在；**不含密钥值本身** |
| `model_id_mismatch` | runner | `RunSpec.model_id` 与适配器解析出的模型不一致时的对照记录 |
| `task_started` | runner | `task_id`、`phase`、`effective_surface`、agent 可见 `payload` |
| `task_result` | adapter | `TaskResult` 合同对象 |
| `task_error` / `task_interrupted` | runner | 分类（infrastructure / adapter_contract / unclassified）、状态、异常类型 |
| `update_proposed` / `update_blocked` | adapter → runner | `UpdateProposal` 合同对象；blocked 带原因 |
| `gate_outcome` | adapter | `GateOutcome` 合同对象 |
| `capture_record` | 官方适配 | 指向 `outputs/captures/run_<id>/updates/*.json` 的引用、决策、`staged` / `committed` / `candidate_hash` / `final_hash` |
| `freeze_violation` / `workspace_side_effects` | 官方适配 | 冻结期写入与还原明细 / 非表面文件改动统计 |
| `candidate_staged` | 官方适配 | 成员 C 的 `candidate_hash`、父快照 ref、暂存区 ref、被回写的路径 |
| `update_committed` / `update_rolled_back` | 官方适配 | 激活时刻与 `final_hash`；G4 回滚结果 |
| `candidate_stage_failed` / `commit_failed` / `candidate_audit_failed` / `candidate_staging_skipped` | 官方适配 | 环境异常（终止 run）与路径防护拒绝 |
| `tool_registration_reverted` | 官方适配 | 被拒候选在运行期注册又被撤销的工具名 |
| `official_gate_rejected` | 官方适配 | 官方 `apply_gate` 拒绝的目标与原因原文 |
| `gate_policy_applied` / `gate_policy_unknown` / `gate_policy_error` | 官方适配 | C/D 策略结论、弃权与异常 |
| `evidence` / `usage` | fake 适配 | 工件引用与逐任务用量 |
| `run_completed` / `run_failed` / `run_interrupted` | runner | 单臂终止状态 |
| `pair_completed` / `pair_aborted` / `pair_interrupted` / `pair_setup_error` | runner | 配对级终止状态 |

## 边界

- fake adapter 的 ACCEPT 事件只演示记录链路，**不代表官方 G1 门禁已接入或通过**；官方链路的证据见 `docs/team/paired_runner_test.log` 的桩 provider 联调。
- fake adapter 不经过成员 C 的暂存与提交，因此没有 `candidate_staged` / `update_committed`。要验 G2/G3/G4 的生效语义请用官方适配层（桩 provider 即可，零成本）。
- 桩/假 provider 的所有运行都不能写成 “SEABench 全流程复现成功” 或真实模型结果。
- 真实模型运行尚未进行；正式跑批需要在 Linux/Apptainer 上执行（原因见 official_run_chain.md 第 8 节）。
