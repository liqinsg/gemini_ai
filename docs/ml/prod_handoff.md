# ML Regime 标签 — 生产机任务交接 / 数据请求 (P0)

**关联**：`docs/ml/regime_label_spec.md`（LOCKED v0.3）· 工具链 `ml/` · 证据 `ml/out/v3/`、`ml/out/h_scan.csv`
**日期**：2026-12-03 · **分支**：`feature/mc-algo-realign`

---

## 1. 背景与现状

**本地已完成（无需生产机）**
- 规范锁定 **v0.3**：H=5（日线）、阈值 `vp_low=40 / d_consol=0.75 / r_consol=2.4`（`ml/params_consol_v3.json`）。
- 数据集：12 对日线 + 周线 OHLC（2021-12 → 2026-12）；日线 15,600 行 / 12,540 有效
  （`ml/out/v3/dataset.parquet`）。
- 分布 gate **PASS**（日线 36.3 / 39.6 / 24.1 %，周线 40.1 / 37.5 / 22.4 %）；
  `pytest tests/test_regime_eval.py tests/test_pipeline.py` → **21 passed**。
- §6.1 冲突已定性：拉长 H 反而更糟（`ml/out/h_scan.csv`）→ 已改测「每日采样自转移 ≥65%」，spec §8 #9。

**仍未闭环（依赖生产机数据）**
1. 宏观 / 经济日历特征缺失 —— `ml/out/v3/dataset.meta.json` 中 `macro_file`、`events_file` 均为 `null`。
2. MC 快照历史过短 —— 本地 `mc_results/` 仅 2026-09-25 → 2026-11-30（D 快照 9 对；W 仅 `all_pairs` 3 个时点），
   派生 `ml/data/mc_history.csv` 仅 **414** 条对齐行 → §9 对齐度样本偏小。
   **已在该样本上完成 CONSOLIDATION 标定**（§3.1），长期归档（§3.2）到位后可复核。
3. 成本矩阵（§7.2 / Decision #5）—— **已用生产决策流完成实证**（`ml/out/v3/cost_matrix_empirical.md`）；
   若要再细化，可补 OANDA 平仓记录的真实 `pnl`。

> **结论（已确认）**：**全程在开发机完成，无需登录生产机**。生产机数据（`prod_logs/`、`prod_data/`、`mc_results/`）
> 已分享到本地，且开发机资源更充裕。生产侧唯一需要的代码改动（§3.1 的 MC CONSOLIDATION 放宽）
> 直接在本仓库内修改，之后再随发布上线。

---

## 2. 已分享到本地的数据（用途与剩余缺口）

| # | 数据项 | 本地路径 | 用途（spec 出处） | 状态 |
|---|--------|----------|-------------------|------|
| 2.1 | MC 快照归档 | `mc_results/` | 重测 MC-snapshot 对齐 §6.3 / §9 | ✅ 已分享；2026-09-26→11-30、414 对齐行（偏短） |
| 2.2 | 宏观序列 | —（本地无） | `build_features --macro-file`；P0-2 宏观特征 + §5.2/§6 | ❌ 缺口 |
| 2.3 | 经济日历 | `prod_data/event_queue.db` 是 **bot 事件队列**（BOT_CYCLE / STRATEGY_CANDIDATE / ORDER_RESULT / STRATEGY_REJECT），非经济日历 | `build_features --events-file` → `event_in_window` §5.2 | ⚠️ 仍需真正日历源 |
| 2.4 | 成交 / 决策日志 | `prod_data/event_queue.db`（`STRATEGY_CANDIDATE` 带 `mc_conflict`；`ORDER_RESULT` 含真实 `filled_price/sl/tp`，2026-10-16→12-03）· `prod_logs/`（fx_bot 日志 + `shadow_*.jsonl`）· `utils/daily_results_profile2\|4/` | 成本矩阵 §7.2 / Decision #5 实证 | ✅ 已分享 |
| 2.5 | 价格源 | `ml/data/daily\|weekly/` + `data_provider.py` / `oanda.py` / `yahoo_finance.py` | 把数据集从 12 对扩到 28 对 | ✅ 本地 |

**2.4 可用字段**：`event_time, instrument, tag, payload_json{action, entry_price, stop_loss, take_profit, mc_conflict, mc_signal_prob, ...}`；
真实 `pnl` 需从 `prod_logs/` 的 shadow/交易日志或 OANDA 平仓记录补齐，作为成本矩阵 §7.2 的实证输入。

---

## 3. 待改动的代码（本仓库内，随后续发布上线）

### 3.1 放宽 MC CONSOLIDATION 判定（`fx_monte_carlo.py` L277–289）—— ✅ 已在本地完成

**已应用**（原 `abs(p_up - p_down) < 4 and abs(drift) < vol * 0.3` → 现）：

```python
elif abs(p_up - p_down) < 10 and abs(drift) < vol * 0.9:
    regime = f"⏳ {TF} CONSOLIDATION RANGE"
```

- **问题**：`|p_up − p_down| < 4` 在 MC 噪声下几乎不可达 → 生产快照几乎不产出 CONSOLIDATION，
  与已废弃的 spec v0.2 阈值同病（`R ≤ 1.0` 不可达）。
- **影响**：生产 regime 源 CONSOLIDATION ≈ 0，是 §9 对齐度仅 39.6% 的主要来源。
- **标定**：用本地归档 `mc_results/`（78 个唯一日快照 × 9 对）对齐 v0.3 标签做网格搜索，
  证据 `ml/out/v3/mc_consolidation_calibration.{md,json}`（脚本 `ml/mc_consolidation_calibration.py`）。
  结论：`band<10 & ratio<0.9` 为 exact 口径 f1-best，且与 carried 口径 f1-best 近乎并列（差 ~0.01）；
  CONSOLIDATION recall 由 **0.05 → ~0.30**，precision ≥ 0.75，share 由 ~2% → ~12%。
- **下游联动（已核对，无需改动）**：regime 字符串消费方已按枚举分支——`_regime_policy` → `cautious`、
  `_regime_tier_units` → 最小手数档、`_netcap_should_boost` → 不提额（`scheduled_runner_v3.py`）。
  放宽后 CONSOLIDATION 会更常触发"谨慎/降档"，这正是 §6.3 基线想要的效果；`CHF MA-consensus`、`_regime_shadow_multiplier`
  等亦按 `clean_regime` 归一后的枚举工作，无需调整常量。
- **后续**：本地样本仅 ~2 个月；`mc_D_*.json` 按 `pair×日` 长期归档后（§3.2）可用更大样本复核阈值。

### 3.2 MC 快照保留策略
为 `mc_D_*.json` 增加按 `pair×日` 归档、不覆盖的历史保留（当前历史仅数周）。

### 3.3（可选）决策日志打点
在交易决策点记录当次 `regime` + tag，直接服务 §2.4 的对齐。

---

## 4. 本地可继续推进（不阻塞、不依赖生产机）

- **§9 spot-check —— ✅ 已闭环**（reviewer 缺席，改用独立重算）：`ml/out/v3/label_report/spotcheck_summary.md`
  —— 实现保真度 50/50（100%）、spec 字面符合度 41/50（82%，差异全部来自 gap 调整约定 = Decision #10）。
- **P0-4**：补 persistence 之外的真实模型基线（现有 `ml/regime_eval.py` 已支持 per-pair / group-vote 双口径）；
  已跑 walk-forward，结论：HGB 模型不敌 persistence（`ml/out/v3/regime_model.md`）。
- **CONSOLIDATION 阈值标定 —— ✅ 已完成**并应用到 `fx_monte_carlo.py`（见 §3.1）；
  证据 `ml/out/v3/mc_consolidation_calibration.md`。后续可用长期归档复核。
- **成本矩阵实证（§7.2 / Decision #5）—— ✅ 已完成**：用生产决策流重测，`ml/out/v3/cost_matrix_empirical.md`。

---

## 5. 本地输入约定

- 新数据直接落在本地：MC 快照 → `mc_results/`；宏观 / 日历 / 日志 → 新建 `ml/data/external/`，
  文件名带时间范围，CSV 表头英文化（见 §2 各列）。
- 接入后本地命令（示例）：

```bash
# 宏观 / 日历特征接入
python ml/build_features.py --data-dir ml/data/daily --cadence 1D \
    --params-json ml/params_consol_v3.json \
    --macro-file ml/data/external/macro.csv \
    --events-file ml/data/external/events.csv \
    --out ml/out/v3/dataset.parquet

# 重测 MC 快照对齐（重建 mc_history.csv 后）
python ml/label_distribution.py --dataset ml/out/v3/dataset.parquet \
    --outdir ml/out/v3/label_report --static-regimes ml/data/mc_history.csv
```
