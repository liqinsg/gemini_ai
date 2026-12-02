# Regime Label Specification (P0-1)
**Branch**: `feature/mc-algo-realign` | **Status**: LOCKED v0.2 | **Date**: 2026-12-03

All numeric thresholds are **proposals** to be tuned in P0-3 against the real label distribution. Decisions 1–8 are locked (see §8). P0-1 sign-off is recorded in `response_to_regime_label_spec.md`.

---

## 1. Scope and Conventions

### 1.1 Granularity & Cadence
- **Bar timeframe**: daily bars (UTC, aligned to session close) — matches MC snapshot cadence
- **Label horizon H**: **5 trading days forward window** — matches V3's existing MC forecast cycle
- **Label unit**: one label per currency pair per timestamp → consumed via group majority vote at runtime (`_get_group_mc_regime`)
- **Consumption rule**: per-pair predictions are aggregated per group using **majority vote** (`_get_group_mc_regime`). On an equal count, the shipped implementation returns the regime **first encountered in `group_pairs` iteration order** (Counter insertion order — `counts.most_common(1)[0]`). This behavior is replicated exactly in evaluation metrics. *(Note: this is insertion order, NOT lexicographic order.)*
- **Regime source baseline**: the fallback regime is fetched from the **MC snapshot** via `get_mc_data()`. `mc_data.yml` contains simulation parameters only — no regime values.

### 1.2 Enum Set (3 values — matches codebase)
| Enum | Internal Policy | Meaning |
|------|----------------|---------|
| `STRONG_MOMENTUM` | `aggressive` | Sustained directional movement — relaxed CHF MA-consensus; higher position ceiling |
| `CONSOLIDATION` | `cautious` | Range-bound/choppy — entry filters active, lower ceiling, wider stops |
| `NEUTRAL` | `normal` | Transitional or no clear character — baseline rules apply |

> **Note on 4th state**: the raw MC engine produces `OVERBOUGHT`/`OVERSOLD` states that are currently collapsed into `NEUTRAL`. Promoting these to a 4th enum (`REVERSION_RISK`) is tracked as a **separate enhancement** — not in scope for v0.2/v1.0. Adding it requires changes to `_clean_mc_regime`, `_regime_policy`, position-ceiling constants, and scheduler policy logic.

### 1.3 Strict Time Separation
- **Features at time t**: only data with timestamp ≤ t
- **Label at time t**: forward window (t, t+H] — strictly future relative to t
- **Baseline scale factors**: trailing statistics known at t only — never full-sample distributions (leakage prevention)

---

## 2. Forward-Window Measurements (H = 5 Trading Days)

All metrics computed per pair, at timestamp t, over window (t, t+H]:

| Symbol | Formula (over forward window only) | Meaning |
|--------|------------------------------------|---------|
| **D** | `abs(C[t+H] - C[t]) / ATR_d(t)` | Net displacement in daily-ATR units |
| **ER** | `abs(C[t+H] - C[t]) / sum(|ΔC_i|)` | Efficiency ratio: 1.0 = straight trend, →0 = sideways chop |
| **R** | `(max(High) - min(Low)) / ATR_d(t)` | Total price range covered |
| **RV_percentile** | Percentile rank of forward realized volatility vs trailing 250-trading-day distribution | Relative volatility level — ranked against trailing only, never full-sample |

**Trailing references (known at t):**
- `ATR_d(t)` = ATR(14) on completed daily bars up to t
- `RV_hist(t)` = empirical distribution of 5-day realized volatility over prior 250 trading days

---

## 3. Labeling Rules (Fixed Precedence — First Match Wins)

| Priority | Regime | Condition (proposed thresholds — tune in P0-3) |
|----------|--------|------------------------------------------------|
| 1 | **STRONG_MOMENTUM** | `ER >= 0.35 AND D >= 1.0` — sustained directional move |
| 2 | **CONSOLIDATION** | `RV_percentile <= 30 AND D <= 0.5 AND R <= 1.0` — quiet range-bound conditions |
| 3 | **NEUTRAL** | Everything else — transitional, mixed, or ambiguous |

**Rationale:**
- Momentum takes precedence: a clear directional move is tradable regardless of accompanying volatility
- Consolidation requires **low volatility AND small move AND contained range** — strict triple condition avoids mislabeling noisy sideways
- NEUTRAL is the residual — monitored cap at ≤40% distribution share; revisit thresholds if exceeded

---

## 4. Persistence Filter & Overlap Handling

### 4.1 Label-Level Smoothing
- A raw label is only confirmed if **≥ 2 consecutive daily timestamps** produce the same result
- Single-island labels get reassigned to the longer-running neighbor, or NEUTRAL on ties
- **Inference mirroring**: at prediction time, apply identical 2-dwell hysteresis — the model should not predict labels the consumption layer cannot stably hold

### 4.2 Forward-Window Overlap Handling (Critical — H=5 Daily = 80% Overlap)
- **Training**: walk-forward CV with **purge/embargo gap = H = 5 trading days** between folds — no information leakage across time
- **Evaluation reports TWO sampling schemes**:
  - **Daily sampling**: every timestamp (standard — but note inflated persistence baseline)
  - **Stride-H sampling**: one independent window every H days only — reports true out-of-sample performance with no overlap
- **Baseline annotation**: explicitly note that "next = current regime" persistence accuracy is inflated by ~80% window overlap in daily sampling

---

## 5. Data Handling Rules

### 5.1 Unlabelable Rows
- Drop final H rows per pair — incomplete forward window
- Drop first 250 trading days — insufficient `RV_hist` baseline
- Forward-window crosses weekend/holiday gap: extend forward to cover H **trading** days; `label_valid=False` if gap > 1 missing bar in window

### 5.2 Event Windows
- Major news/event calendar: boolean flag `event_in_window` attached to label — **do not drop rows**
- Evaluation reports metrics **with and without flagged windows** — decide on exclusion after measuring actual impact

---

## 6. Label Quality & Evaluation Metrics

### 6.1 Distribution Sanity Checks (P0-3 Gate)
| Check | Target | Action on Failure |
|-------|--------|-------------------|
| NEUTRAL share | ≤ 40% | Tighten CONSOLIDATION thresholds |
| Minimum class share | ≥ 8% | Adjust thresholds or resample minority class |
| Self-transition rate (**stride-H only**) | 65–85% | Adjust persistence filter or thresholds |
| Implausible jumps | None (e.g., CONSOLIDATION → STRONG_MOMENTUM > 5%) | Review labeling logic |
| Threshold sensitivity | ≤ 15% label change per ±20% threshold shift | Stabilize or soften sensitive thresholds |

> **Sampling note**: the 65–85% self-transition target is defined **only** for stride-H sampling. Under daily sampling the rate will be higher (~85%+) purely because of the ~80% window overlap — this is expected, not a failure.

### 6.2 Dual-Level Evaluation — Per Pair vs Consumption Group
All classification and trading metrics are reported at **two levels**:

| Level | Method | Why It Matters |
|-------|--------|----------------|
| **Per-pair** | Direct model output | Raw signal quality — where the model learns |
| **Group-vote** | Majority vote per trading group (`_get_group_mc_regime`) | **This is what actually reaches V3's decision layer** — a per-pair accuracy gain that doesn't flip the group vote changes nothing |

### 6.3 Baselines to Beat
| Baseline | Definition | Purpose |
|----------|------------|---------|
| **Persistence** | Next regime = current regime (daily sampling + stride-H reported separately) | The "do nothing" floor — V3's regime is naturally sticky |
| **MC snapshot** | Existing `get_mc_data()` values aligned to same timestamps | The production baseline — **this is what we must improve or match** |

### 6.4 Leakage Protection — Mandatory Unit Tests
- [ ] **Feature/target separation**: recompute features at truncated timestamp t — must match full-dataset computation at t exactly
- [ ] **No forward leakage**: forward-window statistics must be invariant to feature-set expansion
- [ ] **RV_hist prefix invariance**: `RV_hist` at t is invariant to data after t — recompute at cutoff t; ranks at t must match whether or not post-t rows exist in the dataset

---

## 7. Cost Matrix — Derived from Actual Decision Impact

### 7.1 Regime → Actual Policy Impact (from code audit)

| Regime | Entry Filtering | Position Ceiling | Stop-Loss |
|--------|----------------|------------------|-----------|
| **STRONG_MOMENTUM** | MC-gate: none — all signals pass. **CHF pair extra**: MA-alignment requirement relaxed 1.8→1.4 | ↑ Higher — full position allowed | Baseline ×1.0 |
| **CONSOLIDATION** | Override signals DISABLED; strength ≥ 0.30 required | ↓ Lower — reduced max exposure | Wider ×1.2 |
| **NEUTRAL** | Baseline filtering | Baseline ceiling | Baseline ×1.0 |

**Key asymmetry**: only CONSOLIDATION actively blocks entries. STRONG_MOMENTUM removes restrictions — it does not add new ones (its only entry-side effect is the narrow CHF MA-consensus relaxation).

### 7.2 Cost Matrix — Weighted by Decision Impact, Not Frequency

> Principle: cost weight ≈ expected loss when the **actual triggered policy** differs from the optimal one. Derived from how often each regime change materially alters downstream behavior.

| True ↓ / Predicted → | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|----------------------|-----------------|---------|---------------|
| **STRONG_MOMENTUM** | 0 — correct policy | **1** — tighter ceiling; no filter damage | **3** — missed opportunity cost + tighter ceiling |
| **NEUTRAL** | **2** — overly permissive ceiling; no entry filter change | 0 — correct policy | **2** — tighter ceiling + unnecessary filter |
| **CONSOLIDATION** | **4** — ⚠️ WORST: unblocked override signals + too-large positions + stops too tight → whipsaw losses | **2** — missing filter; ceiling too loose; stops too tight | 0 — correct policy |

**Reading the asymmetry**: predicting STRONG_MOMENTUM in a true CONSOLIDATION market carries the highest cost — the strategy opens more trades, at larger size, with insufficient protection. The reverse error (missing a real trend) costs capital efficiency but preserves capital.

---

## 8. Open Decisions — v0.2 Lock Checklist

| # | Item | Proposal | Status |
|---|------|----------|--------|
| 1 | Granularity | Per pair → group majority vote; tie = first-encountered in pair order | ✅ ACCEPTED |
| 2 | Horizon H | 5 trading days forward window; daily bars | ✅ ACCEPTED |
| 3 | Enum set | 3 enums only; REVERSION_RISK filed separately | ✅ ACCEPTED |
| 4 | Event windows | Flag only; report with/without | ✅ ACCEPTED |
| 5 | Cost matrix | Impact-weighted per §7.2 above | ⏳ Pending P0-3 empirical validation |
| 6 | Persistence filter | Min 2 consecutive daily labels; mirror at inference | ✅ ACCEPTED |
| 7 | Dual sampling | Daily + stride-H independent windows reported separately | ✅ ACCEPTED |
| 8 | Dual-level metrics | Per-pair + group-vote (replicate shipped tie) | ✅ ACCEPTED |

---

## 9. Acceptance Criteria for Locking This Spec

- [ ] All Decisions 1–8 signed off above
- [ ] P0-3 label distribution report within sanity ranges (§6.1) or thresholds revised
- [ ] Leakage unit tests passing (§6.4)
- [ ] 50-sample stratified spot-check — ≥80% agreement; systematic discrepancies documented
- [ ] MC snapshot alignment report — confusion matrix vs existing regimes; major disagreement explained
- [ ] Persistence baseline reported for **both sampling schemes** — expectations set accordingly
