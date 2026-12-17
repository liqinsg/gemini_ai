# 2026-12-17 开发修改报告：拆除「一仓不开」闸门链 + 新增震荡趋势（实时 ER）识别

- 日期：2026-12-17
- 范围：入场闸门链修复（闸门 1–5）+ 统一 28 对 universe + 震荡趋势（实时 ER）闸
- 目标：解决「长期系统性空仓（~97% 周期零开仓）」，并让系统能识别并区别对待最危险的
  「震荡上/下行」形态（易两头扫 SL / 抓不住延续）。

---

## 1. 背景与问题

### 1.1 「一仓不开」的根因
系统过去长期几乎零开仓。逐层定位为一串叠加的入场闸门，任一道都能把信号清零：

1. **可用池窄**：可选池只有静态 12 对白名单（直盘为主），`GBPCHF`、`AUDCAD` 等交叉盘根本不在池内。
2. **全局动态白名单压缩**：`generate_dynamic_whitelist(top_n=3, bottom_n=3)` 把每周期候选压到极少数。
3. **MA 方向冲突**：入场要求「宏观强度方向 == 短线 MA 方向」同时成立；强趋势中 15m 快照的 MA 常在回抽 → 二者几乎不同时同向 → 系统性零开仓。
4. **每组强度通过数下限**：`MIN_STRENGTH_PASSING_PAIRS` 门槛过高，单组不足则整组作废。
5. **净敞口集中度上限**：`_pick_global_basket` 的每币种净敞口 `_cross_net_cap`，把同向集中信号全部挡掉。

### 1.2 市场形态识别过粗
原 regime 只分 `STRONG_MOMENTUM / CONSOLIDATION / NEUTRAL` 三类。用户指出「盘整」实为多种：
- 宽幅盘整、窄幅盘整；
- **震荡上/下行（最危险）**：价格确有方向性位移，但路径低效（来回打）。

其中「震荡上/下行」在旧实现里会落到 **STRONG_MOMENTUM**（被 aggressive 放行，反而加大风险）或 **NEUTRAL**（完全不做处理）——正是最容易两头打 SL 的形态却无人识别。

---

## 2. 改动总览

| 序号 | 主题 | 关键开关 | 默认 |
|---|---|---|---|
| 闸门 1 | 统一 28 对 universe | `UNIFIED_28_ENABLED` | false（**run.env 置 true 启用**）|
| 闸门 2 | 动态白名单不压缩 | 随闸门 1 生效 | — |
| 闸门 3 | MA 方向放宽 + 反向覆盖 + 周线突破分支 | `ENTRY_RELAX_MA_DIRECTION` / `ENTRY_RELAX_MA_OVERRIDE_CONFLICT` / `W_BREAKOUT_ENABLED` | false（**run.env 置 true**）|
| 闸门 4 | 每组强度通过数下限 2→1 | `MIN_STRENGTH_PASSING_PAIRS` | 1 |
| 闸门 5 | 每币种净敞口上限 2→3（boost 到 4）| `CROSS_MAX_NET_PER_CCY` | 3 |
| 新能力 | 震荡趋势（实时 ER）识别与处置 | `CHOPPY_TREND_ENABLED` | false（**run.env 置 true**）|

> 所有新开关均遵循「默认关闭 = 零行为变化；run.env 显式开启；可一键回滚」的既有约定。

---

## 3. 逐项改动

### 3.1 闸门 1 — 统一 28 对 universe

**新增** `utils/unified_universe.py`：把 `mc_data.yml` 的 28 对全部纳入统一强弱打分，并按报价货币自动补齐分组。只负责「universe 计算 + 报价货币分组派生」，**不直接下单**；任何异常由调用方吞掉（fail-safe）。

对外接口：
- `universe_28()` → 28 对 OANDA instrument（`EUR_USD` 形式）
- `extra_pairs(existing)` → 28 对中不在 `existing` 的新增对
- `quote_currencies` → 按顺序去重的报价货币
- `missing_quote_groups` → 缺报价货币分组的 `(组名, 报价)`

**接线**：
- `config_bot.py`：新增 `UNIFIED_28_ENABLED = False`（默认关）。
- `scheduled_runner_v3.py`：新增 `_apply_unified_universe_28()` 与 `_UNIFIED_28_ACTIVE`，在信号生成入口（`unified_universe=_UNIFIED_28_ACTIVE`）注入。
- `run.env`：`UNIFIED_28_ENABLED=true`。

### 3.2 闸门 2 — 动态白名单不再全局压缩

`custom_strategy_v3._dynamic_whitelist()`：当 `UNIFIED_UNIVERSE` 开启时，**不做** 全局「top-N 强 × bottom-N 弱」压缩，直接返回本组全部 `trade_pairs`（组间择优下放给 runner 的 `_pick_global_basket`）；否则沿用旧的 `generate_dynamic_whitelist(top_n=3, bottom_n=3, trend_confirm=True)`（零行为变化）。

### 3.3 闸门 3 — MA 方向放宽 + 反向覆盖 + 周线突破分支

**MA 方向放宽**（`custom_strategy_v3._relax_ma_direction`，位于 [L510](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L510)）：
- 下调 MA 多周期加权投票门槛（`ENTRY_RELAX_MA_REQUIRE_ALIGNED`，默认 1.0；run.env 设 1.4）。
- MA 无共识且强度足够时（`ENTRY_RELAX_MIN_STRENGTH`，run.env 设 0.05）按强度方向入场。

**MA 反向覆盖**（新增能力）：
- 当「MA 明确给方向且与强度相反」时，允许在 **STRONG_MOMENTUM 且 |strength| ≥ `ENTRY_RELAX_MA_CONFLICT_MIN_STRENGTH`（默认 1.5）** 条件下按强度方向覆盖 MA 投票。
- 这是「EURUSD 下跌千点却抓不到」的直接根因修复。

**周线突破分支**：价格击穿 13 周区间时启用突破 SL/TP（豁免 `TP_WRONG_SIDE` / `W_ENFORCE_MIN_RR` / `MACRO_PROTECTION`；其余进场过滤保持生效）。

开关：`run.env` 第 11 节，`ENTRY_RELAX_MA_DIRECTION=true`、`ENTRY_RELAX_MA_OVERRIDE_CONFLICT=true`、`W_BREAKOUT_ENABLED=true`。

### 3.4 闸门 4 — 每组强度通过数下限

`config.py`：`MIN_STRENGTH_PASSING_PAIRS = 1`（原 2 → 降为 1）。

### 3.5 闸门 5 — 每币种净敞口上限 2→3（boost 到 4）

- `run.env`：`CROSS_MAX_NET_PER_CCY=3`（原 2）。
- `scheduled_runner_v3.py`（[L7796](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L7796)）：boost 上限 `max(_CROSS_NET_CAP_BASE, 3)` → `max(_CROSS_NET_CAP_BASE, 4)`。
- 基础上限告警阈值 `>2` → `>3`（BASE 已达/超过 boost 上限时提示失去区分度）。

行为：`STRONG_MOMENTUM` 直接提额；`NEUTRAL` 需 `gap ≥ 1.8`；`CONSOLIDATION` / `NO_MC_DATA` 不提额；`STRONG_GAP` 合成标签再 `+1`（上限 `min(…, 8)`）。

> 副作用：基础上限 2→3 意味着**盘整时每币种也容忍 3**。若只想强趋势多开，可将 `CROSS_MAX_NET_PER_CCY` 改回 2（强趋势仍 boost 到 4）。

### 3.6 新能力 — 震荡趋势（实时 ER）识别与处置

**判定：实时 Kaufman ER**（新增于 `utils/range_detector.py`）
- [efficiency_ratio()](file:///home/ubuntu/projects/gemini_ai/utils/range_detector.py#L87-L124)：用日线算 `ER = |净位移| / 路径长度`，并返回 `D = |net| / ATR` 与方向。
- [is_choppy_trend()](file:///home/ubuntu/projects/gemini_ai/utils/range_detector.py#L127-L151)：命中 = **ER < `er_max`（0.35，路径低效）且 D ≥ `d_min`（1.0，确有位移）**。

判据正好把三种形态分开：

| 形态 | ER | D | 是否命中 |
|---|---|---|---|
| 干净趋势 | 高 | 大 | 否（ER 高）|
| 宽幅/窄幅盘整 | 低 | 小 | 否（D 不足，没走出距离）|
| **震荡上/下行** | **低** | **大** | **是** |

**处置：比 CONSOLIDATION 更谨慎，但不整组跳过**（新增于 `scheduled_runner_v3.py`）
- [`_is_choppy_pair()`](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L3226-L3246)：按 pair 缓存检测结果（`_CHOPPY_CACHE`，随 `_load_mc_cache` 每周期清理）。
- [`_apply_choppy_trend_gate()`](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L3248-L3284)：在 MC 闸之后按信号所属 pair 逐条处理：
  - 丢弃 override 信号；
  - 强度门槛 **≥ 0.50**（CONSOLIDATION 为 0.30）；
  - SL 放宽 **×1.4**（CONSOLIDATION 为 ×1.2）。
- 调用点：`_run_single_group()` 中 `_apply_mc_gate(...)` 之后立即调用。
- 现状：只为「本周期有信号的对」取数（≈一次网络取数/周期），避免无谓开销；未改动 MC 产出端与 regime 字符串。

---

## 4. 变更文件清单

### 代码
- `utils/range_detector.py`：新增 `efficiency_ratio()` / `is_choppy_trend()`（+67 行）。
- `utils/unified_universe.py`：**新增**，统一 28 对 universe 计算模块。
- `config.py`：新增 `CHOPPY_TREND_*` 默认值；`MIN_STRENGTH_PASSING_PAIRS` 1（+57 行）。
- `config_bot.py`：新增 `UNIFIED_28_ENABLED = False`（+5 行）。
- `custom_strategy_v3.py`：MA 方向放宽 / 反向覆盖 / 突破分支 / 动态白名单不压缩（+412 行）。
- `scheduled_runner_v3.py`：run.env 白名单、`_CHOPPY_TREND_SPEC` 解析、常量与缓存、闸门函数、28 对接线、net-cap boost 上限（+293 行）。
- `run.env`：第 11（入场放宽+突破）、12（28 对）、13（震荡趋势）节（+57 行）。

### 测试
- `tests/test_range_detector.py`：+ER 计算与 choppy 判定用例。
- `tests/test_mc_regime_routing.py`：+震荡趋势闸门分支用例。
- `tests/test_unified_universe.py`：**新增**，28 对 universe 用例。
- `tests/test_weekly_structure_sltp.py`：+6 override 用例。
- `tests/test_stage1_topup_cap_order.py`、`tests/test_pick_global_basket_exposure.py`：随 net-cap 上限调整同步。

---

## 5. 验证与测试

- `python -m py_compile scheduled_runner_v3.py config.py utils/range_detector.py`：通过。
- 实进程解析确认：`RESOLVED True 0.35 1.0 0.5 1.4 True`（`CHOPPY_TREND_*` 全部来自 run.env）。
- 相关回归集（`test_mc_regime_routing` / `test_pick_global_basket_exposure` / `test_stage1_topup_cap_order` / `test_netcap_boost_gate`）：通过。
- `tests/test_weekly_structure_sltp.py` 单独运行 **30 passed**。

### 已知的无关失败（非本次引入）
- `tests/test_range_detector.py::TestRangeDetector::test_returns_false_for_trending`：`is_sideways` 既有用例，`git stash` 到 HEAD 仍失败（预存）。
- `test_weekly_structure_sltp.py` 跨文件合并运行时 2 例失败（`test_breakout_default_off_flag` / `test_relax_default_off_in_config`）：跨文件 config 污染，单独运行通过（预存）。

---

## 6. 回滚

- 统一 28 对：`run.env` `UNIFIED_28_ENABLED=false` → 恢复 12 对静态白名单。
- 入场放宽 / 突破：`run.env` `ENTRY_RELAX_MA_DIRECTION=false`、`ENTRY_RELAX_MA_OVERRIDE_CONFLICT=false`、`W_BREAKOUT_ENABLED=false`。
- 净敞口：`run.env` `CROSS_MAX_NET_PER_CCY=2`。
- 震荡趋势：`run.env` `CHOPPY_TREND_ENABLED=false` → 完全恢复原行为。
- 阈值均可在 `run.env` 覆盖：`CHOPPY_TREND_ER_MAX` / `CHOPPY_TREND_D_MIN` / `CHOPPY_TREND_STRENGTH_HURDLE` / `CHOPPY_TREND_SL_WIDEN_FACTOR`。

---

## 7. 后续 / 待观察

- 观察下一个 15 分钟周期日志，确认 `CROSS_MAX_NET_PER_CCY=3` + boost 4 后是否开出新仓；并观察 `[CHOPPY GATE]` 实际命中与处置。
- `CHOPPY_TREND_LOOKBACK_BARS` 当前为默认 20（约一个月）。若希望 ER 更贴近「近期」，可调小到 10–14。
- `CONSOLIDATION` 与「震荡趋势」在少数情形可能叠加（SL 二次放宽），后续可按需加互斥。
- 可选：把 `ml/regime_labels.py` 的规范（D/ER/R/RV 四量）进一步统一进实盘 regime 判定。

---

## 8. 与既有规范的对照

- 震荡趋势判定复用 [ml/regime_labels.py](file:///home/ubuntu/projects/gemini_ai/ml/regime_labels.py) 的 ER 概念与阈值取向（`er_trend=0.35`、`d_trend=1.0`），是其实盘落地的最小切口。
- 对应规范文档：`docs/ml/regime_label_spec.md`、`docs/ml/response_to_regime_label_spec.md`。
