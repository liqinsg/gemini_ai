# P1–P3 完工总结与下一步建议

**日期：** 2026-11-29（UTC+8）
**范围：** `scheduled_runner_v3.py` 实盘链路之上的三层影子能力 —— P1 28 对横截面强弱、P2 Router v1.1.5 影子仲裁 + 反事实、P3 Doc A 风险金额化 + net/gross 暴露层 + Doc B 出场仲裁骨架。
**总原则（Owner 口径）：** 实盘为主、影子记录为分析副产品；测试与验证在 practice/demo；生产路径改动以 env 开关默认保守，禁止放开 live 下单。

---

## 1. 完工范围一览

| 阶段 | 交付模块 | 测试 | runner 接线（全部 try/except 非致命） |
|---|---|---|---|
| P1 28 对强弱影子 | `utils/strength_matrix_28.py`（28 对 universe；短 M30/H1、长 H4/D1、融合三档 slope/ATR 动量；货币 Z-score；6h 时间 EMA；alignment；篮子乘子截断 0.5–1.5） | 13 passed | 周期默认 `safe_compute()`；信号挂 `s28_alignment`；排序乘子默认 0.15；覆盖不全回退 1.0 |
| P2 仲裁影子 + 反事实 | `global_portfolio_router_v1_1_5.py`（gross 帽、覆盖闸、相关性 fail-closed、H1 成本分、Z-score floor、EMA 默认开、换算接口预留）；`utils/router_adapter.py`；`utils/router_counterfactual.py` | 14 + 12 passed | 篮子选出后写 `logs/router_shadow_*.jsonl`；未入选候选写 `logs/router_cf_*.jsonl`（离线 SL/TP/TIMEOUT 三态 R 结算） |
| P3 Doc A 风险金额化 | `utils/risk_budget.py`（`risk_amount = equity × risk_pct × dispersion`；`units = risk_amount ÷ (sl_distance × fx_rate)`；PASS/DEGRADED/REJECT 三态；总风险帽 3×单笔；NAV 缺失不臆造） | 9 passed | 候选执行前写 `logs/risk_budget_shadow_{YYYYMMDD}.jsonl`；`RISK_BUDGET_APPLY_UNITS` 默认 False，不覆盖手数 |
| P3 暴露层 | `utils/exposure_budget.py`（net/gross 风险单位映射；net 帽 2.0、gross 同向帽 3.0 检查；相关性闸 <20 根 fail-closed；组合风险单位 Σ\|net\|；影子写入器） | 9 passed | 篮子选择前后写 `logs/exposure_budget_shadow_{YYYYMMDD}.jsonl`：net/gross 映射 + 篮子候选 `check_caps` verdict；只记录不阻断 |
| P3 Doc B 出场仲裁骨架 | `utils/exit_arbitration.py`（L0 应急 > L1 broker 原生 SL/TP > L2 风险动量 > L3 弱势退出 > L4 分批 > HOLD；幂等键 `{trade_id}\|L{level}\|{bar_id}`；统一 reason 枚举） | 8 passed | 未接执行循环（刻意保留，见 §4） |
| P3 T3.4 MC 定位固化 | `tests/test_prob_zone_contract.py`（契约测试，非新模块） | 4 passed | 固化 `prob_zone_sizing` 只改 `size_units`，禁止产出 entry/sl/tp/direction 等订单字段 |

**测试合计（本轮目标集 + 相邻回归）：120 passed**
- P3 30（risk 9 + exposure 9 + exit 8 + MC 契约 4）
- P1/P2 39（strength28 13 + router 缺口 14 + 适配/反事实 12）
- 相邻回归 51（篮子暴露 8 + stage2a 策略暴露 31 + 弱势退出 12）

**基线说明：** 全量 pytest 存在改动前既有失败（旧 runner 文件引用、lot 解析环境值、trading_core_v2 内部、`test_currency_strength` 数据依赖等）；其中 6 个相邻失败已在干净 HEAD（`git stash` runner 改动后）复现确认，与本次改动无关。验收口径为目标测试文件 + 相邻回归，不以全量绿为门槛。

**冒烟验证：** practice `--dry-run` 单周期干净跑完：`[EXPOSURE] net_units=0.00` 正常输出、HOLD 周期结束、无 Traceback；全部改动文件 `py_compile` 通过、runner 模块 import 无错误。

---

## 2. 影子日志清单（副产品，不参与下单）

| 日志 | 写入方 | 内容 | 开关 |
|---|---|---|---|
| `logs/strength_28_{day}.jsonl` + `logs/strength_28_state.json` | P1 | 28 对动量/Z-score/alignment、EMA 状态 | `STRENGTH_28_ENABLED` 默认 1；`STRENGTH_28_BASKET_WEIGHT` 默认 0.15（0=只记录） |
| `logs/router_shadow_*.jsonl` | P2 | Router 影子仲裁结果（best / rejected 理由） | 影子块 try/except 常驻 |
| `logs/router_cf_*.jsonl` | P2 | 未入选候选的假设 entry/sl/tp + 反事实 R 结算记录 | 同上 |
| `logs/risk_budget_shadow_{day}.jsonl` | P3 Doc A | 每候选风险预算三态、计算明细、planned_units 对照、`applied=false` | `RISK_BUDGET_SHADOW` 默认开；`RISK_BUDGET_APPLY_UNITS` 默认关 |
| `logs/exposure_budget_shadow_{day}.jsonl` | P3 暴露层 | net/gross 映射、组合风险单位、候选帽检查 verdict、`applied=false` | `EXPOSURE_BUDGET_SHADOW` 默认开 |

纪律：原始 JSONL 不直接改 SL/TP/手数、不直接否决信号；转化路径为「结构化特征 → 影子样本验证 → 受控权重并入（乘子截断、独立开关、可一键回退）」，与计划 §8-Q1 一致。

---

## 3. 实盘链路未被改变的部分

- 下单参数（手数、SL、TP、入场价）仍由 runner 既有 practice/demo 路径产生；
- 篮子排序目前唯一新增因子是 P1 强弱乘子（0.15，截断 0.5–1.5，异常回退 1.0）；
- P2 仲裁、P3 风险计划与暴露 verdict 均为只读对照；
- 持仓帽、净暴露帽（`CROSS_MAX_NET_PER_CCY` 等）维持现值，未因「28」上调（见计划 §8-Q2：28 是监控池，不是持仓上限）；
- live 订单路径未启用、未测试、未修改。

---

## 4. 刻意保留的边界（下一步不能跳过的前置）

1. **暴露闸未进否决链：** net/gross 帽、相关性闸当前只产 verdict；阻断候选需要样本外影子证据 + Owner 批准。
2. **Doc B 未接出场循环：** broker SL/TP 仍是 L1 最高优先级可执行出口；仲裁模块先以离线契约固化层级与幂等键。
3. **Doc A 手数覆盖未开：** `RISK_BUDGET_APPLY_UNITS=0`；`existing_risk_amount` 暂以 0 记账，待暴露层汇总真实持仓风险额后接入；`fx_rate` 换算接口预留未启用。
4. **ML（SVM）仍默认关闭且未评测：** 标签污染、单次切分、概率质量缺陷未修；与 LLM 是两条独立工作流。
5. **候选范围仍为原 12 对：** 28 对目前只出强弱榜与 Router 仲裁对照，不产生新入场信号。

---

## 5. 下一步建议（按优先级与依赖排序）

### 建议 0 — 影子样本积累期（无需新代码，优先级最高）
- 让 practice/demo 周期持续产出上述五类影子日志；分组统计先积累样本：被拦候选反事实 R、风险预算三态分布、暴露 verdict 触发频率、强弱乘子与实际 R 的相关性。
- **门槛纪律：** 样本 <30 的分组只列观察、不调参；禁止用单个周期结果改参数。

### 建议 1 — P3.5 暴露层与风险预算的受控接入（证据达标后，小步走）
1. `existing_risk_amount` 接入真实持仓风险额（由暴露层 + Doc A 逐笔风险额汇总）；
2. 暴露 verdict 先以 `WARN` 影子统计 → 证据一致后，env 开关控制的 `DENY` 闸门（先只作用于非 override 通道）；
3. `fx_rate`（报价币 → 账户币换算）按账户币种补齐；
4. `RISK_BUDGET_APPLY_UNITS` 仅在风险计划 `PASS/DEGRADED` 且影子对照误差 <1% 后，以 env 显式开启。
- 前置：建议 0 的样本量与分组 expectancy；Owner 逐子项批准。

### 建议 2 — Doc B 出场仲裁影子化（先记录、不执行）
- 在出场管理周期对每个持仓调用 `arbitrate()`，决策写影子 JSONL（含 level/reason/key/evidence），broker SL/TP 不变；
- 影子对照现有 SL/TP/主动退出路径的盈亏贡献占比后，再讨论 L2/L3 动作的受控开启。

### 建议 3 — P4 受控并入（计划 §3-P4）
- T4.1 排序并入：Router/暴露特征以 env 可调权重并入 `_pick_global_basket`（建议起步 0.0 影子 → 0.3 观察 → 达标再调；回退值 0.0/1.0 常备）；维持加权因子并入，不做 Top-1 独占（对应 Q7 建议 A）；
- T4.3 候选范围放开顺序：主流对 → 商品对 → 交叉盘；每档放开前要求该档反事实 expectancy>0、回撤不高于基线、TP/SL 触发比不劣化；
- T4.2 4 类 pair 模板（低波主要货币 / 高波交叉盘 / 商品货币 / 日元组）参数只由 P2 反事实 + P3 影子数据估计，不手工拍 28 套；模板粒度对应 Q6 建议 A（数据不足退化为 2 类）。

### 建议 4 — ML 离线 challenger（Q4 批准后启动，全程默认关闭）
- F1 尾部缺失标签剔除；F2 `TimeSeriesSplit` walk-forward + Brier/log loss/校准表；F3 LR / NB / HGB / SVM 对照；F4 shadow challenger ≥200 条样本外记录再议启用；F5 不先做 regime 切换模型。

### 建议 5 — LLM 三级参与（§4.4）
- L1 每日离线复盘 cron 先行；L2 开仓前结构化 shadow 审查（schema 先行、超时降级、不生成订单参数、不做否决器）；L3 证据达标后才作为受控排序因子。

---

## 6. 待 Owner 决策项（汇总自计划 §6）

| # | 决策项 | 当前状态 | 建议 |
|---|---|---|---|
| Q3 | Doc A 是否批准进入实施 | 纯计算 + 影子版已落地；手数覆盖未开 | 影子样本达标后再批 apply 开关 |
| Q4 | ML challenger 是否本轮启动 | 未启动 | 建议离线启动（建议 4），不进实盘 |
| Q6 | pair 模板类别粒度 | 未定 | 4 类起步，不足退化 2 类 |
| Q7 | Router 与篮子关系 | 现双轨对照 | 加权因子并入，不做 Top-1 独占 |
| — | 暴露闸/Doc B 是否进入执行链 | 影子记录中 | 先样本证据，逐项 env 受控开启 |

**回滚能力：** 各层均有独立 env 开关且默认保守；任一新层关闭后行为回到 P0 基线（P1 乘子回退 1.0、P2/P3 影子块静默跳过、下单参数不变）。

---

## 附：与上游 Step 3a 合并说明（rebase `f006ba0`）

上游 `b915e33`（Router Step 3a：只读影子桥 + ATR 透传）已把 v1.1.4 原型演进为 `global_portfolio_router_v1_1_5.py` 主干，并提供 `router_shadow_bridge.py`（`ROUTER_SHADOW` 默认 off）。合并后架构：

- **主干** `global_portfolio_router_v1_1_5.py`：暴露帽、覆盖闸、H1 相关性守卫、成本分、ShadowEngine/MetaController + 只读桥；
- **覆盖层** `router_v115_overlay.py`：P2 缺口补齐（`coverage_gate`、`correlation_strict`、`cost_score_h1`、`size_units_fx`、`RouterV115`、`shadow_arbitration`），import 主干 dataclass；
- **适配/反事实** `utils/router_adapter.py`、`utils/router_counterfactual.py` 不变；
- runner 两个影子块并存：上游桥（默认 off）+ overlay 仲裁/反事实记录（try/except 非致命）；
- 旧 `global_portfolio_router_v1_1_4.py` 仅本地未跟踪回退文件，clean checkout 不依赖；最终验证 135 passed（缺口 14 + 适配/反事实 12 + 桥 15 + 强弱 13 + P3 30 + 相邻回归 51）。
