# Whipsaw rate by state (v0.2, labels only)

Data: `ml/data/daily_oanda`, 12 pairs, 15202 hypothetical entries. Entries follow the 20-bar direction; they are not the bot's signals.

| state | entries | whipsaw rate | 95% CI vs all | stopped first | stopped in total |
|---|---|---|---|---|---|
| CHOP | 9888 | 27.7% | -0.5% to 0.9% | 34.2% | 61.9% |
| TREND | 2056 | 27.5% | -3.4% to 2.6% | 39.5% | 67.0% |
| ACCEL | 775 | 27.0% | -5.8% to 4.8% | 40.4% | 67.4% |
| EXHAUST | 2089 | 27.4% | -2.4% to 2.1% | 36.4% | 63.9% |
| BREAK | 394 | 26.6% | -5.1% to 4.2% | 39.3% | 66.0% |
| all | 15202 | 27.6% | - | 35.7% | 63.3% |

## Primary comparison: EXHAUST+BREAK minus TREND+ACCEL

| measure | EXHAUST+BREAK | TREND+ACCEL | difference | 95% CI | 1st half | 2nd half |
|---|---|---|---|---|---|---|
| whipsaw (primary) | 27.3% | 27.3% | -0.0% | -3.0% to 3.5% | 1.9% | -1.9% |
| whipsaw (same-bar counted) | 28.6% | 29.8% | -1.2% | -4.5% to 2.7% | -0.2% | -2.2% |
| stopped in total (context) | 64.2% | 67.1% | -2.9% | -7.9% to 1.4% | -1.7% | -4.2% |

# W5: NOT SUPPORTED
