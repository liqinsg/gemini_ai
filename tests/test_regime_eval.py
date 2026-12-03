"""Dual-level regime evaluation (ml/regime_eval.py).

The load-bearing guarantee: the group vote reproduced for evaluation is
BIT-FOR-BIT the shipped ``scheduled_runner_v3._get_group_mc_regime`` — including
the tie rule (Counter insertion order, i.e. first pair in the group), the
missing-pair skip, and the blank→NEUTRAL normalisation.

Run:  pytest -q tests/test_regime_eval.py
"""
from __future__ import annotations

import os
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import regime_eval as re  # noqa: E402  (pythonpath=ml from pytest.ini)

with redirect_stdout(StringIO()):  # the runner bootstrap is chatty
    import scheduled_runner_v3 as v3


# --------------------------------------------------------------------------- #
def test_group_vote_tie_is_insertion_order():
    assert re.group_vote(["NEUTRAL", "CONSOLIDATION"]) == "NEUTRAL"
    assert re.group_vote(["CONSOLIDATION", "NEUTRAL"]) == "CONSOLIDATION"
    assert re.group_vote(["STRONG_MOMENTUM", "NEUTRAL"]) == "STRONG_MOMENTUM"


def test_group_vote_skips_missing_and_counts_blank():
    assert re.group_vote([None, "CONSOLIDATION", "consolidation"]) == "CONSOLIDATION"
    assert re.group_vote(["", "CONSOLIDATION", None]) == "NEUTRAL"   # blank is present and counts
    assert re.group_vote([None, None]) == re.NO_MC_DATA
    assert re.group_vote([]) == re.NO_MC_DATA


@pytest.mark.parametrize("mapping", [
    {"USD_JPY": "STRONG_MOMENTUM", "EUR_JPY": "NEUTRAL", "GBP_JPY": None},
    {"USD_JPY": "STRONG_MOMENTUM", "EUR_JPY": "STRONG_MOMENTUM", "GBP_JPY": "NEUTRAL"},
    {"USD_JPY": "NEUTRAL", "EUR_JPY": "CONSOLIDATION"},                 # tie
    {"USD_JPY": "CONSOLIDATION", "EUR_JPY": "NEUTRAL"},                 # tie, reversed
    {"USD_JPY": None, "EUR_JPY": None, "GBP_JPY": None},                # no data
    {"USD_JPY": "⚡ H4 STRONG MOMENTUM", "EUR_JPY": "n/a", "GBP_JPY": "consolidation"},
])
def test_group_vote_parity_with_shipped_runner(mapping):
    """Our vote must equal the production vote for every shape of input."""
    pairs = list(mapping)
    seq = [mapping[p] for p in pairs]

    def fake_item(pair, _m=mapping):
        r = _m.get(pair)
        return None if r is None else {"regime": r}

    with patch.object(v3, "_get_mc_item", side_effect=fake_item):
        assert re.group_vote(seq) == v3._get_group_mc_regime(pairs)


def test_clean_regime_parity_with_shipped_runner():
    for raw in (None, "", "   ", 0, "n/a", "🔹 D NEUTRAL", "⚡ H4 STRONG MOMENTUM",
                "⏳ D CONSOLIDATION RANGE", "momentum only", "garbage"):
        assert re.clean_regime(raw) == v3._clean_mc_regime(raw), raw


def test_persistence_prediction_is_label_h_bars_ago():
    t = pd.date_range("2024-01-01", periods=5, freq="D", tz="UTC")
    df = pd.DataFrame({
        "pair": "A", "close_time": t,
        "label": ["NEUTRAL", "NEUTRAL", "STRONG_MOMENTUM", "STRONG_MOMENTUM", "CONSOLIDATION"],
    })
    out = re.add_predictions(df, "persistence", 2)
    assert out["pred"].iloc[:2].isna().all()
    assert out["pred"].iloc[2:].tolist() == ["NEUTRAL", "NEUTRAL", "STRONG_MOMENTUM"]


def test_metrics_perfect_and_asymmetric_cost():
    y = ["STRONG_MOMENTUM", "NEUTRAL", "CONSOLIDATION"]
    m = re.classification_metrics(y, y)
    assert m["balanced_accuracy"] == 1.0 and m["macro_f1"] == 1.0 and m["weighted_cost"] == 0.0
    # false momentum in a true consolidation is the most expensive error (spec 7.2)
    assert re.classification_metrics(["CONSOLIDATION"], ["STRONG_MOMENTUM"])["weighted_cost"] == 4
    assert re.classification_metrics(["STRONG_MOMENTUM"], ["CONSOLIDATION"])["weighted_cost"] == 3
    assert re.classification_metrics(["NEUTRAL"], ["CONSOLIDATION"])["weighted_cost"] == 2
    assert re.classification_metrics(["STRONG_MOMENTUM"], ["NEUTRAL"])["weighted_cost"] == 1


def test_group_vote_table_uses_declared_pair_order():
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    df = pd.DataFrame([("USD_JPY", t0, "NEUTRAL", "NEUTRAL"),
                       ("EUR_JPY", t0, "CONSOLIDATION", "STRONG_MOMENTUM")],
                      columns=["pair", "close_time", "label", "pred"])
    ab = re.group_vote_table(df, {"JPY": ["USD_JPY", "EUR_JPY"]}, "label", "pred")
    assert ab.loc[0, "label"] == "NEUTRAL"          # tie → first pair (USD_JPY)
    assert ab.loc[0, "pred"] == "NEUTRAL"
    ba = re.group_vote_table(df, {"JPY": ["EUR_JPY", "USD_JPY"]}, "label", "pred")
    assert ba.loc[0, "label"] == "CONSOLIDATION"    # reversed order flips the tie
    assert ba.loc[0, "pred"] == "STRONG_MOMENTUM"


def test_evaluate_levels_per_pair_and_group():
    t = pd.date_range("2024-01-01", periods=3, freq="D", tz="UTC")
    rows = []
    # USD group: model matches truth everywhere
    for ts in t:
        rows += [("EUR_USD", ts, "NEUTRAL", "NEUTRAL"), ("GBP_USD", ts, "STRONG_MOMENTUM", "STRONG_MOMENTUM")]
    # JPY group: model is wrong on one pair, but the group vote is still correct
    for ts in t:
        rows += [("USD_JPY", ts, "NEUTRAL", "NEUTRAL"), ("EUR_JPY", ts, "NEUTRAL", "CONSOLIDATION")]
    df = pd.DataFrame(rows, columns=["pair", "close_time", "label", "pred"])
    groups = {"USD": ["EUR_USD", "GBP_USD"], "JPY": ["USD_JPY", "EUR_JPY"]}
    res = re.evaluate_levels(df, groups)
    assert res["per_pair"]["n"] == len(df)
    assert res["group"]["n"] == 2 * len(t)                       # one vote per group per timestamp
    assert res["per_pair"]["accuracy"] < 1.0                     # EUR_JPY mispredicted
    assert res["group"]["balanced_accuracy"] == 1.0              # group vote recovers it


def test_default_groups_by_quote_ccy():
    g = re.default_groups(["EUR_USD", "GBP_USD", "USD_JPY", "EUR_JPY"])
    assert g == {"JPY": ["EUR_JPY", "USD_JPY"], "USD": ["EUR_USD", "GBP_USD"]}
    assert re.default_groups(["EUR_GBP"]) == {"ALL": ["EUR_GBP"]}   # no JPY/USD/CHF quote


def test_static_agreement_normalises_emoji_regimes(tmp_path):
    """Regression: MC snapshot strings like '🔹 D NEUTRAL' must normalise before the
    comparison, otherwise agreement is spuriously 0%."""
    import label_distribution as ld

    t = pd.date_range("2024-01-01", periods=4, freq="D", tz="UTC")
    v = pd.DataFrame({"pair": "EUR_USD", "close_time": t,
                      "label": ["NEUTRAL", "NEUTRAL", "STRONG_MOMENTUM", "CONSOLIDATION"]})
    s = pd.DataFrame({"timestamp": t, "pair": "EUR_USD",
                      "mc_regime": ["🔹 D NEUTRAL", "🔹 D NEUTRAL",
                                    "⚡ D STRONG MOMENTUM", "⏳ D CONSOLIDATION RANGE"]})
    path = tmp_path / "mc.csv"
    s.to_csv(path, index=False)
    conf, agree, n = ld.static_agreement(v, path)
    assert n == 4
    assert agree == 100.0
    assert list(conf.columns) == list(re.REGIMES)


def test_align_static_preserves_merge_misses(tmp_path):
    """Rows with no MC snapshot before them must stay NaN (excluded), NOT default to NEUTRAL."""
    t = pd.date_range("2024-01-01", periods=4, freq="D", tz="UTC")
    long = pd.DataFrame({"pair": "EUR_USD", "close_time": t, "label": "NEUTRAL"})
    s = pd.DataFrame({"timestamp": [t[2]], "pair": ["EUR_USD"], "mc_regime": ["🔹 D NEUTRAL"]})
    path = tmp_path / "mc.csv"
    s.to_csv(path, index=False)
    out = re.align_static(long, path)
    assert out["static"].iloc[:2].isna().all()
    assert out["static"].iloc[2] == "NEUTRAL"
    assert out["static"].iloc[3] == "NEUTRAL"    # carried forward
