# ATR 闸门与短线 SL/TP 解耦 · 修改规格（Spec）

**Status:** Draft for review — 不含实现授权（不改代码、不改 live 配置、不下单）
**Date:** 2026-12-03
**Scope:** `scheduled_runner_v3` 的**短线**入场门槛（是否交易）与**短线** SL/TP 计算
**Related:**
- `docs/plans/2026-12-01-weekly-structure-sl.md`（周线中长线设计 —— 本 spec **不**与其合并）
- `docs/plans/2026-12-01-global-entry-exit-position-control-plan.md`（exit 未全局仲裁）
- `docs/plans/2026-11-30-volatility-gate-mc-pipeline-fixes.md`（ATR 门现状基线，Task 4）
- `docs/plans/2026-11-29-28-pair-router-integration.md`（含"时段窗口"模板，尚未在 v3 落地）
- 外部评审稿：《Short-Term D/W-Aware Stop-Loss and Take-Profit Design Plan》(2026-12-03)

---

## 0. 一句话

把"**是否交易**"的判据从**时间轴（session 时段）**换成 **ATR（市场状态）**；并把 ATR 从 SL/TP 里彻底拿出去，只留在**门槛侧**。

## 1. 原则（本 spec 的全部依据）

1. **ATR = 市场状态尺**：衡量"有没有行情 / 波动多大"，**不衡量方向**。
2. **ATR 只做门（gate）**：低 ATR 不开仓；高 ATR 且**方向确认**才开/加仓。
3. **ATR 绝不进 TP**；SL 侧也只能做"结构锚之外的 buffer"，锚点必须是结构。
4. **门与尺必须同一把钟**（同一时间框架）。门用日线、尺用周线 = 缝。
5. **session 时段门是 ATR 门的粗代理** → 由 ATR 门取代（例：澳新/亚盘大多无行情或反行情，ATR 天然偏低，无需硬编码时段）。

## 2. 现状对账（源码即真相）

| # | 事实 | 证据 |
|---|---|---|
| A1 | **ATR 硬地板已存在**：`ATR_MIN_PIPS=6.0` + `ATR_MIN_RELATIVE_PCT=0.045%` | `config_bot.py`；`custom_strategy_v3.py:353-368`、`_atr_low_vol_gate:376-409` |
| A2 | override 旁路**已关**（`ATR_MIN_FILTER_BYPASS_OVERRIDE=False`），门槛**已脱离** `ENABLE_ATR_SLTP` | `custom_strategy_v3.py:331-339, 934-947` |
| A3 | **相对历史软门仅影子**：`ATR_REL_VOL_SHADOW=True / ATR_REL_Z_FLOOR=-1.0`，z ≤ −1 只打日志**不阻断** | `custom_strategy_v3.py:341-352, 401-408` |
| A4 | 门槛 ATR 用**默认粒度 "D"（日线）** | `utils/strategy_helpers.py:109-114` |
| A5 | 短线 SL/TP 走 **W-ATR（周线）** | `custom_strategy_v3.py:966-971` |
| A6 | `ENABLE_ATR_SLTP=True` 时 v3 短线用 **13 周结构锚**（中长线坐标） | `custom_strategy_v3.py:411-481, 950-1025` |
| A7 | **ATR×系数旧口径仍在 legacy** | `config.py:171-174`；`config_bot.py:237-242`；`global_portfolio_router_v1_1_5.py:101-105`；`utils/custom_strategy.py:186-207` |
| A8 | runner v3 **无任何 session/时段过滤**（既往已判"不做"） | volatility-gate 计划 §0-F2、§6 |
| A9 | router 计划含**"时段窗口"**模板（尚未在 v3 落地） | `28-pair-router-integration.md:200, 297-298` |
| A10 | 波动**分档上限**存在：`MAX_OPEN_LOW_VOL=2 / MID=2 / HIGH=6` | `config_bot_v3.py:580-582` |

**结论**：贵原则落下来，真正缺的是两条 —— **A3 的相对门没上闸**（门还漏），**A4/A5/A6 门与尺不同钟且短线锚跑去了周线**（尺换错了钟）。

## 3. 目标 / 非目标

**Goal**
- 用 ATR 门取代 session 时段门（原则 5）。
- 相对波动门从影子升为**可配置阻断**，且与 SL/TP **同钟**（原则 4）。
- 短线 SL/TP **脱周线**：结构锚（H4/H1 swing）+ ATR 仅 buffer；TP 零 ATR（原则 3）。

**Non-goal**
- 不改 MC 方向概率 / regime 分类 / 入场资格 / MC 仓位策略。
- 不重设计 exit 全局仲裁（仅登记依赖）。
- 不动周线中长线策略（`W_ANCHOR_LOOKBACK_WEEKS=13` 系列）。
- 不部署、不改 live 配置、不下单。

## 4. 修改项

> 每项给出：动机 / 触点 / 行为 / 验收。均为**提案**，未实现。

### M1｜ATR 入场门取代 session 时段门（可阻断 + 同钟）— 最高优先

- **动机**：原则 2/4/5。低波动不交易应由 ATR 判定，不由时钟判定。
- **触点**
  - `custom_strategy_v3.py`：`_atr_low_vol_gate`（把 `ATR_REL_VOL_SHADOW` 从 log-only 升为**可配置 blocking**）。
  - 配置：`ATR_REL_VOL_SHADOW` / `ATR_REL_Z_FLOOR`；新增"门与尺同钟"粒度开关 `ATR_GATE_GRANULARITY`（默认取 `SLTP_EXEC_TIMEFRAME`）。
  - `docs/plans/2026-11-29-28-pair-router-integration.md`：模板"时段窗口"列 → 标注**由 ATR 门取代**，不再是入场判据。
- **行为**
  - 低 ATR（绝对值 + 相对自身历史分位）→ skip（绝对值已有；补相对那半）。
  - 门槛 ATR 粒度**显式**与短线 SL/TP 同钟。
  - 保留 shadow 开关做灰度（先 log 后 enforce）。
- **验收**：`low_vol_atr` / `low_vol_relative_shadow` 计数分周期对照；灰度期 skip 率按 pair/TF 归因。
- **注意**：与 `MAX_OPEN_LOW_VOL=2` 等分档上限**不重复扣**（门 ≠ 上限）。

### M2｜短线 SL/TP 脱周线锚 — 主菜

- **动机**：原则 3 + 用户"短线与周线结构必须分离"。
- **触点**：`custom_strategy_v3.py` 的 `ENABLE_ATR_SLTP=True` 分支（现为 W 结构锚）。
- **行为**（对接外部稿 §5/§6）
  - 锚点 = **H4 优先、无则 H1 的确认 swing**（结构失效点）；H4/H1 都无 → skip。
  - ATR 仅作 buffer：`floor` 防塌 **且** 相对 swing 距离设**上限护栏**（防"止损随 ATR 漂移"复发，见 weekly-structure-sl §0）。
  - TP = **MFE 分位（walk-forward，禁未来信息）** + **最近 D1 结构封顶**；**全程零 ATR**。
  - 显式 `SLTP_EXEC_TIMEFRAME`，不从 H4/H1/M30 对齐推断。
  - 周线极值仅作 context，不作短线锚。
- **隔离**：新增独立开关，**不复用** `ENABLE_ATR_SLTP`；与 Pair Timeframe Adapter 分开 rollout。
- **验收**：**同入场候选**上 A/B 回放（新 swing 法 vs 现 W 结构法），比对 net R:R、持仓时长、拒绝原因、尾部损失。

### M3｜ATR 彻底退出 TP、清理 legacy 系数

- **动机**：原则 3。
- **触点**：`config.py`（`JPY_ATR_RR_MULTIPLE` / `ATR_MULTIPLIER_SL/TP`）、`config_bot.py` 各 profile（`ATR_SL_MULT` / `ATR_TP_MULT`）、`global_portfolio_router_v1_1_5.py`（`SL_ATR_MULT` / `SHADOW_EXIT_TP_ATR`）、`utils/custom_strategy.py`。
- **行为**：标 `deprecated`（保留以不破坏 legacy runner）；确认活跃 TP 路径**无 ATR**。
- **验收**：grep 确认无活跃 TP 由 ATR 决定；legacy 路径行为不变。

### M4｜"大 ATR + 方向确认 → 加仓"触发（可选，单独 rollout）

- **动机**：原则 2。
- **现状**：只有 `MC=STRONG_MOMENTUM` 的 net-cap boost（挂 MC 强度、非 ATR）+ 波动分档上限。
- **触点**：`scheduled_runner_v3.py` TOPUP / net-cap 逻辑。
- **约束**：受 `MIN_POSITION_HOLD_MIN=120`、`MC_TOPUP_COOLDOWN_MIN=120` 约束；方向确认口径须单独定义。
- **验收**：单独回放，**不与 M1–M3 混**一个 rollout。

## 5. 决策清单（写码前必须全部拍板，blocking）

| ID | 决策 | 关联 |
|---|---|---|
| S1 | 门的粒度 = `SLTP_EXEC_TIMEFRAME`？阈值口径（绝对 pips + 相对价格% vs 相对 ATR 均值%）二选一，不混用 | M1/A3/A4 |
| S2 | 相对历史门是否上线阻断；灰度期长度与放行条件 | M1/A3 |
| S3 | 短线执行 TF 显式取值（H1 / H4 / M30） | M2 |
| S4 | swing 确认 `N_SWING`、最大时效、最小/最大停损距离 | M2 |
| S5 | buffer 上限护栏系数（防 ATR 漂移） | M2/weekly-structure-sl §0 |
| S6 | MFE horizon `H` 与分位；walk-forward 窗口 | M2 |
| S7 | time exit 与现有 exit 通道的优先级（**依赖全局仲裁**） | M2/global plan §2.1 |
| S8 | 加仓触发的"方向确认"口径与 net-cap 交互 | M4 |

## 6. 回放 / 验收口径

1. 固定入场生成，只对比退出/风控设计，隔离变量。
2. walk-forward 切分；每轮只校准少量参数；不在最终 holdout 上调参。
3. 同 bar 双触（SL & TP）：用 M1/M5 定序；无法定序 → 标 ambiguous，**绝不假设 TP first**。
4. 指标：净期望(R)、回撤、尾部损失、平均持仓、成交数、拒绝率/原因、成本。
5. 校验无未来函数（swing 确认、分位、D1 位、MFE 构造）。
6. 先影子记录，再谈订单效果。

## 7. 分阶段

1. **M1**（低风险、纯门槛）：先补缝、同钟；灰度。
2. **M2**（主菜）：短线 SL/TP 脱周线；A/B 回放。
3. **M3**（清债）：ATR 退出 TP、标 deprecated。
4. **M4**（新策略）：单独定方向确认与触发。

## 8. 不做清单

- 不做 session/时钟过滤（沿用 volatility-gate §6 结论；由 ATR 门取代）。
- 不用 D1/W1 极值替换短线 SL。
- 不把 ATR 加进 TP，不跨钟相加/相除 ATR。
- 不在 exit 全局仲裁到位前，把 time exit / TP update 接成独立竞争路径。
