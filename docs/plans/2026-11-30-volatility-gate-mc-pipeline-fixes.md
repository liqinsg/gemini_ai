# Volatility Gate & MC Data Pipeline Fixes Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 让 gemini_ai runner（`scheduled_runner_v3.py`）做到：低波动不入场、强趋势不被砍到 1 手、MC 缺失时不静默降级也不盲目提额；并把 2026-11-30 排查确认的外部仓（ai_training_cnn v685 bot）问题单列成可执行清单。

**Architecture:** 两条独立系统不混改：① `gemini_ai` 仓库 = JPY 趋势 runner（本计划 Task 1–7）；② `ai_training_cnn/fx_trade_bot_v685.py` = 另一套 demo bot（Task 8，仅清单，需在该仓库执行）。gemini_ai 内部再分三层：信号层（`custom_strategy_v3.py`）、执行编排层（`scheduled_runner_v3.py`）、独立覆盖模块（`utils/prob_zone_sizing.py`、`utils/scale_out.py`、`utils/weak_strength_exit.py`）。

**Tech Stack:** Python 3 / oandapyV20 / pytest；配置源优先级 CLI `--lots` > `run.env` > `config_bot.py` > `config.py`；MC 数据远端 `raw.githubusercontent.com/liqinsg/fx_monte_carlo/main/api`。

---

## 0. 本轮排查结论（2026-11-30，作为修改依据）

### 0.1 已验证事实（源码 + 日志证据）

| # | 事实 | 证据位置 |
|---|---|---|
| F1 | 市场闸口以 OANDA `tradeable` 实时状态为准，不靠时钟 | `config_oanda.py:157-194`；`scheduled_runner_v3.py:310-317`；`utils/trading_core_v2.py` 全部 mutation 前 `if dry_run or market_closed`（L131/188/260/417/474/530/585） |
| F2 | runner v3 **没有任何时段/小时过滤**；cron 只负责每 15 分钟叫醒 | 全文检索 `.hour/.minute/weekday/session` 仅命中日志时间戳；`crontab` L3 `10-55/15 * * * *` |
| F3 | 旧日历闭市函数是死代码（未被 v3 import） | `utils/trading_core.py:507-515`、`utils/utils.py:78-88`；v3 import 清单 L39/L64-73 不含 `forex_market_closed` |
| F4 | MC 链路①（regime 缓存 `_MC_CACHE`）静默失败 → `NO_MC_DATA` | `runner:2644-2664`（异常吞成 None，`debug=False` 无输出）；`get_mc_data.py:250-298`（`local_dir="mc_results"` 相对路径；无本地文件且远程失败 → `RuntimeError` L295） |
| F5 | MC 链路②（prob 索引 `_PROB_INDEX`）纯本地、无网络回源、要求当天文件名 | `runner:6454-6468` → `utils/prob_zone_sizing.py:65-90` → `interface.py:38-64` |
| F6 | 远端 MC API 在线：`latest/all.json` = 2026-11-27T08:16Z；USDJPY/EURJPY/GBPJPY/AUDJPY 四个交易对文件齐全（NEUTRAL / STRONG_MOMENTUM / NEUTRAL / STRONG_MOMENTUM） | `dates.json` total=46；逐对 `latest/{PAIR}.json` 可取 |
| F7 | `NO_MC_DATA` 被当作「非 CONSOLIDATION」参与 NETCAP 提额（2→3） | `runner:6588-6601`；日志实证 `[NETCAP BOOST] gap=2.946 MC=NO_MC_DATA → 2→3` |
| F8 | ATR 最低波动门槛**已存在**，但有 override 旁路，且配置键双源 | `custom_strategy_v3.py:767-778`（`and not is_override` 旁路）；`config_bot.py:45-47`（`ATR_MIN_PIPS=6.0`、`ATR_MIN_RELATIVE_PCT=0.045`）；`config.py:157-159`（旧名 `ATR_MIN_ABSOLUTE`，v3 不读） |
| F9 | 入场手数管线五层叠加：名义手数 → DLOT 追势减仓 → regime 分档 → prob-zone 缩 → 整数 clamp；持仓后另有 TOPUP 阶梯与 scale-out | `runner:4789-4885`、`2946-2979`、`5262+`、`4964-5068`；`utils/prob_zone_sizing.py`、`utils/scale_out.py` |
| F10 | 本仓库不存在 `WORK/WORKING` 状态枚举；状态词表为 OPEN/PENDING/CLOSED、EXISTS/CLOSED/UNKNOWN、事件 GENERATED/SUCCESS/REJECTED/FAILED/STARTED/COMPLETED | `utils/oanda_state.py:114-216`；`risk_engine_v22.py:20-39`；`runner:787-793` |
| F11 | v685 bot（外部仓）当日 MC 健康：`mc_D_all_pairs_20261130_0000.json` 6/6、周线 6/6、PROB-ZONE 27 条；候选手数链 0.27→2739→2500→TIER2 boosted 5000；最终 MAX_OPEN=6/6 未下单 | 2026-11-30 13:20 运行日志 |

### 0.2 上午方案 → 本轮证据后的修订对照

| 上午提议 | 修订结论 | 落点 |
|---|---|---|
| 新增 ATR 双门槛（6.0 pips 绝对 + 相对 0.70×均值），不达标直接跳过 | **门槛已存在**（6.0 pips / 0.045% 价格百分比）；改为：修 override 旁路、对齐配置键、脱离 SL/TP 开关、加跳过计数。相对口径（0.70×近期 ATR 均值）与现有价格百分比口径不同，先记录待 Owner 定口径，不直接改值 | Task 4 |
| DYNAMIC_LOT 放松：tier1 1.5ATR→0.75、tier2 2.5ATR→0.50、MIN_SCALE 0.25→0.50，趋势追势不被压到名义的 1/4 | 保留为正式改动，附分层测试；名义手数与 `--lots` 优先级不动（cron 名义=8） | Task 5 |
| R:R < 1.2 硬门槛（SL 动态、TP 静态不对称） | **暂缓**（Owner 裁定：潜在因素，暂不管）；列入 §6 观察项 | §6 |
| `EXPECT_ACCOUNT_ID` 账户守卫 | **可选**（Owner：可有可无）；仅做文档化与开关说明，不强制开启 | Task 7 |
| 时段/session 时钟过滤 | **不做**：F1/F2 证明闸口已由 OANDA tradeable 承担；删除反向死代码即可 | Task 6 |
| —（新增）MC 链路静默失败、NETCAP 误提额、prob 层无回源 | 本轮新增 Task 1–3 | Task 1–3 |
| —（新增）外部仓 v685 五项问题 | 本轮新增 Task 8（不在本仓库执行） | Task 8 |

### 0.3 纪律（沿用仓库约定）

- 源码即真相；状态区分 implemented / intended / observed / proposed。
- runner 由 cron 直接跑工作树（改码即生效），每个 Task 必须先过测试再 commit，避免线上裸奔。
- 真实资金相关改动（Task 5 手数档位、Task 2 提额语义）需 Owner 显式批准后才进 `run.env` / 实盘分支。

---

## Task 1 [P0] MC regime 缓存：静默失败改为可观测 + 缓存路径绝对化

**问题（F4）**：`_get_mc_item` 把所有异常吞成 `None`；`get_mc_data` 本地缓存是相对路径 `mc_results`，cron 未 `cd` 时落空；远程失败且无本地文件时抛 `RuntimeError` → 上层只看到 `NO_MC_DATA`。

**Files:**
- Modify: `scheduled_runner_v3.py:2644-2664`（`_get_mc_item`）
- Modify: `get_mc_data.py:250-298`（`get_mc_data` 调用处传绝对 `local_dir`；`debug=True` 透传）
- Test: 新增 `tests/test_mc_cache_failure_logging.py`

**Step 1: 写失败测试**

```python
def test_mc_cache_failure_logs_reason(capsys, monkeypatch):
    import scheduled_runner_v3 as v3
    def boom(*a, **k):
        raise RuntimeError("simulated remote fetch failure")
    monkeypatch.setattr(v3, "get_mc_data", boom) if hasattr(v3, "get_mc_data") else None
    # 直接 monkeypatch get_mc_data.get_mc_data；调用 v3._get_mc_item("USD_JPY")
    out = capsys.readouterr().out
    assert "[MC] USD_JPY unavailable" in out
    assert v3._get_mc_item("USD_JPY") is None  # 行为不变：仍 fail-closed
```

**Step 2: 运行确认失败**
`python -m pytest tests/test_mc_cache_failure_logging.py -q` → FAIL（当前无日志输出）。

**Step 3: 实现**
- `_get_mc_item` 异常分支改为：
  ```python
  except Exception as exc:
      print(f"  [MC] {pair} unavailable: {type(exc).__name__}: {str(exc)[:160]}")
      return None
  ```
- 调用处改为绝对路径：
  ```python
  mc = get_mc_data(timeframe="D", date_val="latest", pair=pair,
                   local_dir=str(PROJECT_ROOT / "mc_results"), debug=True)
  ```
  （`PROJECT_ROOT` 已定义于 `runner:2982`。）

**Step 4: 验证**
- `python -m pytest tests/test_mc_cache_failure_logging.py tests/test_mc_regime_routing.py -q` → PASS
- `python -m py_compile scheduled_runner_v3.py get_mc_data.py`
- dry-run 一轮：日志应出现 `[MC] Cached n/4 trade pairs` 或明确的 `[MC] PAIR unavailable: ...`，不再只有 `NO_MC_DATA`。

**Step 5: Commit**
`git add scheduled_runner_v3.py get_mc_data.py tests/test_mc_cache_failure_logging.py && git commit -m "fix(mc): log regime-cache failures and use absolute local_dir"`

---

## Task 2 [P1] NETCAP 提额语义：`NO_MC_DATA` 不得触发 2→3

**问题（F7）**：`runner:6589` 条件 `_global_mc != "CONSOLIDATION"` 把 `NO_MC_DATA` 也当成可提额状态；数据缺失时应维持基础上限并显式告警。

**Files:**
- Modify: `scheduled_runner_v3.py:6588-6601`
- Test: `tests/test_pick_global_basket_exposure.py`（新增用例）

**Step 1: 失败测试**：构造 `_global_mc="NO_MC_DATA"`、`gap=2.946`、base=2 → 断言 `_cross_net_cap == 2` 且日志含 `no boost (data missing)`。

**Step 2: 实现**
```python
_boost_net_cap = False
if _global_mc in ("NEUTRAL", "STRONG_MOMENTUM"):
    if _global_max_gap >= 1.8 or _global_mc == "STRONG_MOMENTUM":
        _boost_net_cap = True
elif _global_mc == "NO_MC_DATA":
    print("  [NETCAP] MC=NO_MC_DATA → keep base cap; do not boost on missing data")
```

**Step 3: 验证**：相关 pytest 全绿；`py_compile`；dry-run 一轮核对 `[NETCAP BASE/BOOST]` 行。

**Step 4: Commit**：`fix(netcap): no cross-cap boost while MC data missing`

> 注意：`STRONG_GAP` 合成标签分支（`runner:6608+`）保持现状，本 Task 只改原始 MC regime 的提额条件。

---

## Task 3 [P1] Prob 索引：本地缺失时远程回源 + 过期失效判定

**问题（F5）**：`interface.get_latest_fib_mc_data` 只按当天文件名匹配，无网络回源；快照自带 `expires_utc`（24h TTL）但消费方未使用。

**Files:**
- Modify: `utils/prob_zone_sizing.py:65-90`（`load_prob_index`）
- Modify: `interface.py:38-64`（可选：暴露 TTL 校验辅助函数）
- Test: 新增 `tests/test_prob_zone_fallback.py`

**Step 1: 失败测试**：本地无当天文件时，mock `get_mc_data.get_mc_data` 返回单对记录 → 断言索引非空；`expires_utc` 已过期 → 该记录被剔除。

**Step 2: 实现要点**
- 本地 `results` 为空时，对候选交易对调用 `get_mc_data(timeframe="D", date_val="latest", pair=...)`；
- 每条记录校验 `expires_utc`（`interface._parse_utc` 已存在，L85+），过期不入索引；
- 远程也失败 → 返回 `{}`（fail-closed 不变，由 prob 层 `F_LO=0.25` 兜底，不放大）。

**Step 3: 验证**：pytest 绿；`py_compile`；dry-run 观察 `[LOTS/PROB] MC prob index loaded: n pairs` 与缺失时的非致命日志。

**Step 4: Commit**：`feat(prob-zone): remote fallback and TTL expiry for prob index`

---

## Task 4 [P1] ATR 最低波动门槛：旁路、键对齐、独立性、可观测

**现状（F8）**：门槛存在但 ① `and not is_override` 让 override 信号完全绕过；② `config.py:157-159` 旧键与 `config_bot.py:45-47` 新键双源；③ 门槛嵌在 `if ENABLE_ATR_SLTP:` 块内（`custom_strategy_v3.py:758`），SL/TP 模式关闭时门槛一起消失；④ 无周期级跳过计数。

**Files:**
- Modify: `custom_strategy_v3.py:283-299`（配置读取）、`758-778`（门槛位置与旁路）
- Modify: `config_bot.py:45-47`、`config.py:157-159`（键统一/旧键标注废弃）
- Modify: `scheduled_runner_v3.py:4113-4127`、`6671-6675`（策略实例参数透传）
- Test: 新增 `tests/test_atr_min_filter.py`

**Step 1: 失败测试（四条行为）**
1. ATR 低于绝对阈值 → `continue`（信号被跳过）；
2. 相对百分比低于阈值 → 跳过；
3. `ATR_MIN_FILTER_BYPASS_OVERRIDE=False` 时 override 信号同样受门槛约束；`True` 时保留旧旁路；
4. `ENABLE_ATR_SLTP=False` 时门槛仍生效（独立性）。

**Step 2: 实现要点**
- 新增开关 `ATR_MIN_FILTER_BYPASS_OVERRIDE`（默认 `False`，配置读取走 `_env_or_config` 同款模式）；
- 门槛块移出 `if ENABLE_ATR_SLTP:`，仅依赖 `atr` 可用；`atr` 缺失维持现有 `atr_unavailable` 跳过；
- 键统一为 `config_bot.ATR_MIN_PIPS / ATR_MIN_RELATIVE_PCT`；`config.py` 旧键加 `# DEPRECATED: v3 reads config_bot; kept for legacy runners` 注释，不删除以免破坏 v1441；
- `_skip_reasons["low_vol_atr"] += 1`，周期汇总打印各 skip 计数。

**Step 3: 验证**：新测试绿；`tests/test_scheduled_runner_v3.py` 等既有套件无回归；dry-run 日志出现 `→ Skip low-vol: ATR=...` 与汇总计数。

**Step 4: Commit**：`fix(strategy): close override bypass on ATR min-filter; unify config keys; add skip counter`

> **待 Owner 决策（写码前确认）**：① override 是否保留旁路；② 阈值口径：维持 6.0 pips 绝对 + 0.045% 价格百分比，还是改用「相对近期 ATR 均值（如 <70% 20 期均值）」口径——两者不要混用。

---

## Task 5 [P2] DYNAMIC_LOT 档位放松：强趋势不被砍到底层

**现状**：`run.env` tier1=1.0ATR→0.5、tier2=2.0ATR→0.25、`MIN_SCALE=0.25`。**cron 实盘名义手数 = `--lots 8`（crontab 实证：`--live -a 1 --lots 8`）**，旧档下 tier1→4 手、tier2→2 手；极端追势被压到名义的 1/4。设计原意是波动大=风险大应轻仓，但趋势 Bot 在强趋势中应保持在场；极端波动才温和降仓。

**Files:**
- Modify: `run.env` §6
- Modify: `scheduled_runner_v3.py`（配置加载区、`_dlot_scale_for_extension`、`_compute_extension_lot_scale`、横幅）
- Test: `tests/test_dynamic_lot_tiers.py`

**Step 1: 档位表（scale 系数；整数手数 = `int(nominal × scale + 0.5)`）**

| extension（追势同向） | 旧 scale → 8 手单位 | 新 scale → 8 手单位 | 新 scale → 4 手对照 |
|---|---|---|---|
| < 1.5 ATR（含反向回调） | 1.0 → 8 | 1.0 → 8 | 1.0 → 4 |
| 1.5 ≤ ext < 2.5 | 0.50 → 4 | 0.75 → 6 | 0.75 → 3 |
| ≥ 2.5 | 0.25 → 2 | 0.50 → 4 | 0.50 → 2 |

断言：最深档在名义 8 下 `int(8×0.50)=4`、名义 4 下 `int(4×0.50)=2`；反向（回调）信号恒为 1.0；计算异常 fail-open 回 1.0。

**Step 2: 实现**
```ini
DYNAMIC_LOT_ENABLED=true
DYNAMIC_LOT_TIER1_ATR=1.5
DYNAMIC_LOT_TIER2_ATR=2.5
DYNAMIC_LOT_TIER1_SCALE=0.75
DYNAMIC_LOT_MIN_SCALE=0.50
```
代码常量默认值同步；`reason` 文案 `chase_tier1_075` / `chase_tier2_floor`。

**Step 3: 验证**：测试绿；`py_compile`；实盘周期横幅核对 `tier1=1.5ATR→0.75 tier2=2.5ATR→0.5`；`--lots` 优先级（`_resolve_effective_lots`）不动。

**Step 4: Commit**：`feat(sizing): relax dynamic-lot chase tiers to 0.75/0.50`

> **Owner 批准项（2026-11-30 已确认）**：直接 live、不跑 practice 影子周；名义基准 **8 手**（cron `--lots 8`）批准执行：tier1=0.75→6 手、tier2=0.50→4 手（旧 4/2）；并发上限 4 笔、每周期 1 笔、prob-zone F_LO=0.25 下限不变。首周核对 `lots_sizing_shadow_*.jsonl`；若最深档风险偏高，回退 `DYNAMIC_LOT_MIN_SCALE=0.25`（tier1 可单独保留 0.75）。

---

## Task 6 [P2] 删除日历闭市死代码，统一 OANDA tradeable 唯一闸口

**Files:**
- Delete/retire: `utils/trading_core.py:507-515`（`forex_market_closed`）
- Delete/retire: `utils/utils.py:78-88`（同名函数）

**Step 1: 依赖确认**
`grep -rn "forex_market_closed" --include=*.py .` 应只剩定义处与 `fx_monte_carlo.py` 相关测试注释；v3/v1441 调用处为零。

**Step 2: 处理**
- v3 路径无引用 → 删除函数体；若 `fx_monte_carlo.py`（独立脚本）仍依赖，则保留在该脚本本地，不从共享 utils 导出。
- 删除后 `python -m py_compile utils/trading_core.py utils/utils.py`。

**Step 3: 回归基线**：对照 `docs/HANDOFF_2026-11-27.md` §5 基线（16F/194P 既有漂移），新增失败必须为 0。

**Step 4: Commit**：`refactor: remove unused calendar-based market-closed helpers; OANDA tradeable is sole gate`

---

## Task 7 [P2] 环境一致性与账户守卫（文档化为主，不强制改码）

**事实**：`.env:2` `OANDA_ENV="practice"`（本地 shell 残留，cron 命令行未 source 它）；实盘 cron 实证为 `scheduled_runner_v3.py --live -a 1 --lots 8`（`-a 1` → profile1 live = `001-003-21515688-001`）；`_resolve_effective_lots()`（`runner:6938-6949`）优先级 CLI `--lots` > `run.env LIVE_LOT_SIZE` > 配置，cron 的 `--lots 8` 已覆盖 `LIVE_LOT_SIZE=8`；`EXPECT_ACCOUNT_ID` 未设置时启动告警（日志实证 `WARNING: live run without EXPECT_ACCOUNT_ID`）。

**Files:**
- Modify（可选）：`run.env` 新增 `EXPECT_ACCOUNT_ID=001-003-21515688-001`
- Modify（文档）：`docs/HANDOFF_2026-11-27.md` 后续交接段或新增 `docs/env_consistency_notes.md`

**Step 1: 核对**：`--live` 标志直接走 live 配置，不依赖 `OANDA_ENV=live`；`DEMO_LOT_SIZE=5000` 仅 practice 路径读取，cron `--lots 8` 显式传值后不会被 env 文件覆盖。

**Step 2: Owner 二选一**
- (a) 开启账户守卫：`run.env` 写 `EXPECT_ACCOUNT_ID`，连接错账户直接退出；
- (b) 维持现状：在文档记录「守卫未启用，依赖 `-a`  Profile 选择」的风险与人工核对步骤。

**Step 2b（Owner 第三轮拍板追加）**：runner argparse `--profile/-a` 默认 `2` → `1`（`scheduled_runner_v3.py:216`）。
- 裸 `--live`（不带 `-a`）解析 profile1 live = `001-003-21515688-001`，与 cron `-a 1` 口径一致；
- `-a 2` 仍映射 `001-003-21515688-002`（`config_oanda.py:78` 与 gitignored `.env:17` 未改，映射表保留）；
- `scheduled_runner_v1441.py` 按 Owner 要求本轮不动；cron 命令行（`-a 1 --lots 8`）不变；
- 副作用提示：`scripts/parallel_runner.sh` 裸跑 `--live --dry-run` 原隐式 profile2，现隐式 profile1（dry-run 不下单，仅账户上下文/持仓快照来源变化）。

**Step 3: Commit**（仅文档或仅一行 env 注释）。

---

## Task 8 [外部仓 · 不在本仓库执行] ai_training_cnn `fx_trade_bot_v685.py` 清单

> 证据：2026-11-30 13:20（Singapore）`-p 3` 运行日志；账户 `101-003-39389016-003`（DEMO）；MAX_OPEN=6/6；本次 EXECUTE 模式但无成交（满仓拦截）。需在 `~/projects/ai_training_cnn` 目录内由该仓库环境执行，本会话工具无权访问该目录。

### 8.1 [P0] pandas_ta 依赖对齐
- 现象：`ta.atr / RSI / MACD failed (No module named 'pandas_ta')`；ATR、RSI 有手动回退，**MACD 无回退**；`model_n_features=34 … use_macd=True`，缺失特征可能以 0 填充，与训练分布不一致。
- 动作：
  1. `pip show pandas_ta`（训练环境）vs `pip list | grep -i pandas`（ai-sprint）；
  2. 同版本安装到 ai-sprint；
  3. 重跑 `python fx_trade_bot_v685.py -p 3 --dry-run`，确认三条 `failed` 警告消失；
  4. 抽 2–3 个品种对比前后 ATR/RSI/MACD 数值，记录偏差。

### 8.2 [P1] `OPT_XGB_MISSING_NEUTRAL` 策略决策
- 现象链（日志原文）：`score=46.1 < min_conviction=55.0 — skipping` → `sig=None` 被标注 `XGB model missing` → 合成中性 X（33.5×0.12）计入 `FINAL=56.90`，2/3 共识放行候选。
- 决策点：低 conviction 拒绝后应 **(a) block 入场** 还是 **(b) 中性弃权票**；当前实现为 (b) 的设计内兜底，但弱模型票可能推过阈值。建议先影子统计两种口径的后续成交表现，再切硬闸。

### 8.3 [P2] 组合持仓风险（单独复盘，勿混入功能修改）
- 证据：5 SHORT / 1 LONG；浮亏 −3.1p ~ −84.8p；`bars_held` 最高 621.3/9999（时间止损实质关闭）；`REVISE-OWNED-POSITION: DISABLED` 固定 SL/TP 硬抗；AUD_USD/EUR_USD/GBP_USD 三个 USD 空头高度相关。
- 建议项：相关性净敞口上限；有限最大持仓周期（替换 9999 或先影子告警）；组合浮亏总预算。
- 已知健康事实（勿回退）：MC D/W bundle 当日 6/6 加载；prob-zone 27 条；手数链 `size_scale=0.27 → 2739 → 2500 → TIER2 boosted 5000` 工作正常。

### 8.4 [P3] 文案与版本号
- `D-GATE SUMMARY … SHADOW=False (log-only, no block)` 措辞矛盾：SHADOW=False 为强制生效，括号应改为 `(enforced)`；
- banner `v6.8.4` 与文件名 `fx_trade_bot_v685.py` 不一致，统一版本串；
- D-gate f-string 修复（Tail(2) 格式化）经 `--dry-run` 验证后再 `git commit -am`。

### 8.5 验证命令
`python fx_trade_bot_v685.py -p 3 --dry-run`（测试轮一律 dry-run；EXECUTE 轮仅在 Owner 明确批准时跑）。

---

## §6 暂缓 / 不做清单（Owner 已裁定或证据不支持）

| 项 | 结论 | 重估条件 |
|---|---|---|
| ~~R:R < 1.2 硬门槛~~ **T9 已放开**（2026-11-30 Owner 拍板） | `ENABLE_MIN_RR_GATE=False`（config_bot 默认）→ 不再 `Skip: R:R … below 1.2`；`risk_reward` 仍计算并写入信号/审计；诊断行标注 `gate OFF — recorded only` | 如需恢复硬门：`ENABLE_MIN_RR_GATE=True`（config_bot.py / profile dict / `_PROFILE_CFG` 透传）；TP 是否改 ATR 联动另议 |
| `EXPECT_ACCOUNT_ID` 强制开启 | 可选，见 Task 7 | 实盘账户数量增加或出现错账户事故时再开 |
| 时钟/session 时段过滤 | 不做；F1/F2 已证明 OANDA tradeable 是唯一需要的闸口 | — |
| `fx_jpy_joint_mc.py` 影子观察 | 维持 observation-only（`log_jpy_joint_observation` 不入决策） | 观察样本积累后再议 |

---

## §7 验证总表

| 命令 | 预期 |
|---|---|
| `python -m py_compile scheduled_runner_v3.py custom_strategy_v3.py get_mc_data.py utils/prob_zone_sizing.py` | 全部通过 |
| `python -m pytest tests/test_mc_cache_failure_logging.py tests/test_netcap_boost_gate.py tests/test_prob_zone_fallback.py tests/test_atr_min_filter.py tests/test_dynamic_lot_tiers.py -q` | 新增全绿（unittest/pytest 均可） |
| `python -m pytest tests/ -q` | 不新增失败；基线对照 `docs/HANDOFF_2026-11-27.md` §5（16F/194P 既有漂移不得扩大） |
| dry-run：`python scheduled_runner_v3.py --live -a 1 --lots 8 --dry-run`（对齐 cron 口径） | 出现 `[MC] Cached n/4` 或明确 `[MC] … unavailable`；`Skip low-vol` 计数；`[CONFIG] DYNAMIC_LOT … tier1=1.5ATR→0.75 tier2=2.5ATR→0.5`；`[NETCAP] MC=NO_MC_DATA → keep base cap` |
| 裸跑默认 profile：`python scheduled_runner_v3.py --live --dry-run`（不带 `-a`） | 横幅 `Profile : profile1`、`Account : 001-003-21515688-001`，锁名含 `_p1.lock`；显式 `-a 2` 仍解析 `...002`（映射未改） |
| R:R 硬门（T9 放开）：同一裸跑 | 诊断 `MIN_RR : 1.2 (gate OFF — recorded only)`；候选不再出现 `Skip: R:R … below 1.2`；`✅ VALID … | R:R x.xx` 仍记录数值；`ENABLE_MIN_RR_GATE=True` 可随时恢复 |
| 远端连通：`curl -s …/api/latest/all.json` 取 `generated_utc` | 与 producer 最新日期一致；连续缺失超过 1 个工作日即触发 Task 1 告警排查 |

---

## §8 Owner 决策 Checklist（2026-11-30 第二轮已拍板）

- [x] T1：`_get_mc_item` 增加故障日志输出（行为不变，仅可观测）— 已实现
- [x] T2：`NO_MC_DATA` 禁止 NETCAP 2→3 提额 — 已实现（`_netcap_should_boost`）
- [x] T3：prob 索引允许远程回源（只读，不放大手数）+ 过期 TTL 剔除 — 已实现
- [x] T4.1：override 纳入 ATR 门槛；`ATR_MIN_FILTER_BYPASS_OVERRIDE` 默认 False — 已实现
- [x] T4.2：**组合口径**：保留 6.0 pips + 0.045% 硬地板；新增相对历史软闸门（z ≤ −1.0，影子 log-only）— 已实现
- [x] T5：档位 1.5→0.75、2.5→0.50；**Owner 已按 cron 名义 8 手确认（tier1=6 / tier2=4，旧 4/2）**；直接 live；并发上限 4、每周期 1 笔、`--lots` 优先级不变
- [x] T6：删除两个日历闭市辅助函数（grep 确认无引用）— 已实现
- [x] T7：`EXPECT_ACCOUNT_ID` 默认关闭（文档化 + run.env 注释样例）；`-a n` 只选 profile 键，不等同账户硬校验；profile2 live 默认 `001-003-21515688-002`（以 OANDA 后台为准）
- [x] T7+（Owner 第三轮追加，v3 only）：runner `--profile/-a` 默认 `2` → `1`；裸 `--live` 默认落 profile1 = `...001`；`-a 2` → `...002` 映射保留；`scheduled_runner_v1441.py` 不动 — 已实现
- [x] T9（Owner 拍板完全放开）：R:R < MIN_RR 硬门默认关闭 `ENABLE_MIN_RR_GATE=False`；rr 仍计算/记录/审计，不阻断；恢复置 True — 已实现（v3；legacy v1/v1441 不动）
- [ ] T8：外部仓任务另立会话执行（P0 pandas_ta 优先；本仓库代码不涉及）

---

## §9 相关代码与文档索引

- `scheduled_runner_v3.py`：手数管线 L4789-4885；MC 缓存 L2644-2673；NETCAP L6588-6606；TOPUP L5262+；scale-out L4964-5068
- `custom_strategy_v3.py`：ATR 门槛 L767-778；配置读取 L283-299
- `utils/prob_zone_sizing.py`：shrink-only 覆盖层；`utils/scale_out.py`：分批止盈；`utils/weak_strength_exit.py`：主动出局
- `config.py` / `config_bot.py` / `run.env`：三层配置源
- `docs/WEAK_EXIT_AND_LOTS_FIX_PLAN_2026-11-22.md`：前序手数 clamp/min-lot 修复（已落地）
- `docs/HANDOFF_2026-11-27.md`：基线测试指纹与环境约束

---

## §10 落地记录（2026-11-30 第二轮；代码已改，测试待服务器执行）

> 本环境 shell 被执行策略拦截，无法跑 pytest/py_compile；下列改动在仓库工作树落盘，
> 服务器按 §7 命令验证全绿后逐 Task commit。改动遵循 fail-closed/fail-open 原语义，
> 仅 Task 5 改变真实手数（已获 Owner 直接 live 授权）。

### 10.1 已改文件

| Task | 文件 | 关键改动 |
|---|---|---|
| T1 | `scheduled_runner_v3.py` `_get_mc_item`（~L2658-2700） | ImportError/异常/空负载均打印 `[MC] PAIR unavailable: …`；`local_dir` 改为绝对 `PROJECT_ROOT/mc_results`；`debug=True`；返回契约不变（None） |
| T2 | `scheduled_runner_v3.py` `_netcap_should_boost`（~L3001）+ 调用点（~L6658） | 按**原始标签**判定（不用 `_clean_mc_regime`，它会把 `NO_MC_DATA` 归一成 NEUTRAL）：仅 NEUTRAL(gap≥1.8)/STRONG_MOMENTUM 可提额；`NO_MC_DATA`/空/CONSOLIDATION 保持 base 并打印说明；STRONG_GAP 合成分支本就只认 `NEUTRAL` 精确值，不受影响 |
| T3 | `utils/prob_zone_sizing.py` `load_prob_index` + `_remote_prob_bundle` + `_filter_fresh` | 本地无快照→远程 `get_mc_data` 回源；`pairs` 列表归一到 `XXX=X` 键；带 `belief.expires_utc` 的过期记录剔除；无 belief 旧记录保持宽容路径；异常一律 `{}` |
| T4 | `custom_strategy_v3.py`：`__init__`（新增 2 参数）、`_atr_low_vol_gate`（新方法）、信号循环门槛块；`config_bot.py` L45-52 / profile3 dict；`config.py` L154-162 标注；`scheduled_runner_v3.py` 两处策略实例透传 | 硬地板 6.0 pips + 0.045%；override 旁路默认关；门槛脱离 `ENABLE_ATR_SLTP`；z ≤ −1.0 影子记录不阻断；`low_vol_atr` 计数 |
| T5 | `run.env` §6（T1=1.5、T2=2.5、TIER1_SCALE=0.75、MIN=0.50）；`scheduled_runner_v3.py` 默认值/解析/`_dlot_scale_for_extension`/横幅 | 名义 8 手（cron `--lots 8`，Owner 已确认）：tier1 4→6、tier2 2→4；反向回调恒 1.0；异常 fail-open 1.0 |
| T6 | `utils/trading_core.py`、`utils/utils.py` | 删除 `forex_market_closed()`；`trading_core.py` 移除未再使用的 `ZoneInfo` import；注释指回 `config_oanda.is_market_open()` |
| T7 | `run.env` §2b | 守卫默认关闭，注释样例 `EXPECT_ACCOUNT_ID=001-003-21515688-002`；说明 `-a n` 仅选 profile 键 |
| T7+ | `scheduled_runner_v3.py` argparse（L216） | `--profile/-a` 默认 `2`→`1`；裸 `--live` = profile1 `...001`；`-a 2` 仍映射 `...002`；`config_oanda.py:78` / `.env:17` 未改；v1441 不动；无新增测试（不影响 27 passed） |
| T9 | `custom_strategy_v3.py`（ctor `min_rr_gate_enabled`；`ENABLE_MIN_RR_GATE` 解析；L1032 门控；rules 行）；`config_bot.py`（全局 `ENABLE_MIN_RR_GATE=False`/`MIN_RR=1.2` + `_GLOBAL_CONSTANT_KEYS` + profile1/profile3 镜像）；`config.py` 两处回退；`scheduled_runner_v3.py` 两处实例 kwargs + 诊断行 | R:R 硬门默认 OFF：`rr < MIN_RR` 不再 `continue`；`risk_reward` 仍写入信号与审计；诊断 `gate OFF — recorded only`；`True` 即恢复；legacy `custom_strategy.py`/`v1.py`/v1441 未动 |

### 10.2 新增测试文件

| 文件 | 覆盖 |
|---|---|
| `tests/test_mc_cache_failure_logging.py` | 异常日志 + fail-closed；空负载；缓存只取一次；绝对 local_dir；ImportError 日志 |
| `tests/test_netcap_boost_gate.py` | NO_MC_DATA 不提额；NEUTRAL gap 阈值；STRONG 直接提；CONSOLIDATION/未知不提；畸形 gap 不抛 |
| `tests/test_prob_zone_fallback.py` | 本地优先；远程 pairs 归一；过期 belief 剔除、无 belief 保留；远程失败 `{}`；不支持时间框架不触后端 |
| `tests/test_atr_min_filter.py` | 缺 ATR 拒；绝对/相对硬地板拒；quiet 仅影子；健康放行；bypass 开/关两向 |
| `tests/test_dynamic_lot_tiers.py` | 三档映射；名义 8 最深档=4、名义 4=2；配置覆盖；反向不减；取数异常 fail-open |

### 10.3 服务器执行顺序（每步绿了再下一步）

```bash
cd ~/projects/gemini_ai
python -m py_compile scheduled_runner_v3.py custom_strategy_v3.py \
    get_mc_data.py utils/prob_zone_sizing.py config_bot.py config.py \
    utils/trading_core.py utils/utils.py
python -m pytest tests/test_mc_cache_failure_logging.py tests/test_netcap_boost_gate.py \
    tests/test_prob_zone_fallback.py tests/test_atr_min_filter.py tests/test_dynamic_lot_tiers.py -q
python -m pytest tests/ -q   # 对照 HANDOFF §5 基线，新增失败必须为 0
python scheduled_runner_v3.py --live -a 1 --lots 8 --dry-run   # 观察横幅与门槛/MC 日志（对齐 cron 口径）
python scheduled_runner_v3.py --live --dry-run                 # T7+ 追加：不带 -a 应默认 profile1 / ...001（横幅 Account 与锁名 _p1 核实）
```

全绿后按 Task 粒度 commit（T1/T2/T3/T4/T5/T6/T7 分开），禁止把 T8（ai_training_cnn）混入本仓 commit。

### 10.4 已知边界与后续

- T4 软历史闸门当前仅影子；积累两周 `low_vol_relative_shadow` 计数后再决定是否强制。
- T5 直接 live 后首周核对 `logs/lots_sizing_shadow_*.jsonl` 的 `size_units` 分布；若最深档 4 手（名义 8）导致单周期风险偏高，回退只需 `run.env DYNAMIC_LOT_MIN_SCALE=0.25`（tier1 可单独保留 0.75）。
- T8 外部仓（v685）待另开会话；证据锚点见 §8。

### 10.5 服务器验证记录（2026-11-30 实跑）

- 新增 5 个测试文件：**27 passed**（`test_mc_cache_failure_logging / test_netcap_boost_gate / test_prob_zone_fallback / test_atr_min_filter / test_dynamic_lot_tiers`）。
- 实盘周期日志确认：
  - Task 2：`[NETCAP BASE] gap=2.101 MC=NO_MC_DATA → CROSS_MAX_NET_PER_CCY = 2 (no boost)`；诊断行 `CROSS_MAX_NET_PER_CCY: 2`（旧行为会被提到 3）。
  - Task 1：`[DEBUG] local today cache hit: …/mc_results/mc_D_AUDJPY_20261130_0003.json`（绝对目录命中当日快照）。
  - Task 5：横幅 `DYNAMIC_LOT = ON tier1=1.5ATR→0.75 tier2=2.5ATR→0.5`。
  - Task 3：`[LOTS/PROB] MC prob index loaded: 28 pairs`。
  - 既有 R:R<1.2 跳过（0.14 / 0.08）属暂缓项，符合预期；本轮 `No qualifying signals → HOLD`，无新订单。
- 名义手数已核实并经 Owner 确认：crontab 行为 `--live -a 1 --lots 8`（profile1 live = `001-003-21515688-001`），`LIVE_LOT_SIZE=8` 与 CLI 一致；Task 5 按名义 8 手执行 tier1=6 / tier2=4。
- 全量旧套件按 Owner 要求本轮不强制；基线对照见 `docs/HANDOFF_2026-11-27.md` §5。
- Owner 追加（T7+，第三轮拍板，v3 only）：`scheduled_runner_v3.py:216` argparse `--profile/-a` 默认 `2`→`1`。**待服务器核实**：裸跑 `python scheduled_runner_v3.py --live --dry-run` 应显示 `Profile : profile1`、`Account : 001-003-21515688-001`、锁名 `…_p1.lock`；显式 `-a 2` 仍为 `...002`。该默认值不被 5 个新测试覆盖，27 passed 不受影响；`scripts/parallel_runner.sh` 裸 `--live --dry-run` 的隐式账户上下文由 profile2 变为 profile1（dry-run 不下单）。
- T9（R:R 完全放开，待服务器核实）：`ENABLE_MIN_RR_GATE=False` 默认；诊断应显示 `MIN_RR : 1.2 (gate OFF — recorded only)`；候选不再出现 `Skip: R:R … below 1.2`，`✅ VALID … | R:R x.xx` 仍记录数值并进入信号 payload。注意放开后入场仍须过 MA 共识 / MACD / ATR 硬地板 / 组级最小对数；2026-11-30 07:44 周期 EUR_JPY、EUR_USD 死于 mixed_alignment（非 R:R），USD_CHF 是唯一被 R:R 0.05 拦住的候选。legacy `custom_strategy.py` / `custom_strategy_v1.py` / `scheduled_runner_v1441.py` 未改动。
