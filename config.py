# config.py
"""
Central configuration — edit this file to control all strategy behaviour.
Do not hardcode these values elsewhere in the codebase.

v7 (legacy compatibility)
-------------------------
Most strategy parameters have been migrated to the config_bot_v3.py v4 block
(generic, no JPY_ prefix) plus config_bot_v3.STRATEGY_GROUPS / PIP_SIZE_BY_QUOTE.
This file retains the JPY-prefixed legacy params + scheduler-specific constants
so the existing runners keep working unchanged. New code should import from
config_bot_v3, not config.py.
"""

import os
from pathlib import Path
from dotenv import load_dotenv
from config_oanda import *

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env", override=False)
load_dotenv(PROJECT_ROOT / "run.env", override=False)

# ==========================================
# Scheduler
# ==========================================
CHECK_INTERVAL_MINUTES = 15  # 15 min matches the fastest signal timeframe (M15)
# ==========================================
# ACTIVE STRATEGY SETTINGS (simple runner)
# Simple MA5 multi-timeframe trend strategy on JPY pairs.
# ==========================================
# Pairs to actually trade (direct orders placed here)
TRADE_PAIRS = [
    "USD_JPY",
    "EUR_JPY",
    "GBP_JPY",
    "AUD_JPY",
]
# Timeframes that must ALL be above MA5 for an entry signal
SIGNAL_TIMEFRAMES = [
    "H4",
    "H1",
    "M30",
]  # ["H4", "H1", "M30", "M15"] for testing now ignore M15
# =====================================================
# 策略入场门槛配置 — 唯一修改入口
# 仅模块级严格默认值。运行时由 load_strategy_config(debug_level) 覆盖。
# 请勿在此处硬编码测试值 → 用 CLI --debug 1/2/3 代替。
# =====================================================
ALIGNMENT_THRESHOLD = 3  # 严格默认：3
STRENGTH_GAP_THRESHOLD = 1.5  # 严格默认：1.5
MIN_STRENGTH_SCORE = 0.15  # -2.0  # 严格默认：-2.0
STRENGTH_CUTOFF_RATIO = 0.4  # 默认0.4（max_gap 的比例作为最低入场门槛）

REQUIRE_ALIGNED = ALIGNMENT_THRESHOLD
# TP / SL in pips (JPY pairs: 1 pip = 0.01)
TP_PIPS = 100  # fixed take profit: entry + 100 pips
SL_BUFFER_PIPS = 20  # pips below today's daily low
SPREAD_PIPS = 3  # conservative spread buffer added to SL
# NOTE: if your code imports SL_PIPS (as your earlier traceback showed),
# add this alias (it does not rename anything else).
SL_PIPS = SL_BUFFER_PIPS
MIN_RR = 1.2
# R:R 硬门回退（v3 主源 config_bot.ENABLE_MIN_RR_GATE，默认 False = 放开，只记录不阻断）
ENABLE_MIN_RR_GATE = False
# ==========================================
# RISK LEVEL (1 = safest, 10 = most aggressive)
# Controls position size per trade.
# ==========================================
RISK_LEVEL = 10
RISK_PROFILE = {
    1: {"units": 1000, "min_confidence": 0.90},
    2: {"units": 2000, "min_confidence": 0.85},
    3: {"units": 3000, "min_confidence": 0.80},
    4: {"units": 4000, "min_confidence": 0.75},
    5: {"units": 5000, "min_confidence": 0.70},
    6: {"units": 6000, "min_confidence": 0.65},
    7: {"units": 7000, "min_confidence": 0.60},
    8: {"units": 8000, "min_confidence": 0.55},
    9: {"units": 9000, "min_confidence": 0.50},
    10: {"units": 10000, "min_confidence": 0.40},
}
# ==========================================
# AI / GEMINI (disabled for simple strategy)
# Set True to re-enable LLM validation when needed.
# ==========================================
USE_GEMINI_AI = True
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_NEWS_MODEL = "gemini-3.5-flash"
GEMINI_NEWS_FALLBACK_MODEL = "gemini-flash-lite-latest"
# ==========================================
# ADVANCED STRATEGY SETTINGS (full scheduled_runner.py)
# Safe to ignore when running scheduled_runner_simple.py.
# ==========================================
# Meta selector
META_MODE = "MANUAL"  # e.g. "MANUAL"
MANUAL_STRATEGY = (
    1  # 1=TREND_COMBINED, 2=RANGE_REVERSION, 3=BREAKOUT_CONFIRM, 4=TREND_PULLBACK
)
STRATEGY_PULLBACK = 4
# ADX regime thresholds
ADX_TREND_THRESHOLD = 25
ADX_BREAKOUT_THRESHOLD = 20
# ATR-based SL/TP (used by full runner, not simple runner)
ATR_GRANULARITY = "D"
ATR_CANDLE_COUNT = 20
ATR_MULTIPLIER_SL = 0.75
ATR_MULTIPLIER_TP = 2.0
# Range strategy (full runner)
RANGE_LOOKBACK = 20
RANGE_TP_RATIO = 0.6
RANGE_SL_RATIO = 0.25
# Breaking / coiling entry
BREAKOUT_DURATION_HOURS = 4
BREAKOUT_WIDTH_PCT = 2.0
# Test mode — forces a specific pair regardless of signal
FORCE_TEST_PAIR = False
TEST_PAIR = None  # e.g. "USD_JPY"
# Order expiry for pending limit/stop orders
EXPIRE_AFTER = 1440  # minutes (1 day)
# ==========================================
# JPY TREND STRATEGY (custom_strategy.py) — single source of truth
# ==========================================
# Minimum number of candidate JPY-cross pairs that must independently pass
# every filter in a single cycle before ANY trade is taken.
MIN_QUALIFYING_PAIRS = 3  # or 2-3
# Candidate currencies / pairs universe
CURRENCIES = ["USD", "EUR", "GBP", "AUD", "JPY", "CHF"]
# STRENGTH_PAIRS 单一真源 = config_bot.py（2026-11-30 T0 迁移）；此处 re-export，
# 保持既有 `from config import STRENGTH_PAIRS` 调用点不变，勿在本文件重复定义。
from config_bot import STRENGTH_PAIRS  # noqa: F401  (re-export)
STRENGTH_TIMEFRAMES = {"H1": 1, "H4": 3, "H8": 6}
STRENGTH_FAST_LOOKBACK = 5  # bars
STRENGTH_SLOW_LOOKBACK = 20  # bars
STRENGTH_FAST_WEIGHT = 0.7
STRENGTH_SLOW_WEIGHT = 0.3
ENABLE_STRENGTH_ACCELERATION = False
STRENGTH_ACCELERATION_WEIGHT = 0.5
STRENGTH_ATR_PERIOD = 14
ENABLE_EMA_TREND = False
ENABLE_ATR_NORMALIZED_STRENGTH = False
ENABLE_BREAKOUT_CONFIRMATION = False
BREAKOUT_CONFIRMATION_CLOSES = 2
ENABLE_ATR_SLTP = True
# --- ATR LOW-VOLATILITY FILTER (entry gate) ---
# 在行情清淡 (ATR 过低) 时拒绝开仓，避免被假突破轻易止损。
# 关闭 → 跳过检查；开启 → ATR 低于任一阈值即 SKIP。
# DEPRECATED FOR v3: v3 主源是 config_bot.ENABLE_ATR_MINIMUM_FILTER / ATR_MIN_PIPS /
# ATR_MIN_RELATIVE_PCT；下面的键仅作旧 runner 回退。2026-11-30 Task 4：override
# 旁路默认关闭（config_bot ATR_MIN_FILTER_BYPASS_OVERRIDE=False）。
ENABLE_ATR_MIN_FILTER = True
ATR_MIN_ABSOLUTE = 0.060  # legacy fallback; v3 uses config_bot ATR_MIN_PIPS=6.0
ATR_MIN_RELATIVE_PCT = 0.045  # 与 config_bot ATR_MIN_RELATIVE_PCT 保持一致
# --- News filter ---
ENABLE_NEWS_FILTER = False
NEWS_LOG_PATH = "news_events.log"
NEWS_CURRENCIES = ["USD", "JPY", "EUR", "GBP"]
# --- Signal corroboration (directional consensus across JPY crosses) ---
MIN_DOMINANCE_RATIO = 1.5
ENABLE_VOLATILITY_NORMALIZED_DOMINANCE = False
DOMINANCE_ATR_PERIOD = 14
# --- JPYTrendStrategy trade parameters ---
JPY_PIP = 0.01
MIN_MARKET_STRENGTH = 0.03
FRONT_RUN_PIPS = 15
MIN_RR = 1.2
ENABLE_MIN_RR_GATE = False  # v3 主源 config_bot；默认 False = 放开，rr 仅记录
# --- JPYTrendStrategy ATR-based SL/TP (only used when ENABLE_ATR_SLTP=True) ---
JPY_ATR_PERIOD = 14
JPY_ATR_HISTORY_LOOKBACK = 50
JPY_ATR_SL_MULTIPLIER_NORMAL = 2.2
JPY_ATR_SL_MULTIPLIER_HIGH_VOL = 2.8
JPY_ATR_SL_MULTIPLIER_LOW_VOL = 1.8
JPY_ATR_RR_MULTIPLE = 2.0  # TP distance = SL distance * this
# --- Weekly-breakout branch (2026-12-17) ---
# 仅当价格已击穿 13 周周线区间时启用「突破/动量」SL/TP 分支：
#   SL = entry ∓ W_BREAKOUT_SL_ATR_MULT × ATR(周期)
#   TP = 破位方向延伸 W_BREAKOUT_TP_RANGE_MULT × 周区间高度，并以
#        W_BREAKOUT_TP_MIN_R × risk 作为下限（至少该 R 倍）。
# 该分支豁免 TP_WRONG_SIDE / W_ENFORCE_MIN_RR / MACRO_PROTECTION；
# 多周期对齐、MACD、DOMINANCE、强度等其余进场过滤保持生效。
# 当前启用周线突破分支；设为 False 可回滚到原「区间回归」行为。
W_BREAKOUT_ENABLED = True
# SL 基准："period" = 周期ATR × W_BREAKOUT_SL_ATR_MULT（默认）；
#          "weekly" = 周ATR × ATR_SL_MULTIPLIER_NORMAL（Codex 方案，≥ FLOOR_ATR_MULT）
# 恢复 5ad1c75（Codex 本地版）行为：SL = 2.2 × 周ATR（w_atr），而非周期 ATR。
W_BREAKOUT_SL_SOURCE = "weekly"
W_BREAKOUT_SL_ATR_MULT = 2.2
# TP 模式："weekly_extension" = 周区间延伸 + min-R 下限（默认）；
#          "atr_multiple"    = entry ± risk × W_BREAKOUT_TP_ATR_R（Codex 方案）
# 恢复 5ad1c75 行为：TP = risk × R 倍数（旧 ATR_RR_MULTIPLE = 6.0），
# 而非「突破方向延伸 1× 周区间高度、至少 6R」。
W_BREAKOUT_TP_MODE = "atr_multiple"
W_BREAKOUT_TP_RANGE_MULT = 1.0
W_BREAKOUT_TP_MIN_R = 6.0
# 旧版 ATR_RR_MULTIPLE = 6.0（config.py 无该键，策略取默认 6.0）；此处保持一致。
W_BREAKOUT_TP_ATR_R = 6.0
# --- Entry MA-direction relax (2026-12-17；默认关闭 = 零行为变化) ---
# 背景：入场要求「宏观强度方向 == 短线 MA 方向」同时成立；强趋势中 15m 快照的 MA
# 常在回抽，二者几乎不同时同向 → 系统性空仓（实测 ~97% 周期 HOLD）。
# 开启后（1+2 同时生效）：
#   1) MA 多周期投票门槛 require_aligned 下调至 ENTRY_RELAX_MA_REQUIRE_ALIGNED；
#   2) 当 MA「未明确反对」(多周期无共识, direction is None) 且强度足够强
#      (|strength| ≥ ENTRY_RELAX_MIN_STRENGTH) 时，按强度方向入场。
# 方向明确与强度相反时仍拦截（不放行明确反对）。默认 False = 原严格行为（可回滚）。
ENTRY_RELAX_MA_DIRECTION = False
ENTRY_RELAX_MA_REQUIRE_ALIGNED = 1.0
ENTRY_RELAX_MIN_STRENGTH = 0.04
# 3) MA「明确给方向且与强度相反」时是否允许按强度覆盖（2026-12-17）。
# 强趋势中，快周期把每次反抽当成「上穿 MA5」→ MA 投 BUY，而强度 = SELL，
# 于是每一个顺势信号都被 direction_mismatch 否决（EURUSD 下跌千点抓不到的根因）。
# 仅在 regime == STRONG_MOMENTUM 且 |strength| ≥ ENTRY_RELAX_MA_CONFLICT_MIN_STRENGTH
# 时按强度方向入场；其余情况保持以 MA 为准。默认 False = 不放行明确反对（零行为变化）。
ENTRY_RELAX_MA_OVERRIDE_CONFLICT = False
ENTRY_RELAX_MA_CONFLICT_MIN_STRENGTH = 1.5
# --- Unified 28-pair universe (2026-12-17；默认关闭 = 零行为变化) ---
# 开启后用 mc_data.yml 的 28 对扩展 STRENGTH_PAIRS 并自动补齐报价货币分组；
# 真源见 config_bot.UNIFIED_28_ENABLED，调度器侧经 run.env 覆盖。
UNIFIED_28_ENABLED = False
# ==========================================
# DATA PROVIDER SETTINGS
# ==========================================
DATA_SOURCE = "OANDA_WITH_YAHOO_FALLBACK"
# ==========================================
# ML Confirmation Layer
# ==========================================
# 2026-12-03：ML 直接进入打分系统（排序乘子，见 config_bot.ML_SCORE_*）。
# ENABLE_ML_CONFIRMATION=True → 训练/推理模型（ml_confirmation 读本文件）。
# ML_MIN_CONFIDENCE=0.0 → 硬门（should_avoid_pair）中性化，不丢单；
#   ML 仅通过打分乘子影响排序，而非硬过滤。
ENABLE_ML_CONFIRMATION = True
ML_MIN_CONFIDENCE = 0.0
ML_MODEL_PATH = "ml_trade_model.pkl"
ENABLE_ML_WEIGHTED_DOMINANCE = False
ML_RETRAIN_HOURS = 24
ML_TRAIN_GRANULARITY = "H1"
ML_TRAIN_CANDLE_COUNT = 3000
ML_HOLDOUT_FRACTION = 0.2
ML_LABEL_HORIZON = 3
ML_MIN_HOLDOUT_F1 = 0.0
# ==========================================
# SIDEWAYS / RANGE DETECTION (final optimized values)
# ==========================================
ENABLE_RANGE_DETECTOR = False
RANGE_DETECT_LOOKBACK_DAYS = 3
RANGE_DETECT_MAX_RANGE_PCT = 2.0
RANGE_DETECT_MIN_VOL_RATIO = 0.6
SKIP_SIDEWAYS_PAIRS = False
# --- Choppy-trend (震荡趋势) live-ER detector (2026-12-17；默认关闭 = 零行为变化) ---
# 用户观察：「盘整」有多种——宽幅/窄幅盘整之外，还有「震荡上/下行」：价格确有
# 方向性位移，但路径低效（来回打）。后者最危险（易两头扫 SL / 抓不住延续）。
# 用实时 Kaufman ER（净位移/路径长度）识别：ER 低（路径低效）且 D=|net|/ATR 够大
# （确有位移）。命中后按「比 CONSOLIDATION 更谨慎但不跳过」处理。
CHOPPY_TREND_ENABLED = False
CHOPPY_TREND_LOOKBACK_BARS = 20        # 算 ER 的日线回看根数
CHOPPY_TREND_ER_MAX = 0.35             # ER < 该值 = 路径低效（对齐 ml/regime_labels.er_trend）
CHOPPY_TREND_D_MIN = 1.0               # |net|/ATR ≥ 该值 = 确有位移（对齐 d_trend）
CHOPPY_TREND_STRENGTH_HURDLE = 0.50    # 强度门槛（严于 CONSOLIDATION 的 0.30）
CHOPPY_TREND_SL_WIDEN_FACTOR = 1.4     # SL 放宽系数（宽于 CONSOLIDATION 的 1.2）
CHOPPY_TREND_DISABLE_OVERRIDE = True   # 震荡趋势下丢弃 override 信号
# --- Weekly protection / entry gating ---
MACRO_PROTECTION_PIPS = 10
MIN_VALID_PAIRS_TO_TRADE = 1
# Minimum number of qualifying pairs that must agree in the same direction
# before a trade is taken (e.g. require at least 2 BUYs or 2 SELLs).
# Set to 2 or 3 if you want stricter consensus.
MIN_DOMINANT_PAIRS = 1
# Multi-currency resonance gate: N pairs must pass strength cutoff
# 2026-12-17：2 → 1（用户决策「门槛过高就降低一些」）。统一 28 对下各组对少，
# 组内常只有 1 个通过强度门槛，为 2 时整组 NO TRADE → 系统性空仓。
MIN_STRENGTH_PASSING_PAIRS = 1
DEBUG_SLTP = True  # print raw entry/sl/tp/S-R values before the validity check; flip off once diagnosed
# --- Allow single strong pair & only trade top pair(s) ---
TRADE_TOP_PAIRS = 3  # Always trade only single strongest/weakest pair per cycle
# --- Trading groups (named sets of instruments) ---
# Define groups so runner/guardian can operate on related instruments only.
# Example: `JPY_GROUP` contains all JPY cross pairs from `TRADE_PAIRS`.
JPY_GROUP = [p for p in TRADE_PAIRS if p.endswith("_JPY")]
# --- ML CONFIRMATION (MERGED MODE) ---
# (kept as the final/authoritative block)
ENABLE_ML_CONFIRMATION = True
ML_MIN_CONFIDENCE = 0.0
ML_TRAIN_PAIR = "USDJPY=X"
DEMO_MODE = False
# --------------------------
# STRENGTH & TREND SETTINGS
# --------------------------
MIN_STRENGTH_GAP = 1.2
SIDEWAYS_LOOKBACK_DAYS = 7
MIN_LONG_TREND_ANGLE = 15
BREAKOUT_LOOKBACK_DAYS = 30
MAX_SIDEWAYS_RANGE_PCT = 1.8
BREAKOUT_THRESHOLD_PCT = 0.3
MACRO_PROTECTION_PIPS = 10
# set False to disable the weekly-resistance/support proximity check entirely
ENABLE_MACRO_PROTECTION = False
DEFAULT_PAIRS = [
    # 歐美與主要貨幣
    "EURUSD=X",
    "GBPUSD=X",
    "AUDUSD=X",
    "USDCHF=X",
    "NZDUSD=X",
    "USDCAD=X",
    "EURGBP=X",
    # 日圓交叉盤 (JPY Crosses)
    "USDJPY=X",
    "EURJPY=X",
    "GBPJPY=X",
    "AUDJPY=X",
    "CADJPY=X",
    "CHFJPY=X",
    "NZDJPY=X",
    # 其他交叉盤
    "GBPAUD=X",
    "EURCHF=X",
]
# Additions needed in config.py for Phase 2.
# All are read via getattr() with sensible defaults in risk_integration.py,
# so the runner will NOT crash if you don't add these yet — but
# stays dormant (byte-for-byte original behavior) until you explicitly add
# and set it to True.
# Deprecated stateful risk manager. The active runner is stateless and uses
# OANDA as its sole runtime trading-state source of truth.
ENABLE_DYNAMIC_RISK_MANAGER = False
# --- RiskConfig defaults (snapshotted into each new cluster at entry time —
#     changing these later does NOT affect already-open positions) ---
# Tuning guide: see docs/exit_tuning_cheatsheet.md (section D) before editing.
RISK_ATR_MULTIPLIER_INIT = 2.0
RISK_BE_TRIGGER_R = 1.0
RISK_CHANDELIER_K_DEFAULT = 3.0
RISK_ENABLE_TIME_STOP = True
RISK_T_EXPECTED_HOURS = 24.0  # calibrate from your backtest's median hours-to-TP
RISK_TIME_REDUCE_THRESHOLD = 1.0
RISK_TIME_REDUCE_RATIO = 0.5
RISK_TIME_EXIT_THRESHOLD = 1.5
RISK_TIME_TIGHTEN_THRESHOLD = 1.5
RISK_VOL_COMPRESSION_FRAC = 0.6
RISK_MAX_SIZE_DECAY_RATIO = (
    0.7  # unused until pyramiding signals exist — harmless to add now
)
# --- Candle granularity for the Chandelier Exit's rolling high/low since entry ---
RISK_EXTREME_LOOKBACK_GRANULARITY = "H1"
# --- Strategy-Driven Exit: Strength Invalidation Close ---
# If a managed position's held direction no longer matches the base currency's
# strength vs JPY (per the freshly computed Currency Strength Matrix), close it
# immediately instead of waiting for SL/Chandelier/time-decay to catch up.
# NOTE: unlike RISK_* above, all invalidation params (sections A-B in
# docs/exit_tuning_cheatsheet.md) are read LIVE every cycle — edits here
# affect ALREADY-OPEN positions on the next run.
ENABLE_STRATEGY_INVALIDATION_CLOSE = True
# The base-vs-JPY strength gap must still exceed this in the trade's favor —
# a merely non-negative, decaying edge is NOT enough (prevents holding a
# stubborn, mediocre/lagging trade waiting for a full sign-flip).
STRATEGY_INVALIDATION_MIN_GAP = 0.2  # 0.15, 0.5
# Additionally require the base currency to still sit in the favorable half
# of the absolute strength ranking (top half for LONG, bottom half for SHORT).
ENABLE_STRATEGY_INVALIDATION_RANK_CHECK = True
STRATEGY_INVALIDATION_TOP_TIER_FRACTION = 0.5
# Additionally require the gap to still clear the SAME dynamic "entry-grade"
# cutoff (max_gap * factor) that JPYTrendStrategy applies to fresh entries —
# a position that wouldn't qualify for a new entry this cycle is closed
# rather than held on the static floor above alone.
ENABLE_STRATEGY_INVALIDATION_PROPORTIONAL_CHECK = True
STRATEGY_INVALIDATION_PROPORTIONAL_FACTOR = 0.4
# --- Strategy-Driven Exit: Technical (MA5 alignment) Invalidation Close ---
# Automates closing a position whose MA5 multi-timeframe alignment (the same
# check used at entry) has turned mixed or fully opposite — the bot closes it
# itself instead of requiring a manual close_all_trades() intervention.
ENABLE_TECHNICAL_INVALIDATION_CLOSE = True
# Defaults to REQUIRE_ALIGNED (same bar as entry) if left unset.
# Set to 2 (of 3 timeframes: H4/H1/M30) to tolerate a single-timeframe pullback
# (e.g. M30 dipping below MA5) without closing the position.
TECHNICAL_INVALIDATION_REQUIRE_ALIGNED = 2
# --- Global Invalidation Sweep (kill switch) ---
# Legacy setting for the retired stateful risk manager. The active runner uses
# OANDA's live trade and order state before every entry.
ENABLE_GLOBAL_INVALIDATION_SWEEP = True
# --- Multi-Factor Deterioration Invalidation (combined scoring) ---
# Sums the weight of EVERY currently-failing factor above (fundamental
# strength + technical alignment) instead of stopping at the first one
# found — several merely-borderline factors (e.g. a thin-but-still-passing
# strength gap AND a newly-mixed MA5 alignment) can combine and close a
# position that no single hard check alone would have flagged yet. With the
# default weights/threshold below, this reproduces "any single factor
# closes" by default — raise the threshold to require multiple factors, or
# tune individual weights to make specific factors dominate the score.
ENABLE_MULTI_FACTOR_INVALIDATION = True
# 2.0 = require at least TWO failing factors (multi-factor consensus) before
# closing — a single MA wobble or gap jitter alone no longer closes a trade.
INVALIDATION_DETERIORATION_SCORE_THRESHOLD = 2.0
INVALIDATION_WEIGHT_GAP_ROBUSTNESS = 1.0
INVALIDATION_WEIGHT_RANK_TIER = 1.0
INVALIDATION_WEIGHT_PROPORTIONAL_CUTOFF = 1.0
INVALIDATION_WEIGHT_TECHNICAL_MIXED = 1.0
INVALIDATION_WEIGHT_TECHNICAL_OPPOSITE = 2.0
# ==========================================
# POST-EXIT GATE — Adaptive Threshold Engine
# ==========================================
# LIVE mode: gate participates in actual demo/live decisions.
# Never overrides hard risk-manager controls — existing safety remains authoritative.
POST_EXIT_GATE_ENABLED = True
POST_EXIT_GATE_SHADOW = False
POST_EXIT_TIER_MULTIPLIER = {
    "tier1": 1.00,
    "tier2": 1.10,
    "tier3": 1.20,
}
POST_EXIT_RANK_MULTIPLIER = {
    1: 1.00,
    2: 1.00,
    3: 1.03,
    4: 1.07,
}
POST_EXIT_MC_REGIME_MULTIPLIER = {
    "STRONG_MOMENTUM": 0.97,
    "NEUTRAL": 1.00,
    "CONSOLIDATION": 1.05,
}
POST_EXIT_SIZE_MULTIPLIER = {
    "tier1": 1.00,
    "tier2": 0.85,
    "tier3": 0.70,
}
POST_EXIT_STRICT_WINDOW_HOURS = 24.0
# ==========================================
# LOTS MANAGEMENT — Item 1: PROB-CONVICTION ENTRY SIZING (shrink-only)
# ==========================================
# Consumed by utils/prob_zone_sizing.py. Reduces entry lots when the MC
# probability annotation shows low directional conviction. NEVER amplifies:
# size_scale ∈ [F_LO, 1.0]. Missing/stale/degenerate/narrow data → F_LO
# (fail-closed, never full size).
#   ENABLED       : master switch (compute + apply)
#   SHADOW        : also append a shadow record every time (apply + shadow)
#   MC_TIMEFRAME  : MC snapshot timeframe driving the sizing ("D" only for now)
#   REQUIRE_ALIGNED: block entry when MC direction conflicts (default False = shrink only)
PROB_ZONE_SIZING = {
    "ENABLED": True,
    "SHADOW": True,
    "MC_TIMEFRAME": "D",
    "S0": 0.10,
    "S1": 0.40,
    "F_LO": 0.25,
    "R_REF": 2.0,
    "C_LO": 0.25,
    "MIN_LOT_LIVE": 1,
    "MIN_LOT_DEMO": 1000,
    "REQUIRE_ALIGNED": False,
    "MC_MIN_ALIGNED_PCT": 50.0,
    # 2026-12-02 Owner 拍板（方案 A，见 docs/plans/2026-12-01-mc-algo-realign.md P1）：
    # regime 已由 _regime_tier_units 定档（天花板），此处不再按 regime 二次缩仓，
    # 消除「同一 regime 被惩罚两次」。=1.0 后：CONSOLIDATION 仍因档位基数=最小而保持小仓；
    # NEUTRAL 改由 conv(S) 确信度 / risk_cap(W) 主导（低确信轻仓、高确信重仓）。
    "REGIME_MIN_MULT": 1.0,
    "VERDICT_MODE": "soft",
    "VERDICT_SOFT_MULT": 0.5,
    "FAILCLOSED_SKIP": False,
}
# ==========================================
# LOTS MANAGEMENT — Item 2: SCALE-OUT (partial take-profit)
# ==========================================
# Consumed by utils/scale_out.py. At +1R close 50% of the original lots, at
# +2R close the remaining 50%. R is anchored on the INITIAL entry/SL.
#   ENABLED  : master switch (compute + apply)
#   SHADOW   : also append a shadow record every time (apply + shadow)
#   LADDER   : [(R threshold, fraction of ORIGINAL units), ...]
#   MIN_UNITS: smallest closeable chunk (OANDA integer lots)
SCALE_OUT = {
    "ENABLED": True,
    "SHADOW": True,
    "LADDER": [(1.0, 0.5), (2.0, 0.5)],
    "MIN_UNITS": 1,
}
# ==========================================
# 主动出局 — WEAK-STRENGTH EXIT (weakest-in-group proactive close)
# ==========================================
# Consumed by utils/weak_strength_exit.py. 出场与入场对称：入场按 strength
# 取最强，出场按「方向调整支撑分」升序，平掉**组内垫底 N 名**。
# 支撑分: BUY=base−quote / SELL=quote−base（越低越该平）。
#   ENABLED        : master switch (compute + apply)
#   SHADOW         : also append a shadow record every time (apply + shadow)
#   N              : 每个组每周期最多主动平 N 笔（默认 1；调大 = 一次多平）
#   MIN_GROUP_SIZE : 组内可评估笔数下限（默认 2）；不足 → 整组本轮不主动平
#                    （消除「单笔组必然垫底被平」的提前出局）
# NOTE: 按用户确认，本轮不做 tag/comment 所有权过滤，也不跳过 OVERRIDE
#       （bot 账号不手工开仓，故「条件够一律关」安全）。
WEAK_STRENGTH_EXIT = {
    "ENABLED": True,
    "SHADOW": True,
    "N": 1,
    "MIN_GROUP_SIZE": 2,
}
# ==========================================
# ORDER IDEMPOTENCY TAG — brokered, not file-backed
# ==========================================
# Prefix stamped into every order's clientExtensions.tag. Duplicate-entry
# prevention matches this tag against OANDA's LIVE open trades and pending
# orders (see utils/oanda_state.check_pair_level_strategy_position). No local
# state/ file is read or written for idempotency, so the guard cannot be
# defeated by a stale, missing, or CWD-relative copy of a state file.
STRATEGY_TAG_PREFIX = "JPY-STRENGTH"
# ==========================================
# CENTRALIZED THRESHOLDS — Tune ONLY in config.py
# ==========================================
# DYNAMIC_RISK_TIMEFRAME: Which candle timeframe drives MA5 crossover exit.
#   "H4" = slow exit (current, more pullback, more tail).
#   "H1" = faster exit, less pullback, trend reverses → exit immediately.
DYNAMIC_RISK_TIMEFRAME = "H4"
# TP_RATIO / SL_RATIO: Profit-Taking / Stop-Loss multipliers (× risk distance).
#   TP_RATIO default 1.0 = 1R profit (current).  Relaxed 1.8 = let profits run.
#   SL_RATIO default 1.5 = 1.5R stop (final defense).  Usually keep as-is.
#   Note: MC-regime-specific TP multipliers (MC_TP_MULTIPLIER_*) override this
#         on a per-cycle basis. This is the global FALLBACK when no regime match.
TP_RATIO = 1.0
SL_RATIO = 1.5
# ==========================================
# TUNING CHEAT SHEET (edit the 4 values above, NOT here)
# ==========================================
# Mode A — Strict (default):
#   ALIGNMENT_THRESHOLD = 1
#   DYNAMIC_RISK_TIMEFRAME = "H4"
#   TP_RATIO = 1.0
#   SL_RATIO = 1.5
#
# Mode B — More signals:
#   ALIGNMENT_THRESHOLD = 2
#   DYNAMIC_RISK_TIMEFRAME = "H4"
#   TP_RATIO = 1.0
#   SL_RATIO = 1.5
#
# Mode C — Faster exit + let profits run (RECOMMENDED):
#   ALIGNMENT_THRESHOLD = 2
#   DYNAMIC_RISK_TIMEFRAME = "H1"
#   TP_RATIO = 1.8
#   SL_RATIO = 1.5
#
# Mode D — Aggressive:
#   ALIGNMENT_THRESHOLD = 2
#   DYNAMIC_RISK_TIMEFRAME = "H1"
#   TP_RATIO = 2.0
#   SL_RATIO = 1.5
# ==========================================
# Legacy shadow-only settings (preserved for backward compatibility, no longer used for live decisions)
POST_EXIT_SHADOW_MODE = True
POST_EXIT_HALF_LIFE_HOURS = 6.0
POST_EXIT_RULES = {
    "tier1": {"baseline": 1.00, "m_reason": 1.00},
    "tier2": {"baseline": 1.05, "m_reason": 1.10},
    "tier3": {"baseline": 1.15, "m_reason": 1.25},
}
# ==========================================
# MC REGIME-AWARE TRADING — v2 参数矩阵
# ===========================
MC_REGIME_ENABLED = True
# CONSOLIDATION 模式下, 候选信号的 |strength_score| 必须 ≥ 此门槛才放行。
MC_REGIME_STRENGTH_HURDLE_CONSOLIDATION = 0.08
# --- Full cross-strength (all currencies) extreme threshold ---
# When |delta| ≥ this → logs ⚠️ EXTREME flag (v1: display-only, no trade)
CROSS_STRENGTH_EXTREME_THRESHOLD = 2.0
# --- 每 regime 的最大并发持仓数 (并发上限 = 4) ---
# CONSOLIDATION: 严格限 1 个 (防守, 即使多个合格也只选 top1)
# NEUTRAL:       最多 4 个 (并发上限 4)
# AGGRESSIVE:    最多 4 个 (强共识 → 逐周期建仓填满到 4)
# 注: 每周期仍最多开 1 笔 (MAX_NEW_ENTRIES_PER_CYCLE / run.env MAX_ENTRIES)。
MC_MAX_POSITIONS_NEUTRAL = 4
MC_MAX_POSITIONS_CONSOLIDATION = 1
MC_MAX_POSITIONS_AGGRESSIVE = 4
# --- 止盈倍率 (take_profit = entry ± |entry - SL| * TP_MULTIPLIER) ---
# NEUTRAL:       ×1.5 放大盈利目标
# CONSOLIDATION: ×0.8 保守止盈, 快进快出
# AGGRESSIVE:    ×1.0 保持默认
MC_TP_MULTIPLIER_NEUTRAL = 1.5
MC_TP_MULTIPLIER_CONSOLIDATION = 0.8
MC_TP_MULTIPLIER_AGGRESSIVE = 1.0
# --- 主动平仓紧密度 (<1 宽松, >1 收紧, 1.0 默认) ---
# NEUTRAL:       0.7 更宽松持有
# CONSOLIDATION: 1.3 收紧条件, 提前离场
# AGGRESSIVE:    1.0 保持默认 (当前 risk layer 尚未对接, 仅日志追踪)
MC_EXIT_TIGHTNESS_NEUTRAL = 0.7
MC_EXIT_TIGHTNESS_CONSOLIDATION = 1.3
MC_EXIT_TIGHTNESS_AGGRESSIVE = 1.0
# --- Basket execution vs single-pair (v1.3 compatible) ---
# False (default): 始终只执行 strength ranking 的 top1 pair, 忽略 max_pos / candidate pool.
#   这是 v1.3 的行为 —— 一次信号只开一单, 永不产生 EUR_JPY + GBP_JPY + USD_JPY 式的
#   同向相关 basket. 安全, 适合实盘.
# True: 启用 v1.4 basket loop, 按 MC regime 的 max_pos 取 top N 方向兼容 pair,
#   逐个实盘下单. 实验性功能, 默认关闭.
ENABLE_MC_BASKET_EXECUTION = True

# ===== v1.5.5 渐进加仓控制 =====
MAX_NEW_ENTRIES_PER_CYCLE = 1

# ==========================================
# MC-REGIME → Dynamic-Risk exit_tightness threading
# ==========================================
# If a fill is confirmed at OANDA but PyramidCluster registration then fails,
# the position is LIVE but UNMANAGED (native broker SL/TP only). Log that
# failure loudly via utils/logging_utils (pair, fill price, exception) ON TOP
# of the runner's stdout prints — the silent fail-open that produced the
# stacked same-direction AUD/JPY shorts must not recur quietly.
# Default True (loud by default, opt-out only).
ENABLE_CLUSTER_LOUD_LOG_ON_FILL_FAILURE = True

# ==========================================
# MONTE CARLO — DAILY + WEEKLY 双周期
# Phase A: Observation Only — 仅记录, 不控制入场
# ==========================================
# — Scheduler (UTC 0) —
MC_DAILY_RUN_UTC_HOUR = 8  # Daily MC: every day at 08:00 UTC
MC_WEEKLY_RUN_UTC_DAY = 1  # Weekly MC: every Monday
MC_WEEKLY_RUN_UTC_HOUR = 8  #            at 08:00 UTC

# — Probability Direction Thresholds —
MC_BULL_THRESHOLD = 0.55  # >55% → Bullish
MC_BEAR_THRESHOLD = 0.45  # <45% → Bearish
# 0.45 ~ 0.55 → Neutral

# — Daily MC (D: short-term / timing) —
D_WINDOW_DAYS = 90  # Lookback window
D_FORECAST_DAYS = 5  # Forecast horizon

# — Weekly MC (W: medium-term / regime context) —
W_WINDOW_DAYS = 728  # ~104 weeks lookback
W_FORECAST_DAYS = 35  # ~5 weeks forecast horizon

# — JPY Cross-Market Regime Consistency (W dimension) —
JPY_REGIME_PAIRS = ["USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY"]
JPY_REGIME_STRONG_COUNT = 3  # ≥3 same direction = STRONG regime

# — Alignment Observation Schema —
# Phase A: labels & logs only. NO trading / NO filtering.
# Scoring rules:
#   W+D both bullish → +2 / STRONG_BULL
#   W+D both bearish → +2 / STRONG_BEAR
#   One matches + one neutral → +1 / MODERATE
#   Opposite directions →  0 / CONFLICT
#   Any neutral alone →    0 / NEUTRAL
MC_ALIGNMENT_LOG_FIELDS = [
    "timestamp_utc",
    "pair",
    "strategy_direction",
    "D_p_up",
    "D_p_down",
    "D_regime",
    "W_p_up",
    "W_p_down",
    "W_regime",
    "mc_internal_alignment",
    "mc_strategy_alignment",
    "jpy_regime_weekly",
    "outcome",
    "realized_pnl",
    "max_favorable_pips",
    "max_adverse_pips",
]

# =====================================================
# 策略入场门槛配置 — 运行时加载器
# =====================================================
NORMAL_CONFIG = {
    "ALIGNMENT_THRESHOLD": ALIGNMENT_THRESHOLD,
    "STRENGTH_GAP_THRESHOLD": STRENGTH_GAP_THRESHOLD,
    "MIN_STRENGTH_SCORE": MIN_STRENGTH_SCORE,
}

DEBUG_LEVELS = {
    3: {
        "ALIGNMENT_THRESHOLD": 1,
        "STRENGTH_GAP_THRESHOLD": 999,
        "MIN_STRENGTH_SCORE": -999,
    },
    2: {
        "ALIGNMENT_THRESHOLD": 2,
        "STRENGTH_GAP_THRESHOLD": 999,
        "MIN_STRENGTH_SCORE": -999,
    },
    4: {
        "ALIGNMENT_THRESHOLD": 2,
        "STRENGTH_GAP_THRESHOLD": 3.0,
        "MIN_STRENGTH_SCORE": -3.0,
    },
}


def load_strategy_config(debug_level=None):
    if debug_level is None:
        return NORMAL_CONFIG.copy()
    level = int(debug_level)
    if level in DEBUG_LEVELS:
        cfg = DEBUG_LEVELS[level].copy()
        print(f"\n🔧 [CONFIG] DEBUG LEVEL {level} — ENTRY RULES RELAXED")
        print(
            f"   ALIGN={cfg['ALIGNMENT_THRESHOLD']}  GAP={cfg['STRENGTH_GAP_THRESHOLD']}\n"
        )
        return cfg
    print(f"⚠️  Invalid debug level {level} → using NORMAL config")
    return NORMAL_CONFIG.copy()
