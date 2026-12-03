# Empirical cost matrix (spec 7.2) — measured from the production decision stream

Source: `../prod_data/event_queue.db` (STRATEGY_CANDIDATE) + `out/v3/dataset.parquet` (v0.3 labels) + `data/daily` (daily OHLC).

## 1. Sample (candidate signals)

- candidates with usable levels: **1824**
- forward-resolved: **988** (54%)  — status: sl=878, open=836, tp=110
- resolved outcome: mean R = **-0.828**, win 106 / loss 878 (win rate 11%)
- regime coverage: STRONG_MOMENTUM=479, NEUTRAL=1196, CONSOLIDATION=149, unmatched=0

> Outcome resolution uses daily high/low from the bar strictly AFTER the entry date (no intrabar look-ahead); trades whose TP and SL fall in the same daily bar are dropped as `ambiguous`.

## 2. Policy model (spec 7.1)

| index | gate | size | stop |
|---|---|---|---|
| STRONG_MOMENTUM | none | 1.000 | 1.000 |
| NEUTRAL | baseline | 0.750 | 1.000 |
| CONSOLIDATION | strict | 0.500 | 1.200 |

Entry gate: *none*/<i>baseline</i> admit all signals; *strict* blocks overrides and requires |strength| >= 0.3. `cost(T,P) = mean over candidates with true=T of [impact(T) - impact(P)]`; `cost(T,T)=0`, positive = P does worse than the optimal policy T.

## 3. Empirical cost matrix (R units; rows = true, cols = predicted)

| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | +0.000 | -0.059 | -0.164 |
| NEUTRAL | +0.237 | +0.000 | -0.688 |
| CONSOLIDATION | +0.708 | +0.458 | +0.000 |

One R ≈ |outcome| mean = 0.949. Normalised to R (divide by mean |R|):

| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | +0.00 | -0.06 | -0.17 |
| NEUTRAL | +0.25 | +0.00 | -0.72 |
| CONSOLIDATION | +0.75 | +0.48 | +0.00 |

**Entry-gate channel only** (size=1, stop=1 — isolates the gating effect):

| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | +0.000 | +0.000 | +0.015 |
| NEUTRAL | +0.000 | +0.000 | -0.900 |
| CONSOLIDATION | +0.417 | +0.417 | +0.000 |

## 4. Proposed integer weights (penalty scale: worst cell -> 4)

Negative cells (where the alternate policy measurably *helped*) are clipped to 0; the largest positive cost is mapped to 4 (the spec's worst). The diagonal stays 0.

| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 0 | 0 | 0 |
| NEUTRAL | 1 | 0 | 0 |
| CONSOLIDATION | 4 | 3 | 0 |

Compare to the hand-set spec 7.2 matrix (STRONG_MOMENTUM / NEUTRAL / CONSOLIDATION rows):

| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | 0 | 1 | 3 |
| NEUTRAL | 2 | 0 | 2 |
| CONSOLIDATION | 4 | 2 | 0 |

## 5. Robustness — de-duplicated candidates
The bot re-emits the same signal every cycle, so rows are correlated. Repeating the measurement on candidates de-duplicated by (pair, action, entry, day):

| index | STRONG_MOMENTUM | NEUTRAL | CONSOLIDATION |
|---|---|---|---|
| STRONG_MOMENTUM | +0.00 | -0.07 | -0.20 |
| NEUTRAL | +0.25 | +0.00 | -0.72 |
| CONSOLIDATION | +0.73 | +0.47 | +0.00 |
De-duplicated candidates: 1682 (from 1824).

## 6. Findings

1. Production candidate economics are measurably poor: mean forward R = -0.828 with a 11% hit rate across 988 resolved signals (daily-bar resolution; R-multiple uses the candidate's own SL/TP).
2. The measured matrix reproduces the spec 7.2 *asymmetry*: misclassifying a CONSOLIDATION market as STRONG_MOMENTUM is the costliest cell (unblocked overrides + oversized positions), while the reverse (missing a trend) is cheap.
3. The measured row for true=NEUTRAL is captured by the *sizing* channel: NEUTRAL and STRONG_MOMENTUM share the same entry gate, so the gate-only matrix is ~0 there — the spec's 2/2 NEUTRAL row is a position-ceiling effect, not an entry-filter effect.
4. Several cells are **negative**: in NEUTRAL / STRONG_MOMENTUM windows the strict bucket's block (override + weak-strength) removed net-losing signals, so applying the CONSOLIDATION policy *helped*. The spec 7.2 matrix assumes every mismatch is a non-negative cost; the data say the entry gate is not purely a cost.
5. Sizing multipliers are the single un-logged lever; they are exposed as CLI flags.

_Verdict_: the spec 7.2 hand-set integers are directionally consistent with the measured *positive* costs (row ordering matches), but the measurement shows the entry gate is dual-edged and that the NEUTRAL row is a sizing, not filtering, effect. The empirical matrix (JSON) is offered as the calibration reference.
