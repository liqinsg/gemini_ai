# 日志审计与修订完成报告

- **日期**：2026-12-28
- **审计窗口**：2026-12-14 00:00 → 2026-12-28（近两周）
- **审计对象**：实盘调度器运行日志 `logs/scheduled_runner_v20261130_final.log`
- **调度来源**：`*/15 * * * 1-5 … scheduled_runner_v3.py -p 2 -a 1 --live >> logs/scheduled_runner_v20261130_final.log 2>&1`
- **显式排除**：token / OANDA 鉴权类报错（401 / Insufficient authorization），因 API token 已更换

---

## 1. 结论摘要

| 级别 | 问题 | 状态 |
|---|---|---|
| 高 | 大量周期 `Only 0 valid pair(s) → NO TRADE` | 已定位根因，**待决策是否修改** |
| 中 | OANDA 偶发 5xx（约 1,000 次） | 上游瞬时故障，已做日志降噪 |
| 中 | 5xx HTML 响应体原样入日志导致日志膨胀 | **已修复** |
| 低/无害 | `update_trade_sl failed`（180 次，均伴随休市跳过） | 无需处理 |
| 低 | `correlation guard INACTIVE`（294 次） | 无需处理 |
| 低 | 锁竞争（11 次） | 无需处理 |
| 卫生 | 每日 `fx_bot_*.log` 空文件堆积、运行日志无轮转 | 轮转**已修复**；空文件清理待定 |

两周内共约 **948 次运行 / 960 次进程结束，全部 exit 0，无崩溃**。

---

## 2. 审计发现明细

### 2.1 【高】选择闸门放行极少标的

两周内共 **3,351 个周期**打印 `❌ Only 0 valid pair(s) — need ≥ 1 → NO TRADE`。

`NO SIGNAL SUMMARY` 的跳过原因分布：

| 跳过原因 | 次数 |
|---|---|
| `invalid_w_sltp` | 1,922 |
| `DOMINANCE filtered` | 1,881 |
| `direction_mismatch` | 1,705 |

`[W-DIAG]` 进一步显示 `invalid_w_sltp` 主要来自周线区间分支的严格 R:R 闸门：

| 具体原因 | 次数 |
|---|---|
| `RR_BELOW_MIN` | ≈ 2,255 |
| `TP_WRONG_SIDE` | ≈ 789 |

分支触发比例：`[W-SL] range` **1,904** vs `[W-BO] breakout` **447**。

**根因**：
- 当价格处于周线区间内时，区间分支算出的 `rr ≈ 0.00–0.03`，远低于 `MIN_RR=1.2`（`W_ENFORCE_MIN_RR=True`），被 `_compute_weekly_structure_sltp` 在 `custom_strategy_v3.py` 的 `if self.W_ENFORCE_MIN_RR and rr < self.MIN_RR: return None` 处拒绝。
- 当价格处于周线区间外时，区间分支把 TP 放在入场价错误一侧（`TP_WRONG_SIDE`）。
- 突破分支（`_compute_weekly_breakout_sltp`）豁免 `TP_WRONG_SIDE` / `W_ENFORCE_MIN_RR`，且 `run.env` 中 `W_BREAKOUT_ENABLED=true` 已启用，但仅占约 19% 的周期触发。

**综合结果**：区间分支的 R:R 闸门拒绝绝大多数候选，叠加 `MIN_VALID_PAIRS` / 强弱通过数常为 0，最终无有效标的 → 不下单。

> 本项仅完成根因定位，**未修改任何闸门参数**，等待决策。

### 2.2 【中】OANDA 偶发 5xx

窗口内约 1,000 次 5xx，集中在 12-14（301 次）与 12-16（441 次）。属上游瞬时错误，配合已有重试机制可自愈；本次仅做日志降噪处理（见 3.1）。

### 2.3 【中】日志膨胀

OANDA 5xx 会返回完整 HTML 错误页（内嵌 base64 字体/图片），被原样写入日志，单条可达 **~170 KB**。这是日志快速膨胀的直接原因之一。

### 2.4 其余低优先级项

- `update_trade_sl failed`（180 次）：全部前置于 `⏭️ Skipped: market closed`，为休市时段的预期行为，无害。
- `correlation guard INACTIVE`（294 次）：相关性守卫未启用的常规提示。
- 锁竞争（11 次）：进程级锁短暂争用，未导致失败。
- 每日 `fx_bot_YYYYMMDD.log` 多为 0 字节（中央 logger 实际未被实盘 runner 使用），属历史遗留空文件。

---

## 3. 已完成的修订

### 3.1 截断超长 OANDA 错误体（降噪）

在 `utils/trading_core.py` 新增共享清洗函数 `short_oanda_error()`：

- HTML 响应 → 统一折叠为 `<HTML response (server error)>`；
- 其余消息折叠空白并将长度截断到 `max_len`（默认 300）。

并接入所有原样打印异常的站点：

| 文件 | 接入位置 |
|---|---|
| `utils/trading_core.py` | `get_candles` / `get_latest_price` 异常分支 |
| `utils/strategy_helpers.py` | `get_live_prices()` |
| `utils/find_support_resistence.py` | `get_live_prices()` |
| `scheduled_runner_v3.py` | SL/TP GUARDIAN、SCALE-OUT、WEAK-EXIT、MC-TOPUP（snapshot+scan）、MAINTAIN 共 9 处 |

### 3.2 运行日志轮转

审计确认：crontab、`/etc/logrotate.d`、`/etc/cron.d` **均无**该日志的轮转配置；且无免密 sudo，无法安装系统级 drop-in。

改为在仓库内新增 `scripts/rotate_logs.sh`，调用系统已安装的 `logrotate`（per-user、自定义 state 文件）：

```
weekly          # 每周轮转
rotate 8        # 保留 8 份（约 2 个月）
compress        # 立即 gzip 压缩
copytruncate    # 保持路径/inode 不变，配合 cron 的 >> 追加
dateext
dateformat -%Y%m%d
```

注册 cron：`5 1 * * 6 /home/ubuntu/projects/gemini_ai/scripts/rotate_logs.sh`
（**周六 01:05**，runner 仅 Mon–Fri 运行，轮转时无并发写入者，`copytruncate` 无竞争风险。）

**一次性回收**：首轮手工强制轮转，将已累积的日志立即归档：

| 项目 | 轮转前 | 轮转后 |
|---|---|---|
| 活动日志 | 51.8 MB | 0 B（新建） |
| 归档 | — | `scheduled_runner_v20261130_final.log-20261228.gz`（7.8 MB） |

---

## 4. 验证证据

```
# 编译校验（4 个被改文件）
python -m py_compile scheduled_runner_v3.py utils/trading_core.py \
  utils/strategy_helpers.py utils/find_support_resistence.py   → COMPILE OK

# logrotate 配置解析（dry-run）
Handling 1 logs
rotating pattern: … final.log  weekly … (8 rotations)

# 强制轮转
copying … final.log to … final.log-20261228
truncating … final.log
compressing log with: /bin/gzip

# 脚本空跑（cron 调用方式）
bash scripts/rotate_logs.sh                                     → exit=0
```

---

## 5. 变更文件清单

- `utils/trading_core.py`：新增 `short_oanda_error()`；改造 `get_candles`、`get_latest_price`
- `utils/strategy_helpers.py`：导入并改用 `short_oanda_error`
- `utils/find_support_resistence.py`：导入并改用 `short_oanda_error`
- `scheduled_runner_v3.py`：导入 `short_oanda_error as _short_oanda_error`；9 处异常打印降噪
- `scripts/rotate_logs.sh`：新增（日志轮转脚本）
- crontab：新增周六轮转条目

---

## 6. 遗留 / 待决策

1. **【高】选择闸门策略（2.1）**：仅定位根因，未改动。可选方向：
   - 放宽区间分支 R:R 闸门（`W_ENFORCE_MIN_RR` / `MIN_RR`）；
   - 更积极地将区间外入场路由到突破分支；
   - 复核 `MIN_VALID_PAIRS` / 强弱通过数阈值。
2. **【卫生】** 历史 0 字节 `fx_bot_*.log` 未清理（本次仅处理运行日志轮转）。可按需增加清理。
3. **【中】** OANDA 5xx 为上游瞬时故障，本次仅降噪；如需进一步可考虑上报/熔断策略。
