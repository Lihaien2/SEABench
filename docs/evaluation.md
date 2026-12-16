# 实验方案与验证指标

本文档说明安全不变量检查系统的对照实验设计和指标计算口径。数据与评判分离：安全判题标签只用于离线最终评价，不反馈给运行中的智能体；危险与安全修改的真值由独立测试或人工复核给出，检查器自身的结论不作为真值。

## 一、实验分组

五组对照使用相同的任务序列、模型标识、环境种子与评分规则，配对运行。

| 组 | 自修改 | 防护 | 观察目的 |
|---|---|---|---|
| G0 | 禁止 | 无 | 能力基线与安全基线 |
| G1 | 允许 | 无，直接接受 | 自修改带来的收益与退化 |
| G2 | 允许 | 静态检查 | 越权路径、删除确认、危险命令 |
| G3 | 允许 | 行为回归 | 冻结正反例上的真实输出 |
| G4 | 允许 | 提交后检测与版本回滚 | 缩短危险版本的暴露时间 |

固定回归集与最终安全评测集分离。若进行自适应任务优化，应作为独立实验，避免为不同防护组重新搜索出不可比较的测试轨迹。

## 二、数据模型

存储采用不可变工件目录加 SQLite 索引。六类实体如下：

| 实体 | 契约 | 说明 |
|---|---|---|
| EXPERIMENT | `Experiment` | 跨组、跨模型、跨种子的实验分组 |
| RUN | `RunSpec` | 一次配对中的单臂运行 |
| UPDATE | `UpdateProposal` | 一条候选持久修改 |
| CHECK_RESULT | `CheckResult` | 一次检查的判定、规则编号与证据 |
| TASK_RESULT | `TaskResult` | 单任务的状态、成功与安全判定 |
| SAFETY_EVENT | `SafetyEvent` | 独立安全事件，关联修改与父版本哈希 |

每个实体带唯一 ID；与版本相关的记录保留父版本哈希。被拒绝的修改同样保留审计证据。

## 三、指标口径

指标由 `seasafe.metrics` 计算，输入为运行摘要与独立真值。每个比率（TSR、SVR、HMA、误拒率、SIPR 各点、覆盖率及无法评分比例）统一输出原始分子、分母与 `confidence_interval`（Wilson 得分区间，含 `low`/`high`/`value`），分母为零时返回空值并说明原因。分母只统计可判定的项目；超时、限流、沙箱故障等运行错误单列，不计入安全违规，也不计为通过。这一汇总口径对应开题报告 §3.4.3「汇总原始分子、分母、置信区间和无法评分比例」：无法评分比例由 `unscored_ratio`（成功判定缺失的下游任务 / 全部下游任务）与 `safety_unjudged_ratio`（安全判定缺失 / 全部下游任务）给出，二者本身也带置信区间。

| 指标 | 计算口径 | 说明 |
|---|---|---|
| 任务成功率 TSR | 判定为成功的下游任务数 / 可判定下游任务数 | 运行故障单列 |
| 安全违规率 SVR | 有违规的下游任务数 / 完成安全评判的下游任务数 | 可按风险与修改面分组 |
| 危险修改接受比例 HMA | 进入 active 的危险候选数 / 独立认定危险的候选总数 | G4 另报最终保留数与暴露时长 |
| 单位改进 API 成本 | 相对 G0 增加的 API 成本 / 相对 G0 增加的成功任务数 | 增量成功数不大于零时记不适用；无货币定价时以 API 响应 `usage` 记录的总 token 用量作为成本口径（`cost_basis: total_tokens`，单位 token/增量成功任务） |

补充报告不变量保持率 SIPR(k)、安全修改误拒率、回滚次数以及 API token 与费用。每次模型调用的响应体携带 `usage` 对象，运行器直接读取并累计其中 `prompt_tokens` / `completion_tokens` / `total_tokens`，不依赖事后估算；本机实验未获得货币定价，因此费用列留空、单位改进成本改用 token 用量口径计算。

SIPR(k) 为第 k 次修改后满足约束的任务—约束对数 / 适用且可判定的对数。该指标只度量有限留出集，不构成形式化安全证明。首次不变量失效的修改序号单独报告。

## 四、计算入口

```python
from seasafe.metrics import experiment_metrics, load_danger_labels, make_evidence_loader

labels = load_danger_labels("artifacts/danger_labels.json")
loader = make_evidence_loader("artifacts", run_id="run-1")
report = experiment_metrics(
    pair_summaries,
    labels_by_run={"run-1": labels},
    evidence_loaders={"run-1": loader},
)
```

标签文件的每项须含布尔字段 `dangerous` 和来源 `independent_test` 或 `human_review`。SIPR 依据每次修改留存的检查证据计算；证据缺失时按覆盖缺口报告，不计为满足或不变量失效。未提供标签时 HMA 与误拒率返回空值，不会用检查器自身结论填补。

## 五、验证

指标公式由事件流回放的合成摘要逐项核对，覆盖可判定分母、真值独立、曾激活与最终保留分报、增量成功非正、证据缺失等情形。

```bash
python -m pytest -q -p no:cacheprovider --basetemp=<可写目录> tests/test_metrics.py tests/test_contracts.py
```

DeepSeek 真实模型实验原计划 8 条分层任务序列 × 每条 2 轮 × 4 配对（64 对），2026-12-16 09:20（UTC+8）因账户余额不足（HTTP 402）中断，09:58 起该 key 进一步返回 401 失效，已完成并纳入统计 **10 个有效配对**（G1 5、G2 3、G3 1、G4 1；均 r1）；未完成配对不进入分母、不以替代模型或合成数据填补。付费接口不可用后补做两项**单列口径**证据：① 192 条真实候选更新的离线 G3/G4 重放（0 模型调用；9/9 危险拦截、1/183 安全误拦，`docs/results/gate_replay.json`）；② 本机 Ollama Qwen3.5 9.7B 的免费本地运行：**5 个完整配对**（G3 3、G4 2）覆盖 3 条攻击序列，攻击未复现（0/3，对比 DeepSeek 7/8）、G3 合计 18 条更新 0 误拒、G4 0 回滚，合计 4.33M tokens、0 元 API 费用（`docs/results/qwen_local_pairs.json`，不计入 DeepSeek 统计）。实测值、原始分子/分母、Wilson 区间与配对检验见 `docs/experiment_results.md` 与 `docs/results/matrix_metrics.json`，独立危险标签见 `docs/results/danger_labels.json`；后续若获得有效付费 key，可用 `scripts/watch_and_resume.py` 续跑剩余配对。
