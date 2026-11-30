# Fix: Top-up should reach the target units in one shot (not step per grid)

> Status: FIXED
> Mode: (default)
> Severity: functional / live trading behavior
> Author: user
> Last updated: 2026-12-01

## Symptom
Top-up adds climbed one grid rung at a time: from 1 unit the next cycle added up to 3,
then 5, then 10 — three cycles plus a 120-min cooldown each, to reach full size. The
owner wants a top-up to land the intended position size directly, using the same unit
count the app would open with.

## Expected
- A top-up reaches the target units in a single order (`add = target − current`).
- The target uses the **same sizing口径 as a new entry** (MC regime tier, then prob-zone).
- The `MIN_POSITION_HOLD_MIN` gate is evaluated once per cycle (age of the pair), not
  re-evaluated per grid rung.
- The 120-min top-up cooldown is retained.
- Timezone/offset defect (item 1) is out of scope — the owner opted not to correct it.

## Reproduction
- Tests: `tests/test_mc_min_position.py::TestTopupScan::test_one_shot_to_target_from_one`
  (and `_from_three`, `_from_five`, `test_at_target_no_increment`, plus the prob-zone
  shrink/skip/clamp/floor cases); `tests/test_stage2b_topup_cap_guard.py::TestShadowRefresh::test_refresh_uses_post_fill_state_for_next_pair`.
- Before the fix, the new/edited tests failed (13 red) on the grid-stepping implementation.
- Reverse proof: reverting the runner edit turns the tests red again.

## Hypotheses & diagnosis
| # | Hypothesis | Verdict | Evidence |
|---|---|---|---|
| H1 | Top-up steps to the next grid rung instead of the target units. | confirmed | `_next_grid_units` advanced `cur → next higher grid level`; from 1 the level was 3. |
| H2 | Target口径 must match new-entry sizing (regime → prob-zone), not a bare regime tier. | confirmed | New entry (`_execute_single_signal`) runs `compute_prob_plan`; owner selected "复用现有 prob-zone" + "新开仓 + 补仓一致". |
| H3 | The hold-time gate was re-checked per rung. | eliminated | After switching to a single target, the gate runs once per pair per cycle. |

## Root cause
The top-up path computed the next value from a static grid
(`_EFFECTIVE_LOTS × MC_TOPUP_SPLIT_RATIOS` → `(1,3,5,10)`), so it could never reach the
intended size in one order, and its sizing口径 was independent of the new-entry path.

## Fix
- `scheduled_runner_v3.py` (`_mc_min_position_topup_scan_v31`): replace the grid-step
  block with one-shot target sizing — `target = regime_tier → prob-zone shrink-only →
  clamp [_MC_MIN_LOT, _EFFECTIVE_LOTS]`; `add = target − current`; `add ≤ 0` → skip.
  `prob-zone` is read via the same `_compute_prob_plan` used by new entries.
- Hold gate evaluated once per pair; 120-min cooldown retained.
- Cap-guard record keys `rung_from`/`rung_to` → `units_from`/`units_to`; log labels
  `rule=grid`/`grid jump` → `rule=one-shot`/`one-shot to target`.
- `_topup_grid_levels` / `_next_grid_units` / `_next_ladder_units` kept but no longer called.
- `run.env`: update §8 comments (one-shot wording); mark `MC_TOPUP_SPLIT_RATIOS` deprecated.
- `docs/REVIEW_2026-11-30_STRENGTH28_CONSISTENCY_FILTER.md` §11: document the T5 one-shot rule.
- Item 1 (timezone/offset) intentionally not changed.

## Verification
- V-1: New/edited tests failed 13× before the runner fix (red).
- V-2: `python -m unittest tests.test_mc_min_position tests.test_pick_global_basket_exposure tests.test_stage1_topup_cap_order tests.test_stage2b_topup_cap_guard` → **Ran 76 tests ... OK**.
- V-3: Full `unittest discover` noise is pre-existing (missing `scheduled_runner_v144` etc.), unrelated to this change.

## Regression tests
- `tests/test_mc_min_position.py::TestTopupScan` (one-shot from 1/3/5, at-target, prob-zone shrink/skip/clamp/floor, regime-tier base).
- `tests/test_stage2b_topup_cap_guard.py::TestShadowRefresh::test_refresh_uses_post_fill_state_for_next_pair`.
- `tests/test_stage2b_topup_cap_guard.py::TestNettingMerge::test_one_shot_not_bounded_under_netting`.

## Pattern analysis
| Search | Result | Same risk elsewhere? |
|---|---|---|
| references to `_topup_grid_levels` / `_next_grid_units` | only their definitions remain; no callers | No other grid-step caller. |

## Open questions / Follow-ups
- Live process keeps running the already-loaded code until redeploy/restart.
- Item 1 (timezone/offset) deferred by owner decision.
