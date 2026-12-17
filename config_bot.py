# config_bot.py — UNIFIED · v3 Master File
# All profiles + global constants + load_profile()
"""
Purpose: Strategy & profile parameters ONLY
Connection/OANDA keys → config_oanda.py
This is THE ONLY config file — do NOT maintain config_bot.py separately
"""
from __future__ import annotations
from pathlib import Path
from typing import Any

# ==========================================
# GLOBAL DEFAULTS — shared across ALL profiles
# ==========================================
ALL_PAIRS = [
    "EURUSD=X", "GBPUSD=X", "EURJPY=X", "GBPJPY=X", "AUDUSD=X",
    "USDJPY=X", "GBPAUD=X", "USDCHF=X", "AUDJPY=X", "EURGBP=X",
    "NZDUSD=X", "CADJPY=X",
]
YAHOO_TO_OANDA = {
    "EURUSD=X": "EUR_USD", "GBPUSD=X": "GBP_USD", "EURJPY=X": "EUR_JPY",
    "GBPJPY=X": "GBP_JPY", "AUDUSD=X": "AUD_USD", "USDJPY=X": "USD_JPY",
    "GBPAUD=X": "GBP_AUD", "USDCHF=X": "USD_CHF", "AUDJPY=X": "AUD_JPY",
    "EURGBP=X": "EUR_GBP", "NZDUSD=X": "NZD_USD", "CADJPY=X": "CAD_JPY",
}

# ── PIP Sizes — CRITICAL for import in strategy code ──
PIP_SIZE_BY_QUOTE = {
    "USD": 0.0001, "EUR": 0.0001, "GBP": 0.0001, "AUD": 0.0001,
    "NZD": 0.0001, "CAD": 0.0001, "CHF": 0.0001, "JPY": 0.01,
}

YF_INTERVAL = "4h"
YF_PERIOD_FULL = "30d"
YF_PERIOD_RESAMPLE = "60d"
PERIODS_YEAR = 252
MC_BAND_PCT = 90
MC_MAX_AGE_HOURS = 24
SIMULATIONS = 5000
CONFIDENCE = MC_BAND_PCT / 100.0
ATR_PERIOD = 14
BASE_TP_PIPS = 50
MIN_SL_PIPS = 35
MIN_SL_PIPS_JPY = MIN_SL_PIPS + 10
ENABLE_ATR_MINIMUM_FILTER = True
ATR_MIN_PIPS = 6.0
ATR_MIN_RELATIVE_PCT = 0.045
# 2026-11-30 Task 4：override 信号是否绕过最低波动门槛（默认 False = 不绕过）；
# ATR_REL_VOL_SHADOW=True 时，z_score ≤ ATR_REL_Z_FLOOR 只记录影子不阻断。
ATR_MIN_FILTER_BYPASS_OVERRIDE = False
ATR_REL_VOL_SHADOW = True
ATR_REL_Z_FLOOR = -1.0
# 2026-12-03 ATR 门（M1 灰度）：
# ATR_GATE_GRANULARITY = 门槛所用 ATR 粒度，应与短线 SL/TP 执行周期一致（"门与尺同钟"）。
#   "D" = 维持现状（零行为变化）；短线执行 TF 落地后改为对应 TF（H1/H4）。
# ATR_REL_VOL_ENFORCE = True 时相对历史门（z ≤ ATR_REL_Z_FLOOR）直接拒单；
#   False（默认）= 仅影子记录（ATR_REL_VOL_SHADOW），零行为变化。
ATR_GATE_GRANULARITY = "D"
ATR_REL_VOL_ENFORCE = False
# R:R 最小收益风险比硬门：2026-11-30 Owner 拍板完全放开。
# False（默认）= 只记录 risk_reward，不阻断信号；True = 恢复 rr < MIN_RR 拒绝。
ENABLE_MIN_RR_GATE = False
MIN_RR = 1.2
DEBUG_MODE = False
NO_COOLDOWN = True
DEMO_LOT_SIZE = 10000
LIVE_LOT_SIZE = 4
USE_MACD = True

# ── MC 方向冲突闸（v4）──
# SEVERE（反向概率 ≥ MC_CONFLICT_SEVERE_THRESHOLD）硬拦截：逆 MC D/W 先验的信号
# 属于左侧交易，交由独立策略处理（2026-12-02 Owner 拍板）。
ENABLE_MC_CONFLICT_CHECK = True
ENABLE_MC_CONFLICT_BLOCK = True
MC_CONFLICT_PROB_THRESHOLD = 0.52
MC_CONFLICT_SEVERE_THRESHOLD = 0.58

# ── MC 历史趋势闸（2026-12-03）──
# 单日 MC 快照只给"水平"（p_up / regime / drift 当前值），读不出"拐头/转势"。
# 本块用 MC 日线序列（mc_results/ 落盘快照）的一阶变化做入场前置：当反向概率在
# 窗口内走强（拐头）时，把该方向信号从"无冲突"升级为 MODERATE_HISTORY。
# MC_HISTORY_ENABLE=False → 完全不读历史，零行为变化。
# MC_HISTORY_ENFORCE_BLOCK=True（2026-12-03 Owner 开启）→ MODERATE_HISTORY 直接拒单；
#   False → 仅标记 + 日志，不拒单。
MC_HISTORY_ENABLE = True
MC_HISTORY_WINDOW_DAYS = 5          # 用最近 N+1 个交易日的日线快照算 Δ
MC_HISTORY_PROB_DELTA_PCT = 1.0     # 反向概率 N 日变化 ≥ 该值(百分点) → 视为拐头
MC_HISTORY_ENFORCE_BLOCK = True     # True → MODERATE_HISTORY 直接拒单

# ── MC regime → 最大并发持仓数 (并发上限 = 4) ──
# 消费方: scheduled_runner_v3 (getattr 兜底) 与 config.py 的 MC 参数矩阵保持一致。
# CONSOLIDATION 防守=1; NEUTRAL/AGGRESSIVE 上限=4 (逐周期建仓填满)。
MC_MAX_POSITIONS_NEUTRAL = 4
MC_MAX_POSITIONS_CONSOLIDATION = 1
MC_MAX_POSITIONS_AGGRESSIVE = 4

# ── MC-TOPUP 补仓网格 & 最小持仓门槛 (2026-12-01) ──
# 老仓补仓前的最小持仓时长（分钟）：未满该时长不碰（不加仓）。run.env 可覆盖。
MIN_POSITION_HOLD_MIN = 120
# 补仓冷却时长（分钟）：距该 pair 上次补仓不足该时长 → 不加仓。run.env 可覆盖。
MC_TOPUP_COOLDOWN_MIN = 120
# 补仓网格分割比例（相对 _EFFECTIVE_LOTS，升序；四舍五入取整）：
# 0.125/0.25/0.5/1.0 → lots=10 得格子 (1,3,5,10)。run.env MC_TOPUP_SPLIT_RATIOS 可覆盖。
MC_TOPUP_SPLIT_RATIOS = (0.125, 0.25, 0.5, 1.0)

# ── MACD Per-Timeframe ──
MACD_TF_PARAMS: dict[str, dict[str, int]] = {
    "H4": {"fast": 12, "slow": 26, "signal": 9},
    "H1": {"fast": 12, "slow": 26, "signal": 9},
    "M30": {"fast": 12, "slow": 26, "signal": 9},
    "M15": {"fast": 12, "slow": 26, "signal": 9},
    "M5": {"fast": 12, "slow": 26, "signal": 9},
}

# ── STRATEGY GROUPS — CRITICAL for runner_v3 ──
STRATEGY_GROUPS = {
    "JPY": {"quote_ccy": "JPY", "tag_prefix": "JPY-STRENGTH"},
    "USD": {"quote_ccy": "USD", "tag_prefix": "USD-STRENGTH"},
    "CHF": {
        "quote_ccy": "CHF", "tag_prefix": "CHF-STRENGTH",
        "MIN_STRENGTH_PASSING_PAIRS": 1,
        "MIN_DOMINANT_PAIRS": 1,
    },
}

# ── STRENGTH universe — 权威定义（单一真源） ──
# runner_v3 从本字段派生各策略组的 instruments；custom_strategy_v3 通过
# `from config import STRENGTH_PAIRS` 复用（config.py 已改为 re-export 本字段）。
# config_bot_v3.py 中的同名列表为历史参考（legacy），非当前主源，勿再修改。
STRENGTH_PAIRS = [
    "EUR_USD",
    "GBP_USD",
    "AUD_USD",
    "USD_JPY",
    "USD_CHF",
    "EUR_GBP",
    "EUR_JPY",
    "EUR_AUD",
    "GBP_JPY",
    "GBP_AUD",
    "AUD_JPY",
    "NZD_USD",
]

# ── 统一 28 对 universe（2026-12-17；默认关闭 = 零行为变化） ──
# 开启后 runner_v3 用 mc_data.yml 的 28 对扩展 STRENGTH_PAIRS，并按报价货币
# 自动补齐缺失分组（AUD/GBP/CAD/NZD …）。见 utils/unified_universe.py。
UNIFIED_28_ENABLED = False

# ── Early Exit ──
EARLY_EXIT_MIN_HOLD_MINUTES = 180
EARLY_EXIT_OVERRIDE_MIN_HOLD_MINUTES = 10080
EARLY_EXIT_OVERRIDE_DISABLE_RUNNER_CLOSE = True
EARLY_EXIT_REQUIRE_MA_ALIGNED_NORMAL = 2.4
EARLY_EXIT_REQUIRE_MA_ALIGNED_OVERRIDE = 3.5
EARLY_EXIT_REQUIRE_MACD_AGREE_TF_COUNT = 2
EARLY_EXIT_STRENGTH_REVERSAL_MIN_ABS = 0.5
EARLY_EXIT_STRENGTH_REVERSAL_MIN_RANK_DROP = 2
EARLY_EXIT_ALLOW_AT_LOSS = False
EARLY_EXIT_TF_LIST_MA = ["H4", "H1", "M30"]
EARLY_EXIT_TF_LIST_MACD = ["H4", "H1", "M30"]
EARLY_EXIT_REQUIRE_H4_CONFIRM = True

EARLY_EXIT_CONFIG = {
    "MIN_HOLD_MINUTES": EARLY_EXIT_MIN_HOLD_MINUTES,
    "OVERRIDE_MIN_HOLD_MINUTES": EARLY_EXIT_OVERRIDE_MIN_HOLD_MINUTES,
    "OVERRIDE_DISABLE_RUNNER_CLOSE": EARLY_EXIT_OVERRIDE_DISABLE_RUNNER_CLOSE,
    "REQUIRE_MA_ALIGNED_NORMAL": EARLY_EXIT_REQUIRE_MA_ALIGNED_NORMAL,
    "REQUIRE_MA_ALIGNED_OVERRIDE": EARLY_EXIT_REQUIRE_MA_ALIGNED_OVERRIDE,
    "REQUIRE_MACD_AGREE_TF_COUNT": EARLY_EXIT_REQUIRE_MACD_AGREE_TF_COUNT,
    "STRENGTH_REVERSAL_MIN_ABS": EARLY_EXIT_STRENGTH_REVERSAL_MIN_ABS,
    "STRENGTH_REVERSAL_MIN_RANK_DROP": EARLY_EXIT_STRENGTH_REVERSAL_MIN_RANK_DROP,
    "ALLOW_AT_LOSS": EARLY_EXIT_ALLOW_AT_LOSS,
    "TF_LIST_MA": EARLY_EXIT_TF_LIST_MA,
    "TF_LIST_MACD": EARLY_EXIT_TF_LIST_MACD,
    "REQUIRE_H4_CONFIRM": EARLY_EXIT_REQUIRE_H4_CONFIRM,
}

# ── Dominance / Override ──
DOMINANCE_RATIO_ENABLED = True
DOMINANCE_RATIO_THRESHOLD = 1.3
DOMINANCE_OVERRIDE_ENABLED = True
DOMINANCE_OVERRIDE_THRESHOLD = 1.8
CROSS_MAX_NET_PER_CCY = 2

# ── 篮子择单增强打分（T2, 2026-11-30） ──
# adjusted_score = WEIGHT_DOMINANCE×norm_dom
#                + WEIGHT_CONSISTENCY×pair_consistency
#                + WEIGHT_PURITY×dir_purity
# STRENGTH28 不可用 → 回退 adjusted_score = norm_dom（另两项权重归零，见 REVIEW §8 Q4）。
PAIR_SELECTION_ENABLED = True
WEIGHT_DOMINANCE = 0.50
WEIGHT_CONSISTENCY = 0.30
WEIGHT_PURITY = 0.20

# ── ML 进打分系统（2026-12-03）──
# ML 模型置信度（0..1，中性 0.5）作为 adjusted_score 的中性乘子并入排序分：
#   ml_mult = 1 + ML_SCORE_WEIGHT × (ml_confidence − 0.5) × 2   →   范围 [1−W, 1+W]
#   adjusted_score = (w_dom·norm_dom + w_cons·cons + w_pur·purity) × ml_mult
# 模型未训练/不可信/关闭 → ml_confidence=0.5 → ml_mult=1.0（零影响）。
# ML_SCORE_ENABLED=False（默认）→ 完全不调用模型，零行为变化。
# 注：模型训练/推理开关 ENABLE_ML_CONFIRMATION 位于 config.py（ml_confirmation 读 config）。
ML_SCORE_ENABLED = True
ML_SCORE_WEIGHT = 0.30

# ── Shared Resources ──
D_STRATEGY_GROUPS = STRATEGY_GROUPS
EXCLUDE_CURRENCIES_GLOBAL = []

# ==========================================
# ACCOUNT IDs — from config_oanda
# ==========================================
from config_oanda import api as OANDA_API
from config_oanda import (
    OANDA_ACCOUNT_ID_1 as OANDA_ACCOUNT_ID_PROFILE1,
    OANDA_ACCOUNT_ID_2 as OANDA_ACCOUNT_ID_PROFILE2,
    OANDA_ACCOUNT_ID_3 as OANDA_ACCOUNT_ID_PROFILE3,
    OANDA_ACCOUNT_ID_4 as OANDA_ACCOUNT_ID_PROFILE4,
)

# ==========================================
# Explicit merge keys — prevent wild-card dir() merge
# ==========================================
_GLOBAL_CONSTANT_KEYS: tuple[str, ...] = (
    "ALL_PAIRS", "YAHOO_TO_OANDA", "PIP_SIZE_BY_QUOTE",
    "YF_INTERVAL", "YF_PERIOD_FULL", "YF_PERIOD_RESAMPLE",
    "PERIODS_YEAR", "MC_BAND_PCT", "MC_MAX_AGE_HOURS", "SIMULATIONS", "CONFIDENCE",
    "ATR_PERIOD", "BASE_TP_PIPS", "MIN_SL_PIPS", "MIN_SL_PIPS_JPY",
    "DEBUG_MODE", "NO_COOLDOWN", "DEMO_LOT_SIZE", "LIVE_LOT_SIZE",
    "USE_MACD", "MACD_TF_PARAMS",
    "STRATEGY_GROUPS", "D_STRATEGY_GROUPS", "EXCLUDE_CURRENCIES_GLOBAL",
    "STRENGTH_PAIRS",
    "ENABLE_ATR_MINIMUM_FILTER", "ATR_MIN_PIPS", "ATR_MIN_RELATIVE_PCT",
    "ATR_MIN_FILTER_BYPASS_OVERRIDE", "ATR_REL_VOL_SHADOW", "ATR_REL_Z_FLOOR",
    "ATR_GATE_GRANULARITY", "ATR_REL_VOL_ENFORCE",
    "ENABLE_MIN_RR_GATE", "MIN_RR",
    "EARLY_EXIT_CONFIG",
    "EARLY_EXIT_MIN_HOLD_MINUTES", "EARLY_EXIT_OVERRIDE_MIN_HOLD_MINUTES",
    "EARLY_EXIT_OVERRIDE_DISABLE_RUNNER_CLOSE",
    "EARLY_EXIT_REQUIRE_MA_ALIGNED_NORMAL", "EARLY_EXIT_REQUIRE_MA_ALIGNED_OVERRIDE",
    "EARLY_EXIT_REQUIRE_MACD_AGREE_TF_COUNT", "EARLY_EXIT_STRENGTH_REVERSAL_MIN_ABS",
    "EARLY_EXIT_STRENGTH_REVERSAL_MIN_RANK_DROP", "EARLY_EXIT_ALLOW_AT_LOSS",
    "EARLY_EXIT_TF_LIST_MA", "EARLY_EXIT_TF_LIST_MACD", "EARLY_EXIT_REQUIRE_H4_CONFIRM",
    "DOMINANCE_RATIO_ENABLED", "DOMINANCE_RATIO_THRESHOLD",
    "DOMINANCE_OVERRIDE_ENABLED", "DOMINANCE_OVERRIDE_THRESHOLD",
    "CROSS_MAX_NET_PER_CCY",
    "MC_MAX_POSITIONS_NEUTRAL", "MC_MAX_POSITIONS_CONSOLIDATION",
    "MC_MAX_POSITIONS_AGGRESSIVE",
    "ENABLE_MC_CONFLICT_CHECK", "ENABLE_MC_CONFLICT_BLOCK",
    "MC_CONFLICT_PROB_THRESHOLD", "MC_CONFLICT_SEVERE_THRESHOLD",
    "MC_HISTORY_ENABLE", "MC_HISTORY_WINDOW_DAYS",
    "MC_HISTORY_PROB_DELTA_PCT", "MC_HISTORY_ENFORCE_BLOCK",
    "MIN_POSITION_HOLD_MIN", "MC_TOPUP_SPLIT_RATIOS", "MC_TOPUP_COOLDOWN_MIN",
    "PAIR_SELECTION_ENABLED",
    "WEIGHT_DOMINANCE", "WEIGHT_CONSISTENCY", "WEIGHT_PURITY",
    "ML_SCORE_ENABLED", "ML_SCORE_WEIGHT",
)

# ==========================================
# PROFILES — ALL 4 DEFINED
# ==========================================
PROFILE_CFG = {
    # profile1 — Account001 · JPY LIVE
    "profile1": {
        "LABEL": "PROFILE1",
        "ACCOUNT_NAME": "Account 001",
        "OANDA_ACCOUNT_ID": OANDA_ACCOUNT_ID_PROFILE1,
        "COOLDOWN_FILE": "cooldown_profile1.json",
        "RESULTS_DIR": "daily_results_profile1",
        "MODE": "LEVEL10",
        "BASE_MIN_EDGE": 0.50,
        "quote_ccy": "JPY",
        "max_entries": 2,
        "max_positions": 2,
        "lot_size_live": 1,
        "min_hold_minutes": 180,
        "min_hold_override_minutes": 10080,
        "rr_min": 1.2,
        "ENABLE_MIN_RR_GATE": False,
        "atr_min_pips": 6.0,
        "use_macd": True,
        "trade_jpy_only": True,
        "jpy_weighted_pass_threshold": 0.8,
        "jpy_weighted_strong_min_count": 2,
        "jpy_weighted_ccy_min_abs_score": 0.1,
        "cross_max_net_per_ccy": 2,
        "override_max_positions": 3,
        "MAX_OPEN_POSITIONS": 2,
        "MAX_OPEN_PER_RUN": 1,
        "TREND_FILTER_ENABLED": False,
        "WEEK_EMA100_FILTER_ENABLED": False,
        "TP_MULT": 2.0,
        "ATR_SL_MULT": 2.0,
        "ATR_TP_MULT": 2.5,
        "BE_TRIGGER_ATR_MULT": 2.5,
        "TRAIL_TRIGGER_ATR_MULT": 3.5,
        "TRAIL_ATR_MULT": 2.8,
        "MAX_HOLD_BARS": 24,
        "WEIGHT_STRENGTH": 0.35,
        "WEIGHT_RSI": 0.20,
        "WEIGHT_ADX": 0.15,
        "WEIGHT_XGB": 0.20,
        "WEIGHT_MC": 0.10,
        "MIN_CONVICTION_SCORE": 30.0,
        "MIN_SCORE_GAP": 0.10,
        "XGB_BULLISH_THRESHOLD": 0.52,
        "MC_BULLISH_THRESHOLD_PCT": 52.0,
        "MC_STRONG_THRESHOLD": 0.60,
        "REQUIRE_DIRECTION_CONSENSUS": True,
        "CONSENSUS_THRESHOLD": 2,
        "CONSENSUS_REQUIRED_VOTES": 2,
        "EMA_PERIOD_FAST": 20,
        "EMA_PERIOD_SLOW": 40,
        "TP_STRONG_MULT": 2.5,
        "USE_DYNAMIC_SL": 2,
        "DYNAMIC_SL_MULT": 1.5,
        "SL_USE_ZONE_HIERARCHY": True,
        "USE_TOP_PAIRS_ONLY": False,
        "TOP_PAIRS_COUNT": 4,
        "TOP_PAIRS_MIN_GAP": 0.25,
        "SKIP_MC": False,
    },

    # profile2 — Account002 · Standard
    "profile2": {
        "LABEL": "PROFILE2",
        "ACCOUNT_NAME": "Account 002",
        "OANDA_ACCOUNT_ID": OANDA_ACCOUNT_ID_PROFILE2,
        "COOLDOWN_FILE": "cooldown_profile2.json",
        "RESULTS_DIR": "daily_results_profile2",
        "MODE": "LEVEL10",
        "BASE_MIN_EDGE": 0.50,
        "WEIGHT_STRENGTH": 0.35,
        "WEIGHT_RSI": 0.20,
        "WEIGHT_ADX": 0.15,
        "WEIGHT_XGB": 0.20,
        "WEIGHT_MC": 0.10,
        "MIN_CONVICTION_SCORE": 30.0,
        "MIN_SCORE_GAP": 0.10,
        "MAX_OPEN_POSITIONS": 3,
        "MAX_OPEN_PER_RUN": 1,
        "XGB_BULLISH_THRESHOLD": 0.52,
        "MC_BULLISH_THRESHOLD_PCT": 52.0,
        "MC_STRONG_THRESHOLD": 0.60,
        "REQUIRE_DIRECTION_CONSENSUS": True,
        "CONSENSUS_THRESHOLD": 2,
        "CONSENSUS_REQUIRED_VOTES": 2,
        "TREND_FILTER_ENABLED": False,
        "WEEK_EMA100_FILTER_ENABLED": False,
        "EMA_PERIOD_FAST": 20,
        "EMA_PERIOD_SLOW": 40,
        "TP_MULT": 2.0,
        "TP_STRONG_MULT": 2.5,
        "ATR_SL_MULT": 2.0,
        "ATR_TP_MULT": 2.5,
        "USE_DYNAMIC_SL": 2,
        "DYNAMIC_SL_MULT": 1.5,
        "BE_TRIGGER_ATR_MULT": 2.5,
        "TRAIL_TRIGGER_ATR_MULT": 3.5,
        "TRAIL_ATR_MULT": 2.8,
        "MAX_HOLD_BARS": 24,
        "SL_USE_ZONE_HIERARCHY": True,
        "USE_TOP_PAIRS_ONLY": False,
        "TOP_PAIRS_COUNT": 4,
        "TOP_PAIRS_MIN_GAP": 0.25,
        "SKIP_MC": False,
    },

    # profile3 — Account003 · Conservative
    "profile3": {
        "LABEL": "PROFILE3",
        "ACCOUNT_NAME": "Account 003",
        "OANDA_ACCOUNT_ID": OANDA_ACCOUNT_ID_PROFILE3,
        "COOLDOWN_FILE": "cooldown_profile3.json",
        "RESULTS_DIR": "daily_results_profile3",
        "MODE": "LEVEL10",
        "BASE_MIN_EDGE": 0.50,
        "ENABLE_ATR_MINIMUM_FILTER": True,
        "ATR_MIN_PIPS": 6.0,
        "ATR_MIN_RELATIVE_PCT": 0.045,
        "ATR_MIN_FILTER_BYPASS_OVERRIDE": False,
        "ATR_REL_VOL_SHADOW": True,
        "ATR_REL_Z_FLOOR": -1.0,
        "ENABLE_MIN_RR_GATE": False,
        "WEIGHT_STRENGTH": 0.40,
        "WEIGHT_RSI": 0.15,
        "WEIGHT_ADX": 0.15,
        "WEIGHT_XGB": 0.20,
        "WEIGHT_MC": 0.10,
        "MIN_CONVICTION_SCORE": 20.0,
        "MIN_SCORE_GAP": 0.10,
        "MAX_OPEN_POSITIONS": 6,
        "MAX_OPEN_PER_RUN": 2,
        "XGB_BULLISH_THRESHOLD": 0.55,
        "MC_BULLISH_THRESHOLD_PCT": 55.0,
        "MC_STRONG_THRESHOLD": 0.55,
        "REQUIRE_DIRECTION_CONSENSUS": True,
        "CONSENSUS_THRESHOLD": 2,
        "CONSENSUS_REQUIRED_VOTES": 2,
        "TREND_FILTER_ENABLED": True,
        "WEEK_EMA100_FILTER_ENABLED": True,
        "EMA_PERIOD_FAST": 40,
        "EMA_PERIOD_SLOW": 80,
        "TP_MULT": 2.5,
        "TP_STRONG_MULT": 3.0,
        "ATR_SL_MULT": 2.5,
        "ATR_TP_MULT": 3.0,
        "USE_DYNAMIC_SL": 2,
        "DYNAMIC_SL_MULT": 1.5,
        "BE_TRIGGER_ATR_MULT": 1.5,
        "TRAIL_TRIGGER_ATR_MULT": 2.5,
        "TRAIL_ATR_MULT": 1.5,
        "MAX_HOLD_BARS": 12,
        "SL_USE_ZONE_HIERARCHY": True,
        "USE_TOP_PAIRS_ONLY": False,
        "TOP_PAIRS_COUNT": 4,
        "TOP_PAIRS_MIN_GAP": 0.25,
        "SKIP_MC": False,
        "SL_ZONE_TRAILING": True,
    },

    # profile4 — Account004 · DEMO Aggressive
    "profile4": {
        "LABEL": "PROFILE4",
        "ACCOUNT_NAME": "Account 004",
        "OANDA_ACCOUNT_ID": OANDA_ACCOUNT_ID_PROFILE4,
        "COOLDOWN_FILE": "cooldown_profile4.json",
        "RESULTS_DIR": "daily_results_profile4",
        "MODE": "LEVEL10",
        "BASE_MIN_EDGE": 0.50,
        "DEMO_LOT_SIZE": 5000,
        "WEIGHT_STRENGTH": 0.40,
        "WEIGHT_RSI": 0.15,
        "WEIGHT_ADX": 0.15,
        "WEIGHT_XGB": 0.20,
        "WEIGHT_MC": 0.10,
        "MIN_CONVICTION_SCORE": 15.0,
        "MIN_SCORE_GAP": 0.05,
        "MAX_OPEN_POSITIONS": 10,
        "MAX_OPEN_PER_RUN": 3,
        "XGB_BULLISH_THRESHOLD": 0.52,
        "MC_BULLISH_THRESHOLD_PCT": 52.0,
        "MC_STRONG_THRESHOLD": 0.55,
        "REQUIRE_DIRECTION_CONSENSUS": True,
        "CONSENSUS_THRESHOLD": 2,
        "CONSENSUS_REQUIRED_VOTES": 2,
        "TREND_FILTER_ENABLED": True,
        "WEEK_EMA100_FILTER_ENABLED": False,
        "EMA_PERIOD_FAST": 15,
        "EMA_PERIOD_SLOW": 30,
        "TP_MULT": 2.5,
        "TP_STRONG_MULT": 3.0,
        "ATR_SL_MULT": 2.5,
        "ATR_TP_MULT": 3.0,
        "USE_DYNAMIC_SL": 2,
        "DYNAMIC_SL_MULT": 1.5,
        "BE_TRIGGER_ATR_MULT": 1.5,
        "TRAIL_TRIGGER_ATR_MULT": 2.5,
        "TRAIL_ATR_MULT": 1.5,
        "MAX_HOLD_BARS": 12,
        "SL_USE_ZONE_HIERARCHY": True,
        "USE_TOP_PAIRS_ONLY": False,
        "TOP_PAIRS_COUNT": 4,
        "TOP_PAIRS_MIN_GAP": 0.25,
        "SKIP_MC": False,
    },
}

# ==========================================
# load_profile() — ENTRY POINT
# ==========================================
def load_profile(profile_name: str) -> dict:
    import copy
    base_dir = Path(__file__).resolve().parent

    # ✅ Robust fallback — never KeyError
    template = PROFILE_CFG.get(profile_name)
    if template is None:
        for fb in ["profile2", "profile1", "profile3", "profile4"]:
            if fb in PROFILE_CFG:
                template = PROFILE_CFG[fb]
                print(f"[CONFIG] WARN: '{profile_name}' not found → fallback to '{fb}'")
                break
        else:
            raise RuntimeError(f"No valid profile — requested: {profile_name}")

    final: dict[str, Any] = copy.deepcopy(template)

    # Merge global constants
    for key in _GLOBAL_CONSTANT_KEYS:
        if key not in final and key in globals():
            final[key] = globals()[key]

    # Attach shared resources
    final["INSTRUMENT_OVERRIDES"] = D_STRATEGY_GROUPS
    final["EXCLUDE_CURRENCIES"] = list(EXCLUDE_CURRENCIES_GLOBAL)
    final["OANDA_API"] = OANDA_API
    final["BASE_DIR"] = base_dir
    final["PROFILE_NAME"] = profile_name
    final["COOLDOWN_FILE_PATH"] = base_dir / final.get("COOLDOWN_FILE", f"cooldown_{profile_name}.json")
    final["RESULTS_DIR_PATH"] = base_dir / final.get("RESULTS_DIR", f"daily_results_{profile_name}")
    return final

def cfg(P: dict, key: str, default: Any = None) -> Any:
    return P.get(key, default) if P else default