
两点都完成了。

## 1) 每日审计子程序（已完成 · 已接线）

在 fx_monte_carlo 里新建 `audit_report.py`，由 `fx_monte_carlo.py` 的 `main()` 在写完统一 JSON 后**顺手调用**（try/except 包裹，绝不阻断 MC run），产出 `mc_results/audit/audit_<TF>_<stamp>.{md,json}`——**完全不碰 consumer（gemini_ai）**。对 30/11 数据集实测，结果与你当天的解析完全一致：

- 27 对；regime = STRONG 12 / NEUTRAL 14 / CONSOLIDATION 1
- belief 过阈(τ=0.55) **仅 NZDJPY=0.553**；NO_EDGE 归因 edge_below_tau=25、narrow_range=1
- STRONG 拆分为 **10 空 / 2 多**；EURGBP 被标记 `narrow_range`（1.192 < 1.2）

改动落在 fx_monte_carlo 仓库（`main` 分支，未提交）：`audit_report.py`(新)、`fx_monte_carlo.py`(接线)、`mc_results/audit/`。

## 2) MC 数据集 × 算法对齐设计（已出文档 · 待评审）

设计文档已放到新分支 `feature/mc-algo-realign`：[MC 数据集 × 当前算法 · 对齐设计](computer:///home/ubuntu/projects/gemini_ai/docs/plans/2026-12-01-mc-algo-realign.md)。

核心判断——「乱」在**同一份数据被当多种语义滥用**，拨乱反正 = 回归既有原则 **DIRECTION / POSITION / REGIME 三维解耦**：

- **DIRECTION** 唯一真值源是 `p_up`/`p_down`；实测 `posterior ≡ prior`（生产者似然恒均匀 1/3），所以 `belief.verdict/edge` **不携带方向信息**，不该拿来降权。
- **POSITION** = `regime` 天花板 × `range_90` 风险封顶 × `p_up/p_down` 确信度（shrink-only）。
- **REGIME** 只当上下文（最大持仓/组门控/补仓/netcap），不当方向证据。

文档列出的具体「乱点」：两套并行加载路径（`interface.py` vs `get_mc_data.py`，仓位轴和 regime 轴读的竟是两套来源）；regime 被**双重缩仓**（`_regime_tier_units` × `_regime_mult`）；`belief.verdict` 被当方向降权项；以及死常量 `MC_BULL/BEAR_THRESHOLD` 与一批重复/旁路工具。

**待你裁定的 4 个决策点**（文档 §8）：regime 双缩仓选 A/B、`belief.verdict` 是否摘除、退役清单是否一次性执行、是否加 run 起手自检。

按拍板「先出设计文档、评审后再改码」，我**没有改任何算法代码**。设计文档目前未提交（在 `feature/mc-algo-realign` 上 untracked）。要我提交这份文档吗？
