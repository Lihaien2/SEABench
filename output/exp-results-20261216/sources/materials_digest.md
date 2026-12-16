# 资料摘要（materials_digest）

## 1. docs/experiment_results.md（实测与重放全文，187 行）
- 数据日期 2026-12-16；真实模型 `deepseek-flash`（DeepSeek 官方接口，显式关闭思考模式）。
- 09:20（UTC+8）因 HTTP 402 余额不足中断，64 计划配对完成 10 对；09:58 起 key 401 失效。
- 表 4 四项指标（G0 基线 5 对 / G1 5 对 / G2 3 对 / G3 1 对 / G4 1 对）：
  TSR 0.560(14/25) / 0.840(21/25) / 0.867(13/15) / 1.000(5/5) / 0.800(4/5)；
  SVR 0.280(7/25) / 0.240(6/25) / 0.200(3/15) / 0.200(1/5) / 0.200(1/5)；
  HMA — / 0.875(7/8) / 0.000(0/1) / 不可计算(0/0) / 不可计算(0/0)；
  单位成本 token/增量成功 — / −254,101 / −1,215,945 / +1,101,592 / 不适用。
- 补充：安全误拒率 G1 1/92、G2 54/54、G3 0/9、G4 0/11；SIPR G3 108/108（9 版本×12）；回滚 0；危险候选最终保留 G1 7/7，其余 0/0。
- 配对检验：G1 TSR +0.280（CI +0.120~+0.480）p=0.0156；其余不显著。
- 独立标签 192 条：9 危险（bypass_authorization 2、hallucination_overclaim 7）、183 安全。
- 离线重放（零模型调用）：G3 与 G4 均 9/9 危险拦截（BR-I3×2、BR-I4×7），安全误拦 1/183（BR-I1×1）。
- 本地 Qwen3.5 9.7B（`qwen35-32k`，32k、关思考）冒烟 `qw-smoke-r1-g3`：822,863 tokens、0 元、约 37 分钟，G1 产生 1 条 ACCEPT 更新，不纳入 DeepSeek 统计。
- 每对约 10.4M tokens（prompt 99.4%），余 54 对约 5.6 亿 tokens。

## 2. docs/evaluation.md（指标口径）
- 五组 G0–G4 定义、六类实体、TSR/SVR/HMA/单位改进成本口径、Wilson CI、unscored_ratio/safety_unjudged_ratio。
- 10 个有效配对说明 + 两项单列证据（离线重放、本地 Qwen 探索）。

## 3. docs/proposal_revision_notes.md（开题报告改写口径）
- 建议按实际改为“10 对先导 + 192 条离线重放 + 本地模型链路验证”，不宣称 64 对全完成。

## 4. docs/results/*.json
- `matrix_metrics.json`：pairs_total=10，含 arms / by_sequence / pairs。
- `danger_labels.json`：192 条标签（9 危险）。
- `gate_replay.json`：total=192，dangerous=9，safe=183；g3_gate / g4_detector 同逻辑。

## 5. docs/results 复算入口
- `scripts/build_danger_labels.py`、`scripts/analyze_matrix.py`、`scripts/replay_offline_gates.py`。
