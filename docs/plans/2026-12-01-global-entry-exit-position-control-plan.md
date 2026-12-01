# Global Entry/Exit Orchestration and Position Control Plan

**Status:** Review draft v3; no implementation authorization  
**Date:** 2026-12-01  
**Repository:** `gemini_ai`  
**Purpose:** Independent review by other LLMs and human owner

## 1. Executive Summary

The intended work has two connected goals:

1. Coordinate entry and exit decisions globally in the runner, rather than letting separate paths make conflicting decisions or execute independently.
2. Keep position sizing simple and faithful to the existing plan: determine the permitted target position, open or add only when the strategy gives a valid signal, and add only the amount needed to reach that target.

Position reduction remains part of the exit plan. It is triggered by explicit exit rules (for example, the planned +1R partial close), not by a sizing routine trying to keep the current position equal to a target. A partial reduction must not automatically trigger a top-up.

This document proposes a reviewable direction. It does not authorize code changes, live configuration changes, deployment, or live orders.

## 2. Current Progress and Evidence

### 2.1 Global entry/exit coordination

- **Not complete in code.** Entry candidates are filtered and executed through existing runner paths; exits are still handled by multiple independent paths.
- The exit arbitration contract describes a shared snapshot, proposals, arbitration, live validation, execution, and confirmation. It remains a draft and explicitly has no code authorization: `docs/EXIT_ARBITRATION_CONTRACT_DRAFT.md`.
- The existing design notes already describe the intended entry and position behavior, including staged sizing, partial reduction, same-direction re-entry, and reverse-signal handling: `docs/V3_D_W_MC_POSITION_AND_EXIT_DESIGN_2026-11-20.md`.

### 2.2 Position-control changes in the recent commits

The current branch is `feature/mc-algo-realign` at `d6b38e8f62df964bdf2fe036c13884abdc5519ec`. The position changes relevant to this review are `c5fce657e32afffb863c0e3b669b3f299649f825` and `4509a62bc49205240097358135723ae2362fae74` (both titled `lots mgmt.`). Those commits replaced stepwise top-up with a one-shot add to a calculated target. The current path also involves MC regime eligibility, a fresh same-direction strategy signal, fresh entry/SL/TP values, a minimum holding time, a top-up cooldown, probability-zone sizing, and cap-guard handling.

The checked-in `run.env` says `MIN_LOT_STRONG_ENABLED=true`, `MIN_POSITION_HOLD_MIN=120`, `MC_TOPUP_COOLDOWN_MIN=120`, and `MC_TOPUP_CAP_GUARD=shadow`. `config_bot.py` also sets both time gates to 120. The runner resolves settings from its loaded environment/config path, and the cap guard defaults to `off` when unset. These are repository values, **not proof of the effective settings in a currently running or deployed process**; process-level environment overrides and runtime logs have not been independently verified. `shadow` records would-block cap outcomes and does not itself turn off the top-up path.

The latest top-up call is in `run_cycle`, after strategy signals are collected; scale-out is called earlier in the cycle. The functions remain separate, so global entry/exit arbitration is not implemented. Before extending either path, classify every gate as execution safety, approved strategy policy, or optional/uncertain policy. Preserve ownership validation and broker-state confirmation. Do not remove holding/cooldown gates until their execution-safety role is replaced or shown unnecessary.

### 2.3 Stage 0 preliminary finding: legacy top-up after scale-out

**Code fact (current checked-out branch):** `_scale_out_scan_v31()` records fired rungs in scale-out state by trade ID, then `run_cycle()` invokes `_mc_min_position_topup_scan_v31()` later. The top-up scan aggregates current eligible units by instrument and calculates `add_units = target − current`; it does not read the scale-out fired-rung state or otherwise exclude positions that have already been partially reduced. Therefore the current code **permits a later top-up to replace scale-out units** when its other conditions pass. Those conditions include a fresh same-direction strategy signal, aligned strong MC regime/direction, the holding gate, cooldown, and a target greater than current units. The cap guard in `shadow` does not block such an order.

**Checked-in configuration:** `config.py` sets `SCALE_OUT.ENABLED=True`; `run.env` sets `MIN_LOT_STRONG_ENABLED=true` and `MC_TOPUP_CAP_GUARD=shadow`.

**Runtime evidence:** Not available in this repository inspection. The checked-in settings do not prove what a deployed process loaded, and no execution log was examined to establish that a post-scale-out top-up actually occurred.

**Owner attention required now:** This is a present code-path behavior, not only a future-policy concern. Review it before waiting for Stage 2. This plan does not change the current switch or code; any interim change to a running system requires a separate explicit decision.

## 3. Proposed Position-Control Rules

These rules are the intended simple baseline for review:

1. **Calculate one target position** for a qualifying signal from the approved base size and the approved sizing constraints. The target is the maximum permitted size for that position at that time.
2. **New position:** enter only when the normal strategy produces a qualified entry. Apply the target-size calculation once and submit no more than the target.
3. **Existing same-direction position:** add only when the normal strategy produces a qualified same-direction signal, adding is enabled, the position lifecycle permits an add, and current eligible units are below the applicable add cap. Add the positive difference between that cap and current eligible units, rounded down to valid broker units; never round up past the cap.
4. **At or above target:** do not add.
5. **No signal, no top-up.** MC regime or a size shortfall alone must not create an entry/add order.
6. **A reduction is not a sizing shortfall.** A fresh signal alone does not authorize replacing units removed by a partial exit. Until the owner explicitly chooses a post-reduction policy, the safe default is **no further add after a partial exit has fired for that position lifecycle**. If adds after reduction are later approved, define a ratcheting authorized-unit cap or another explicit lifetime rule before implementation.
7. **Do not use a top-up as a reverse-signal handler.** A qualified opposite-direction signal follows the approved exit/reversal policy; do not close and reverse in the same cycle unless that behavior is explicitly approved.

### 3.1 Define the unit of position and reduction policy

For this plan, **eligible units** means broker-confirmed open units belonging to the bot's configured strategy/tag population for the instrument and direction being considered. The implementation must also identify whether it operates on an individual trade ID or an aggregate instrument position. These are not interchangeable: +1R scale-out is described per trade, while adding may create a new trade or alter netted exposure.

The existing design states that 50% of original units are reduced at +1R, with the remainder managed by approved runner/exit rules. R is anchored to that trade's initial entry and initial stop. The +1R reduction is not automatically replenished. Before implementing adds alongside this rule, specify how an add's entry/SL relates to R and how aggregate risk is kept within an approved risk budget.

Other reductions or full exits should occur only through explicitly approved exit decisions. Do not reduce a position merely because a newly calculated target is smaller, unless a specific risk-reduction rule is approved to do so.

## 4. Global Decision and Execution Flow

The runner should own cycle-level coordination and final execution. Strategy and risk components may produce candidates or recommendations, but should not independently submit orders.

1. **Cycle snapshot:** obtain the broker/account and open-position view needed for decisions.
2. **Candidate generation:** collect qualified entry, add, partial-exit, and full-exit proposals with an instrument, direction, units, reason, and source. Normalize a new entry and same-cycle add for the same instrument/direction into one open-or-add candidate; never submit both because of duplicate proposal paths.
3. **Arbitration:** for the same trade, full exit takes precedence over partial exit; duplicate partial exits are deduplicated and cumulative reductions cannot exceed confirmed units. Any exit proposal suppresses same-cycle adds for that instrument. An opposite-direction entry is suppressed for the entire instrument/cycle if an exit is proposed, rejected, failed, or has an unknown outcome. Unknown exits must be reconciled before retry or later entry. Revalidate units before partial close because proposal quantities may be stale. Exits on distinct trade IDs are independent unless an explicitly approved instrument-level rule says otherwise. A failed add does not suppress an otherwise valid exit.
4. **Sizing and limits:** calculate the permitted target and ensure the proposed add cannot exceed it or explicitly defined portfolio/risk limits. Specify the limits, units (including any aggregate JPY exposure/risk cap), and deterministic priority when multiple candidates qualify before treating them as implementation requirements.
5. **Live validation:** immediately before execution, verify the trade/position still exists as expected, ownership is valid, and the requested operation is still valid for current units.
6. **Single execution boundary:** route approved orders through one controlled execution layer. Persist per-account/instrument in-flight and pending/unknown order state so it survives process restart and overlapping cron cycles. Do not clear or expire an unknown order solely because a timer elapsed: reconcile it against broker state first. Stage 0 must identify an appropriate shared/atomic state mechanism and define lock scope, recovery, and any safe TTL/lease behavior.
7. **Confirmation and state update:** confirm broker-side position changes before recording the action as complete or clearing related state. Unknown outcomes must be reconciled before retrying.

The cycle snapshot is decision input, not execution authorization. The execution-time validation and post-order confirmation remain necessary to handle broker changes and concurrent activity.

## 5. Scope and Non-Goals

### In scope

- A single, understandable target-size calculation for new entries and adds.
- Same-direction top-up only in response to a qualified strategy signal, capped at the target.
- Global coordination of entry/add and exit proposals.
- Explicit precedence, execution validation, and broker confirmation.
- Clear logs for proposed, accepted, suppressed, rejected, executed, confirmed, and unknown actions.

### Out of scope unless separately approved

- Introducing new holding-time or cooldown policy as a strategy requirement.
- Allowing MC data alone to trigger a new add.
- Automatically refilling a +1R partial close or any other exit reduction.
- Changing the approved base sizes, risk limits, or live configuration.
- Reworking MC semantics, indicators, or strategy signal generation as part of the orchestration refactor.
- Live deployment or live-account execution.

Any new add-policy implementation requires a separate switch that defaults to **off** until the owner decisions below are recorded. This proposal does not authorize changing the existing `run.env` value.

## 6. Suggested Implementation Sequence

### Stage 0 — Baseline and decision freeze (read-only)

- Record the current branch/commit and the actual entry, top-up, partial-exit, and full-exit call paths.
- Record checked-in and effective runtime values for the MC minimum-position feature and cap guard, with source/log evidence. If runtime evidence is unavailable, mark it unknown; do not infer it from `run.env` alone.
- Map each existing rule to: required execution safety, approved strategy policy, optional/uncertain policy, or legacy behavior.
- Resolve the owner decisions in §7 before changing live behavior.

### Stage 1 — Shadow orchestration (no order-policy changes)

- Generate and log proposals and arbitration results without taking execution away from legacy paths.
- Compare shadow decisions with legacy actions using a stable schema: `cycle_id`, `proposal_id`, `source`, `reason_code`, and `state` (`proposed/accepted/suppressed/rejected/executed/confirmed/unknown`). Label every mismatch as `intended_policy_difference`, `shadow_bug`, `legacy_bug`, or `unclassified`.
- Before collecting comparison results, freeze the comparison rules and record a replay corpus manifest (log paths, date range, instruments, and checksums). Define the observation window, minimum match rate, and allowed mismatch budget with the owner before starting; no threshold is assumed in this draft.
- D1, D5, D6, D8, and D9 must be answered before a shadow-vs-expected-policy comparison can pass. Until then shadow output is diagnostic only. D6 also blocks trade-level proposal/idempotency design.
- Do not change target sizing, add eligibility, holding/cooldown rules, or live configuration in this stage.

### Stage 2 — Position policy (separate, switch-gated change)

- This stage is blocked until add eligibility, target lifetime, position unit, R/stop semantics, and portfolio limits are decided in §7.
- Use a new policy switch that defaults off. Preserve legacy behavior when off; do not change `run.env` as part of the refactor.
- Only after approval, define the target and cap, min-size/rounding rules, per-instrument in-flight state, and post-fill reconciliation.

### Stage 3 — Exit arbitration takeover

- Unify full-exit and partial-exit proposals under explicit precedence and idempotency keys such as `(trade_id, rule, phase)`.
- Enforce full exit over partial exit, and suppress same-cycle adds and opposite-direction entries for that instrument when an exit is pending or unresolved.
- Revalidate trade identity and units before execution; reconcile partial fills and unknown outcomes before any retry.
- Do this before entry execution takeover so exit conflicts and partial-close safeguards are settled first.

### Stage 4 — Entry orchestration takeover

- Take over entry/add execution only after shadow comparison is reviewed and the position policy is approved.
- Until D11 is answered, enforce only the approved per-position target. Do not invent or imply an aggregate portfolio limit. Use an explicit deterministic candidate order, based on an owner-approved ranking with a stable instrument-ID tie-break; record that order in logs.
- Preserve ownership, live validation, persisted pending/unknown order handling, and broker confirmation.

### Stage 5 — Verification and rollout decision

- Add focused tests for target sizing, no-signal behavior, no-refill-after-reduction, rounding/minimum size, idempotency under stale snapshots, full/partial/add/entry/reverse precedence, multiple trades per instrument, partial fills, ownership failures, rejections, and unknown broker outcomes.
- Simulate process termination after submit but before confirmation; after restart, prove the persisted pending/unknown state prevents a duplicate order until broker reconciliation completes.
- Verify switch-off behavior using the effective value logged by the running process, and prove it matches the intended legacy behavior on the frozen replay corpus.
- With switches off, compare behavior against recorded legacy output; any intentional policy change requires an explicit approved case.
- For each switch-gated stage, document its off-state and verify the effective value in the running process's startup/health log. A value in `run.env` alone is insufficient rollback evidence.
- Run a non-live/shadow observation period if the owner decides live behavior needs empirical comparison.
- Review logs and behavior before separately approving deployment or any live configuration change.

## 7. Owner Decisions Needed

Record each decision as **Decision / Answer / Date / Commit**. Stages 2–5 remain blocked on decisions marked blocking.

| ID | Decision | Current draft position | Status |
|---|---|---|---|
| D1 | Must every add have a fresh qualified same-direction signal? | Yes | **Blocking before shadow comparison and entry takeover** |
| D2 | May an add occur while the existing position is losing? | Unresolved; new add policy stays off until decided | **Blocking** |
| D3 | After +1R reduction, can this position lifecycle be topped up? If yes, what lifetime cap ratchets? | Safe default: no add after any partial exit until explicitly approved | **Blocking** |
| D4 | What defines target units and phase/base-size inputs? | Must be explicit and shared by entry/add sizing | **Blocking** |
| D5 | Can MC/probability-zone reduce the target? Can it independently trigger an add? | MC alone cannot trigger an add; cap role unresolved | **Blocking before shadow comparison and entry takeover** |
| D6 | What is the position unit: trade ID or aggregate instrument/direction? What is the account fill mode? | Scale-out is described per trade. `position_management_review.md` records netting as owner-confirmed; obtain current broker/account evidence before relying on it | **Blocking before Stage 1 trade-level comparison and all takeovers** |
| D7 | What are the add's entry/SL/R semantics and approved total-risk cap? | Unresolved; no add implementation until defined | **Blocking** |
| D8 | On an opposite signal, close and wait for the next cycle? | Existing design says yes | **Blocking before shadow comparison and exit takeover** |
| D9 | Confirm +1R 50% reduction and other active full/partial exits | +1R 50% is in existing design; complete exit inventory in Stage 0 | **Blocking before shadow comparison and exit takeover** |
| D10 | Keep 120-minute hold and cooldown? What replaces any execution-safety role? | Retain until classified and duplicate/in-flight safety is otherwise guaranteed. Classify a gate as safety if stale snapshots, delayed broker confirmation, or overlapping cycles can cause duplicate/over-cap orders without it; otherwise treat it as strategy policy and require an owner decision | **Blocking before removal** |
| D11 | Define aggregate portfolio limits and priority among simultaneous candidates | Not specified; do not invent new caps during implementation | **Blocking before enforcing new limits** |

## 8. Review Questions for Other LLMs

Review the proposal against the repository and answer with evidence, preferably file/function references. Label each claim `code_fact`, `checked_in_config`, `runtime_evidence`, or `assumption`:

1. Does §3 match the intent in `docs/V3_D_W_MC_POSITION_AND_EXIT_DESIGN_2026-11-20.md`? Identify any contradictions or missing owner decisions.
2. Does the no-add-after-partial-exit default resolve the refill contradiction? If not, specify a safer lifetime cap.
3. Which current top-up gates are execution-safety controls versus discretionary strategy policy? Do not remove a safety control without an equivalent.
4. Does the revised arbitration handle duplicate partial exits, stale units, same-cycle entry plus add proposals, multiple trades per instrument, opposite entries after failed/unknown exits, failed adds alongside exits, and partial fills?
5. Are the separation between shadow orchestration and switch-gated policy changes, and the stage dependencies sound?
6. Are aggregate risk limits sufficiently specified, or should they remain an explicit prerequisite rather than a vague implementation input?
7. What acceptance criteria are missing, including restart recovery, shadow thresholds, replay corpus, and runtime switch verification? Identify claims not supported by repository evidence.
8. List concerns as **blocking**, **important**, or **optional**; distinguish code facts, checked-in config, runtime evidence, and assumptions.

## 9. Review Boundaries

- This is a design/review document, not a command to implement it.
- Do not infer deployment approval from this document.
- Treat broker and production configuration behavior as requiring source/log evidence; do not assume a config value is harmless because a guard is in shadow mode.
- Keep strategy-policy decisions separate from execution-safety controls.
- Propose the smallest change that satisfies the approved rules.

## 10. Review Log

| Version | Change |
|---|---|
| v1 | Initial English review plan. |
| v2 | Incorporated the first independent review: addressed refill ambiguity with a conservative default, separated shadow orchestration from switch-gated policy work, and expanded position/R semantics and arbitration cases. |
| v3 | Incorporated the second review and read-only Stage 0 code finding: current top-up can refill after scale-out when its gates pass; added this as an immediate owner finding, clarified runtime evidence limits, gated Stage 1 comparisons on policy decisions and account evidence, specified persistent pending-order recovery, shadow pass criteria, arbitration edge cases, deterministic ordering, replay corpus, and off-state verification. No live runtime or broker evidence was available. |

## 11. Source Documents

- `docs/V3_D_W_MC_POSITION_AND_EXIT_DESIGN_2026-11-20.md`
- `docs/EXIT_ARBITRATION_CONTRACT_DRAFT.md`
- `docs/position_management_review.md`
- `docs/position_management_development_plan.md`
- `docs/RISK_SIZING_CONTRACT_DRAFT.md`
- `docs/plans/2026-12-01-mc-algo-realign.md` (related MC work; separate scope)
