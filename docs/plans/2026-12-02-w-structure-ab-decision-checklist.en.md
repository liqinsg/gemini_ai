# Weekly-Structure Stop-Loss · A/B Decision Checklist

> Purpose: turn every divergence between "the implemented design (A)" and "the new revised proposal (B)" into a checklist the owner can rule on item by item.
> Created: 2026-12-02 · Branch `feature/mc-algo-realign` (sandbox only — not merged, not deployed)
> Documents compared
> - **A (implemented)**: [2026-12-01-weekly-structure-sl.md](file:///home/ubuntu/projects/gemini_ai/docs/plans/2026-12-01-weekly-structure-sl.md) + [custom_strategy_v3.py](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py)
> - **B (new proposal)**: [W_STRUCTURE_SLTP_REVISED_SECTION.md](file:///home/ubuntu/projects/gemini_ai/docs/plans/W_STRUCTURE_SLTP_REVISED_SECTION.md) + [W_STRUCTURE_REPLAY_SPEC.md](file:///home/ubuntu/projects/gemini_ai/docs/plans/W_STRUCTURE_REPLAY_SPEC.md)
> The "Recommendation" column is advisory only; the owner makes the final call.

---

## 0. One-page overview

| # | Topic | A (implemented) | B (new proposal) | Severity | Can replay decide first? | Recommendation |
|---|---|---|---|---|---|---|
| 1 | SL anchor (D1) | Donchian extremes over last N weeks (13w) | Last confirmed weekly HL/LH + trend check | 🔴 Hard conflict | ✅ (B's replay Q2/Q3 targets exactly this) | Run replay before deciding |
| 2 | Floor behavior | Price hugs structure → widen to floor | Price hugs structure → `SKIP_TOO_CLOSE_TO_STRUCTURE` | 🔴 Hard conflict | ✅ | Lean B (semantics stay intact) |
| 3 | Rollout mode (D3) | Direct replacement, no switch | Keep `SL_MODE` switch during sandbox | 🔴 Hard conflict | — | Lean B (rollback + regression safety) |
| 4 | Take-profit (D4) | Single leg = next weekly structure | Two legs: TP1 partial + runner trailing | 🔴 Hard conflict | ✅ | Split in two; settle TP1 first |
| 5 | Buffer formula | `max(MIN_SL_BUFFER_PIPS, 0.25×W-ATR)` | `spread + 0.10×W-ATR` | 🟠 Parameter | ✅ (grid) | Decide via replay grid |
| 6 | Floor default | `1.0` | `0.5` | 🟠 Parameter | ✅ (grid) | Decide via replay grid |
| 7 | Min R:R | Reuse `MIN_RR=1.2` | Dedicated `W_MIN_RR=1.5` | 🟠 Parameter | ✅ | Lean B (dedicated key, can't be silently disabled) |
| 8 | Risk-cap basis | Pip distance | Account currency + FX (`RISK_BUDGET_ACCT`) | 🟠 Definition | — | Adopt B (existing module already account-currency) |
| 9 | Below min size | Unspecified (currently rounds up) | Never round up, `SKIP_BELOW_MIN_SIZE` | 🟠 Definition | ✅ | Adopt B (requires a `risk_budget` fix) |
| 10 | Parameter names | `W_ANCHOR_LOOKBACK_WEEKS=13` | `W_SWING_WINDOW=2` + `W_LOOKBACK=52` | 🟠 Naming | — | Follows D1 |
| 11 | `is_pivot` flag | Not needed | `get_support_resistance` must expose it | 🟡 New | — | Follows D1 |
| 12 | Replay engine | None (one line on "Shadow") | Full `tools/replay_w_structure/` suite | 🟡 New | — | Build first (decides #1/#2/#4) |
| 13 | D5 active exit | Not done | Optional soft exit (deferred) | 🟢 Aligned | — | No decision needed |

**Prerequisites**: `#1 D1` and `#2 floor` are the foundation; `#4 D4`, `#10`, and `#11` all move with `#1`. Changing the rest before `#1` is locked is wasted work.

---

## 1. Hard conflicts (prerequisites)

### #1 · SL anchor (D1) 🔴

| | Detail |
|---|---|
| **A implemented** | `get_weekly_extremes(pair, weeks=13)`: lowest/highest of the last 13 weekly bars (Donchian extremes); BUY anchors the low, SELL anchors the high. |
| **B proposal** | Take `L1`, the **last confirmed weekly swing low/high**, and require `L1 > L2` (higher low) as a trend check; BUY requires `anchor=L1` and `anchor < entry`, else `SKIP_STRUCTURE_AMBIGUOUS` / `SKIP_ANCHOR_WRONG_SIDE`; relies on `is_pivot`, and explicitly **rejects fallback levels**. |
| **Conflict** | A's "window extreme" is exactly what B calls a **fallback level**, which B forbids as an anchor/TP1/trail. Two opposed routes. |
| **Cost of A** | Anchor may be too far (the lowest point of the whole lookback) → very wide SL → size squeezed to `MIN_LOT` or skipped; also lacks trend context and may anchor on a stale low already broken. |
| **Cost of B** | The HL/LH sequence rule may **skip many valid signals** (B itself flags this for replay re-test); depends heavily on `is_pivot` and fractal confirmation timing. |
| **Replay decidable?** | ✅ **Yes — and this is precisely why B wrote replay Q2/Q3**: "do winners routinely draw down past the structural stop" is the falsification test for the anchor definition. |
| **Recommendation** | Do not decide now. Build replay (#12) first and backtest both anchors over the same signal set: if A's "winner MAE breach rate" is high → A is wrong; if B's "structure-ambiguous skip rate" is high → B is too strict, fall back to B's own relaxed rule ("last confirmed pivot on the correct side"). |

### #2 · Floor behavior 🔴

| | Detail |
|---|---|
| **A implemented** | `if raw < floor: raw = floor` → **widen the SL** beyond `FLOOR_ATR_MULT×W-ATR`. |
| **B proposal** | `if struct < floor: SKIP_TOO_CLOSE_TO_STRUCTURE` → **skip**, arguing a widened stop is no longer "beyond structure", so the design contradicts itself. |
| **Conflict** | Same situation: A **widens**, B **skips**. Opposite behavior. |
| **Cost of A** | SL no longer sits at structure → breaks the "structure-driven" premise; ATR silently rewrites the anchor. |
| **Cost of B** | Discards a set of "price hugging the weekly low" entries — often the early stage of a new trend. |
| **Replay decidable?** | ✅ Yes. The replay retention table split by skip reason quantifies how many signals B drops. |
| **Recommendation** | Lean B (self-consistent semantics), but quantify the skip increase via replay first. |

### #3 · Rollout mode (D3) 🔴

| | Detail |
|---|---|
| **A implemented** | **Direct replacement** of the `ENABLE_ATR_SLTP=True` body; no new switch; live isolation via branch only. |
| **B proposal** | Keep `SL_MODE` (`"atr"` / `"weekly_structure"`) during the sandbox so regression can be **byte-identical**; remove the switch only on promotion. |
| **Conflict** | "No switch, direct replacement" vs "switch, gradual rollout". |
| **Cost of A** | No byte-level A/B regression on one code path; rollback depends on git. |
| **Cost of B** | An extra switch path to maintain long-term; risk of a leftover switch. |
| **Replay decidable?** | — (pure engineering decision) |
| **Recommendation** | Lean B. In a sandbox, `SL_MODE` greatly reduces "broke it and nobody noticed" risk, and the replay's baseline mode needs to run the old logic anyway. Remove the switch on promotion. |

### #4 · Take-profit and exit (D4/D5) 🔴

| | Detail |
|---|---|
| **A implemented** | **Single leg**: `TP = next weekly structure − FRONT_RUN_PIPS`; a `_weekly_mode` gate bypasses the 6R tail block; no partials, no trailing. |
| **B proposal** | **Two legs**: `TP1` partial (if a forward structure exists → `min(structure, TP1_MAX_R×risk)`; if not → `TP1_R×risk`); the remainder is a runner trailed on **weekly HL/LH** (closed bars only, favorable direction only); no fixed full-size TP. |
| **Conflict** | Single full-size leg vs two legs (partial + trailing stop); B's runner also depends on #1's HL/LH definition. |
| **Cost of A** | Single target with no runner to ride a trend; exits fully at the next structure, possibly too early. |
| **Cost of B** | Materially more complex (partial fills, trailing, breakeven move); the runner's HL/LH is coupled to #1. |
| **Replay decidable?** | ✅ Yes. B's replay grid already includes `TP1_FRAC` / `TP1_R` / `TP1_MAX_R`. |
| **Recommendation** | Split in two: **settle TP1 semantics first** (keep structure vs introduce R-based); runner trailing as step two (depends on #1). |

---

## 2. Parameters and definitions (decouplable from D1)

| # | Topic | A | B | Recommendation |
|---|---|---|---|---|
| 5 | Buffer formula | `max(MIN_SL_BUFFER_PIPS, 0.25×W-ATR)` | `spread + BUF_ATR_FRAC(0.10)×W-ATR` | Both include spread; the difference is "explicit add + spread" vs "take the max". Decide via replay grid (`BUF_ATR_FRAC` ∈ {0, 0.10, 0.25}). |
| 6 | Floor default | `1.0` | `0.5` | Decide via replay grid ({0.25, 0.5, 1.0}). |
| 7 | Min R:R | Reuse `MIN_RR=1.2` (gated by `W_ENFORCE_MIN_RR`) | Dedicated `W_MIN_RR=1.5` | Lean B: a dedicated key cannot be silently disabled by the legacy `ENABLE_MIN_RR_GATE`. |
| 8 | Risk-cap basis | Pip distance (design doc) | Account currency + FX (`RISK_BUDGET_ACCT`) | Adopt B. **[risk_budget.plan_units(…, fx_rate)](file:///home/ubuntu/projects/gemini_ai/utils/risk_budget.py#L91) is already account-currency** — reuse it directly. |
| 9 | Below min size | Unspecified (currently **rounds up**) | **Never round up, skip** | Adopt B. **Note**: [risk_budget.py L133-L135](file:///home/ubuntu/projects/gemini_ai/utils/risk_budget.py#L133-L135) currently does `units = max(min_units, round(raw))` — that **rounds up**, the opposite of B; needs a fix. |
| 10 | Parameter names | `W_ANCHOR_LOOKBACK_WEEKS=13` | `W_SWING_WINDOW=2` + `W_LOOKBACK=52` | Follows #1: A anchors on a window, B anchors on a fractal window. |

---

## 3. New items

| # | Topic | A | B | Recommendation |
|---|---|---|---|---|
| 11 | `is_pivot` flag | Not needed (Donchian) | `get_support_resistance` must expose `is_pivot`, and flag fallbacks separately | Follows #1; not needed if A is chosen. |
| 12 | Replay engine | None (design doc only says "record in parallel via Shadow") | Full offline replay: no-lookahead rules, wick fill model, parameter grid, time split, thresholds set before running, `tools/replay_w_structure/` | **Build first.** It is the **only objective arbiter** for #1/#2/#4, rather than intuition-driven anchor choices. |

---

## 4. Already aligned (no decision needed)

- ATR **re-anchored, not deleted**: W-ATR used only for buffer + floor; `ENABLE_ATR_MIN_FILTER` (dead-market filter) unchanged.
- **No upper cap** (D2 core); far structure handled by risk-cap sizing.
- **The 6R tail block must be bypassed/replaced in weekly mode** — A's `_weekly_mode` gate already does this.
- Remove the STRONG_MOMENTUM anti-whipsaw patch (original L884-L898).
- `get_atr_with_volatility_context` must support a timeframe — A already added `granularity`.
- **Closed bars only**: A's data fetch goes through [get_candles (`complete` filter, L421)](file:///home/ubuntu/projects/gemini_ai/utils/trading_core.py#L421), so it already satisfies B's no-lookahead rule.
- **Risk cap is a prerequisite**; [risk_budget.py](file:///home/ubuntu/projects/gemini_ai/utils/risk_budget.py) already supports FX conversion.
- D5 active (soft) exit: A "not done" agrees with B "optional, deferred".

---

## 5. Recommended decision order

```
#12 replay engine (build the objective basis first)
      │
      ├──► #1 anchor D1 ──┬──► #10 parameter names
      │                   └──► #11 is_pivot
      │
      ├──► #2 floor (widen vs skip)
      │
      └──► #4 D4 take-profit ──► runner trailing (step two, depends on #1)

#3 switch (engineering call; can be settled in parallel)
#5/#6/#7 parameters ──► after replay grid results
#8/#9 definitions ──► adopt B directly (has an existing/near-existing module)
```

---

## 6. If you don't want to go item by item: one self-consistent default

> For a fast start only; owner confirmation required. #1 is still strongly recommended to go through replay.

1. **#3 → B**: add the `SL_MODE` switch; keep regression intact for now.
2. **#12 → build replay first**; produce numbers for #1/#2/#4 from real signals.
3. **#8 / #9 → adopt B** (account-currency basis + never round up; patch `risk_budget.py`).
4. **#5 / #6 / #7 → defer to the replay grid**; do not hard-code yet.
5. **#1 / #2 / #4 → decide after replay results**; until then, keep A's implementation as a rollback-able baseline.
