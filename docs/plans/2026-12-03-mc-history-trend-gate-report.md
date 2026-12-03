# MC 历史趋势闸 —— 修改完成报告

- 日期：2026-12-03
- 状态：**已完成并自测通过；`MC_HISTORY_ENFORCE_BLOCK=True`（已开启拦截）**
- 触发事件：回放 30 Nov EUR/JPY 空单，发现系统只看当日 MC 快照、漏读 history 拐头
- 落点（Owner 确认）：**冲突闸前置条件 (a)**；窗口口径 **N=5 交易日、原始 Δ**

---

## 1. 问题与根因

### 现象
30 Nov EUR/JPY 顺势空单被"无冲突"放行，但 MC 历史序列已显示反向概率（p_up）在回升（拐头）。

### 根因
执行链路只消费**当日单快照**：

- `_get_mc_item(date_val="latest")` 只取最新一份 MC 快照。
- 冲突闸 `_check_mc_direction_conflict` 只用**一个标量**判定：
  - `reverse_prob ≥ MC_CONFLICT_SEVERE_THRESHOLD(0.58)` → SEVERE
  - `reverse_prob ≥ MC_CONFLICT_PROB_THRESHOLD(0.52)` → MODERATE
  - 否则 → 无冲突
- 30 Nov 快照（[mc_D_EURJPY_20261130_1130.json](file:///home/ubuntu/projects/gemini_ai/mc_results/mc_D_EURJPY_20261130_1130.json)）：`p_up=34.8`、`p_down=65.2`、`ann_drift_pct=-18.67`、`regime="⚡ D STRONG MOMENTUM"`。
- SELL 的逆向概率 = `p_up = 0.348 < 0.52` → **既不 SEVERE 也不 MODERATE → 放行**。

> 结论：单快照只给"**水平**"（当前 p_up / regime / drift），给不出"**斜率/拐头**"。回升迹象是一阶信息，单点天然缺失。

---

## 2. 修改范围（3 个文件）

| 文件 | 改动 | 说明 |
|---|---|---|
| [config_bot.py](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L78-L88) | 新增 4 个全局配置键 + `_GLOBAL_CONSTANT_KEYS` 登记 | v3 全局配置主源 |
| [scheduled_runner_v3.py](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2755-L2950) | 常量区 + 3 个新函数 + 冲突闸升级块 + cycle 缓存清理 | 真实执行器 |
| [scheduled_runner.py](file:///home/ubuntu/projects/gemini_ai/scheduled_runner.py#L2755-L2950) | 与 v3 逐字节同步 | 同套逻辑，须同步 |

---

## 3. 设计与实现要点

### 3.1 配置键（[config_bot.py](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L85-L88)）
```python
MC_HISTORY_ENABLE = True
MC_HISTORY_WINDOW_DAYS = 5          # 用最近 N+1 个交易日的日线快照算 Δ
MC_HISTORY_PROB_DELTA_PCT = 1.0     # 反向概率 N 日变化 ≥ 该值(百分点) → 视为拐头
MC_HISTORY_ENFORCE_BLOCK = True     # True → MODERATE_HISTORY 直接拒单
```
- 已在 `_GLOBAL_CONSTANT_KEYS` 登记，确保 profile 合并可读取。
- `MC_HISTORY_ENABLE=False` → 完全不读历史，零行为变化。

### 3.2 三个新函数（两 runner 同位置）
- `_normalize_mc_pair()` — 归一化 pair（`EURJPY=X` / `EUR_JPY` → `EURJPY`）。
- `_load_mc_history_series(pair)` — 扫描 `mc_results/`，**合并两类落盘快照**：
  - per-pair：`mc_D_<PAIR>_YYYYMMDD_HHMM.json`（扁平）
  - all_pairs：`mc_D_all_pairs_YYYYMMDD_HHMM.json`（`results` 字典）
  - 同日多份取**时间戳最新**者；cycle 内按 pair 缓存 `_MC_HISTORY_CACHE`。
- `_fetch_mc_history_trend(pair)` — 算近窗口一阶变化：
  `{days_available, window, base_day, cur_day, dp_up, dp_down, ddrift}`。

### 3.3 冲突闸前置条件（[scheduled_runner_v3.py](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2925-L2950)）
仅当**当日快照无冲突**（`mc_conflict is None`）时，再查历史：

- SELL 取 `Δp_up`、BUY 取 `Δp_down`；`rev_delta ≥ MC_HISTORY_PROB_DELTA_PCT` → 升级为 `mc_conflict="MODERATE_HISTORY"`。
- 记录 `mc_hist_dp_up` / `mc_hist_d_drift`，打日志：
  `[MC HIST] SELL EUR_JPY | 反向概率5日 +2.8pt (Δp_up=+2.8, Δdrift=+0.00) [2026-11-24→2026-12-01]`
- `MC_HISTORY_ENFORCE_BLOCK=True` → 直接 `continue` 剔除该信号。

### 3.4 cycle 缓存清理
`_cycle_cache_reset()` 增加 `_MC_HISTORY_CACHE.clear()`（与 `_MC_CACHE` 同生命周期）。

---

## 4. 安全护栏（fail-open，宁可不算也不误伤）

1. **数据不足**：可用交易日 `< N+1` → 返回 `None`，退回纯当日快照逻辑。
2. **交易日连续性护栏**：base 快照必须落在 cur 之前 `N+4` 个日历日内，否则判定历史有缺口（稀疏快照）→ 返回 `None`。
   - 此护栏为自测时发现并补：实盘 EUR/JPY 仅稀疏点，取 `days[-1-5]` 会拿到"2 个月前的点"当成"5 日前的点"，算出无意义 Δ。
3. **开关默认安全**：`MC_HISTORY_ENABLE=False` 完全不读盘；`MC_HISTORY_ENFORCE_BLOCK` 关闭时只标记不拒单。

---

## 5. 自测结果（全部通过）

| 用例 | 数据 | 期望 | 结果 |
|---|---|---|---|
| A 实盘稀疏 | 实盘 `mc_results/`（EUR_JPY） | `None`（护栏生效） | ✅ |
| B 连续拐头 | 合成 2026-11-24→12-01，p_up 32.0→34.8 | `MODERATE_HISTORY`，记录 dp_up，默认 kept | ✅ |
| C 平坦历史 | 合成无变化 | 不升级 | ✅ |
| D 强制拦截 | B + `ENFORCE_BLOCK=True` | SELL 被剔除（kept=0） | ✅ |
| E 同日多份 | 同日 0000 + 0900 两份 | 取 0900（时间戳最新） | ✅ |

- `python -m py_compile scheduled_runner_v3.py scheduled_runner.py config_bot.py` → **通过**。
- 运行时实测：`config_bot` / `scheduled_runner_v3` / `scheduled_runner` 三者 `MC_HISTORY_ENFORCE_BLOCK` 均为 `True`。

---

## 6. 当前状态与注意点

- **拦截已开启**：`MC_HISTORY_ENFORCE_BLOCK=True`（2026-12-03 Owner 开启）；阈值保持 `WINDOW_DAYS=5`、`PROB_DELTA_PCT=1.0`。
- **实盘历史仍稀疏**：当前 `mc_results/` 多为零星快照 → 历史闸**多走 fail-open**，等快照积累到连续 N+1 日才真正参与判断。
- **观察点**：
  - 日志 `[MC HIST] ... 反向概率5日 +X.Xpt` 出现频率与拒单量；
  - 若误伤/过频，回调 `MC_HISTORY_PROB_DELTA_PCT`（放宽→调大）或 `MC_HISTORY_WINDOW_DAYS`；
  - 若需临时回退为"只标记不拒单"：`MC_HISTORY_ENFORCE_BLOCK=False`；完全停用：`MC_HISTORY_ENABLE=False`。

---

## 7. 变更清单（便于回滚）

| 位置 | 内容 |
|---|---|
| `config_bot.py` L78-L88 | MC 历史趋势闸配置块（4 键） |
| `config_bot.py` L231 | `_GLOBAL_CONSTANT_KEYS` 登记 4 键 |
| `scheduled_runner_v3.py` L2670-L2679 | 常量区（4 常量 + 两缓存字典） |
| `scheduled_runner_v3.py` L2755-L2870 | 3 个新函数 |
| `scheduled_runner_v3.py` L2925-L2950 | 冲突闸前置条件升级块 |
| `scheduled_runner_v3.py` L535 | `_cycle_cache_reset` 增加 `_MC_HISTORY_CACHE.clear()` |
| `scheduled_runner.py` 同位置 | 与 v3 逐字节同步 |
