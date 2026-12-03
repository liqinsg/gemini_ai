# Response to `regime_label_spec.md` v0.1
**Branch**: `feature/mc-algo-realign` | **From**: TRAE (codebase-grounded review) | **Date**: 2026-12-02
**Supersedes**: `regime_label_spec_1.md` (its "all CONFIRMED" table is premature — see Section A)

---

## 0. Verdict

The direction is right: two-axis taxonomy, strict time separation, persistence/hysteresis, and strategy-replay-as-gate are all good. **But the spec and its review rest on three factual premises that do not match the shipped code, and one of them invalidates the "zero downstream change" claim.** Do not lock P0-1 until Section A is reconciled.

I am **not** confirming Decisions 5 and 2 as written. Decisions 1, 3, 4 are confirmable with wording fixes; Decision 6 needs to move with the horizon.

---

## A. Factual corrections (verified against code)

### A1. `mc_data.yml` is not the regime store — regimes come from the MC snapshot
`mc_data.yml` contains only simulation parameters plus a flat list of 28 pairs (`mc_data.yml:1-44`). It holds **no regime values and no group structure**.

The `mc_regime` consumed by V3 is fetched per pair from the Monte Carlo snapshot:
- `scheduled_runner_v3.py:2677-2708` — `_get_mc_item()` calls `get_mc_data.get_mc_data(pair)`
- `get_mc_data.py:250-267` — default `timeframe="D"` (daily snapshot)

**Correction to the outline**: replace "static `mc_data.yml` values" everywhere with **"the current MC-snapshot regime"**. The fallback we are demoting is the MC snapshot, not `mc_data.yml`. This affects §2.1, §2.2, §2.3, §3.1, §5.2 of the outline.

### A2. `HIGH_VOLATILITY` does not exist in the codebase
`_clean_mc_regime` (`scheduled_runner_v3.py:2601-2610`) recognizes **only three** values: `STRONG_MOMENTUM`, `CONSOLIDATION`, `NEUTRAL`. `_regime_policy` (`:2613-2619`) maps those to `aggressive / cautious / normal`, with a catch-all `else → normal`.

Consequences:
- The spec's claim that the four enums are "identical to the existing `mc_regime` values" is **false** — there are three.
- Adding `HIGH_VOLATILITY` is **not zero-change**. It requires touching at minimum `_clean_mc_regime`, `_regime_policy`, and the position-ceiling constants (`:2646-2657`). A raw `HIGH_VOLATILITY` string today silently collapses to `NEUTRAL` (no `MOMENTUM` substring, no match).
- Therefore the outline's "`custom_strategy_v3.py` ❌ None — zero changes" row must be revised.

### A3. The horizon does not match V3's actual cadence
V3 consumes the **daily** MC snapshot (`get_mc_data.py:251`), and the daily MC forecast is **5 days** (`mc_data.yml:8`, wired via `fx_monte_carlo.py:142-159`). So the naturally matching label horizon is on the order of **a few trading days, refreshed daily** — not "hourly bars, H = 24 trading hours".

**Correction**: Decision 2 cannot default to 24h. Re-baseline H against the daily/≈5-day cadence before writing `build_features.py`. Note also that `_get_group_mc_regime` (`scheduled_runner_v3.py:2622-2643`) majority-votes per group, and that vote only changes when the underlying daily snapshot changes — so a finer (hourly) label buys you precision the consumption layer cannot use.

### A4. The genuinely missing 4th state is mean-reversion, not `HIGH_VOLATILITY`
The raw MC already emits **five** states, not three (`fx_monte_carlo.py:275-286`):
`OVERBOUGHT (Mean-Reversion Risk)`, `OVERSOLD (Bullish Reversal Chance)`, `STRONG MOMENTUM`, `CONSOLIDATION RANGE`, `NEUTRAL`.

`_clean_mc_regime` **silently discards `OVERBOUGHT`/`OVERSOLD` into `NEUTRAL`** (they contain no matching substring and no `MOMENTUM`).

So the fourth state the system actually loses is **trend exhaustion / mean-reversion**. If we are going to introduce a 4th enum (and pay its downstream cost), it should be a state we already generate and currently throw away — not a new `HIGH_VOLATILITY` invented in the spec. This also stays consistent with the project's hard constraint: **Regime is a position ceiling only and carries no direction evidence** (see project memory), so an "overbought/oversold" label must not be read as a short/long signal.

### A5. Consumption is grouped, and Regime has limited downstream authority
Today `mc_regime` drives:
- **Position ceiling** per group/global via majority vote (`scheduled_runner_v3.py:2622-2643`, constants `:2646-2657`)
- **CHF-only** MA-consensus relaxation when `STRONG_MOMENTUM` (`custom_strategy_v3.py:666-704`)
- SL widen/narrow factors and MC conflict checks (`scheduled_runner_v3.py:2648-2667`)

**Correction to `regime_label_spec_1.md`'s "V3 behaves per regime" table**: the CHF relaxation is real (and is CHF-specific, not general), but "STRONG_MOMENTUM relaxes filters / accepts more signals" is overstated, and the table omits that Regime's primary lever is the **position ceiling**, not entry acceptance. The cost matrix in §7 was justified by that table, so its weights are not yet grounded.

---

## B. Decision table (amended)

| # | Decision | My response |
|---|----------|-------------|
| 1 | Per pair vs global | ✅ Confirm **per pair** — but state explicitly that consumption is **group/global majority vote**, so a per-pair label must still move the aggregate to be useful |
| 2 | Horizon H | ⛔ **Do not lock 24h.** Re-baseline to V3's daily / ≈5-day cadence; pick H after that |
| 3 | `HIGH_VOLATILITY` vs momentum precedence | ✅ Directional-first is right, **but the rule table must be rewritten** because `HIGH_VOLATILITY` isn't a real state (A2). Decide on the exhaustion/reversal 4th state instead (A4) |
| 4 | Event windows | ✅ Confirm flag-only |
| 5 | Cost matrix weights | ⏸️ **Defer.** Weights derive from an overstated behavior table (A5); re-derive from real regime behavior before acceptance |
| 6 | Persistence filter length | ⏸️ Move with Decision 2 — a 3-hour dwell is meaningless against a daily-cadence label |

---

## C. Required edits before P0-1 can be locked

1. **Outline**: replace every "static `mc_data.yml`" reference with "current MC-snapshot regime" (A1). Revise the "custom_strategy_v3.py — zero changes" row (A2).
2. **Spec §1 / §3**: state that only three enums exist today; if a 4th is proposed, name it and file the downstream change list (A2, A4).
3. **Spec §1 (Horizon)**: re-anchor to daily cadence (A3).
4. **Spec §7**: mark cost matrix as provisional pending the behavior re-check (A5).
5. Add an explicit "**downstream change impact**" section listing every file/symbol a new enum touches.

---

## D. What we need back

1. A revised `regime_label_spec.md` v0.2 reflecting Sections A–C.
2. A decision on the 4th state: **keep 3 enums**, or **promote `OVERBOUGHT`/`OVERSOLD` (exhaustion)** instead of inventing `HIGH_VOLATILITY`.
3. Confirmation of the re-based horizon H.

Once those land, P0-1 is lockable and P0-2 (`features.py`) can start.

---

## E. v0.2 Confirmation (response to the revised alignment)

**Verdict: proceed to draft v0.2 — with 4 additions folded in.** The v0.2 alignment resolved the source issue, the enum question (3-enum baseline; `REVERSION_RISK` filed as a future ticket), the horizon (daily bars, H = 5), and the consumption note. Those are all accepted.

The four items below must appear in the v0.2 spec, because the A4 table as written is now **under-specified** (it trimmed CONSOLIDATION down to "ceiling only" and missed its real entry filter).

### E1. A4 is still incomplete — CONSOLIDATION carries a real entry filter
Verified against code:
- **CONSOLIDATION (`cautious`, `scheduled_runner_v3.py:2825-2844`)**: drops override signals (`MC_CONSOLIDATION_DISABLE_OVERRIDE`), enforces `strength_score >= MC_CONSOLIDATION_STRENGTH_HURDLE` (0.30), and widens SL by `MC_CONSOLIDATION_SL_WIDEN_FACTOR` (×1.2).
- **STRONG_MOMENTUM (`aggressive`, `scheduled_runner_v3.py:2809-2823`)**: all signals pass; SL left at baseline (×1.0). The old ×0.9 "narrow" is deprecated (dead code `MC_AGGRESSIVE_SL_NARROW_FACTOR`).
- **NEUTRAL**: pass-through.

So the accurate statement is: **only CONSOLIDATION filters entries; STRONG_MOMENTUM does not.** This directional asymmetry is the real basis for the cost matrix and must be stated explicitly in A4.

### E2. Overlapping forward windows (H=5, daily sampling) → label autocorrelation
Consecutive daily labels share 4 of 5 forward days. Consequences:
- The **persistence baseline is inflated** — overlap makes "next label = current label" true almost by construction.
- Effective sample size is far smaller than the row count.
V0.2 must: (a) keep CV purge/embargo ≥ H; (b) report metrics under **both daily sampling and stride-H sampling**; (c) annotate the persistence baseline as overlap-inflated.

### E3. Evaluate at consumption granularity, not only per pair
V3 consumes `_get_group_mc_regime()` — a group **majority vote** (`scheduled_runner_v3.py:2622-2643`). P0-4/P1-4 must report metrics at **both per-pair and group-vote level**; a per-pair accuracy gain that does not flip the group vote has zero trading effect. Also pin a deterministic tie rule — the current `most_common(1)[0]` (`:2634-2638`) breaks ties arbitrarily.

### E4. Cost matrix must be weighted by decision impact, not class frequency
Regime only moves the **position ceiling** and (for CONSOLIDATION) the entry filter. A misclassification costs something only when the ceiling is binding or the CONSOLIDATION filter would actually have blocked a signal. P0-3 should emit **the empirical frequency with which each regime changes the downstream decision**, and the cost weights / thresholds should be anchored to that — not to label proportions.

### Minor
- `MC_AGGRESSIVE_SL_NARROW_FACTOR` is now dead code — safe to remove (non-blocking).

**Status**: Decisions 1, 3, 4, 6 confirmed for v0.2; Decision 2 (H=5) accepted for daily cadence; Decision 5 stays in-progress and is re-derived per E4.

---

## F. v0.2 Final Draft — Sign-off Review

**Verdict: nearly there — 2 required fixes, 2 wording fixes; then P0-1 locks and `build_features.py` can start.** The draft absorbs E1–E4 correctly (daily/H=5, 3-enum, dual sampling, dual-level metrics, impact-weighted cost matrix, CHF-specific asymmetry).

### R1 (required) — the `tie → NEUTRAL` group-vote rule is a downstream change
§1.1 defines group-vote tie-breaking as `NEUTRAL`. But the shipped `_get_group_mc_regime` uses `counts.most_common(1)[0]` — **arbitrary**, not NEUTRAL (`scheduled_runner_v3.py:2634-2638`). Pick one and state it:
- (a) file a small change to `_get_group_mc_regime` (then it is *not* "zero downstream change"), or
- (b) evaluation must replicate the shipped arbitrary tie, otherwise §6.2's group-vote metrics diverge from production.

### R2 (required) — §7.1 omits the STRONG_MOMENTUM CHF-only MA relaxation
§7.1 lists STRONG_MOMENTUM entry filtering as "None", but that covers only the MC-gate (`scheduled_runner_v3.py:2809-2823`). A real second path exists: when `quote_ccy == "CHF"` and regime is `STRONG_MOMENTUM`, `require_aligned` is relaxed 1.8 → 1.4 (`custom_strategy_v3.py:666-704`). Add a CHF note to §7.1, or drop the "relaxed entry rules" phrasing in §1.2 to match.

### M1 (wording) — §6.1 self-transition target is sampling-dependent
65–85% self-transition presumes stride-H sampling. Under daily sampling with ~80% window overlap the rate will exceed 85%. State which sampling scheme the §6.1 target is measured under.

### M2 (wording) — §6.4 test 3 is tautological
"truncated ranks must not equal full-sample ranks" compares two wrong implementations and is trivially true. Replace with a **prefix-invariance** assertion: `RV_hist` at t must be identical whether or not rows after t exist (same spirit as test 1).

Everything else accepted: §1.1–1.3, §2, §3, §4, §5, §6.2–6.3, §7.2, §8 (Decisions 1–8). After R1+R2 and M1+M2: **P0-1 lockable; proceed to `build_features.py`.**

---

## G. v0.2 — Lock (final)

**Verdict: LOCKED**, pending one text correction inside R1. R2 ✅, M1 ✅, M2 ✅ and §1–§9 all accepted.

### R1 correction — the shipped tie rule is NOT "lexicographic"
The v0.2 resolution (replicate the shipped tie instead of prescribing NEUTRAL) is the right call, but the stated rule is inaccurate. Code path:

`counts.most_common(1)[0]` (`scheduled_runner_v3.py:2637`) → `heapq.nlargest(1, ...)` → `max(...)`, and `max` returns the **first** maximal element. Combined with `Counter`'s insertion order, a tie returns the regime **first encountered in `group_pairs` iteration order** — i.e. Counter insertion order, **not** the lexicographically first.

**Worked example**: `group_pairs` yields `['NEUTRAL', 'NEUTRAL', 'CONSOLIDATION', 'CONSOLIDATION']` → shipped returns `NEUTRAL` (first inserted); a "lexicographic" rule would wrongly return `CONSOLIDATION`.

**Correct §1.1 text**:
> On an equal count, the shipped `_get_group_mc_regime` returns the regime **first encountered in `group_pairs` iteration order** (Counter insertion order). Evaluation replicates this exactly.

With that one-line fix, **P0-1 `regime_label_spec.md` v0.2 is locked**, and `build_features.py` / label-distribution / leakage-test scaffolds can start.

---

## H. v0.3 — P0-3 outcome & lock

**Verdict: LOCKED v0.3.** Two substantive changes came out of P0-3 empirical work; everything else in
§1–§9 stands.

1. **CONSOLIDATION thresholds retuned** (§3). The v0.2 bounds were structurally unreachable — `R ≤ 1.0`
   sits below the 5th percentile of the forward range, so CONSOLIDATION collapsed to ~1.5 %. New values:
   `RV_percentile ≤ 40 AND D ≤ 0.75 AND R ≤ 2.4` → daily 36.3 / 39.6 / 24.1 %, weekly 40.1 / 37.5 / 22.4 %
   (distribution gate PASS).

2. **§6.1 self-transition gate revised** (new Decision #9). The v0.2 **stride-H 65–85 %** target is
   **retired**. The horizon scan (`ml/out/h_scan.csv`) shows the stride-H self-transition rate ≈ the
   corresponding class share at every H — H=5: 38.9/44.9/30.7 vs shares 36.3/39.6/24.1; H=20: 21.1/69.6/0.0
   vs shares 24.8/71.2/4.0 — i.e. the forward label is **~memoryless across independent windows**, and
   lengthening H **worsens** both balance and persistence. Replaced by a **daily-sampling ≥ 65 %**
   anti-jitter floor; genuine regime persistence is now validated **downstream** via the model's
   out-of-sample balanced accuracy (§6.2/§6.3), not by a raw self-transition threshold.

3. **Decision #5 (cost matrix)** marked **ACCEPTED** with proxy-weighted costs
   (`ml/out/v3/regime_eval.md`); real-trade validation is pending production logs (see
   `docs/ml/prod_handoff.md` §2.4 and spec §9).

**Code aligned**: `LabelParams` defaults now equal the v0.3 values (`ml/regime_labels.py`);
`pytest tests/test_regime_eval.py tests/test_pipeline.py` → **21 passed**.
