# Spot-check — independent re-derivation (spec §9)

Rows: 50 | **implementation fidelity** (v0.3-convention re-derivation vs stored `label_raw`): **50/50 (100%)** | **spec-literal §2 conformance** (raw closes): **41/50 (82%)** | convention-sensitive rows: 9 | near-threshold flags: 7 | charts: 50 in `spot_check_charts/`.

Method: the forward-window metrics are recomputed from the RAW daily OHLC on an independent code path and classified twice — once mirroring the shipped pipeline (gap-adjusted forwards, Wilder/EWM ATR) and once literally per spec §2 (plain close, simple-MA ATR). Each is compared to the stored **`label_raw`** (pre-persistence), because `label` has the 2-dwell smoothing baked in (it differs from `label_raw` on 9/50 rows here).

## Agreement by convention

| variant | matches `label_raw` |
|---|---|
| v0.3-convention (gap-adjusted + EWM ATR) | 50/50 (100%) |
| spec-literal §2 (raw close + MA ATR) | 41/50 (82%) |

## Per-label agreement (v0.3-convention vs `label_raw`)

| label | impl ok | n |
|---|---|---|
| CONSOLIDATION | 100% | 17 |
| NEUTRAL | 100% | 17 |
| STRONG_MOMENTUM | 100% | 16 |

## Disagreements / flags

| pair | close_time | label_raw | v0.3-conv | spec-literal | notes |
|---|---|---|---|---|---|
| EUR_JPY | 2022-12-16 | NEUTRAL | NEUTRAL | STRONG_MOMENTUM | v0.3-conv=NEUTRAL (impl OK); spec-literal=STRONG_MOMENTUM [convention-sensitive] |
| USD_CHF | 2023-09-06 | STRONG_MOMENTUM | STRONG_MOMENTUM | STRONG_MOMENTUM | v0.3-conv=STRONG_MOMENTUM (impl OK); spec-literal=STRONG_MOMENTUM; NEAR-BOUNDARY (margin 0.11) |
| GBP_JPY | 2023-09-15 | STRONG_MOMENTUM | STRONG_MOMENTUM | NEUTRAL | v0.3-conv=STRONG_MOMENTUM (impl OK); spec-literal=NEUTRAL [convention-sensitive]; NEAR-BOUNDARY (margin 0.09) |
| EUR_GBP | 2023-10-28 | CONSOLIDATION | CONSOLIDATION | CONSOLIDATION | v0.3-conv=CONSOLIDATION (impl OK); spec-literal=CONSOLIDATION; NEAR-BOUNDARY (margin 0.11) |
| GBP_JPY | 2024-03-05 | CONSOLIDATION | CONSOLIDATION | STRONG_MOMENTUM | v0.3-conv=CONSOLIDATION (impl OK); spec-literal=STRONG_MOMENTUM [convention-sensitive]; NEAR-BOUNDARY (margin 0.05) |
| NZD_USD | 2024-07-12 | CONSOLIDATION | CONSOLIDATION | CONSOLIDATION | v0.3-conv=CONSOLIDATION (impl OK); spec-literal=CONSOLIDATION; NEAR-BOUNDARY (margin 0.14) |
| GBP_USD | 2024-07-20 | STRONG_MOMENTUM | STRONG_MOMENTUM | STRONG_MOMENTUM | v0.3-conv=STRONG_MOMENTUM (impl OK); spec-literal=STRONG_MOMENTUM; NEAR-BOUNDARY (margin 0.03) |
| USD_JPY | 2024-10-29 | NEUTRAL | NEUTRAL | CONSOLIDATION | v0.3-conv=NEUTRAL (impl OK); spec-literal=CONSOLIDATION [convention-sensitive] |
| USD_JPY | 2025-07-24 | CONSOLIDATION | CONSOLIDATION | STRONG_MOMENTUM | v0.3-conv=CONSOLIDATION (impl OK); spec-literal=STRONG_MOMENTUM [convention-sensitive] |
| NZD_USD | 2025-10-10 | NEUTRAL | NEUTRAL | STRONG_MOMENTUM | v0.3-conv=NEUTRAL (impl OK); spec-literal=STRONG_MOMENTUM [convention-sensitive] |
| GBP_AUD | 2025-10-10 | NEUTRAL | NEUTRAL | STRONG_MOMENTUM | v0.3-conv=NEUTRAL (impl OK); spec-literal=STRONG_MOMENTUM [convention-sensitive] |
| GBP_USD | 2026-03-05 | STRONG_MOMENTUM | STRONG_MOMENTUM | NEUTRAL | v0.3-conv=STRONG_MOMENTUM (impl OK); spec-literal=NEUTRAL [convention-sensitive] |
| EUR_GBP | 2026-04-23 | CONSOLIDATION | CONSOLIDATION | STRONG_MOMENTUM | v0.3-conv=CONSOLIDATION (impl OK); spec-literal=STRONG_MOMENTUM [convention-sensitive] |
| NZD_USD | 2026-11-21 | CONSOLIDATION | CONSOLIDATION | CONSOLIDATION | v0.3-conv=CONSOLIDATION (impl OK); spec-literal=CONSOLIDATION; NEAR-BOUNDARY (margin 0.07) |

## Acceptance

- **Implementation fidelity 100%** — an independent re-derivation that mirrors the shipped convention reproduces every stored `label_raw` exactly, so the classifier / forward-measurement code is conformant (no implementation bug).
- **Spec conformance 82%** — read strictly (spec §2 `D = |C[t+H]-C[t]|/ATR` on the plain close), the pipeline differs on 9 row(s) here because it **gap-adjusts the price level**, which spec §2 does not name. Filed as open decision #10 (see spec §8).
- 7 row(s) sit within 15% of a threshold (charts provided); `spot_check_sample.csv` `reviewer_agrees` = y only when *both* conventions agree with `label_raw`.
