# Data dictionary

Columns `D`, `ER`, `R`, `RV_percentile`, `fwd_missing`, `label_*`, `event_in_window` look FORWARD and must never be used as model inputs.

| column | description |
|---|---|
| close_time | Bar close time, UTC (= open time + cadence step). All features are known at this time. |
| pair | Currency pair, BASE_QUOTE |
| close | Bar close price (raw) |
| atr_d | ATR(14) on label-cadence bars (gap-adjusted), price units. Label scale factor. |
| atr_pct | ATR(14) as % of close |
| atr_chg_5d | atr_d / value 5 trading days (1 week) earlier - 1 |
| rsi_14 | RSI(14), Wilder, gap-adjusted closes |
| macd_hist_pct | MACD(12,26,9) histogram as % of close |
| ret_1d | Sum of gap-aware log returns, last 1 trading day |
| ret_5d | Sum of gap-aware log returns, last 5 trading days |
| rv_5d | Std of log returns, last 5 trading days |
| er_past_5d | Efficiency ratio over the PAST 5 trading days (net move / path length) |
| range_past_5d_atr | Past 5-trading-day high-low range in atr_d units |
| dow | Day of week of close time (Mon=0) |
| month | Month of close time |
| base_str_1d | Base-currency strength: mean signed 1d log return across supplied pairs |
| quote_str_1d | Quote-currency strength, 1d |
| base_str_5d | Base strength, 5d |
| quote_str_5d | Quote strength, 5d |
| pair_str_diff_1d | base - quote strength, 1d |
| pair_str_diff_5d | base - quote strength, 5d |
| base_str_delta | Base strength 1d minus (5d / 5) (short vs long term) |
| quote_str_delta | Quote strength 1d minus (5d / 5) |
| D | LABEL INPUT (forward). |net move over (t,t+H]| / atr_d |
| ER | LABEL INPUT (forward). Efficiency ratio over (t,t+H] |
| R | LABEL INPUT (forward). High-low range over (t,t+H] / atr_d |
| RV_percentile | LABEL INPUT (forward). Percentile of forward realized vol vs trailing history (past-only) |
| fwd_missing | Missing bars inside the forward window |
| label_valid | True if label is usable (complete window, history available, few gaps) |
| label_raw | Regime before persistence filter (forward-looking, TARGET ONLY) |
| label | Regime after persistence filter (forward-looking, TARGET ONLY) |
| event_in_window | True if a calendar event falls in (t, t+H] (False if no events file given) |
