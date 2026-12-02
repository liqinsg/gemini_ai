# 按周线（W）结构高低点设置止损 · 设计（中长线趋势）

> Status: **IMPLEMENTED（沙盘分支，未合并 / 未部署线上）** — 见 §11
> Date: 2026-12-01
> Branch: `feature/mc-algo-realign`（与另一台服务器上运行的线隔离）
> Scope: 消费者侧止损口径（本仓库 gemini_ai）。生产者 MC **不在**本轮改动范围。
> 关联：[About_TPSL.md](file:///home/ubuntu/projects/gemini_ai/docs/About_TPSL.md)、[V3_D_W_MC_POSITION_AND_EXIT_DESIGN_2026-11-20.md](file:///home/ubuntu/projects/gemini_ai/docs/V3_D_W_MC_POSITION_AND_EXIT_DESIGN_2026-11-20.md)

---

## 0. 一句话结论

现状止损 = **日线 ATR × 系数**（[custom_strategy_v3.py L858-L921](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L858-L921)），
而 **ATR 每周期都在变**：趋势中段波动收缩 → SL 被动收紧 → 被正常回撤扫掉（现有
[STRONG_MOMENTUM anti-whipsaw 补丁 L884-L898](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L884-L898) 正是这个症状的补丁）。
中长线趋势应改为：**以周线结构高低点为锚**，ATR **降级**为「缓冲 + 上下限护栏」，并让**手数按止损距离做风险封顶**，
使「结构不变 → 止损不动；结构失效 → 才出场」。

---

## 1. 现状事实（证据）

### 1.1 SL 是浮动的 D-ATR 止损
- [config.py L144](file:///home/ubuntu/projects/gemini_ai/config.py#L144) `ENABLE_ATR_SLTP = True`（生产走 ATR 分支）。
- [config_bot_v3.py L157-L164](file:///home/ubuntu/projects/gemini_ai/config_bot_v3.py#L157-L164)：
  `ATR_PERIOD=14`，`ATR_SL_MULTIPLIER_NORMAL=2.2` / `HIGH_VOL=2.8` / `LOW_VOL=1.8`，`ATR_RR_MULTIPLE=6.0`。
- [strategy_helpers.py L109-L144](file:///home/ubuntu/projects/gemini_ai/utils/strategy_helpers.py#L109-L144)：
  ATR 取 **D（日线）** K 线；`z_score` 由近 50 个日 ATR 的均值/标准差算出。
- [custom_strategy_v3.py L864-L921](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L864-L921)：
  `sl_distance = atr × multiplier`；`entry∓sl_distance` = SL；`tp_distance = sl_distance × 6.0`（6R）。
  系数按 z 分档（低波 1.8 / 常态 2.2 / 高波 2.8），STRONG_MOMENTUM 强制不低于 2.2。

→ **止损失去了结构含义**：它随 ATR 漂移，与「趋势结构在哪里」脱钩。

### 1.2 周线结构数据其实已经取到了
- [custom_strategy_v3.py L830-L832](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L830-L832)：
  `weekly_levels = get_support_resistance(pair, "W", count=52, window=2)`。
- [find_support_resistence.py L44-L105](file:///home/ubuntu/projects/gemini_ai/utils/find_support_resistence.py#L44-L105)：
  `weekly_levels["support"]` = 现价**下方最近**的周线摆动低；`weekly_levels["resistance"]` = 上方最近的周线摆动高。
- 现状：周线**仅**用于入场过滤（macro protection L923-L939）与尾仓 TP 约束（L1016-L1029），**不用于初始 SL**。

### 1.3 已有「周线结构 → 仓位」的雏形
- [prob_zone_sizing.compute_weekly_structure_plan L414-L479](file:///home/ubuntu/projects/gemini_ai/utils/prob_zone_sizing.py#L414-L479)：
  当「前方周线结构到现价」的距离（以 ATR 归一）过近时，block（≤1.0 ATR）/ tight（≤2.0 ATR，×0.25）/ reduce（≤3.0 ATR，×0.5）。
  → 这是**缩仓**逻辑，不是止损逻辑；可复用其口径。

### 1.4 已知风险缺口（About_TPSL.md 已指出）
- [About_TPSL.md](file:///home/ubuntu/projects/gemini_ai/docs/About_TPSL.md) 第 7 行 owner 批注「中长线应该是周线？」；
  第 78 行：「初始止损若改成周线级别，止损距离会变宽；units 不能仍机械固定为 10,000/4，否则单笔风险金额也会变大。建议把这些数作为仓位上限，再按止损距离做风险封顶。」
- 现状：单笔手数来自 regime 档 × prob-zone 缩仓，**没有**以 `abs(entry−SL)` 的单笔风险封顶
  （仅 [scheduled_runner_v3.py L5425-L5426](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L5425-L5426) 把 `sl_distance` 传给组合风险层，`existing_risk_amount=0.0` 未接单笔）。

---

## 2. 为什么中长线要用 W 结构止损

| 维度 | D-ATR 止损（现状） | W 结构止损（建议） |
|---|---|---|
| 语义 | 波动率距离 | 趋势结构失效位 |
| 稳定性 | 每周期漂移 | 结构不变则不动 |
| 与持仓周期 | D 与 W 级持仓错配 | 对齐 W 级趋势 |
| 被打掉的含义 | 波动放大即被扫 | 结构真的破了 |
| 副作用 | 中段收缩→收紧→扫损 | 距离可能偏宽，需风险封顶 |

### 2.1 「ATR 完全没用、要删掉」——只对一半（owner 请我指出）

**对的部分**：用 **D-ATR 当止损锚** 与中长线持仓周期错配，应替换。✅

**需要纠正的部分**：**ATR 本身不该被删除**，它还有三个正当用途：

1. **min-distance floor（必须留）**：`weekly_levels` 用 `window=2` 的浅分形摆动，当价格刚好贴在某个周线摆动低点上方时，结构 SL 会**贴价** → 一个正常噪音就扫掉。需要一个「不低于 `FLOOR_ATR_MULT × ATR`」的下限护栏。（现状的 STRONG anti-whipsaw 补丁就是在补这个症状，删掉 ATR 只会让它更频繁。）
2. **buffer**：把止损放到结构之外一点点，用 `max(MIN_SL_BUFFER_PIPS, ATR_BUFFER_FRAC × ATR)` 夹住，使 ATR 影响**有界**。
3. **低波动过滤**：现有 [ENABLE_ATR_MIN_FILTER](file:///home/ubuntu/projects/gemini_ai/config_bot_v3.py#L149)（`ATR_MIN_PIPS=6.0`）用于**跳过死盘**，与止损无关，**不要误删**。

**两个必须正视的失败模式（删 ATR 后放大）**：
- **越远越亏、越缩越没**：owner 选「不设上限，只靠风险封顶缩手数」（D2=W）。当周线摆动极远 →
  手数被压到 `MIN_LOT` 甚至不可交易；且「到下一周线结构」的 R:R 可能 <1。
- **风险封顶口径缺失**：无上限 SL + 固定手数理论上可爆仓。**必须先补齐单笔 `RISK_BUDGET` 封顶**
  （现状 [scheduled_runner_v3.py L5425-L5426](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L5425-L5426) `existing_risk_amount=0.0` 未接单笔）。

→ **结论：换锚（ATR 不再定 SL/TP 主体）；不删 ATR（保留 floor + buffer + min-vol 过滤）。**

---

## 3. 设计目标（冻结条款）

1. **SL 锚定结构**：多头锚在周线摆动低之下，空头锚在周线摆动高之上；结构不破则止损不动。
2. **ATR 换锚不删**：ATR 只用于 (a) 缓冲 buffer、(b) **min-distance floor**；不再决定 SL/TP 主体。`ENABLE_ATR_MIN_FILTER` 的低波动过滤保留。
3. **风险金额守恒**：SL 变宽必须联动缩手数，使单笔风险金额有界（对齐 About_TPSL §78）——**先补 `RISK_BUDGET` 单笔封顶**。
4. **直接替换 ATR 分支**（owner D3）：不再新增灰度开关，`weekly_structure` 直接取代 `ENABLE_ATR_SLTP=True` 的 SL/TP 计算。
5. **不动线上**：本分支仅沙盘，不合并 / 不部署到线上服务器。

---

## 4. 止损算法（提案）

记 `entry` = 实时成交价；`A` = **W-ATR**（框架见 §5.2）；`W_low`/`W_high` = **近 N 周最低/最高**（D1）。

```
BUY :  anchor = W_low        ; SELL :  anchor = W_high
buffer = max(MIN_SL_BUFFER_PIPS, ATR_BUFFER_FRAC × A)
raw    = |entry − anchor| + buffer
# 护栏：只设「最近」下限，不设上限（D2=W）
if raw < FLOOR_ATR_MULT × A :  raw = FLOOR_ATR_MULT × A     # 太近 → 放宽到噪音之外
SL = entry ∓ raw
sl_reference = "W{N}wLow +buf" / "W{N}wHigh +buf"
```

要点：
- `anchor` 由方向决定（多/空各取对的近 N 周极值），**结构驱动**。取值口径见 §7 D1（Donchian 极值，非 `weekly_levels` 的浅分形摆动）。
- `buffer` 只是把止损放在结构之外一点点（含点差），值被 `MIN_SL_BUFFER_PIPS` 夹住 → ATR 影响有界。
- `floor` 处理「价格贴着周线低点进场」→ 避免 SL 贴价被噪音扫（**ATR 唯一保留的止损职责**）。
- **不设上限**：结构太远 → 交给 §6 风险封顶缩手数（D2=W）。

### 4.1 结构太远时（决策 D2 — **已定：方案 W**）
**owner 已选：不设上限（`CAP_ATR_MULT` 不启用），只靠 §6 风险封顶缩手数**，保留结构最忠实的语义。接受如下后果并由护栏兜底：
- 周线结构极远 → 手数被风险封顶压小（可能到 `MIN_LOT`）；到 `MIN_LOT` 仍超出风险预算 → **跳过该信号**。
- 若「到下一周线结构」的 R:R < `MIN_RR` → **跳过**（见 §4.2）。
- 因此 §6 的 `RISK_BUDGET` 是方案的**前置依赖**，不是可选项。

### 4.2 止盈（决策 D4 — **已定：顺势下一周线结构**）
用**下一周线结构**作为目标（取代 ATR×6R）：
- BUY → `weekly_levels["resistance"]`，SELL → `weekly_levels["support"]`，减去 `FRONT_RUN_PIPS` 内缩。
- R:R 门槛：`reward_pips < MIN_RR × risk_pips` → 跳过。
- 可选：尾仓 TP = `max(下一周线结构, TAIL_R × risk)`。

### 4.3 结构失效出场（可选，决策 D5）
W 结构 SL 天然带一个「趋势失效」定义：**周线收盘跌破该 W 摆动低（多头）/ 升破 W 摆动高（空头）**。
可作为主动出场条件与 exit 层联动，与被动 SL 互为印证。

---

## 5. 配置与接线

### 5.1 直接替换（决策 D3 — **不新增灰度开关**）
`ENABLE_ATR_SLTP=True` 分支里的 `sl_distance = atr × mult` / `tp = sl_distance × 6R` **直接换成** §4 的周线结构算法。
线上隔离靠**分支**（本分支不合并不部署），不靠开关。

### 5.2 新参数（[config_bot_v3.py L170-L177](file:///home/ubuntu/projects/gemini_ai/config_bot_v3.py#L170-L177)，已落地）
| 参数 | 含义 | 值 |
|---|---|---|
| `W_ANCHOR_LOOKBACK_WEEKS` | 锚点窗口：近 N 周极值（D1） | 13（待 Shadow 校准） |
| `W_ATR_PERIOD` | 周线 ATR 周期（buffer/floor 用，同框架） | 14 |
| `W_ATR_HISTORY_LOOKBACK` | 周线 ATR 历史回看 | 50 |
| `ATR_BUFFER_FRAC` | buffer 中 W-ATR 占比 | 0.25 |
| `MIN_SL_BUFFER_PIPS` | buffer 下限（含点差） | 20 |
| `FLOOR_ATR_MULT` | 最近护栏（min-distance floor） | 1.0 |
| `TP_MODE` | `"weekly_level"`（D4） | `"weekly_level"` |
| `W_ENFORCE_MIN_RR` | W 模式强制 R:R ≥ `MIN_RR`（D2 无上限的必要护栏） | True |

> 无 `CAP_ATR_MULT`（D2=W 不设上限）。
> ATR 框架：结构与护栏统一用 **W-ATR**；`get_atr_with_volatility_context` 已新增 `granularity` 参数（旧调用不含该参数仍走 `"D"`，向后兼容）。
> `RISK_BUDGET`（§6 前置）在 [utils/risk_budget.py](file:///home/ubuntu/projects/gemini_ai/utils/risk_budget.py) 已实现，影子默认关（`RISK_BUDGET_APPLY_UNITS`）。

### 5.3 接线点（已落地）
- [custom_strategy_v3.py L411-L470](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L411-L470)：新增纯函数 `_compute_weekly_structure_sltp`（无 broker/candle 依赖，便于单测）。
- [custom_strategy_v3.py L949-L1025](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L949-L1025)：`ENABLE_ATR_SLTP=True` 主体**直接替换**为 W 结构算法（`get_weekly_extremes` + W-ATR + 纯函数）；尾部 6R 尾仓改写由 `_weekly_mode` gate 跳过（L1086-L1110）。
- 复用已取的 `weekly_levels`（L830-L832）作 TP 与 macro 过滤 → **零新增取数**（仅新增一次 W 极值取数 + 一次 W-ATR 取数）。

---

## 6. 风险与仓位联动（对齐 About_TPSL §78）

W 结构 SL 变宽 → 必须缩手数，否则单笔风险金额放大。建议：
- 以「现 regime 档 × prob-zone 缩仓」得到的 `units` 为**上限**，再按 `abs(entry − SL)` 施加**单笔风险封顶**：
  `units_max = RISK_BUDGET / (|entry − SL| / pip)`，向下取整并 clamp 到 `[MIN_LOT, units]`。
- 与 [compute_weekly_structure_plan](file:///home/ubuntu/projects/gemini_ai/utils/prob_zone_sizing.py#L414-L479) 的 tight/block 逻辑形成「近端 block + 远端 cap」的对称护栏。
- 补齐 [scheduled_runner_v3.py L5425-L5426](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L5425-L5426) 的 `existing_risk_amount=0.0` 单笔风险口径（另立小任务）。

---

## 7. 决策记录

| # | 议题 | 裁定 | 备注 |
|---|---|---|---|
| D1 | 止损锚点 | **近 N 周最低/最高**（Donchian 极值） | → 新增 `get_weekly_extremes(pair, weeks=W_ANCHOR_LOOKBACK_WEEKS)`；**非** `weekly_levels` 的浅分形摆动 |
| D2 | 结构太远 | **不设上限，只靠风险封顶缩手数** | → §4.1、§6；`RISK_BUDGET` 为前置依赖 |
| D3 | 落地范围 | **直接替换 ATR 分支** | → §5.1；不新增灰度开关，靠分支隔离线上 |
| D4 | 止盈 | **顺势下一周线结构** | → §4.2；尾部 6R 尾仓改写由 `_weekly_mode` gate 跳过 |
| D5 | 结构失效主动出场 | **暂不做** | → §4.3 现阶段不做；W 结构 SL 已天然带「趋势失效」语义 |

> 关于「ATR 完全删掉」：已在 §2.1 给出保留建议（floor + buffer + min-vol 过滤），owner 已确认**保留 ATR 做 floor+buffer**，`ENABLE_ATR_MIN_FILTER` 不动。

---

## 8. 验收与测试

- **单测（已执行）**：[tests/test_weekly_structure_sltp.py](file:///home/ubuntu/projects/gemini_ai/tests/test_weekly_structure_sltp.py) —
  给定 `entry + w_low/w_high + W-ATR` → 断言 SL 落点、buffer、floor 行为、R:R skip、`sl_reference` 文案、
  `get_weekly_extremes` 窗口 min/max。**10/10 通过。** 用 `object.__new__` 构造，无 broker/candle。
- **回归（已执行）**：[test_atr_min_filter](file:///home/ubuntu/projects/gemini_ai/tests/test_atr_min_filter.py)、
  [test_router_shadow_bridge](file:///home/ubuntu/projects/gemini_ai/tests/test_router_shadow_bridge.py)、
  [test_custom_strategy](file:///home/ubuntu/projects/gemini_ai/tests/test_custom_strategy.py) 共 **34 通过**。
  `test_custom_strategy_instrumentation.py` 的 5 个失败经 `git stash` 证实为**改动前既有失败**（针对 v1、strength-gap 阈值），与本改动无关。
- **Shadow（待办）**：并行记录「旧 ATR-SL」vs「新 W-SL」的距离与后续被扫率，用真实数据校准 §5.2 参数（不改线上）。

---

## 9. 明确「不做」

- 不改 MC 生产者；不合并 / 不部署到线上服务器（线上隔离靠分支）。
- 保留 `ENABLE_ATR_MIN_FILTER` 低波动过滤，不误删。
- 不为用而用：不引入未经验证的新阈值，先 Shadow 校准。

---

## 10. 与既有文档的关系

- 承接 [About_TPSL.md](file:///home/ubuntu/projects/gemini_ai/docs/About_TPSL.md)（owner 已问「中长线应该是周线？」并预警风险封顶）。
- 与 [2026-12-01-mc-algo-realign.md](file:///home/ubuntu/projects/gemini_ai/docs/plans/2026-12-01-mc-algo-realign.md) 同分支、同主题族：那边对齐**方向/仓位语义**，这里对齐**止损语义**。
- 复用 [prob_zone_sizing.compute_weekly_structure_plan](file:///home/ubuntu/projects/gemini_ai/utils/prob_zone_sizing.py#L414-L479) 的周线口径。

---

## 11. 实现状态（2026-12-01 落地）

分支 `feature/mc-algo-realign`（仅沙盘）。改动文件：

| 文件 | 改动 |
|---|---|
| [utils/find_support_resistence.py](file:///home/ubuntu/projects/gemini_ai/utils/find_support_resistence.py) | 新增 `get_weekly_extremes(instrument, weeks)`（Donchian 极值，D1） |
| [utils/__init__.py](file:///home/ubuntu/projects/gemini_ai/utils/__init__.py) | 导出 `get_weekly_extremes` |
| [utils/strategy_helpers.py](file:///home/ubuntu/projects/gemini_ai/utils/strategy_helpers.py) | `get_atr_with_volatility_context` 新增 `granularity="D"`（向后兼容） |
| [config_bot_v3.py](file:///home/ubuntu/projects/gemini_ai/config_bot_v3.py) | 新增 §5.2 参数（L170-L177） |
| [custom_strategy_v3.py](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py) | 新增 `_compute_weekly_structure_sltp` + 类属性；**直接替换** `ENABLE_ATR_SLTP` 主体；`_weekly_mode` gate 跳过 6R 尾仓 |
| [tests/test_weekly_structure_sltp.py](file:///home/ubuntu/projects/gemini_ai/tests/test_weekly_structure_sltp.py) | 新增 10 个单测 |

**遗留**：
1. §5.2 参数待 Shadow 校准（尤其 `W_ANCHOR_LOOKBACK_WEEKS`）。
2. **D2 前置**：单笔风险封顶（§6）— [utils/risk_budget.py](file:///home/ubuntu/projects/gemini_ai/utils/risk_budget.py) 已实现（P3 Doc A 纯计算模块），
   [scheduled_runner_v3.py L5412-L5447](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L5412-L5447) 为影子接线点（`RISK_BUDGET_APPLY_UNITS` 默认 False），
   尚需暴露真实 `existing_risk_amount` 后方可启用。
3. 信号 dict 的 `"atr"` 字段（[L1145](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L1145)）**保留 D-ATR**：
   [router_shadow_bridge.py L81-L93](file:///home/ubuntu/projects/gemini_ai/router_shadow_bridge.py#L81-L93) 用它算 `space_score=(atr/entry)/CAP` 与 `cost_score`，
   是组合分配的**波动性代理**、与 SL 锚无关；改传 W-ATR（约 5×）会饱和该分数，故**不改**。
