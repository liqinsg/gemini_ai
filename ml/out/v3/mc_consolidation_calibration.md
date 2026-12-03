# MC CONSOLIDATION calibration (spec §9)

Source: 78 unique daily per-pair snapshots in `mc_results/` (2026-09-25 → 2026-11-30, 9 pairs).

Both alignments reproduce the FULL production if/elif chain (overbought → oversold → strong momentum → consolidation → neutral); OVERBOUGHT/OVERSOLD map to NEUTRAL. Predicate: `band = |p_up-p_down|`, `ratio = |ann_drift|/ann_vol`.

## Primary — carried-forward (staleness ≤ 5 bars)
Aligned rows: **130** (9 pairs, 2026-09-25 → 2026-11-27) | CONSOLIDATION base rate: **30.0%**.

| band_max | ratio_max | pred share % | precision | recall | f1 | TP | FP | FN |
|---|---|---|---|---|---|---|---|---|
| 4 | 0.3 | 1.5 | 1.00 | 0.05 | 0.10 | 2 | 0 | 37 |

top grid rows by f1:

| band_max | ratio_max | pred share % | precision | recall | f1 | TP | FP | FN |
|---|---|---|---|---|---|---|---|---|
| 8 | 0.5 | 8.5 | 1.00 | 0.28 | 0.44 | 11 | 0 | 28 |
| 8 | 0.7 | 8.5 | 1.00 | 0.28 | 0.44 | 11 | 0 | 28 |
| 8 | 0.9 | 8.5 | 1.00 | 0.28 | 0.44 | 11 | 0 | 28 |
| 8 | 1.1 | 8.5 | 1.00 | 0.28 | 0.44 | 11 | 0 | 28 |
| 8 | 1.5 | 8.5 | 1.00 | 0.28 | 0.44 | 11 | 0 | 28 |
| 10 | 0.5 | 8.5 | 1.00 | 0.28 | 0.44 | 11 | 0 | 28 |
| 12 | 0.5 | 8.5 | 1.00 | 0.28 | 0.44 | 11 | 0 | 28 |
| 16 | 0.5 | 8.5 | 1.00 | 0.28 | 0.44 | 11 | 0 | 28 |

- f1-best: band<8, ratio<0.5 (f1 0.44, precision 1.00, recall 0.28, share 8.5%).
- share-matched: band<12, ratio<1.1 (share 23.1% ≈ base 30.0%, f1 0.41).

## Sensitivity — exact same-day only
Aligned rows: **51** (9 pairs, 2026-09-25 → 2026-11-26) | CONSOLIDATION base rate: **23.5%**.

| band_max | ratio_max | pred share % | precision | recall | f1 | TP | FP | FN |
|---|---|---|---|---|---|---|---|---|
| 4 | 0.3 | 2.0 | 1.00 | 0.08 | 0.15 | 1 | 0 | 11 |

top grid rows by f1:

| band_max | ratio_max | pred share % | precision | recall | f1 | TP | FP | FN |
|---|---|---|---|---|---|---|---|---|
| 10 | 0.9 | 11.8 | 0.83 | 0.42 | 0.56 | 5 | 1 | 7 |
| 10 | 1.1 | 11.8 | 0.83 | 0.42 | 0.56 | 5 | 1 | 7 |
| 10 | 1.5 | 11.8 | 0.83 | 0.42 | 0.56 | 5 | 1 | 7 |
| 8 | 0.5 | 7.8 | 1.00 | 0.33 | 0.50 | 4 | 0 | 8 |
| 8 | 0.7 | 7.8 | 1.00 | 0.33 | 0.50 | 4 | 0 | 8 |
| 8 | 0.9 | 7.8 | 1.00 | 0.33 | 0.50 | 4 | 0 | 8 |
| 8 | 1.1 | 7.8 | 1.00 | 0.33 | 0.50 | 4 | 0 | 8 |
| 8 | 1.5 | 7.8 | 1.00 | 0.33 | 0.50 | 4 | 0 | 8 |

- f1-best: band<10, ratio<0.9 (f1 0.56, precision 0.83, recall 0.42, share 11.8%).
- share-matched: band<12, ratio<0.9 (share 23.5% ≈ base 23.5%, f1 0.42).

## Adopted

`abs(p_up - p_down) < 10 and abs(drift) < vol * 0.9` (band_max 10, ratio_max 0.9).

- Primary (carried) at this point: f1 0.44, precision 0.75, recall 0.31, share 12.3% (production: share 1.5%, recall 0.05).
- Primary f1-best is band<8, ratio<0.5 (f1 0.44, precision 1.00) — within ~0.01 f1 of the adopted point, i.e. essentially a tie: the extra step to band 10 buys recall at a small precision cost.
- Exact f1-best is band<10, ratio<0.9 (f1 0.56, precision 0.83) — the same point as adopted.

Both alignments lift CONSOLIDATION recall ~6× over the production rule (0.05 → ~0.3) at precision ≥ 0.75, which closes the spec §9 'MC side barely emits CONSOLIDATION' gap without flooding the class.
A conservative alternative (band<8) holds precision at 1.0 on the carried sample; band<10 is preferred so the gate actually fires over a realistic oscillation band, and it is the exact-alignment optimum.

Applied to `fx_monte_carlo.py` (CONSOLIDATION branch).
