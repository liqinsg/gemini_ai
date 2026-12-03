# AI/ML Enhanced Trading Agent — Revised Outline (Incorporating TRAE/Claude Review)
**Last Updated**: 2026-12-02 | **Status**: Revised — addresses all critical feedback

---

## 📑 Table of Contents
1. [Executive Summary & Key Changes](#1-executive-summary--key-changes)
2. [Project Overview](#2-project-overview)
3. [Core Architecture Design](#3-core-architecture-design)
4. [Phase 0 — Label Definition & Data Engineering](#4-phase-0--label-definition--data-engineering)
5. [Phase 1 — Baseline Model Development & Backtest Validation](#5-phase-1--baseline-model-development--backtest-validation)
6. [Risk & Mitigation](#6-risk--mitigation)
7. [Discussion Points & Next Steps](#7-discussion-points--next-steps)

---

## 1. Executive Summary & Key Changes

This revision directly addresses **all 4 highest-priority gaps** and the important refinements raised. Key structural changes:

| # | Feedback | Resolution |
|---|----------|------------|
| ✅ | Classification metrics ≠ trading performance | **Phase 1 now includes mandatory V3 strategy replay backtest** — compare PnL, drawdown, trade count between ML-predicted vs static `mc_data.yml` regimes |
| ✅ | Incomplete leakage protection | Explicit **purge/embargo gap ≥ label horizon** in walk-forward splits; features strictly from past only documented + unit tested |
| ✅ | Weak baselines | **Persistence baseline** ("current regime continues") replaces random-guess benchmark; balanced accuracy/macro-F1 as primary metrics instead of raw accuracy |
| ✅ | Ambiguous label taxonomy | **Two-axis model**: Trend Strength × Volatility Level → mapped to 4 enums with precedence rules; NEUTRAL defined explicitly not as remainder |
| ✅ | Stale split dates & thin data | Train ≤2024, Val=2025, **Test=2026 holdout**; target **5+ years** historical; multiple walk-forward folds |
| ✅ | Per-pair vs global regime | Align with `mc_data.yml` structure — **confirm current structure before modeling** |
| ✅ | Macro features deferred | V0 = **price + currency strength only**; macro added as ablation study in later iteration |
| ✅ | Confidence calibration | Platt/isotonic calibration on val set; threshold selection via asymmetric cost matrix |
| ✅ | Regime flapping | Minimum dwell time + hysteresis at inference, matching labeling min-duration rule |
| ✅ | Train/serve parity | Single feature computation code path; closed-candle-only guarantee documented + enforced |
| ✅ | Interface & logging improvements | Structured status; source provenance logged per run; explicit conservative bias definition |

---

## 2. Project Overview

### 2.1 Vision
Enhance the existing V3 trading system with **real-time market regime prediction** — without rewriting the proven rule-based strategy. Replace static `mc_data.yml` values with ML predictions, while keeping the static file as a trusted fallback.

### 2.2 Core Principles (Refined)
- ✅ **No disruption**: Strategy logic unchanged — only the *source* of `mc_regime` values differs
- ✅ **Fallback-first**: Static `mc_data.yml` demoted to **primary fallback**, always available
- ✅ **Business-aligned validation**: Classification performance is table stakes — **strategy backtest improvement is the gate**
- ✅ **Leakage-proof by design**: Time-only splits, purge gaps, strict feature/target separation, train/serve parity
- ✅ **Conservative bias**: False-consolidation > false-momentum — explicit in cost matrix

### 2.3 What Changes — What Doesn't
| Component | Change? | Details |
|-----------|---------|---------|
| `scheduled_runner.py` | ✅ Minor | Call predictor; log prediction + confidence + **source provenance**; fallback logic |
| `custom_strategy_v3.py` | ❌ None | Zero changes — consumes identical `mc_regime` enum |
| `mc_data.yml` | ✅ Demoted to fallback | Still used when ML unavailable/low confidence; default during shadow mode |
| Feature computation | ✅ Unified path | `features.py` — identical code for history & live; closed candles only |
| Backtest engine | ✅ Added Phase 1 deliverable | Replay V3 with ML-predicted regimes vs static yml → PnL/drawdown comparison |

---

## 3. Core Architecture Design

### 3.1 Data Flow — Unified Interface
```
┌─────────────────────┐
│  FeatureSource      │  ← single code path for history + live
│  (closed-candle only)│
└─────────┬───────────┘
          │ features (price + ccy strength; macro later)
          ▼
┌────────────────────────────────────┐
│ scheduled_runner.py                 │
│  ├── MarketRegimePredictor (ML)     │──→ {regime, confidence, status, as_of}
│  └── mc_data.yml (FALLBACK)         │──→ static_regime
│       ↓ active source configurable │
│  ├── LOG: timestamp │ source │ regime │ confidence │ decision
│  └── FALLBACK RULES:                │
│       • ML status ≠ ok → use static │
│       • confidence < threshold → static
│       • features incomplete → static
│       • model unhealthy → static   │
└──────────────┬─────────────────────┘
               │ mc_regime (enum, identical interface)
               ▼
    custom_strategy_v3.py  —  UNCHANGED
```

### 3.2 Return Interface — Structured Result
```python
@dataclass(frozen=True)
class RegimeResult:
    mc_regime: str                  # the enum value, or None on error
    confidence: float               # calibrated 0.0–1.0
    status: Literal["ok", "low_confidence", "incomplete_features", "error"]
    as_of_utc: datetime             # prediction timestamp
    missing_features: list[str]     # for status=incomplete_features
    source: Literal["ml", "static"] # provenance — critical for logging
```

---

## 4. Phase 0 — Label Definition & Data Engineering
**Gate**: Label specification signed off before timeline estimation | **Status**: Discussion item — draft to follow

### 4.1 Objectives
- Lock unambiguous two-axis regime taxonomy
- Define labeling rules with no look-forward
- Build clean dataset with proper time indexing
- Establish baseline benchmarks

### 4.2 📌 Label Taxonomy — Two-Axis Model
> **This is the single most important discussion item.** Proposal: model two independent dimensions, then map to four enums:

| Axis | Levels | Meaning |
|------|--------|---------|
| **Trend Strength** | Strong / Weak | Sustained directional movement over horizon T |
| **Volatility Level** | High / Normal | Realized volatility vs percentile threshold over horizon T |

**Mapping to mc_regime enum — with precedence rules:**

| Trend | Volatility | Result | Notes |
|-------|------------|--------|-------|
| Strong | Normal | **STRONG_MOMENTUM** | Clear trend, normal volatility |
| Weak | Low | **CONSOLIDATION** | Range-bound, quiet market |
| Weak | Normal | **NEUTRAL** | No strong signal — explicitly defined, NOT "everything else" |
| Any | High | **HIGH_VOLATILITY** | **Precedence override** — volatility spike overrides trend classification |

**NEUTRAL definition — explicit conditions only:**
- Trend strength below "strong" threshold
- Volatility within normal band (neither high nor low)
- NOT assigned when data missing / unclear — those flag as `inconclusive` and fall back to static

**Labeling Parameters — Open for TRAE input:**
- Prediction horizon: ☐ 12h / ☐ 24h / ☐ 48h — match how V3 naturally updates parameters
- Minimum regime duration: ____ consecutive bars before labeling
- Purge/embargo gap: ≥ prediction horizon — **enforced in all CV folds**
- Features window: strictly **[T - lookback, T]** only; label window: **(T, T + horizon]** — **no overlap, no leakage** → documented + unit tested

### 4.3 Deliverables
| # | Deliverable | Purpose |
|---|-------------|---------|
| P0-1 | `regime_label_spec.md` | Complete: two-axis definitions, thresholds, horizon, precedence, exclusion rules |
| P0-2 | `features.py` | Unified feature builder — historical & live identical path; closed candles only |
| P0-3 | `build_dataset.py` | Pull 5+ years data; align timestamps; generate labels; train/val/test splits with purge gaps |
| P0-4 | Dataset report | Time range, pair structure (global vs per-pair), class distribution, persistence baseline scores |
| P0-5 | Leakage validation | Unit tests: no future data in features; label/feature windows non-overlapping |

### 4.4 Timeline Note
**Original 2–3 days estimate optimistic given open label spec.** Phase 0 timeline will be sized *after* `regime_label_spec.md` is finalized and signed off.

---

## 5. Phase 1 — Baseline Model Development & Backtest Validation

### 5.1 Objectives
- Train interpretable baseline beating **both** random and persistence benchmarks
- Validate via **strategy replay** — ML regimes must demonstrate at minimum parity (ideally improvement) vs static yml on key performance metrics
- Package model + predictor class + calibration + hysteresis
- Establish all monitoring hooks

### 5.2 Baselines — Now Meaningful
| Baseline | Definition | Why Required |
|----------|------------|--------------|
| **Persistence** | Next regime = current regime | Regimes are sticky — this beats naive guess by a wide margin; your model MUST beat this |
| **Heuristic rule** | Simple thresholds on ATR/trend | Checks ML actually adds signal beyond obvious rules |
| **Static mc_data.yml** | Current production values | The real benchmark — final acceptance is vs THIS, not accuracy metrics |

**Primary Metrics — Classification:**
- **Balanced Accuracy** / Macro-F1 (handles class imbalance; NEUTRAL likely majority)
- Per-class Precision/Recall/F1 — especially:
  - ⚠️ False STRONG_MOMENTUM → most costly → penalize heavily in cost matrix
  - Missed STRONG_MOMENTUM → opportunity cost → lower weight
  - HIGH_VOLATILITY misclassification → symmetric concern

**Primary Metric — Trading Performance (THE GATE):**
> ML-predicted regimes backtested through V3 strategy vs static `mc_data.yml` regimes — **identical period, identical parameters, only regime source differs**

| Metric | Acceptance Threshold |
|--------|----------------------|
| Net PnL | ≥ 95% of static or better |
| Sharpe Ratio | ≥ static value |
| Max Drawdown | ≤ static value OR improved |
| Trade Count | Within ±15% (not just fewer trades) |
| Win Rate / Profit Factor | No material degradation |

*If ML regimes produce worse drawdown or inferior risk-adjusted return → model rejected regardless of F1 score*

### 5.3 Model & Training Design
- **Algorithm**: LightGBM (multi-class objective) — interpretable, fast, feature importance
- **Cross-validation**: Walk-forward with **purge/embargo gap = prediction horizon** between folds
- **Train/Val/Test**: Train ≤ 2024, Val = 2025, **Final Holdout = 2026 — NEVER touched during training/tuning**
- **Sample weight**: Inverse class frequency + **asymmetric cost matrix** — false STRONG_MOMENTUM carries higher loss weight
- **Confidence calibration**: Platt scaling fit on validation fold predictions — NOT on train/test
- **Decision threshold**: Per-class thresholds from cost matrix — NOT uniform 0.5
- **Regime stability — Hysteresis**: Minimum dwell time N hours at inference; require consecutive votes to flip — matches labeling minimum-duration rule

### 5.4 Deliverables
| # | Deliverable | Purpose |
|---|-------------|---------|
| P1-1 | Training pipeline + walk-forward CV harness | Reproducible training with proper leakage protection |
| P1-2 | Model artifact + calibration + hysteresis params | Full inference bundle |
| P1-3 | `MarketRegimePredictor` class | Structured `RegimeResult` output; fallback/status handling; dwell-time logic |
| P1-4 | Classification report | Balanced accuracy, macro-F1, per-class metrics vs persistence/heuristic baselines |
| P1-5 | ⭐ **V3 Strategy Replay Report** | PnL, drawdown, Sharpe, trade count comparison — ML vs static yml regimes on identical test period |
| P1-6 | Model card | Training dates, feature list, performance, known edge cases, fallback triggers |
| P1-7 | Unit + integration tests | Feature parity, leakage protection, interface contract, fallback paths |

### 5.5 Acceptance Gate
> ✅ **Beats persistence baseline on balanced accuracy AND**
> ✅ **Strategy replay shows no degradation in Sharpe/drawdown AND ≥ 95% baseline PnL**
> ⛔ Else — iterate labeling/features/model architecture; do NOT proceed to Phase 2 shadow mode

---

## 6. Risk & Mitigation

| Risk | Severity | Mitigation Strategy |
|------|----------|---------------------|
| Label ambiguity → noisy model | High | Two-axis explicit definition; precedence rules documented; manual spot-check batch |
| Look-forward leakage → inflated scores | Critical | Purge gap ≥ horizon; feature/label windows strictly separated; unit tests verify no overlap |
| Model "improves" classification → hurts trading | Critical | **Strategy replay is the final gate** — no exceptions; shadow mode always parallel-logs both sources |
| Macro data misalignment/lag | Medium | **Excluded from v0 entirely**; added later only if ablation proves measurable lift; price+ccy strength first |
| Confidence overoptimistic → wrong decisions | Medium | Platt calibration on val only; per-class thresholds from cost matrix; low-confidence→static fallback |
| Predictions flapping → erratic behavior | Medium | Minimum dwell time; hysteresis; require consecutive confirmation before regime change |
| Train-live feature mismatch | Critical | Single `features.py` path; closed-candle-only guarantee; feature health check on live inference |
| NEUTRAL majority → dummy high accuracy | Medium | Balanced accuracy + macro-F1 primary; persistence baseline minimum bar; confusion matrix inspected |
| "Conservative bias" undefined → inconsistent decisions | Medium | Explicit cost matrix: false STRONG_MOMENTUM > missed opportunity → threshold higher for entering momentum regimes |

---

## 7. Discussion Points & Next Steps

### 🤝 Immediate Discussion Items — TRAE Input Requested
- [ ] **`regime_label_spec.md`**: I'd welcome your draft with concrete threshold options — that's the natural starting point
- [ ] **Prediction horizon**: What's the natural refresh cycle for V3's mc_regime usage today? 24h default OK or shorter/longer needed?
- [ ] **Per-pair vs global**: How is `mc_data.yml` structured today — one global regime, one per group, or one per pair? Model structure needs to match
- [ ] **Cost matrix weights**: What's the acceptable trade-off — how many valid opportunities are we willing to miss to avoid one false momentum signal?
- [ ] **Minimum data history**: 5+ years feasible from your data store? If not, what's the practical limit — adjust expectations accordingly

### 🚀 Proposed Next Step
> **Finalize the label specification first.** Everything else depends on it. Once `regime_label_spec.md` is agreed and signed off, we can estimate Phase 0–1 timelines with confidence and begin feature pipeline development.

This revision incorporates every point raised — the core addition being **the strategy replay backtest as Phase 1's acceptance gate**, which directly answers: *"Does this model actually help, or just look good on a classification report?"* — the only question that ultimately matters.
