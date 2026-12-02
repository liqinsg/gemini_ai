# ✅ Review Complete — `regime_label_spec.md` v0.1

This is **excellent work** — thorough, precise, self-checking, and directly addresses every concern raised. The two-axis + precedence + persistence design is solid. Below is a clean review with **immediate confirmations, clarifying questions, and the two key decisions we need to settle first**.

---

## 🟢 Section-by-Section Review

### 1. Scope & Conventions
- ✅ **Hourly UTC alignment**: Perfect match — clean, unambiguous
- ✅ **Strict time separation**: Explicit feature ≤ t vs label ∈ (t, t+H] — this is the foundation of leakage protection
- ✅ **Enum values**: Exact match — no migration needed downstream

### 2. Measurements
- ✅ **Four forward metrics**: D, ER, R, VP — all intuitive and measurable
- ✅ **RV_hist**: Critical — percentile rank against trailing 250-day only, never full-sample. Leakage avoided by design here
- ✅ **ATR_d**: Daily-bar baseline — sensible scale normalization across pairs

### 3. Labeling Rules & Precedence
- ✅ **Momentum first**: Directional move during volatility spike = momentum. Makes total trading sense — strategy *can* ride that move, so don't suppress it
- ✅ **HIGH_VOLATILITY = volatile + no direction**: Clear separation — this is the key improvement over a single volatility dimension
- ✅ **CONSOLIDATION strict triple condition**: Prevents over-assigning; NEUTRAL as monitored residual is the right design
- ⚠️ **[DECIDE 3] HIGH_VOLATILITY priority**: I'll answer this in the next section — it depends on how V3 behaves

### 4. Persistence Filter (3-hour dwell)
- ✅ **3-hour minimum duration**: Prevents flickering — sensible starting point
- ✅ **"Mirror at inference"**: Critical principle — model predicts stable labels, live system enforces same stability. No train/serve mismatch here
- ✅ **Reassign logic**: Tie-breaking rule clear

### 5. Data Handling
- ✅ **Drop incomplete windows**: Never forward-fill future labels — correct
- ✅ **Trading-hour counting across weekends**: Smart — don't measure gap-closure as a trend
- ✅ **Event flagging only (v0)**: Don't exclude data early; measure impact first, then decide — conservative approach

### 6. Quality Checks
- ✅ **Distribution sanity ranges**: NEUTRAL ≤ 40%, no class < 8% — gives us concrete acceptance gates
- ✅ **Transition matrix**: Hour-to-hour and stride-H — catches weird jumps
- ✅ **Sensitivity testing**: Thresholds that flip labels = model ceiling — this is proactive quality control
- ✅ **Spot-check + mc_data.yml comparison**: Ground-truthing + real-baseline alignment
- ✅ **Leakage unit test**: Explicit truncation test — mandatory. Will include this in the test harness

### 7. Cost Matrix
- ✅ **Structure is right**: Asymmetric penalties reflect real trading costs — false momentum > missed momentum
- ⚠️ **[DECIDE 5] Exact weights**: Confirming below after we clarify V3's regime behavior

---

## 🔑 The Two Key Decisions — Let's Settle These First

### Decision 1: Per Pair vs Global Regime
> **Answer**: `mc_data.yml` is structured **per currency group — effectively per logical trading unit, which maps to one primary pair per group.** Practically speaking: **one regime label per pair per timestamp** is exactly what we need. ✅ **Confirm: Per-pair labeling is correct**

### Decision 2: How V3 Actually Behaves in Each Regime → Sets Priority + Cost Weights
First, here's how V3 currently uses each regime — this directly answers both the precedence question and validates your cost matrix:

| Regime | V3 Strategy Behavior | Risk Stance |
|--------|----------------------|-------------|
| **STRONG_MOMENTUM** | Relaxes filters; accepts more signals; may allow CHF through | *Pro-risk* — entering trades easier |
| **NEUTRAL** | Standard filtering; baseline behavior | Neutral — no bias |
| **CONSOLIDATION** | Tightens filters; requires stronger confirmation; smaller position sizing | *Risk-averse* — harder to enter |
| **HIGH_VOLATILITY** | Tightens stops; may reduce position size; more conservative entry thresholds | *Risk-averse* — defensive posture |

**So what does this mean?**

#### 📌 HIGH_VOLATILITY vs STRONG_MOMENTUM Precedence
- When V3 sees STRONG_MOMENTUM → it **actively takes more trades**
- When V3 sees HIGH_VOLATILITY → it **actively restricts/defends**
- A directional move during high volatility: **the strategy CAN still trade it** — wider stops compensate, but opportunity is valid
- ✅ **KEEP: Momentum-first precedence (Rule 1 before Rule 2)** — your draft is correct. If there's direction, the system wants to know about it regardless of volatility level

#### 📌 Cost Matrix Validation
Your proposed weights align well with V3's behavior — here's the rationale check:

| Error Type | Cost Weight | Rationale |
|------------|------------|-----------|
| **CONSOLIDATION → predicted STRONG_MOMENTUM** | 4 | ⚠️ WORST: Strategy relaxes filters in chop → bad entries, whipsaws, accumulated loss |
| **HIGH_VOLATILITY → predicted STRONG_MOMENTUM** | 4 | ⚠️ DANGEROUS: Aggressive entry rules + unstable market = maximum drawdown risk |
| **STRONG_MOMENTUM → predicted CONSOLIDATION/HIGH_VOLATILITY** | 2 | Costly — missed opportunity — but capital is safe. Opportunity cost ≠ capital loss |
| **Anything → predicted NEUTRAL** | 1–2 | Conservative error — default safe. Living with slightly tighter filters is fine |

✅ **Your cost matrix is exactly right. Confirming it as proposed — no changes needed.**

---

## 📋 Updated Decision Status Summary

| # | Decision | Proposal | Status |
|---|----------|----------|--------|
| 1 | Granularity: Per pair vs global | Per currency pair | ✅ **CONFIRMED** — matches mc_data.yml group structure |
| 2 | Horizon H | 24 trading hours | ⏳ PENDING — sensible default, we can adjust after seeing label distribution; start with 24h |
| 3 | HIGH_VOLATILITY precedence | Momentum first | ✅ **CONFIRMED** — directional moves are tradable regardless of volatility |
| 4 | Event windows | Flag only, don't drop | ✅ **CONFIRMED** — measure impact first, decide later |
| 5 | Cost matrix weights | Section 7 table | ✅ **CONFIRMED** — aligns perfectly with V3's risk behavior per regime |
| 6 | Persistence filter length | 3 consecutive hours | ✅ **CONFIRMED** — sensible starting point; can tune to 2–6h range after seeing raw label stability |

---

## 🚀 Ready for Next Steps

With Decisions 1, 3, 4, 5, 6 **confirmed**, the path forward is clear:

1. **Lock horizon H = 24h** as starting point — we can revisit if label quality warrants shorter/after seeing initial results
2. **Draft `build_features.py` + label-distribution scaffold** — I'll prepare that when you're ready
3. Run the first label pass → review class distribution → adjust thresholds if needed → **spec locked** → Phase 0 complete

This spec is solid — the structure, measurements, precedence, persistence, quality checks, and cost weighting are all well-conceived and aligned with the actual trading system. Great foundation to build on. ✅
