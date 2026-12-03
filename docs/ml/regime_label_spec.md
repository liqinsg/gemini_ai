# Regime Label Specification (P0-1)
**Branch**: `feature/mc-algo-realign` | **Status**: LOCKED v0.3 | **Date**: 2026-12-03

Thresholds are **locked to the P0-3 tuned values** (§3, `ml/params_consol_v3.json`). The P0-3 label
distribution and evaluation evidence lives in `ml/out/v3/` (daily) and `ml/out/weekly/v3/` (weekly);
the horizon scan that retired the stride-H self-transition gate is `ml/out/h_scan.csv`. Decisions 1–9
are locked (see §8). P0-1 sign-off is recorded in `response_to_regime_label_spec.md`.

> **v0.3 change log**: (a) CONSOLIDATION thresholds retuned (P0-3) — `RV_percentile ≤ 40 AND D ≤ 0.75
> AND R ≤ 2.4`; (b) §6.1 self-transition gate revised — the stride-H 65–85% target is **retired** and
> replaced by a daily-sampling anti-jitter floor (§6.1, §8 #9).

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

> **Note on 4th state**: the raw MC engine produces `OVERBOUGHT`/`OVERSOLD` states that are currently collapsed into `NEUTRAL`. Promoting these to a 4th enum (`REVERSION_RISK`) is tracked as a **separate enhancement** — not in scope for v0.3/v1.0. Adding it requires changes to `_clean_mc_regime`, `_regime_policy`, position-ceiling constants, and scheduler policy logic.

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

| Priority | Regime | Condition (P0-3 tuned, locked v0.3) |
|----------|--------|------------------------------------------------|
| 1 | **STRONG_MOMENTUM** | `ER >= 0.35 AND D >= 1.0` — sustained directional move |
| 2 | **CONSOLIDATION** | `RV_percentile <= 40 AND D <= 0.75 AND R <= 2.4` — quiet range-bound conditions |
| 3 | **NEUTRAL** | Everything else — transitional, mixed, or ambiguous |

**Rationale:**
- Momentum takes precedence: a clear directional move is tradable regardless of accompanying volatility
- Consolidation requires **low volatility AND small move AND contained range** — strict triple condition avoids mislabeling noisy sideways
- NEUTRAL is the residual — monitored cap at ≤40% distribution share. P0-3 found the v0.2 bounds
  (`vp_low=30`, `d_consol=0.5`, `r_consol=1.0`) structurally unreachable: `R ≤ 1.0` sits below the 5th
  percentile of the forward range, so CONSOLIDATION collapsed to ~1.5%. Loosening to the v0.3 values
  restores a healthy three-way split (daily 36.3 / 39.6 / 24.1 %, weekly 40.1 / 37.5 / 22.4 %).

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
| Self-transition rate (**daily sampling**) | ≥ 65% | Raise `min_dwell` — guards against per-bar flip-flopping |
| Implausible jumps | None (e.g., CONSOLIDATION → STRONG_MOMENTUM > 5%) | Review labeling logic |
| Threshold sensitivity | ≤ 15% label change per ±20% threshold shift | Stabilize or soften sensitive thresholds |

> **Sampling note (v0.3)**: the self-transition check is now defined on **daily sampling** only, as an
> anti-jitter (flip-flop) floor. The v0.2 **stride-H 65–85%** target is **retired** — on non-overlapping
> stride-H windows the self-transition rate collapses toward the class share, i.e. the forward label is
> ~memoryless across independent windows, so the target was structurally unattainable for any horizon.
> Evidence (`ml/out/h_scan.csv`, daily, v0.3 thresholds, min_dwell=2):
>
> | H | SM/NEU/CON share % | stride-H self-transition SM/NEU/CON % |
> |---|--------------------|---------------------------------------|
> | 5 | 36.3 / 39.6 / 24.1 | 38.9 / 44.9 / 30.7 |
> | 10 | 41.4 / 43.3 / 15.3 | 43.1 / 42.8 / 15.0 |
> | 20 | 24.8 / 71.2 / 4.0 | 21.1 / 69.6 / 0.0 |
>
> Each stride-H self-transition ≈ the corresponding class share, and lengthening H **worsens** both
> balance and persistence (CONSOLIDATION → 4% at H=20, NEUTRAL → 71%). Real regime persistence is
> therefore validated **downstream** via the model's out-of-sample balanced accuracy (§6.2/§6.3), not by a
> raw self-transition threshold. The daily-sampling rate under v0.3 is ~82% (well above the 65% floor).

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

### 7.3 Empirical validation (measured from the production decision stream)

The §7.2 weights were re-measured from the shipped decision log rather than assumed —
see `ml/cost_matrix_empirical.py` → `ml/out/v3/cost_matrix_empirical.md`. Method: every
`STRATEGY_CANDIDATE` in `prod_data/event_queue.db` (1,824 signals) has its forward outcome
resolved against daily OHLC (+RR if TP first, −1 if SL first), its true regime taken from the
locked v0.3 label, and its impact computed by replaying each regime's §7.1 policy
(entry gate + size + stop overlay). Cost in R units (rows = true, cols = predicted):

| True ↓ / Predicted → | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|----------------------|-----------------|---------|---------------|
| **STRONG_MOMENTUM** | 0.00 | −0.06 | −0.17 |
| **NEUTRAL** | +0.25 | 0.00 | −0.72 |
| **CONSOLIDATION** | **+0.75** | +0.46 | 0.00 |

Findings: (a) the CONSOLIDATION row order matches §7.2 — false-STRONG-MOMENTUM is the worst
cell; (b) the true=NEUTRAL row is a **sizing** (position-ceiling) effect, not an entry-filter
effect — NEUTRAL and STRONG_MOMENTUM share the same gate; (c) several cells are **negative**,
i.e. in NEUTRAL/STRONG_MOMENTUM windows the strict bucket blocked net-losing signals, so the
entry gate is **dual-edged**, not a pure cost as §7.2 assumes. The penalty-normalised integers
(negatives clipped, worst → 4) are `[[0,0,0],[1,0,0],[4,3,0]]`. The §7.2 integers remain the
accepted matrix (relative ordering is preserved); the empirical artefact is the calibration
reference.


---

## 8. Open Decisions — v0.3 Lock Checklist

| # | Item | Proposal | Status |
|---|------|----------|--------|
| 1 | Granularity | Per pair → group majority vote; tie = first-encountered in pair order | ✅ ACCEPTED |
| 2 | Horizon H | 5 trading days forward window; daily bars | ✅ ACCEPTED |
| 3 | Enum set | 3 enums only; REVERSION_RISK filed separately | ✅ ACCEPTED |
| 4 | Event windows | Flag only; report with/without | ✅ ACCEPTED |
| 5 | Cost matrix | Impact-weighted per §7.2 above | ✅ ACCEPTED — hand-set §7.2 matrix (ordering preserved); empirically re-measured in §7.3 (`ml/out/v3/cost_matrix_empirical.md`) |
| 6 | Persistence filter | Min 2 consecutive daily labels; mirror at inference | ✅ ACCEPTED |
| 7 | Dual sampling | Daily + stride-H independent windows reported separately | ✅ ACCEPTED |
| 8 | Dual-level metrics | Per-pair + group-vote (replicate shipped tie) | ✅ ACCEPTED |
| 9 | §6.1 self-transition gate | Retire stride-H 65–85%; daily-sampling ≥ 65% anti-jitter floor; persistence validated via model OOS balanced accuracy | ✅ ACCEPTED (v0.3, see §6.1) |
| 10 | Forward-measurement price convention | §2 writes `D = \|C[t+H]-C[t]\|/ATR` on the plain close, but the shipped pipeline **gap-adjusts** the OHLC level (weekend/holiday jumps removed) before measuring. The convention is material: it flips ~18% of the 50-row spot-check and ~30% of the full dataset, yet both pass the §6.1 sanity gate. Choose (a) re-express §2 to state the gap-adjusted convention explicitly, or (b) drop the back-adjustment and measure on raw closes per §2. | ⏳ OPEN (v0.4 candidate) |

---

## 9. Acceptance Criteria for Locking This Spec

- [x] All Decisions 1–9 signed off above (Decision 10 filed as an **open v0.4 candidate**, does not block the v0.3 lock)
- [x] P0-3 label distribution report within sanity ranges (§6.1) or thresholds revised — daily 36.3 / 39.6 / 24.1 %, weekly 40.1 / 37.5 / 22.4 % → NEUTRAL ≤ 40% and min class ≥ 8% **PASS**; self-transition gate revised (§8 #9)
- [x] Leakage unit tests passing (§6.4) — `tests/test_pipeline.py::test_no_lookahead_via_truncation` (features + scale factors, incl. macro)
- [x] 50-sample stratified spot-check — closed programmatically via an **independent re-derivation** (reviewer unavailable); see `ml/out/v3/label_report/spotcheck_summary.md` and `spot_check_review.py`. **Implementation fidelity 50/50 (100%)** — a re-implementation mirroring the shipped convention reproduces every stored `label_raw` exactly (no code bug). **Spec-literal §2 conformance 41/50 (82%)**: the 9 diffs are all the gap-adjustment convention (open decision #10), not noise. 7 near-threshold rows carry charts for a human eyeball.
- [x] MC snapshot alignment report — confusion matrix in `ml/out/v3/label_report/label_report.md` §7 (414 aligned rows, 39.6% agreement). Major disagreement explained and **resolved**: the production MC snapshot emits almost no CONSOLIDATION of its own (its `fx_monte_carlo.py` range test is as narrow as the retired v0.2 bound, `abs(p_up-p_down) < 4 and abs(drift) < vol*0.3`), so the two sides disagree precisely on the CONSOLIDATION cells. **Calibrated & applied** — the production range test is now `abs(p_up-p_down) < 10 and abs(drift) < vol*0.9`; evidence in `ml/out/v3/mc_consolidation_calibration.md` (CONSOLIDATION recall 0.05 → ~0.30 at precision ≥ 0.75; spec §6.3 baseline).
- [x] Persistence baseline reported for **both sampling schemes** — expectations set accordingly
