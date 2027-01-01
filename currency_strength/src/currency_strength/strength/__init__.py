"""Project-agnostic 28-pair cross-sectional strength core."""
from .matrix import (
    CandleProvider,
    PairConfigProvider,
    PairMomentum,
    StrengthReport,
    TimeEma,
    assert_consistency_subset,
    basket_multiplier,
    build_report,
    compute_ccy_consistency,
    compute_pair_momentum,
    consistency_pairs,
    tf_momentum,
    zscore,
)

__all__ = [
    "CandleProvider",
    "PairConfigProvider",
    "PairMomentum",
    "StrengthReport",
    "TimeEma",
    "assert_consistency_subset",
    "basket_multiplier",
    "build_report",
    "compute_ccy_consistency",
    "compute_pair_momentum",
    "consistency_pairs",
    "tf_momentum",
    "zscore",
]
