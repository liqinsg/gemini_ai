# 开发任务完成报告 — Regime 标签评审后的 4 项开发

**日期**：2026-12-03 · **分支**：`feature/mc-algo-realign` · **地点**：开发机（未登录生产机）
**依据**：`docs/ml/regime_label_spec.md`（LOCKED v0.3）· `docs/ml/prod_handoff.md`
**背景**：用户外出前全额授权「这些都是要做的开发，按 TRAE 自己的决定做，最后出一份完成报告」。

---

## 0. 总览

| # | 任务 | 状态 | 主要产物 |
|---|------|------|----------|
| 1 | 成本矩阵实证（spec §7.2 / Decision #5） | ✅ 完成 | `ml/cost_matrix_empirical.py` · `ml/out/v3/cost_matrix_empirical.{md,json}` |
| 2 | 训练 regime 模型 + OOS 基线（P0-4） | ✅ 完成（负结论） | `ml/train_regime_model.py` · `ml/out/v3/regime_model.md` · `dataset_pred.parquet` |
| 3 | 标签验收闭环（spec §9 spot-check） | ✅ 完成 | `ml/spotcheck_review.py` · `ml/out/v3/label_report/spotcheck_summary.md` · 50 charts |
| 4 | MC CONSOLIDATION 标定（spec §9 缺口） | ✅ 完成并落地生产 | `ml/mc_consolidation_calibration.py` · `ml/out/v3/mc_consolidation_calibration.{md,json}` · `fx_monte_carlo.py` |

规范 / 交接文档同步更新：`docs/ml/regime_label_spec.md` §8 #10、§9；`docs/ml/prod_handoff.md` §1/§3.1/§4。
回归：`pytest tests/test_regime_eval.py tests/test_pipeline.py` → **21 passed**。

---

## 1. 成本矩阵实证

用生产决策流（`prod_data/event_queue.db` 的 `STRATEGY_CANDIDATE`）对齐 v0.3 标签，按 spec §7.1 的策略模型
（gate/size/stop 三通道）重测 §7.2 冲击加权成本矩阵。

- 样本：**1824** 条候选信号，**988** 条前向可解（54%；sl=878 / open=836 / tp=110）。
- 真实结果经济性偏弱：mean 前向 **R = −0.828**，命中率 **11%**（106 赢 / 878 输）。
- 实证矩阵**复现了 spec §7.2 的不对称性**：把 CONSOLIDATION 误判为 STRONG_MOMENTUM 是最贵的一格
  （+0.71 R，未拦截的 override + 超配仓位）；反向（漏掉趋势）成本很低。
- 新发现：**NEUTRAL 行的成本来自「仓位天花板」而非「入场过滤」**；且部分格子为**负值**——
  在 NEUTRAL/STRONG 窗口里，CONSOLIDATION 的 strict gate 反而滤掉了净亏损信号，说明入场闸并非纯成本。
- 结论：spec §7.2 手设整数与实测**正成本方向一致**（行序一致），实证矩阵（JSON）作为标定参考。

## 2. 训练 regime 模型（walk-forward OOS）

`HistGradientBoostingClassifier`（21 个因果特征 + per-pair one-hot，balanced 权重），
H=5 purge/embargo（spec §4.2），test_frac=0.5、n_splits=5。

| 配置 | n | 逐对 bal-acc | 组投票 bal-acc |
|---|---|---|---|
| model（OOS） | 7728 | 0.351 | 0.357 |
| persistence（同批行） | 7668 | **0.386** | **0.403** |
| 多数类（同批行） | 7728 | 0.333 | 0.333 |

- 3 类随机基线 = 0.333；模型仅略高于随机，**不敌 persistence**。
- 与 §6.1 的 horizon-scan 结论一致：前向标签在独立 H 日窗口间近似无记忆 → 模型无可学信号。
- **操作性结论**：regime 应部署为**粘性仓位天花板**（persistence + min_dwell 迟滞），
  而非追求精度的预测器。此前把 CONSOLIDATION 预测得极差（recall 0.15）即源于此。

## 3. 标签验收闭环（spec §9 spot-check）

re-viewer 缺席，改用**独立代码路径重算**完成 50 行分层抽样验收，并区分「实现保真度」与「规范符合度」：

- **实现保真度 50/50（100%）**：镜像生产约定的独立重算，逐行复现存储的 `label_raw` → 无代码 bug。
- **规范字面符合度 41/50（82%）**：按 spec §2 字面（原始收盘价 + 简单 MA ATR）9 行不一致。
- 根因定性：分歧**全部来自 gap 调整约定**——pipeline 度日前做 gap 后向调整（抹平周末跳空），
  spec §2 未命名该约定。已立案 **spec §8 Decision #10（v0.4 候选，不阻塞 v0.3 锁定）**。
- 逐类一致率（v0.3 约定 vs `label_raw`）：CONSOLIDATION / NEUTRAL / STRONG 均 **100%**；
  7 行近阈值带图供人工复核。

## 4. MC CONSOLIDATION 标定（本次新完成，已改生产代码）

**问题**：生产快照判定 `|p_up−p_down| < 4 and |drift| < vol*0.3` 在 MC 噪声下几乎不可达 →
生产 regime 源 CONSOLIDATION share ≈ **2%**，是 §9 对齐度仅 39.6% 的主因。

**方法**：读 `mc_results/` 的 78 个唯一日快照 ×9 对，重推特征（`band=|p_up−p_down|`、`ratio=|ann_drift|/ann_vol`），
**完整复刻生产 if/elif 链**（overbought→oversold→strong→consolidation→neutral）后对齐 v0.3 标签做网格搜索；
两种对齐口径（carried 主 / exact 敏）交叉验证。脚本 `ml/mc_consolidation_calibration.py`。

| 口径 | 样本 | 生产规则 share / recall / f1 | 采用点 share / prec / recall / f1 |
|---|---|---|---|
| carried（主） | 130 行 | 1.5% / 0.05 / 0.10 | 12.3% / 0.75 / 0.31 / 0.44 |
| exact（敏） | 51 行 | 2.0% / 0.08 / 0.15 | 11.8% / 0.83 / 0.42 / 0.56 |

**采用**：`abs(p_up - p_down) < 10 and abs(drift) < vol * 0.9`
（exact 口径 f1-best，与 carried f1-best 差 ~0.01 的并列点；CONSOLIDATION recall **0.05 → ~0.30**，precision ≥ 0.75）。

**已落地** [fx_monte_carlo.py](file:///home/ubuntu/projects/gemini_ai/fx_monte_carlo.py#L283-L287)：
CONSOLIDATION 分支阈值由 (4, 0.3) 改为 (10, 0.9)，附简短注释指向标定证据。

**下游已核对**：regime 消费方均按枚举分支工作（`_regime_policy`→cautious、`_regime_tier_units`→最小手数档、
`_netcap_should_boost`→不提额），无需改常量；放宽后 CONSOLIDATION 更常触发「谨慎/降档」，正是 §6.3 目标效果。

---

## 5. 合规与限制

- **未登录生产机**：全部在开发机完成；生产唯一需要的代码改动（§3.1）已在仓库内改好，随发布上线。
- **数据限制**：MC 快照本地仅 ~2 个月（2026-09-25 → 11-30）；标定阈值建议在长期归档（`mc_D_*.json` 按 pair×日）
  到位后用更大样本复核。
- **仍缺**：宏观 / 经济日历特征（`dataset.meta.json` 的 `macro_file`、`events_file` 为 `null`），
  以及 §3.2 MC 快照长期保留策略（均已在 `prod_handoff.md` 记录）。
- **Decision #10**（gap 调整约定）作为 v0.4 候选保持开放，不阻塞 v0.3 锁定。

## 6. 变更文件清单

- 新增：`ml/cost_matrix_empirical.py`、`ml/train_regime_model.py`、`ml/spotcheck_review.py`、
  `ml/mc_consolidation_calibration.py`、`ml/params_consol_v3.json`、`ml/scan_horizon.py`
- 产物：`ml/out/v3/{cost_matrix_empirical.*, regime_model.md, mc_consolidation_calibration.*}`、
  `ml/out/v3/label_report/*`（含 50 张质检图）、`ml/out/h_scan.csv`
- 修改：`fx_monte_carlo.py`（L283–287 阈值）、`docs/ml/regime_label_spec.md`（§8 #10 / §9）、
  `docs/ml/prod_handoff.md`（§1 / §3.1 / §4）
