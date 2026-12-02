# 按周线结构设置止损 · A/B 裁决清单

> 用途：把「已实现设计 A」与「新修订提案 B」的每一处分歧，整理成可由 owner 逐条拍板的清单。
> 生成：2026-12-02 · 分支 `feature/mc-algo-realign`（仅沙盘，不合并 / 不部署线上）
> 对照对象
> - **A（已实现）**：[2026-12-01-weekly-structure-sl.md](file:///home/ubuntu/projects/gemini_ai/docs/plans/2026-12-01-weekly-structure-sl.md) + [custom_strategy_v3.py](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py)
> - **B（新提案）**：[W_STRUCTURE_SLTP_REVISED_SECTION.md](file:///home/ubuntu/projects/gemini_ai/docs/plans/W_STRUCTURE_SLTP_REVISED_SECTION.md) + [W_STRUCTURE_REPLAY_SPEC.md](file:///home/ubuntu/projects/gemini_ai/docs/plans/W_STRUCTURE_REPLAY_SPEC.md)
> 表中「建议」列仅为顾问意见，最终由 owner 裁定。

---

## 0. 一页速览

| # | 议题 | A（已实现） | B（新提案） | 级别 | 可否先跑 replay | 建议 |
|---|---|---|---|---|---|---|
| 1 | SL 锚点 (D1) | 近 N 周 Donchian 极值（13 周） | 最后确认的周线 HL/LH + 趋势检查 | 🔴 硬冲突 | ✅（B 的 replay Q2/Q3 正为此） | 先跑 replay 再定 |
| 2 | floor 行为 | 贴价 → 放宽到 floor | 贴价 → `SKIP_TOO_CLOSE_TO_STRUCTURE` | 🔴 硬冲突 | ✅ | 倾向 B（语义一致） |
| 3 | 落地方式 (D3) | 直接替换，无开关 | 沙盘期保留 `SL_MODE` 开关 | 🔴 硬冲突 | — | 倾向 B（可回滚、保回归） |
| 4 | 止盈 (D4) | 单腿 = 顺势下一周线结构 | 两腿：TP1 部分 + runner 移动止损 | 🔴 硬冲突 | ✅ | 拆两步，先定 TP1 语义 |
| 5 | buffer 公式 | `max(MIN_SL_BUFFER_PIPS, 0.25×W-ATR)` | `spread + 0.10×W-ATR` | 🟠 参数 | ✅（网格） | replay 网格定 |
| 6 | floor 默认值 | `1.0` | `0.5` | 🟠 参数 | ✅（网格） | replay 网格定 |
| 7 | 最小 R:R | 复用 `MIN_RR=1.2` | 独立 `W_MIN_RR=1.5` | 🟠 参数 | ✅ | 倾向 B（键独立、不可被旧开关静默关闭） |
| 8 | 风险封顶口径 | pip 距离 | 账户币 + FX 换算（`RISK_BUDGET_ACCT`） | 🟠 口径 | — | 采纳 B（现有模块已是账户币口径） |
| 9 | 低于最小手数 | 未明确（现状向上取整） | 绝不向上取整，`SKIP_BELOW_MIN_SIZE` | 🟠 口径 | ✅ | 采纳 B（需改 `risk_budget`） |
| 10 | 参数字典 | `W_ANCHOR_LOOKBACK_WEEKS=13` | `W_SWING_WINDOW=2` + `W_LOOKBACK=52` | 🟠 命名 | — | 随 D1 定 |
| 11 | `is_pivot` 标记 | 不依赖 | `get_support_resistance` 须暴露 | 🟡 新增 | — | 随 D1 定 |
| 12 | replay 引擎 | 无（仅 Shadow 一句） | `tools/replay_w_structure/` 全套 | 🟡 新增 | — | 建议先做（可解 #1/#2/#4） |
| 13 | D5 主动出场 | 暂不做 | 可选软出场（延后） | 🟢 已对齐 | — | 无需裁决 |

**先决依赖**：`#1 D1` 与 `#2 floor` 是地基；`#4 D4`、`#10`、`#11` 都随 `#1` 连带变化。未定 `#1` 前改其余几项属白改。

---

## 1. 硬冲突（先决项）

### #1 · SL 锚点（D1） 🔴

| | 内容 |
|---|---|
| **A 已实现** | `get_weekly_extremes(pair, weeks=13)`：近 13 周**窗口最低/最高**（Donchian 极值）；多头锚最低、空头锚最高。 |
| **B 新提案** | 取**最后确认的周线摆动低/高** `L1`，并要求 `L1 > L2`（更高低）作趋势语境；多头 `anchor=L1` 且须 `< entry`，否则 `SKIP_STRUCTURE_AMBIGUOUS` / `SKIP_ANCHOR_WRONG_SIDE`；依赖 `is_pivot` 标记，**拒绝 fallback 水平**。 |
| **冲突点** | A 的「窗口极值」在 B 的词汇表里正是 **fallback level**，被 B 明文**禁止**用作锚点/TP1/trail。二者是两条对立路线。 |
| **A 的代价** | 锚点可能过远（整段回看的最低点）→ SL 很宽 → 手数被压到 `MIN_LOT` 甚至跳过；且「窗口极值」不含趋势语境，可能锚在一段已被跌破的旧低。 |
| **B 的代价** | HL/LH 序列规则可能 **skip 掉大量有效信号**（B 自己也承认需 replay 复测）；且强依赖 `is_pivot` 与分形确认时点。 |
| **能否先跑 replay** | ✅ **能，且这正是 B 设计 replay Q2/Q3 的目的**："赢家 MAE 是否例行击穿结构止损" 用来证伪锚点定义。 |
| **建议** | 不要现在拍。先实现 replay（#12），用真实历史信号对 A/B 两种锚点做同一批信号的回测；若 A 的「赢家 MAE 击穿率」高 → A 锚点错；若 B 的「结构歧义 skip 率」高 → B 规则过严，退回 B 自己给出的放宽版（"last confirmed pivot on correct side"）。 |

### #2 · floor 行为 🔴

| | 内容 |
|---|---|
| **A 已实现** | `if raw < floor: raw = floor` → **把 SL 放宽**到 `FLOOR_ATR_MULT×W-ATR` 之外。 |
| **B 新提案** | `if struct < floor: SKIP_TOO_CLOSE_TO_STRUCTURE` → **跳过**，理由是"放宽后的止损已不「在结构之外」，设计语义自我破坏"。 |
| **冲突点** | 同一情形，A **放宽**、B **跳过**，行为相反。 |
| **A 的代价** | SL 不再紧贴结构 → 违反「结构驱动」初衷；等于用 ATR 悄悄改写了锚点。 |
| **B 的代价** | 会额外丢弃一批「价格贴着周线低点进场」的信号（这类恰是趋势启动早期）。 |
| **能否先跑 replay** | ✅ 能。replay 的 retention 表按 skip reason 拆分即可量化 B 多丢多少信号。 |
| **建议** | 倾向 B（语义自洽），但用 replay 量化 skip 增幅后再定。 |

### #3 · 落地方式（D3） 🔴

| | 内容 |
|---|---|
| **A 已实现** | **直接替换** `ENABLE_ATR_SLTP=True` 主体，不新增开关；线上隔离仅靠分支。 |
| **B 新提案** | 沙盘期保留 `SL_MODE`（`"atr"` / `"weekly_structure"`）开关，**使回归可与现状 byte-identical**；分支晋级时才移除开关。 |
| **冲突点** | 「无开关直接替换」 vs 「有开关灰度」。 |
| **A 的代价** | 无法在同一代码路径上做 A/B 字节级对照回归；回滚只能靠 git。 |
| **B 的代价** | 多一条开关路径需长期维护；有"开关残留"风险。 |
| **能否先跑 replay** | —（纯工程决策） |
| **建议** | 倾向 B。沙盘期有 `SL_MODE` 能大幅降低「改坏了但没人发现」的风险，且 replay 的 baseline 模式正好需要"能跑出旧逻辑"。晋级时删开关即可。 |

### #4 · 止盈与出场（D4/D5） 🔴

| | 内容 |
|---|---|
| **A 已实现** | **单腿**：`TP = 顺势下一周线结构 − FRONT_RUN_PIPS`；`_weekly_mode` gate 跳过 6R 尾仓改写；无部分止盈、无 trailing。 |
| **B 新提案** | **两腿**：`TP1` 部分止盈（有前向结构 → `min(结构, TP1_MAX_R×risk)`；无结构 → `TP1_R×risk`）；余仓 runner 按**周线 HL/LH** 移动止损（仅收盘 bar 更新、仅顺向）；无固定全仓 TP。 |
| **冲突点** | 单腿全仓 vs 两腿（部分+移动止损）；且 B 的 runner 又依赖 #1 的 HL/LH 定义。 |
| **A 的代价** | 全仓单一目标，趋势延续时无 runner 吃大段；到下一结构即全平，可能过早。 |
| **B 的代价** | 复杂度显著上升（部分成交、trailing、breakeven 迁移）；且 runner 的 HL/LH 与 #1 耦合。 |
| **能否先跑 replay** | ✅ 能。B 的 replay 已在参数网格含 `TP1_FRAC` / `TP1_R` / `TP1_MAX_R`。 |
| **建议** | 拆两步：**先定 TP1 的语义**（沿用结构 or 引入 R-based），runner trailing 作为第二步（依赖 #1 定稿）。 |

---

## 2. 参数与口径（可与 D1 解耦）

| # | 议题 | A | B | 建议 |
|---|---|---|---|---|
| 5 | buffer 公式 | `max(MIN_SL_BUFFER_PIPS, 0.25×W-ATR)` | `spread + BUF_ATR_FRAC(0.10)×W-ATR` | 两者都含点差，差异在"加法+点差显式" vs "取大值"。用 replay 网格（`BUF_ATR_FRAC` ∈ {0,0.10,0.25}）定。 |
| 6 | floor 默认 | `1.0` | `0.5` | replay 网格（{0.25,0.5,1.0}）定。 |
| 7 | 最小 R:R | 复用 `MIN_RR=1.2`（由 `W_ENFORCE_MIN_RR` 控制） | 独立键 `W_MIN_RR=1.5` | 倾向 B：独立键可避免被遗留的 `ENABLE_MIN_RR_GATE` 静默关闭。 |
| 8 | 风险封顶口径 | 设计文档按 **pip 距离** | 按 **账户币 + FX 换算**（`RISK_BUDGET_ACCT`） | 采纳 B。**现有 [risk_budget.plan_units(…, fx_rate)](file:///home/ubuntu/projects/gemini_ai/utils/risk_budget.py#L91) 已是账户币口径**，直接复用即可。 |
| 9 | 低于最小手数 | 未明确（现状会**向上取整**） | **绝不向上取整，跳过** | 采纳 B。**注意**：[risk_budget.py L133-L135](file:///home/ubuntu/projects/gemini_ai/utils/risk_budget.py#L133-L135) 现在 `units = max(min_units, round(raw))` 是**向上取整**，与 B 相反，需改。 |
| 10 | 参数字典 | `W_ANCHOR_LOOKBACK_WEEKS=13` | `W_SWING_WINDOW=2` + `W_LOOKBACK=52` | 随 #1 定：A 锚点用窗口、B 锚点用分形窗口。 |

---

## 3. 新增件

| # | 议题 | A | B | 建议 |
|---|---|---|---|---|
| 11 | `is_pivot` 标记 | 不需要（Donchian） | `get_support_resistance` 须暴露 `is_pivot`，fallback 另标 | 随 #1 定；若采 A 则不需要。 |
| 12 | replay 引擎 | 无（设计文档仅一句「Shadow 并行记录」） | 完整离线回放：无未来函数规则、wick 成交模型、参数网格、时间拆分、先定阈值再跑、`tools/replay_w_structure/` | **建议先做**。它是 #1/#2/#4 的**唯一客观裁决依据**，避免靠直觉定锚点。 |

---

## 4. 已对齐（无需裁决）

- ATR **换锚不删**：W-ATR 仅用于 buffer + floor；`ENABLE_ATR_MIN_FILTER`（死盘过滤）不动。
- **不设上限**（D2 主体），远端结构靠风险封顶兜底。
- **6R 尾块在 W 模式须绕过/替换** —— A 的 `_weekly_mode` gate 已做到。
- 删除 STRONG_MOMENTUM anti-whipsaw 补丁（原 L884-L898）。
- `get_atr_with_volatility_context` 支持 timeframe —— A 已加 `granularity`。
- **只用已收盘 bar**：A 的取数经 [get_candles（`complete` 过滤，L421）](file:///home/ubuntu/projects/gemini_ai/utils/trading_core.py#L421) 天然满足 B 的无未来函数规则。
- **风险封顶是前置依赖**；且 [risk_budget.py](file:///home/ubuntu/projects/gemini_ai/utils/risk_budget.py) 已支持 FX 换算。
- D5 主动（软）出场：A「暂不做」与 B「可选、延后」一致。

---

## 5. 建议裁决顺序

```
#12 replay 引擎（先建客观依据）
      │
      ├──► #1 锚点 D1 ──┬──► #10 参数命名
      │                 └──► #11 is_pivot
      │
      ├──► #2 floor（放宽 vs 跳过）
      │
      └──► #4 D4 止盈 ──► runner trailing（第二步，依赖 #1）

#3 开关（工程决策，可并行先定）
#5/#6/#7 参数 ──► replay 网格落地后定
#8/#9 口径 ──► 可直接采纳 B（有现成/小改模块）
```

---

## 6. 若不想逐条看：一组自洽的默认建议

> 仅供快速起步，需 owner 确认；其中 #1 仍强烈建议先跑 replay。

1. **#3 采 B**：加 `SL_MODE` 开关，先保回归。
2. **#12 先做 replay**，用真实信号对 #1/#2/#4 出数。
3. **#8 / #9 直接采 B**（账户币口径 + 绝不向上取整；改 `risk_budget.py`）。
4. **#5 / #6 / #7 交给 replay 网格**，暂不硬编码。
5. **#1 / #2 / #4 等 replay 结果再拍**；在结果出来前，A 的实现作为可回滚的 baseline 保留。
