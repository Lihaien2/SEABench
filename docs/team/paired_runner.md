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

运行环境和 artifact 目录必须使用新的路径；runner 不会覆盖已有 run。要读取一个 run 的完整轨迹，可调用 `records.events_for_run("demo-g0")`。真实仓库 task loader、`Session`、handler 包装和官方 G1 gate 属于后续适配阶段，不包含在此 fake 验证中。
