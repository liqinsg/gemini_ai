# Regime Label Specification (P0-1)
**Branch**: `feature/mc-algo-realign` | **Status**: DRAFT v0.1 for TRAE review | **Date**: 2026-12-02

All numeric thresholds are **proposals**. They are starting points to be tuned in P0-3 against the real label distribution, not final values. Items marked **[DECIDE]** need sign-off before `build_features.py` is written.

---

## 1. Scope and conventions

- **Granularity**: hourly bars, UTC, aligned to the top of the hour. Label at time `t` refers to the bar closing at `t`.
- **Unit of labeling**: one regime per **currency pair** per timestamp. **[DECIDE]** confirm whether `mc_data.yml` is per pair or global; this spec assumes per pair.
- **Horizon H**: 24 hourly bars (trading hours only, see 5.2). Alternatives: 12 / 48. **[DECIDE]**
- **Strict time separation**:
  - **Features at `t`** use only data with timestamp <= `t`.
  - **Label at `t`** uses only the forward window `(t, t+H]`, except for the baseline scale factors in 2.1, which are trailing and known at `t`.
- **Output enum** (case-sensitive, identical to the existing `mc_regime` values): `STRONG_MOMENTUM`, `NEUTRAL`, `CONSOLIDATION`, `HIGH_VOLATILITY`.

---

## 2. Measurements (computed per pair, per `t`)

### 2.1 Trailing scale factors (known at `t`)
| Symbol | Definition |
|--------|------------|
| `ATR_d(t)` | ATR(14) on daily bars, using only completed days up to `t` |
| `RV_hist(t)` | Distribution of trailing 24h realized volatility over the previous 250 trading days (up to `t`) |

### 2.2 Forward-window measurements over `(t, t+H]`
| Symbol | Definition | Meaning |
|--------|------------|---------|
| `D` | `abs(C[t+H] - C[t]) / ATR_d(t)` | Net displacement in daily-ATR units |
| `ER` | `abs(C[t+H] - C[t]) / sum(abs(C[i] - C[i-1]))` over the window | Efficiency ratio: 1.0 = straight line, near 0 = chop |
| `R` | `(max High - min Low) / ATR_d(t)` | Total range in daily-ATR units |
| `VP` | Percentile rank of forward realized volatility (std of hourly log returns over the window) within `RV_hist(t)` | Volatility level relative to the recent past |

`VP` is ranked against the trailing distribution only. Never rank against the full-sample distribution, which would leak future information.

---

## 3. Labeling rules (evaluate in this order; first match wins)

| Priority | Regime | Condition (proposed thresholds) |
|----------|--------|---------------------------------|
| 1 | `STRONG_MOMENTUM` | `ER >= 0.35` AND `D >= 1.0` |
| 2 | `HIGH_VOLATILITY` | `VP >= 90` (and not matched above, so volatile **without** sustained direction) |
| 3 | `CONSOLIDATION` | `VP <= 30` AND `D <= 0.5` AND `R <= 1.0` |
| 4 | `NEUTRAL` | Everything else |

**Rationale for the precedence**
- A directional move during a volatility spike is momentum, because the strategy can ride it. It matches rule 1 first.
- A volatility spike without sustained direction is `HIGH_VOLATILITY`. This reflects the outline's point that volatility can be sideways.
- `CONSOLIDATION` needs low volatility AND small net move AND small range, so it is strict by design.
- `NEUTRAL` is defined as the residual, but its share is monitored (see 6): if it exceeds about 40%, the thresholds are too strict, not the market too neutral.

**[DECIDE]** Does V3 treat `HIGH_VOLATILITY` as a "reduce risk" state? If so, consider moving it to priority 1. That would be the conservative ordering.

---

## 4. Persistence filter (minimum duration)

Raw labels from section 3 can flicker between adjacent hours. Apply a smoothing pass **on labels only**:
- A regime is accepted only if the raw label is the same for at least **3 consecutive hourly timestamps**; shorter runs are re-assigned to the neighboring regime with the longer run, or to `NEUTRAL` if tied.
- The same dwell concept must be mirrored at inference time (hysteresis) so the model is not asked to predict labels that live decisions cannot hold.

---

## 5. Data handling rules

### 5.1 Unlabelable rows
- The last `H` bars of the dataset have no complete forward window: **drop them**, never pad.
- The first 250 trading days per pair have no `RV_hist`: **drop them**.

### 5.2 Weekends, holidays, gaps
- Count `H` in **trading hours** (skip the weekend close). A window that would span the weekend gap is shifted to cover the next `H` trading hours, so no label measures a Sunday-open gap as a trend.
- A window with more than 2 missing bars is **unlabeled** (flag `label_valid = False`).

### 5.3 News and events (v0)
- **Flag, don't drop**: add `event_in_window` boolean from the calendar feed when available. Evaluation reports metrics with and without flagged windows. **[DECIDE]** whether to exclude them from training later.

---

## 6. Label quality checks (feeds P0-3)

1. **Class distribution** per pair and overall. Target sanity range (rough): `NEUTRAL` <= 40%, no class < 8%. Outside that, revisit thresholds.
2. **Transition matrix** (hour-to-hour and at stride H). Expect high self-transition; investigate any implausible jumps such as `CONSOLIDATION` -> `STRONG_MOMENTUM` appearing often.
3. **Threshold sensitivity**: vary each threshold by +/-20% and report how much of the label set changes. Labels that flip a lot are unstable and a ceiling on model accuracy.
4. **Visual spot-check**: 50 random samples stratified by class, with a chart and the computed `D`, `ER`, `R`, `VP`; reviewer records agree/disagree.
5. **Agreement with `mc_data.yml`**: where historical static regimes exist, report a confusion matrix against the new labels. Disagreement is not automatically wrong, but each systematic disagreement needs an explanation.
6. **Leakage unit test**: recompute features and baseline scale factors on a truncated dataset (cut at `t`) and assert identical values to the full-dataset run at `t`.

---

## 7. Cost matrix (proposal for evaluation and thresholding)

Rows = true regime, columns = predicted. Higher = more costly mistake. Numbers are relative weights only.

| True \ Pred | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION | HIGH_VOLATILITY |
|-------------|-----------------|---------|---------------|-----------------|
| **STRONG_MOMENTUM** | 0 | 1 | 2 | 1 |
| **NEUTRAL** | 2 | 0 | 1 | 1 |
| **CONSOLIDATION** | 4 | 2 | 0 | 2 |
| **HIGH_VOLATILITY** | 4 | 2 | 2 | 0 |

Reading: predicting `STRONG_MOMENTUM` when the market is actually consolidating or volatile-sideways is the most expensive error (bad entries). Missing a real trend is costly but less so. **[DECIDE]** TRAE to confirm or replace these weights from how V3 behaves in each regime.

---

## 8. Open decisions summary

| # | Decision | Default in this draft |
|---|----------|-----------------------|
| 1 | Per pair or global regime | Per pair |
| 2 | Horizon H | 24 trading hours |
| 3 | Priority of `HIGH_VOLATILITY` vs `STRONG_MOMENTUM` | Momentum first |
| 4 | Event windows | Flag only |
| 5 | Cost matrix weights | Table in section 7 |
| 6 | Persistence filter length | 3 hours |

## 9. Acceptance criteria for locking this spec
- [ ] Decisions 1-6 confirmed by TRAE
- [ ] Label distribution report (P0-3) within sanity ranges, or thresholds revised and re-run
- [ ] Leakage unit test passing
- [ ] 50-sample spot-check completed with agreement >= 80% (target, adjust after first pass)
