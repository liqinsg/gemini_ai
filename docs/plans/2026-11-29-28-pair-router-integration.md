# 28 对综合强弱（Global Router）接入实施计划

**Goal:** 在不改变现有 `scheduled_runner_v3.py` 实盘决策的前提下，分阶段把「28 对横截面强弱 + 长短期多周期综合」引入系统：先只读影子，再仲裁影子，再受控并入排序，最后才扩展为分组策略模板。

**Architecture:** 五层结构 —— 统一快照层 → 横截面强弱层 → 候选仲裁层 → 风险预算层 → 现有执行/出场层。新增能力以独立模块 + 影子记录承载，通过 env 开关默认关闭；任何参与下单的改动必须先有样本外影子证据，并经 Owner 批准。

**Tech Stack:** Python 3.12（`~/miniconda3/envs/ai-sprint/bin/python3.12`）、oandapyV20、numpy/pandas、scikit-learn、PyYAML、pytest。

**状态：** PLAN · v1.4 · P1/P2/P3 已落地（2026-11-29，见 §7/§7.1/§7.2；P3 为纯计算 + 影子，执行链接入待批准）；已 rebase 合并上游 Step 3a（`b915e33`），P2 缺口实现收为 `router_v115_overlay.py` 覆盖层；P4 待批准
**日期：** 2026-11-29
**性质：** 分析 + 实施计划。本文档本身不改交易代码；标注 `implemented`（已在代码中）/ `observed`（日志观察到）/ `proposed`（拟新增）。生产路径改动按 `docs/Development_plan.md` 纪律：先契约批准，再动代码。

**配套既有文档（不重复其契约正文）：**
- `docs/Global_Portfolio_Router_v1_1_5.md` — Router 目标设计（v1.1.5 待实现项清单）
- `docs/RISK_SIZING_CONTRACT_DRAFT.md` — 风险金额化定仓契约（DRAFT 未批准）
- `docs/EXIT_ARBITRATION_CONTRACT_DRAFT.md` — 出场仲裁契约（DRAFT 未批准）
- `docs/Development_plan.md` — Stage C 影子遥测先例与阶段纪律

---

## 0. 一页结论（TL;DR）

1. **现状（implemented）**：主 runner 只用 12 对（`config.py:127` STRENGTH_PAIRS）× 6 货币强弱矩阵（`utils/strategy_helpers.py:190`），按 JPY/USD/CHF 三个 quote 组生成信号，篮子排序后下单。28 对 Router（`global_portfolio_router_v1_1_4.py`）是**独立原型**：离线自测全通过，但**没有被 runner import**，下单调用被注释（`global_portfolio_router_v1_1_4.py:726-728`）。
2. **推荐路径**：影子优先、四层递进 —— **P0 记录链闭合 → P1 28 对只读强弱影子 → P2 仲裁影子 + 反事实样本 → P3 风险预算改造（依赖 Doc A/B 批准）→ P4 受控并入排序与分组策略模板**。不要直接让 Router 接管下单，也不要先手工维护 28 套策略参数。
3. **三条前置硬约束**（否则 28 对择优无法验证优劣）：
   - ① 逐笔决策记录链闭合：候选信号 → 订单参数 → broker 接受/拒绝 → 成交 → SL/TP/退出 → 实现盈亏与成本；
   - ② 风险金额化定仓（NAV × Risk% ÷ SL 距离，含账户币→报价币换算）；
   - ③ 被过滤/拒绝候选的反事实样本（记录假设入场与统一退出后的结果）。
4. **ML 定位**：现有 SVM 过滤器默认关闭且存在标签/验证缺陷，先修复并做 walk-forward challenger 评测；贝叶斯/树模型作为同框架对照，不先做多模型 regime 切换。LLM 只做**每日离线复盘 + shadow 结构化审查**，不做同步开仓批准器。
5. **本周可交付（全部只读/影子）**：决策表 schema 与 writer、28 对只读强弱模块与测试、Router 信号适配与影子接线、ML 评估脚本、数据盘点报告。

---

## 1. 事实基线（源码核查，2026-11-29）

### 1.1 主交易链路（implemented）

| 环节 | 现状 | 证据 |
|---|---|---|
| 交易对范围 | 12 对 STRENGTH_PAIRS；`config_bot.ALL_PAIRS` 同为 12 个 Yahoo 代码 | `config.py:127-140`；`config_bot.py:15-19` |
| 强弱矩阵 | 6 货币（USD/EUR/GBP/AUD/JPY/CHF；无 NZD、CAD）；H1×1 / H4×3 / H8×6 加权；动量 = 快/慢周期原始涨跌幅%；无 Z-score、无跨周期状态平滑、无 ATR 归一 | `utils/strategy_helpers.py:152-215`；`config.py:126,141-148` |
| 分组 | JPY / USD / CHF 三个 quote 组；组内 pair 由 STRENGTH_PAIRS 按后缀派生；JPY 组可经 env 黑名单缩减 | `config_bot.py:71-79`；`scheduled_runner_v3.py:2829-2864` |
| 信号生成 | `BaseCurrencyTrendStrategy.generate_signals()`：强弱排序 → dominance 过滤 → MA 跨周期共识 → MACD/新闻/ML 门 → SL/TP | `custom_strategy_v3.py:478-970` |
| 信号字段 | `{pair, action, bar_time, entry, stop_loss, take_profit, strength_score, risk_reward, reasoning, override_source/type/ratio, priority}` | `custom_strategy_v3.py:954-969` |
| SL（ATR 路径） | ATR z-score 选倍数：低波 1.8 / 常态 2.2 / 高波 2.8；STRONG_MOMENTUM 下禁止收紧到 2.2 以下 | `custom_strategy_v3.py:780-818`；`config.py:176-178` |
| TP | `ATR_RR_MULTIPLE` 默认 **6.0**（`config.py` 无该键，走 `getattr` 默认）；ATR 路径 `tp = sl × 6.0`；结构分支同样被 6R 尾目标覆盖，再由周线支撑/阻力方向**缩短**（不会放大）；`MIN_RR=1.2` 兜底拦截 | `custom_strategy_v3.py:248,819,923-949`；`config.py:63,179` |
| 注 | `JPY_ATR_RR_MULTIPLE = 2.0`（`config.py:179`）属于旧 JPYTrendStrategy，**v3 不读取**，勿误认为当前生效参数 | `custom_strategy_v3.py:248` |
| 篮子选择 | `_pick_global_basket`：按 `abs(strength_score) × MC 权重` 排序；整数单位净暴露按货币封顶（`CROSS_MAX_NET_PER_CCY`，base+quote 双侧）；override 独立通道上限 | `scheduled_runner_v3.py:4245-4422` |
| 下单执行 | `_execute_single_signal`：dry-run 直接返回；live 经单主机互斥、override 通道上限等检查后提交；SL/TP 取信号字段 | `scheduled_runner_v3.py:4428-4570` |
| 仓位规模 | 固定 lot × 动态仓位 × MC 概率缩仓；**未按 NAV 与 SL 距离折算风险金额**；MC 数据无效时 `FAILCLOSED_SKIP=False` → 以 `F_LO=0.25` 缩仓继续（不是拒绝开仓） | `config.py:379-396`；`utils/prob_zone_sizing.py:440-490`；`docs/RISK_SIZING_CONTRACT_DRAFT.md:222` |
| 出场 | broker SL/TP + scale-out（+1R 平 50% / +2R 平 50%）+ weak-strength 主动退出 + runner 提前退出门槛；无统一仲裁、无统一退出原因归因；override 交易部分路径只依赖 broker SL/TP | `config.py:406-423`；`docs/EXIT_ARBITRATION_CONTRACT_DRAFT.md` |
| ML 过滤器 | `utils/ml_confirmation.py`：RBF SVM + `CalibratedClassifierCV(ensemble=False)`，按 pair 缓存；`ENABLE_ML_CONFIRMATION=False`、`ENABLE_ML_WEIGHTED_DOMINANCE=False` → 当前不参与决策；调用点为非 override 信号门，关闭时 `should_avoid_pair` 返回 `(False, "")` | `utils/ml_confirmation.py:206-225,326-329`；`config.py:187-196`；`custom_strategy_v3.py:726-733` |
| XGBoost | `utils/trade_model_xgb.pkl` 与 `WEIGHT_XGB` 配置属于旧/独立策略（`ml_forex_strategy.py`、`calc_weighted_score.py`）；**v3 执行路径未加载该模型** | `ml_forex_strategy.py:419`；`config_bot.py:182-317` |

### 1.2 Router 原型（implemented，但孤立）

`global_portfolio_router_v1_1_4.py`（旧文件 `global_portfolio_router.py` 为无 P8/P9 的前一版，建议迁移后归档）：

- **已实现并离线自测通过**：28 对 universe 从 `trading_data.yml` 读取（`PAIRS_FROM_FILE=True`），加载校验通过（实测 `[Universe] loaded 28 pairs`）；per-pair 时间框架配置（`PAIR_TIMEFRAME_CONFIG`，12 个显式配置 + DEFAULT 回退）；ATR 归一化斜率动量 → 货币 bucket 均值 → **Z-score** → EMA 衰减；横截面 FinalScore = 0.40·Raw + 0.35·tanh(Align) + 0.15·Space(含 timeframe 惩罚 1.0/0.85/0.5) + 0.10·Cost；alignment 硬否决；net 风险单位暴露帽；相关性检查；ShadowEngine + MetaController（三连胜、Sharpe 且回撤、单参数提升）；`size_units(risk, sl_distance)` 与输入校验；`REQUIRE_SL`、`DRY_RUN` 默认开；P8 每对 bar-close 触发、P9 yml 读取；自测 8 组全部 PASS。
- **关键缺口（implemented = 未具备，对照 `docs/Global_Portfolio_Router_v1_1_5.md` §8）**：
  1. **gross 暴露帽未实现**：只有 net（`global_portfolio_router_v1_1_4.py:314-325`），无法识别 EUR_USD 多 + USD_CHF 空对 USD 的双向叠加；
  2. **覆盖闸只在并行快照路径生效**（`:557-572`），顺序路径不检查；且只数 pair 数（`MIN_COVERAGE=24`），不校验货币覆盖；
  3. **相关性检查缺失数据时 fail-open**：收益序列不足 20 根直接 `continue`（`:263-273`），目标应为保守阻断并记录数据缺口；
  4. **成本分用候选对自身 ATR**，未统一到 H1 ATR（`:595-596,712-716`）；
  5. Z-score 平滑分母用 `std + 1e-9`（`:231`），目标 `max(std, 1e-6)`；`TIME_BASED_EMA` 默认关（`SW` 类 `:69`）；
  6. **拒绝候选无反事实结果记录**；shadow 仓位固定 tick 到期，无真实退出规则（`SHADOW_HOLD_STEPS=12`）；
  7. `size_units` 不做账户币 → 报价币换算（如 USD 账户交易 JPY 对）（`:639-650`）；
  8. 下单路径被注释（`:726-728`），未对 practice 验证过；无 429 重试与单 tick 共享缓存；约 60–80 次请求/tick 的速率风险未实测；
  9. **未接入 runner**：全仓 grep 无任何 import；`tests/` 目录无 router 测试文件。

### 1.3 数据现状（observed）

| 数据源 | 内容 | 局限 |
|---|---|---|
| `logs/shadow_entry_20261122_*.jsonl` | CYCLE_SHADOW 周期快照：`basket_size=0`、6 货币 `global_scores`、持仓列表（**含 ETH_USD / SPX500_USD / XAG_USD / SG30_SGD 等非 FX 持仓**）、`portfolio_risk_amount: null`、`risk_nav_available: false` | 无 ENTRY_DECISION 逐信号记录；无成交/SL/TP/退出结果；非 FX 持仓不得计入 FX 暴露 |
| `logs/lots_sizing_shadow_20261122.jsonl` | 4 条 USD_JPY BUY，全部 `advisory_invalid`、概率字段 null、`size_scale=0.25` | 不能证明 MC 概率有效；缺历史样本 |
| `daily_results/daily_mc_*.json` | 16 对 × 2 天（20260908 / 20260909） | 与 11 月 runner 日志无法做入场时点匹配；cron 7 天清理（`crontab:13`）；非 28 对全覆盖 |
| `mc_results/mc_D/W_all_pairs_20260916_*.json` | 聚合 D/W 两份，29 个 pair 键，含 `p_up/p_down/regime/range_90` | 历史聚合快照，非逐时点可用；不能替代 as-of 概率流 |
| `utils/daily_results_profile4/*_log.csv`（20260902/03） | 96 条信号、41 条 trade 行；31 条可解析盈亏，其中 28 条退出原因为 AUTO_ROTATION | 旧策略旧 profile；只适合核查记录完整性与退出结构，**不能用于评价当前 V3** |
| `logs/post_exit_gate_live.jsonl`、`logs/arm/jpy_weighted_gate_shadow.jsonl` | 退出门与 JPY 门影子记录 | 与决策表 schema 尚未对齐 |

---

## 2. 目标架构：28 对综合强弱如何落地

### 2.1 分层图（proposed）

```
[数据] 28 对 closed-bar 统一快照（共享缓存 + 429 退避；覆盖闸：pair 数 + 货币覆盖）
   ↓
[强弱] per-pair 多周期 ATR 归一化斜率 → 货币横截面 Z-score → 时间基 EMA 衰减（长短期融合）
   ↓
[候选] 现有 v3 信号（12 对）＋ 28 对扩展候选（影子生成、不发单）；统一 Candidate 字段
   ↓
[仲裁] Router FinalScore + alignment 否决 + net/gross 风险单位暴露 + 相关性闸（先 shadow）
   ↓
[风险] NAV 风险金额化 sizing（Doc A）＋ MC 概率（仅缩仓/门控，不改方向 SL/TP）
   ↓
[执行] 现有 _execute_single_signal + Doc B 统一出场仲裁（只接收仲裁通过的候选）
```

### 2.2 两条「28」必须分开

- **28 对横截面强弱矩阵**（每 tick 计算、用于排序与 alignment 否决）：低风险，P1 先行。
- **28 对入场信号生成**（每对都过入场门并可下单）：高风险，必须在 P2 反事实证据与 P3 风险预算改造完成后，于 P4 逐步放开；先放开高流动性主流对，再放交叉盘。

### 2.3 与现有代码的映射（proposed 改动点）

| 层 | 新增/修改 | 说明 |
|---|---|---|
| 快照 | `utils/market_snapshot_28.py`（新） | 封装 `fetch_candles`、共享 tick 缓存、429 退避、覆盖闸；供强弱与 Router 复用 |
| 强弱 | `utils/strength_matrix_28.py`（新） | 输出 8 货币（USD/EUR/GBP/AUD/JPY/CHF/NZD/CAD）Z-score 强弱 + 每对动量；与现有 6 货币矩阵并排影子输出，不替换 `build_strength_matrix()` |
| 适配 | `utils/router_adapter.py`（新） | v3 信号 dict ↔ Router `SignalCandidate` 双向映射；补 `returns_series/atr/raw_score/space_score/cost_score/timeframe` |
| 仲裁 | `global_portfolio_router_v1_1_5.py`（新，从 v1_1_4 补齐 §1.2 缺口） | 默认 `DRY_RUN=True`、`ENABLE_ROUTER_ARBITRATION=False`；影子模式只产出决策日志 |
| 风险 | 接 `RISK_SIZING_CONTRACT_DRAFT.md` | 风险单位暴露、gross 帽、NAV sizing、币别换算 |
| 执行 | `scheduled_runner_v3.py` 最小接线 | P2：影子调用 `select_best_trade` 写日志；P4：通过 env 把 Router 排序分并入 `_pick_global_basket` 权重，旧逻辑保持回退 |
| 数据 | `utils/decision_table.py`（新，影子） | 统一决策表写入（P0） |

---

## 3. 分阶段路线图

> 每个阶段的开关默认关闭；验收以影子数据为准；任一阶段不达标即停在该阶段，不进入下一阶段。提交粒度：一个 Task 一个 commit。解释器：`/Users/liqin/miniconda3/envs/ai-sprint/bin/python3.12`。
>
> **测试基线说明（2026-11-29 实测）**：`pytest tests/` 全量为 398 passed / 123 failed / 27 errors / 8 skipped，失败集中在既有网络、时序与 cwd 相关用例，属改动前基线。新任务验收以**目标测试文件通过 + 相关既有测试不新增失败**为准，不以全量绿为门槛；每个任务在 commit 前记录基线对比（`pytest <目标文件> -v` + 受影响相邻文件）。

### P0 — 记录链闭合（地基，不改交易路径）

**目标**：让每一个候选信号（含被拒绝的）都可被事后评价。

**任务**：
- T0.1 定义统一决策表 schema（JSONL）：`cycle_id, ts, pair, side, source(strategy group/router), strength_score, alignment, raw/space/cost 分, timeframe, regime, mc{p_up,p_down,state}, atr, spread, entry, sl, tp, units_plan, decision(ACCEPT/REJECT/DEFER), reject_reason, broker_order_id, fill_price, exit_reason, exit_ts, realized_R, costs`。
- T0.2 `utils/decision_table.py`：append-only writer，影子模式写 `logs/decision_table_*.jsonl`；不读写生产 `risk_state.json`（沿用 Stage C 边界纪律）。
- T0.3 MC 数据 as-of join 校验：记录信号时刻所使用的 MC 文件 `generated_utc`，断言 `entry_ts - generated_utc ≤ MC_MAX_AGE_HOURS`（`config_bot.py:38`，当前 24h），过期标记 `STALE_MC`，禁止拿事后文件回填。
- T0.4 反事实池骨架：被 REJECT 候选记录假设 `entry/sl/tp`，按统一退出规则在 N 根 H1 后结算（先离线批量，后在线影子）。

**Files**：Create `utils/decision_table.py`、`tests/test_decision_table.py`；Modify `scheduled_runner_v3.py`（仅在影子分支 append，env `DECISION_TABLE_SHADOW=True` 默认开/默认写独立文件）。
**验收**：① 单元测试覆盖 schema 必填字段与 append 幂等；② 一个 dry-run 周期产出含 REJECT 行的 JSONL；③ MC 时间戳校验测试通过；④ 现有下单路径零行为变化（`git diff` 生产分支无执行路径改动）。
**回滚**：env 关闭 writer；文件独立，直接删除日志目录。

### P1 — 28 对只读强弱影子（本次「引入 28 对综合考量」的主体第一步）

**目标**：每周期产出 28 对横截面强弱矩阵，只观察、不参与下单。

**任务**：
- T1.1 `utils/strength_matrix_28.py`：
  - 读取 `trading_data.yml` 28 对；每对按 `PAIR_TIMEFRAME_CONFIG` 取 primary + confirm 周期 closed bars（`CLOSED_BARS_ONLY` 原则）；
  - 动量 `M = Σ w_tf · slope(close, tf) / ATR(tf)`（OLS slope；ATR 先实现 true-range 备选开关）；
  - 货币 bucket：base `+M`、quote `−M` → 横截面 Z-score（分母 `max(std,1e-6)`）→ 时间基 EMA（`HALF_LIFE_SEC=6h`，`TIME_BASED_EMA` 影子默认开）；
  - 长短期融合：短期（H1/M30）与长期（H4/D1）权重按 pair 配置，输出同时保留 `short_score / long_score / blended_score` 三列，便于事后比较哪种融合更稳。
- T1.2 覆盖闸：有效对 < 24 或任一主要货币（USD/EUR/GBP/JPY）缺失 → 本周期标记 `SNAPSHOT_INCOMPLETE` 并跳过矩阵落库（不阻断旧 runner 主流程）。
- T1.3 影子输出：`logs/strength_28_YYYYMMDD.jsonl`，每周期一行：28 对动量、8 货币强弱、short/long/blended、覆盖率、耗时、429 重试次数；控制台并排打印旧 6 货币矩阵与新 28 对矩阵摘要。
- T1.4 对照报告脚本：Spearman 秩相关（旧矩阵货币排名 vs 新矩阵同货币排名）、覆盖率分布、强弱 Top3/Bottom3 稳定性（跨周期换手）。
- T1.5 测试：`tests/test_strength_matrix_28.py`（离线合成蜡烛：Z-score 符号方向、EMA 时间衰减、覆盖闸阈值、28 对全缺失/部分缺失）。

**Files**：Create `utils/market_snapshot_28.py`、`utils/strength_matrix_28.py`、`tests/test_strength_matrix_28.py`；Modify `scheduled_runner_v3.py`（主循环调用影子函数并 `try/except` 包裹，失败仅告警）。
**验收**：① practice 环境连续 ≥10 个交易日影子运行，覆盖率 ≥24/28 的周期占比 ≥90%；② 合成数据测试全绿；③ 报告产出旧/新矩阵相关性与换手统计；④ 对下单决策零影响（影子开关断开后输出与基线周期一致）。
**回滚**：`STRENGTH_28_SHADOW=False`（默认）即完全不执行。

### P2 — 仲裁影子 + 反事实样本

**目标**：让 Router 对「如果由它选」给出选择，与实际 basket 选择对照，积累反事实结果。

**任务**：
- T2.1 `utils/router_adapter.py`：v3 信号 → `SignalCandidate{pair, side, raw_score, space_score, cost_score, timeframe, returns_series, atr}`；`raw_score` 由 `strength_score/risk_reward/mc_conflict` 归一映射（常量映射表，不引入新调参自由度）。
- T2.2 补齐 Router v1.1.5 缺口（`global_portfolio_router_v1_1_5.py`）：gross 暴露帽 `max_ccy_gross_units=3.0`；通用覆盖闸（顺序+并行路径统一执行，含货币覆盖校验）；相关性缺失数据保守阻断并记 `CORR_DATA_MISSING`；成本分统一 H1 ATR；Z-score 分母 floor；`TIME_BASED_EMA` 默认开；`size_units` 预留币别换算接口（P3 实现）。
- T2.3 影子仲裁：每周期 `select_best_trade()` 结果写入 `logs/router_shadow_*.jsonl`：胜出候选、完整 rejected 原因列表、新旧选择对照（router 选 vs basket 选）。
- T2.4 反事实结算：对 REJECT 与未被选中候选，按统一退出规则（先固定：SL 或 N 根 H1 或 6R/结构目标三先到）结算假设 R；写入决策表，供 P4 样本外比较。
- T2.5 指标汇总：按 pair / 方向 / regime / 信号周期统计：router 选择 vs basket 选择的 expectancy、R 分布、最大回撤、触达率（TP 先于 SL）、MAE/MFE、持仓时长；样本 <30 的分组只展示不下结论。
- T2.6 测试：`tests/test_router_adapter.py`、`tests/test_router_v115_gaps.py`（gross 帽阻断用例、覆盖闸用例、相关性缺失阻断用例、成本分 H1 归一用例）；Router 自测继续通过。

**Files**：Create `utils/router_adapter.py`、`global_portfolio_router_v1_1_5.py`、对应 tests；Modify runner 影子分支。
**验收**：① 影子运行 ≥20 个交易日；② 反事实样本 ≥ 200 条候选记录；③ 指标报告可区分各分组；④ Router 全部新增行为有离线测试；⑤ 仍不产生真实订单。
**回滚**：`ROUTER_ARBITRATION_SHADOW=False`。

### P3 — 风险预算改造（依赖 Doc A / Doc B 批准）

**目标**：让「仓位大小 = 风险金额」，让暴露帽以风险单位计量，为扩大候选范围提供安全底座。

**任务**（按两份 DRAFT 契约批准后的实施顺序）：
- T3.1 Doc A：`Signal → Final SL → RiskBudget(Equity×Risk%×D_final) → Units = RiskBudget ÷ (|entry−SL| × fx(quote→account))`；三态 PASS/DEGRADED/REJECT；`FAILCLOSED_SKIP=True` 时不确定即不开仓；组合风险上限 ≤3×Risk%；NAV 经 v3 当前 client 读取 `AccountSummary.NAV`。
- T3.2 暴露层：net + gross 风险单位帽；相关性闸使用统一 H1、对齐时间戳的收益序列；缺失数据保守阻断。
- T3.3 Doc B：统一出场仲裁（L0 应急 > L1 broker SL/TP > L2 风险动量 > L3 weak-exit > L4 scale-out）；唯一执行出口与二次权属校验；统一 `exit_reason` 枚举写入决策表。
- T3.4 MC 层定位固化：`prob_zone_sizing` 只缩仓/门控，不改方向、SL、TP；`advisory_invalid` 的处理策略（缩仓 vs 跳过）在样本评估后由 Owner 决定，不默认二者之一。

**前置**：P0 决策表可用、Doc A/B 文本批准。**验收**：契约验收标准全部测试化；practice 账单位置核对（每笔风险金额与契约公式误差 <1%）。

### P4 — 受控并入与分组策略模板

**目标**：证据充分后，把 Router 排序从影子转为排序因子，并按 pair 类别应用差异化模板。

**任务**：
- T4.1 排序并入：`_pick_global_basket` 增加 `router_final_score` 加权项，权重 env 可调（先 0.0 影子 → 0.3 → 达标后讨论）；旧 `strength_score` 排序保留为回退；不替换为 Top-1 独占模式，除非影子证据明确支持。
- T4.2 分组模板（4 类，非 28 套）：

| 模板类 | 代表 pair | primary TF | 确认 TF | 入场门 | SL 模板 | TP 模板 |
|---|---|---|---|---|---|---|
| 低波主要货币 | EUR/USD, USD/CHF, EUR/GBP | H1 | H4, D1 | MA 共识 ≥2 周期 + 结构过滤 | ATR 倍数偏下限、宽度小 | 结构目标优先，6R 仅作上限 |
| 高波交叉盘 | GBP/JPY, GBP/AUD, EUR/JPY | H4 | D1, H1 | H4 方向一致才入场；M15/H1 只做入场时机 | ATR 倍数偏上限、宽止损 | 分批止盈、降低固定 RR 依赖 |
| 商品货币 | AUD/USD, NZD/USD, USD/CAD | H1 | H4, D1 | 商品时段 + H4 过滤 | 按品种 ATR 中位数分档 | 结构位 + ATR 通道 |
| 日元组 | USD/JPY, AUD/JPY, NZD/JPY, CHF/JPY | H1 | H4, D1 | 沿用 JPY 极端排名门 | 保留 STRONG_MOMENTUM 防收紧护栏 | 按组反事实结果定 RR |

  - pair 级只允许少量有样本支撑的 override；模板参数由 P2 反事实 + P3 实盘影子数据估计，禁止手工拍 28 套参数。
- T4.3 候选范围放开顺序：主流对 → 商品对 → 交叉盘；每档放开前统计该档反事实 expectancy 与回撤。
- T4.4 Shadow/Meta 提升机制（`MetaController.evaluate_window`）接入真实影子指标（Sharpe、max_dd、n_trades ≥20），单参数连胜 3 窗口才提升；提升记录进入决策表。

**验收**：每档放开前过样本外门槛（建议：分组 expectancy>0、回撤不高于基线、TP/SL 触发比优于基线）；Owner 逐档批准。

---

## 4. 专题答复

### 4.1 开仓策略 / SL / TP / Entry / Exit（对应复审点 1）

**改进顺序不可颠倒**：
1. **先闭合记录链（P0）**：没有逐笔决策与结果归因，调 SL 倍数、TP 倍数都是噪声拟合。
2. **再验证 6R 目标（P2 报告）**：按 pair、波动率 regime、持仓周期统计 6R 触达率、MFE 分布、「到过 4R 却回落止损」的比例；若多数交易 MFE 远低于 6R，再讨论降低尾目标或改为分批目标；在此之前不改 `ATR_RR_MULTIPLE`。
3. **风险金额化先于范围扩大（P3）**：12 对时尚未按 NAV/SL 距离定仓，扩到 28 对只会放大未计量风险。
4. **出场仲裁（Doc B）**：统一 `exit_reason` 与优先级后，才能回答「SL/TP 各路径贡献了多少盈亏」。
5. pair 差异化 SL/TP 模板在 P4，以反事实数据为依据。

Entry 侧保留现有规则门禁（强弱、MA 共识、MACD、新闻、波动过滤）；Router 的作用是**跨候选排序与否决**，不替代单对入场逻辑。

### 4.2 ML 介入与概率应用（对应复审点 2）

**当前 ML 事实**：
- 算法：RBF SVM（`class_weight="balanced"`）+ `CalibratedClassifierCV(ensemble=False)`；特征 = MA20/ATR/RSI/CCI/PriceChange 及滞后；目标 = 未来 `ML_LABEL_HORIZON=3` 根收益方向（`utils/ml_confirmation.py:176-225`）。
- 状态：`ENABLE_ML_CONFIRMATION=False`，实盘不参与；根目录另有旧版 `ml_confirmation.py`（v3 未引用，建议归档）。
- 缺陷：
  1. `_build_labels` 用 `pct_change(horizon).shift(-horizon)`，末尾不完整窗口产生 NaN，`(future_return > 0)` 把 NaN 当作 `False=0`（误标为下跌）→ **训练标签污染**；
  2. 单次时序切分 holdout，`F1 >= 0.0`（`config.py:196`）无过滤力；
  3. 只报告 F1/accuracy，未评估概率质量（校准曲线、Brier score、log loss）；
  4. 每 pair 小样本独立模型，无 regime 分层报告，无基线对照。

**修复与评测方案（离线先行，不进实盘）**：
- F1：尾部 `horizon` 根样本标记缺失并**从训练集删除**；特征在样本内对齐，不使用未来 bar。
- F2：`TimeSeriesSplit` walk-forward（例如 5 折、训练窗递增、测试窗不回流）；报告每折 accuracy/F1 + 概率指标：reliability curve、Brier score、log loss、ECE；分 pair × regime（趋势/震荡，可用 `utils/regime_detector.py` 标签）× 概率分箱报告样本数与净收益。
- F3：同一特征/同一切分下的 challenger 对照：
  - `LogisticRegression`（线性基线，概率天然可校准）；
  - `GaussianNB` / `BernoulliNB`（贝叶斯基线，回答「贝叶斯是否更适合小样本概率输出」）；
  - `HistGradientBoostingClassifier`（树模型，捕捉非线性；样本量足够再上 XGBoost 并复核 `trade_model_xgb.pkl` 去留）；
  - 现有 SVM。
- F4：每个 challenger 先做 shadow challenger（只记录模型概率与是否放行，不下单），与简单启发式基线（如强弱排名分位）比较净收益；≥200 条候选样本外记录后才讨论启用。
- F5：**不先做「按 regime 切换不同模型」**：样本稀疏 + 多次试参易过拟合；先把 regime 作为特征与分层报告维度，待样本充足再验证切换规则。
- 定位纪律：ML 输出只作为过滤器/排序特征，不生成订单参数、不绕过确定性风控；概率模型必须通过校准检验才可用于缩仓权重。

**关于贝叶斯**：朴素贝叶斯提供概率形式输出、小样本下方差低，适合作为对照基线；但概率输出 ≠ 校准良好，也不自动抗 regime shift。是否进入实盘取决于 F2/F4 的样本外证据，而非算法偏好。

### 4.3 基于 logs / jsonl / csv / MC 的数据分析方案（对应复审点 3.1）

**步骤 1 — 数据盘点与对齐（先做，产出 `docs/data_inventory_2026-11-29.md`）**：
- 统一时区（UTC 存储、本地展示）、pair 命名（`EUR_USD` / `EURUSD=X` / `EURUSD` 三种归一）、profile、策略版本号、订单/交易 ID 关联键；
- 检查重复记录、缺失字段、时间乱序、pair 覆盖率；列出每个数据源的起止时间、记录数、字段完整率；
- MC 文件按 `generated_utc` 做 as-of join；过期/缺失标记 `STALE_MC / NO_MC`；禁止用事后文件回填历史信号。

**步骤 2 — 逐笔决策表（P0 产物）**：候选信号全字段 + broker 响应 + 成交 + 修改止损 + 部分平仓 + 最终退出 + 成本（点差/滑点/佣金）；字段 schema 见 T0.1。

**步骤 3 — 反事实样本（P2 产物）**：被过滤/拒绝候选的假设入场价、统一退出规则、持有期限、点差滑点与结果；否则只能评价「成交的赢家/输家」，无法判断过滤器错杀。

**步骤 4 — 分组报告**（输出到 `docs/analysis/`，周频）：
- 分组维度：pair、方向、regime、时段（亚洲/伦敦/纽约）、策略版本、信号周期；
- 指标：净 expectancy（点差后）、R 倍数分布、胜率、盈亏比、最大回撤、MAE/MFE、平均持仓时长、退出原因占比（SL / TP / 主动退出 / 超时 / 人工）、spread 后净收益、规模分布；
- 概率层：分箱校准（预测概率 vs 实际胜率）、覆盖率、`advisory_invalid` 占比与该类记录的后续表现；
- 纪律：样本 <30 的分组只列观察，不据此调参；所有图表附样本量与时间窗口。

**数据源映射**：`shadow_entry_*.jsonl` → 周期上下文快照；`lots_sizing_shadow_*.jsonl` → 概率层决策；`post_exit_gate_live.jsonl` → 退出门事件；`daily_results/*.json` 与 `mc_results/*.json` → MC 概率与 regime（仅 as-of 有效部分）；profile4 CSV → 旧策略记录完整性校验，不参与 V3 评价。

### 4.4 LLM 参与决策链（对应复审点 3.2；按 Owner 要求：积极参与，不做离线摆设）

**定位：LLM 是「结构化审查员 + 受控特征贡献者」，不是订单生成器；与 SVM/ML 概率模型是两条独立工作流，SVM 是否合适由 §4.2 离线评测另行结论，不在这里互相替代。**

**不可逾越的边界（即使积极参与也保留）**：
- 不生成订单参数（手数、SL 价格、TP 价格、入场价）；不修改确定性风控门槛；不充当同步否决器；服务超时/不可用时降级为「无审查分」，绝不阻断或放行交易。
- 通用 LLM 的输出不构成概率预测；概率质量只由 ML 校准评测（Brier/log loss）回答。

**三级参与路线（proposed，逐级放行）**：

| 级别 | 形态 | 输入 | 输出 schema（固定） | 对交易的作用 | 放行条件 |
|---|---|---|---|---|---|
| L1 每日复盘 | cron 离线批量（基线，必做） | 决策表 JSONL、MC 覆盖、退出归因、反事实记录 | 结构化日报：数据异常、被拒清单、退出占比、暴露偏差、人工检查项 | 不回写交易参数，供人决策 | 即刻可用 |
| L2 开仓前结构化审查（shadow） | 每个候选信号调用一次；超时 3–5s 降级 | 固定行情快照：pair、方向、strength/alignment、ATR、spread、MC 概率与 regime、当前 net/gross 暴露、计划 SL/TP、新闻窗口、相关性 | `{verdict: APPROVE/REVIEW/REJECT, confidence: 0–1, reasons[], evidence_refs[], risk_flags[]}` | 仅写日志（`logs/llm_review_*.jsonl`）；不影响订单 | 先积累 ≥200 条对照记录 |
| L3 受控特征（证据达标后） | verdict/confidence 归一为权重 | L2 历史记录 + 后续实际 R | 审查分 `llm_factor ∈ [-1, +1]` | 与 strength_28 乘子并列的排序降权因子；REJECT 只降权、不否决；不进入 SL/TP/仓位 | L2 净贡献为正且显著优于启发式基线；权重上限与截断受控 |

**输入 schema 草案（L2）**：`{cycle_id, pair, side, strength_score, s28_alignment, atr, spread, mc:{p_up,p_down,regime,state}, exposure:{net_per_ccy, gross_per_ccy}, plan:{entry, sl, tp, rr}, news_window, correlated_positions[]}`。
**输出 schema 草案（L2）**：`{verdict, confidence, reasons[], evidence_refs[行情字段名], risk_flags:[NEWS_HIGH/RR_LOW/EXPOSURE_HIGH/CORR_HIGH/SPREAD_WIDE], latency_ms}`。

**领域敏感度建设**：把固定检查清单（强弱一致性、RR≥门槛、暴露帽、相关性、MC 冲突、新闻窗口、点差成本、新事件缺数据）固化为 Forex 审查 prompt/skill，供 Copilot/Gemini/ChatGPT 或本地 Ollama 实例（`start_ollama_ds.sh`）调用；模板提升「按表审查」的稳定性，但不作为预测能力证据。

**与 SVM/ML 的分工**：SVM/贝叶斯/树模型回答「方向概率是否可校准」（§4.2 F1–F5）；LLM 回答「该候选是否违反规则与风险红旗」。L3 因子上线前，二者输出分别记录、分别评测，不合并成一个黑箱分数。


### 4.5 不同货币对应有不同策略（对应复审点 4）

现状是「一锅烩」：三 quote 组共用同一套 MA/MACD/ATR 规则，仅组内 pair 列表不同。改造方向为**三层配置**（不是 28 套独立策略）：

1. **组合层统一规则**：强弱矩阵、暴露帽、相关性闸、成本闸、风险预算、出场仲裁 —— 全组合一致。
2. **类别模板层**：§3-P4 的 4 类模板表（时间框架、入场门、SL 模板、TP 模板、时段窗口、点差/ATR 上限）。
3. **pair 级少量 override**：仅当某 pair 有独立样本证据时调整个别参数（如 GBP/JPY 的 SL 倍数、USD/JPY 的时段过滤）；override 清单与样本量留痕，禁止无样本参数。

实施顺序：先在 P1/P2 影子中按类别分别统计表现 → P3 风险底座完成 → P4 按类别灰度启用模板。每类模板先离线回测 + 影子，再 practice 小仓位，再扩量。

### 4.6 其他事项

- **速率与工程**：28 对 × 多周期约 60–80 请求/tick；需单 tick 共享 candle 缓存 + 429 指数退避重试；先在 practice 实测请求耗时与失败率，再决定并行抓取（`PARALLEL_SNAPSHOT`）。
- **测试缺口**：`tests/` 无 Router 相关测试；P1/P2 任务同步补齐离线测试；新增模块不得只靠日志验证。
- **文档-代码一致性**：`Global_Portfolio_Router_v1_1_5.md` 的目标项逐项映射到 P2 任务（附录 B）；旧 `global_portfolio_router.py` 在 v1_1_5 落地后移入 `archives/`，避免双实现漂移。
- **非 FX 持仓隔离**：账户中 ETH/SPX/XAG/SGD 等持仓不得进入 FX 暴露计算与强弱矩阵；`_build_open_exposure` 现有「仅 bot 自有交易」过滤需在 Router 适配层再次按 instrument 白名单过滤。
- **MC 数据时效**：现有本地 MC 文件停留在 2026-09，且 7 天清理；接入 28 对前需确认每日生成链路（`get_mc_data.py` / `fx_monte_carlo.py`）覆盖 28 对且文件在信号时刻新鲜；否则概率层保持缩仓/失效降级，不参与方向门控。
- **配置卫生**：`config.py` 补齐 `ATR_RR_MULTIPLE` 显式值与注释（消除 getattr 默认 6.0 的隐式行为）；旧 `JPY_ATR_RR_MULTIPLE`、XGB 权重配置标注所属策略版本。

---

## 5. 本周任务清单（只读 / 影子优先，TDD）

> 运行命令前缀：`cd /Users/liqin/projects/gemini_ai && /Users/liqin/miniconda3/envs/ai-sprint/bin/python3.12 -m pytest <test> -v`

| # | 任务 | 文件 | 测试命令 | 完成标准 |
|---|---|---|---|---|
| T0.1 | 决策表 schema + writer 骨架 | `utils/decision_table.py`、`tests/test_decision_table.py` | `pytest tests/test_decision_table.py` | schema 校验与 append 幂等测试通过；不依赖 broker |
| T1.1 | 28 对只读强弱模块（合成数据先行） | `utils/strength_matrix_28.py`、`tests/test_strength_matrix_28.py` | `pytest tests/test_strength_matrix_28.py` | 方向符号、EMA、覆盖闸测试通过 |
| T1.2 | runner 影子接线（try/except 包裹、env 默认关） | `scheduled_runner_v3.py` 影子分支 | `pytest tests/test_pick_global_basket_exposure.py tests/test_strength_matrix_28.py` | 目标测试通过、既有相关测试不新增失败；dry-run 周期影子 JSONL 产出；断开关零行为差异 |
| T2.1 | Router 信号适配层 | `utils/router_adapter.py`、`tests/test_router_adapter.py` | `pytest tests/test_router_adapter.py` | 字段映射与缺失值测试通过 |
| T3-offline | ML 标签修复 + walk-forward 评测脚本（离线） | `utils/ml_confirmation.py` 修复、`tests/test_ml_labels_walkforward.py`、`scripts/ml_challenger_eval.py` | `pytest tests/test_ml_labels_walkforward.py` | 尾部缺失样本被剔除；输出 Brier/log loss/校准表；不改变默认关闭状态 |
| T4-offline | 数据盘点脚本 | `scripts/data_inventory.py`、`tests/test_data_inventory.py` | `pytest tests/test_data_inventory.py` | 输出各数据源记录数/完整率/时间覆盖报告 |

提交节奏：每个任务一个 commit；影子模块先合入 `v2c` 分支影子目录逻辑，生产路径改动待 Owner 批准。

---

## 6. 待 Owner 决策的开放问题

| # | 问题 | 选项 | 建议 |
|---|---|---|---|
| Q1 | P1 是否只做 28 对强弱影子，暂不扩大入场信号范围？ | A. 是，先影子；B. 同步扩展候选 | **A**（证据先行） |
| Q2 | Router v1.1.5 缺口补齐顺序（P2 内）？ | 建议优先级：gross 帽 → 通用覆盖闸 → 相关性保守阻断 → H1 成本 ATR → 时间 EMA 默认开 | 按建议顺序 |
| Q3 | Doc A 风险金额化契约是否在 P2 期间批准进入实施？ | A. P3 前批准；B. 继续观察 | **A**（不完成不扩候选范围） |
| Q4 | ML challenger 本轮是否启动离线评测？对照模型集合？ | A. 启动（LR + NB + HGB + SVM 对照）；B. 仅修 SVM 缺陷 | **A**，离线、默认关闭 |
| Q5 | LLM 复盘形态？ | A. 每日离线 cron 报告；B. 仅手工周报；C. shadow 开仓审查 | **A 先行**，C 待影子审查 schema 验证后再议 |
| Q6 | pair 模板类别粒度？ | A. 4 类（§3-P4 表）；B. 2 类（趋势/震荡）；C. 暂不分类 | **A**，数据不足时退化为 B |
| Q7 | Router 最终与篮子关系？ | A. 加权因子并入现有 basket；B. Top-1 独占；C. 保持双轨对照 | **A** 起步，C 数据期并行，B 仅在强证据下评估 |

---

## 7. 实施记录（2026-11-29 · P1 落地，实盘观察层）

Owner 口径：**实盘为主，影子日志只是分析副产品**。本轮交付 P1 主链路观察层（默认开、practice/demo 可跑、不直接下单）：

| 交付物 | 内容 | 状态 |
|---|---|---|
| `utils/strength_matrix_28.py` | 28 对 universe（`trading_data.yml`）；短(M30/H1)/长(H4/D1)/融合三档动量；slope ÷ ATR(TR14)；货币横截面 Z-score（分母 floor 1e-6）；时间基 EMA（半衰期 6h，状态存 `logs/strength_28_state.json`）；`alignment(pair, side)`；`basket_multiplier`（截断 0.5–1.5）；JSONL 影子日志；`python -m utils.strength_matrix_28` CLI | implemented |
| `tests/test_strength_matrix_28.py` | 13 项离线测试（合成数据，无网络）：universe、动量方向、短长分离、Z-score 与 floor、bucket 方向、EMA 衰减、覆盖闸、对齐符号、异常兜底、乘子边界、记录可序列化、开关 | 13 passed |
| `scheduled_runner_v3.py` | 周期内默认调用 `safe_compute()`；信号挂 `s28_alignment`；`_pick_global_basket._ranking_score` 乘子融合；`try/except` 全兜底，失败回退原排序；不改动 SL/TP、仓位单位与下单路径 | implemented，相邻测试 58 passed |
| 实测（practice） | 28/28 coverage=100%，status=OK，errors=0；输出强弱榜（如 EUR:+1.57 / GBP:+1.08；JPY:−1.36 / CHF:−1.36）；`logs/strength_28_20261129.jsonl` 已落盘 | observed |

**开关（env）**：
- `STRENGTH_28_ENABLED`（默认 `1`；`0` 完全停用，主流程零影响）；
- `STRENGTH_28_BASKET_WEIGHT`（默认 `0.15`；`0` = 只记录不参与排序；上限 1.0）；
- 覆盖不全（<24 对或缺主要货币）→ `INCOMPLETE` → 乘子强制 1.0，只落日志。

**边界（保持不变）**：模块不生成订单参数、不改 SL/TP、不改手数；订单仍由 runner 既有 practice/demo 路径提交。

**本轮未做（对应后续阶段）**：P3 Doc A 风险金额化与 Doc B 出场仲裁；P4 排序权重上调、28 对候选范围放开与 4 类模板；ML 离线 challenger（§4.2 F1–F5）；L2/L3 LLM 审查因子（§4.4）。

**实测命令**：`/Users/liqin/miniconda3/envs/ai-sprint/bin/python3.12 -m pytest tests/test_strength_matrix_28.py -v`

### 7.1 P2 实施记录（2026-11-29 · Router 缺口补齐 + 影子仲裁 + 反事实）

| 交付物 | 内容 | 验证 |
|---|---|---|
| 主干 `global_portfolio_router_v1_1_5.py`（上游 Step 3a `b915e33`）+ `router_shadow_bridge.py` | 主干：gross/net 暴露帽、覆盖闸、H1 相关性守卫、H1 成本分、WLS slope、ShadowEngine/MetaController；`ROUTER_SHADOW` 默认 off 的只读桥 `run_shadow()`（只写对照 JSONL，不发单、不改 runner 状态） | 上游 `tests/test_router_shadow_bridge.py` 15 passed |
| `router_v115_overlay.py`（P2 缺口补齐覆盖层，挂主干 dataclass） | `coverage_gate`（pair 数 + 主要货币覆盖）；`correlation_strict`（<20 根或 NaN → `CORR_DATA_MISSING`，fail-closed）；`cost_score_h1`；`size_units_fx` 换算接口预留；`RouterV115.select_best_trade`（gross 帽 3.0、Z-score `max(std,1e-6)`、时间 EMA 默认开）；`shadow_arbitration()` 对照记录 | `tests/test_router_v115_gaps.py` 14 passed（主干 + 覆盖层合成数据） |
| `utils/router_adapter.py` | v3 信号 dict → 主干 `SignalCandidate`；`strength_score` 常量映射 [0,1]；RR 不并入 raw；缺失字段中性默认（主干优先导入，旧 v1.1.4 仅本地回退） | `tests/test_router_p2_modules.py` 12 passed |
| `utils/router_counterfactual.py` | 反事实 JSONL 记录；统一 SL/TP/TIMEOUT 离线结算 R；分组汇总（样本 <30 只观察） | 同上 12 passed |
| `scheduled_runner_v3.py` | 篮子选出后：overlay 影子仲裁写 `logs/router_shadow_*.jsonl`；未入选候选写 `logs/router_cf_*.jsonl`（含 entry/sl/tp/拒绝理由/router_best）；与上游 `ROUTER_SHADOW` 桥并存（默认 off）；整段 try/except，不影响下单与排序 | 相邻 runner 回归通过；编译通过 |

**边界（P2 保持）**：影子仲裁不返回订单、不改变 `_pick_global_basket` 排序（排序乘子仅来自 P1 强弱层）；反事实结算为离线纯函数；gross/相关性闸门当前只作用于 Router 仲裁记录，纳入执行链属 P3。

**合并说明（rebase `f006ba0`，2026-11-29）**：上游 `b915e33`（Router Step 3a）已把 v1.1.4 原型演进为 `global_portfolio_router_v1_1_5.py` 主干并提供只读桥；本地 P2 缺口实现不复制主干，改为 `router_v115_overlay.py` 覆盖层（import 主干 dataclass/常量，旧 `global_portfolio_router_v1_1_4.py` 仅本地未跟踪回退，clean checkout 不依赖）。runner P2 钩子调用 overlay `shadow_arbitration`，与上游桥互不影响。

**测试合计（本轮新增/相关）**：P1 13 + P2 缺口 14 + P2 模块 12 + 上游桥 15 + 相邻回归，全部通过；`py_compile` 通过。

### 7.2 P3 实施记录（2026-11-29 · Doc A 风险金额化 + net/gross 暴露层 + Doc B 出场仲裁骨架）

| 交付物 | 内容 | 验证 |
|---|---|---|
| `utils/risk_budget.py` | Doc A 纯计算模块：`risk_amount = equity × risk_pct × dispersion`、`units = risk_amount ÷ (sl_distance × fx_rate)`；三态 PASS / DEGRADED / REJECT；组合总风险帽 = 3×单笔；NAV 拉取失败返回 `NO_NAV` 不臆造；`RISK_BUDGET_APPLY_UNITS` 默认 False（只对照记录）；`RISK_BUDGET_SHADOW` 默认开 | `tests/test_risk_budget.py` 9 passed |
| `utils/exposure_budget.py` | 货币 net/gross 暴露映射；net 帽（默认 2.0）/ gross 同向帽（默认 3.0）检查；相关性闸门（数据 <20 根 → `CORR_DATA_MISSING` fail-closed；同向高相关阻断、反向放行）；组合风险单位 = Σ\|net\|；影子写入 `logs/exposure_budget_shadow_{YYYYMMDD}.jsonl`（`EXPOSURE_BUDGET_SHADOW` 默认开，log-only） | `tests/test_exposure_budget.py` 9 passed |
| `utils/exit_arbitration.py` | Doc B 六层仲裁：L0 紧急平仓 > L1 broker 原生 SL/TP > L2 风险动量 > L3 弱势退出 > L4 分批 > HOLD；决策幂等键 `{trade_id}\|L{level}\|{bar_id}`；只产出动作与理由枚举，不生成订单参数 | `tests/test_exit_arbitration.py` 8 passed |
| `tests/test_prob_zone_contract.py` | T3.4 MC 缩仓层契约固化：`compute_prob_plan` 输出禁止出现 entry/sl/tp/direction 等订单字段；`size_units ≤ base_lot`、`size_scale ∈ [F_LO,1.0]`；disabled 不缩放 | 4 passed |
| `scheduled_runner_v3.py` | ① 篮子选择前后：暴露层影子摘要 `[EXPOSURE] net_units=… per_ccy=…`，并把 net/gross 映射 + 篮子候选 `check_caps` verdict 写入 `logs/exposure_budget_shadow_{YYYYMMDD}.jsonl`（只记录，不阻断、不改排序）；② 候选执行前：Doc A 影子计划写 `logs/risk_budget_shadow_{YYYYMMDD}.jsonl`，手数覆盖开关 `RISK_BUDGET_APPLY_UNITS` 默认关；两段均 try/except 非致命，不影响排序与下单 | `py_compile` 通过；runner 模块 import 无 Traceback；practice `--dry-run` 周期（前序记录）：strength28 coverage=28/28、`[EXPOSURE]` 正常输出、0 致命错误 |

**测试合计（P3 新增 + P1/P2 + 相邻回归）**：P3 30（9 risk + 9 exposure + 8 exit + 4 MC 契约）；P1/P2 39（13 strength28 + 14 router 缺口 + 12 适配/反事实）；篮子/出场相邻回归 51（8 篮子暴露 + 31 stage2a 策略暴露 + 12 弱势退出）= **120 passed**。基线既有失败（`test_currency_strength`、`test_problem_two_wiring` lot 解析、`test_scheduled_runner_tradingcore_v2_wiring`、`test_jpy_joint_runner_shadow` 旧文件引用等）已在 HEAD 复现确认，与本次改动无关。

**边界（P3 不越权）**：
- 三模块均为纯计算 / 影子；`RISK_BUDGET_APPLY_UNITS=0`，不改动任何已提交订单的手数、SL、TP；
- 暴露层当前只做影子记录：net/gross 映射、组合风险单位、篮子候选 `check_caps` verdict（`logs/exposure_budget_shadow_*.jsonl`）；net/gross 帽阻断与相关性闸门纳入执行否决链属下一步（需样本外影子证据 + Owner 批准，当前 verdict 不拦截任何候选）；
- Doc B 仲裁未接入 runner 出场循环；broker SL/TP 仍是 L1 最高优先级可执行出口，模块先以离线契约测试固化层级与幂等键；
- `existing_risk_amount` 当前以 0 记账，待暴露层汇总真实持仓风险额后接入；`fx_rate` 换算接口预留，未启用。

**本轮未做（对应后续阶段）**：P4 排序权重上调、28 对候选范围放开与 4 类 pair 模板；ML 离线 challenger（§4.2 F1–F5）；LLM L2/L3 审查因子（§4.4）；暴露闸/仲裁器进执行链；Doc A 手数覆盖受控开启。

---

## 8. FAQ（Owner 提问答复）

### Q1：影子记录了那么多，能不能不只记录、进入实盘因素？

**结论：可以分层转化，但“原始日志”不能直接当因子；先结构化 → 影子验证 → 受控权重并入。**

1. **已经进入实盘排序的部分**：P1 的 28 对强弱 `alignment` 已是篮子排序乘子（默认 0.15，截断 0.5–1.5；覆盖不全自动回退 1.0）——这是“记录数据 → 实盘因素”的第一条通道。
2. **可转化通道（按顺序）**：
   - 原始 JSONL → 结构化特征表：覆盖率、对齐分、拒绝原因码、MC 概率分箱、反事实 R、（L2 后）LLM verdict/confidence；
   - 影子期统计各特征与后续实际 R 的相关性、分组 expectancy；
   - 达标特征以**受控权重**并入排序乘子或过滤器（乘子截断、独立开关、可一键回退 1.0/0.0）；
   - 禁止项：原始日志直接改 SL/TP、直接定手数、直接否决信号。
3. **失效纪律**：数据源缺失/模型超时 → 特征取中性值（排序乘子 1.0、过滤分 0.0），不阻断主流程；与 MC 失效降级同口径。
4. **反事实记录（P2 `router_cf_*.jsonl`）的作用**：先回答“被拦下的候选若成交 R 是多少”，再决定拒绝规则/分数是否值得参与决策——它是记录转因子的证据基础，不是存档废品。

### Q2：MAX_OPEN 是否提高到 28？

**结论：不建议。28 是监控/候选 universe，不是并发持仓上限；持仓上限应由风险预算驱动。**

现状证据（implemented）：
- 普通持仓帽 `_MAX_OPEN_POSITIONS` 取 `config_bot.MC_MAX_POSITIONS_NEUTRAL`（=4），regime 切换：CONSOLIDATION=1、AGGRESSIVE=4（`config_bot.py:57-59`；`scheduled_runner_v3.py:2909,6509-6521`）；
- 每周期新开 `MAX_NEW_ENTRIES_PER_CYCLE=1`（`config_bot_v3.py:260`）；
- 每货币净暴露帽 `CROSS_MAX_NET_PER_CCY=2`（`config_bot_v3.py:323`）；override 通道另有独立上限；
- 尚未按 NAV × Risk% ÷ SL 距离计算每笔风险金额（Doc A 未批准）。

提到 28 的前置条件（缺一不可）：
1. Doc A 风险金额化落地：每笔、每组、总组合风险金额可知；
2. gross 帽 + 相关性阻断进入执行链（P2 已建雏形，P3 接线）；
3. 分 pair/regime 的样本外 expectancy、回撤、TP 触达率证据；
4. 组合预算：总风险 ≤ 3×Risk%、每货币 gross ≤ 3 单位、net ≤ 2 单位（与 P2 闸门一致）。

建议口径：上限用**风险单位/风险金额**表达（如总风险单位 ≤ 6–8、随权益与波动率调整），而不是把“28”设为持仓数；候选空间维持 28，实际持仓数量由预算和证据决定。P3 完成后再重估具体数值。

---

## 附录 A：关键文件索引

| 文件 | 角色 |
|---|---|
| `scheduled_runner_v3.py` | 主 runner（信号调度、篮子选择、执行、出场管理） |
| `custom_strategy_v3.py` | 主策略：强弱、MA/MACD 门、SL/TP、信号字段 |
| `config.py` / `config_bot.py` | 策略常量、组配置、MC/概率层配置 |
| `utils/strategy_helpers.py` | 现有 6 货币 `build_strength_matrix()` |
| `global_portfolio_router_v1_1_4.py` | Router 原型（P0–P9 开关、离线自测） |
| `global_portfolio_router.py` | 旧版 Router（建议归档） |
| `docs/Global_Portfolio_Router_v1_1_5.md` | Router 目标设计与待实现清单 |
| `utils/ml_confirmation.py` | SVM 过滤器（默认关闭） |
| `utils/prob_zone_sizing.py` | MC 概率缩仓层 |
| `utils/decision_table.py`（拟） | 统一决策表 writer |
| `utils/strength_matrix_28.py`（implemented） | 28 对横截面强弱 + 排序乘子 |
| `global_portfolio_router_v1_1_5.py`（implemented） | P2 缺口补齐：gross 帽/覆盖闸/严格相关性/H1 成本/EMA |
| `utils/router_adapter.py`（implemented） | 信号 ↔ Router 候选适配 |
| `utils/router_counterfactual.py`（implemented） | 反事实记录与离线 R 结算 |
| `trading_data.yml` | 28 对 universe 定义 |

## 附录 B：v1.1.5 待实现项 → 阶段映射

| v1.1.5 §8 缺口 | 落地阶段 | 任务 / 状态 |
|---|---|---|
| Bar-close 决策触发 | P2/P4 | T2.x 影子先记录 close 时刻；P4 接正式 tick 节奏（未做） |
| 拒绝交易反事实跟踪 | P0/P2 | ✅ P2 `router_counterfactual.py` 记录 + 离线结算 |
| Gross 暴露帽 | P2/P3 | ✅ P2 模块 `GROSS_MAX_PER_CCY=3.0`；执行链接线属 P3 |
| 通用快照覆盖闸 | P1/P2 | ✅ P2 `coverage_gate`（pair 数 + 货币覆盖） |
| 统一 H1 相关性 + 保守缺失处理 | P2/P3 | ✅ P2 `correlation_strict` fail-closed；执行链接线属 P3 |
| H1 ATR 成本归一 + 默认时间 EMA | P2 | ✅ P2 `cost_score_h1` + EMA 默认开 |
| Shadow 退出规则 | P2/P4 | 部分：P2 提供统一结算函数；shadow 持仓生命周期退出属 P4 |
| sizing 币别换算 | P3 | 接口预留 `size_units_fx`；公式属 Doc A |
| 加权最小二乘斜率 | P4 之后（低优先） | — |
| 实盘 OANDA 响应验证 / 速率限制实测 | P2 影子期 | P1 已实测 28/28 成功；并行抓取与 429 退避待压力实测 |

## 附录 C：数据文件现状快照（2026-11-29 只读盘点）

- `logs/shadow_entry_20261122_001-003-21515688-002.jsonl`：CYCLE_SHADOW 周期记录；`basket_size=0`；`global_scores` 为 6 货币；`portfolio_risk_amount=null`；持仓含非 FX 品种。
- `logs/lots_sizing_shadow_20261122.jsonl`：4 条 USD_JPY BUY，`advisory_state=invalid`，`p_up/p_down=null`，`size_scale=0.25`。
- `daily_results/`：16 对 × 2 天（20260908、20260909）daily MC。
- `mc_results/`：`mc_D_all_pairs_20260916_0142.json`、`mc_W_all_pairs_20260916_0141.json`，`results` 为 29 键字典，含 `p_up/p_down/regime/range_90/var_95/cvar_95`。
- `utils/daily_results_profile4/`：20260902/0903 的 signal/trade CSV（旧策略，仅用于记录完整性核查）。
