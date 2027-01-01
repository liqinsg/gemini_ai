"""28-pair cross-sectional strength matrix — **shim（薄适配层）**.

本文件**不再**持有实现；计算逻辑已收敛到零依赖共享核
``currency_strength.strength``（见
``docs/STRENGTH28_SHARED_CORE_PLAN_20261230.md`` §6.1 / §7-3）。

职责划分：
  - **共享核**：所有纯计算（tf_momentum / z-score / EMA / consistency / 报告）。
  - **本 shim（项目侧适配）**：注入项目相关的东西——取数
    (:func:`default_provider`)、universe (:func:`load_universe`)、时间框架模板
    (:func:`pair_config`)、日志/状态路径、env 开关（:func:`enabled` /
    :func:`basket_weight`）。

公开 API（函数名 / 常量 / 类）与迁移前**逐一同名保留**，故
``scheduled_runner_v3.py`` / ``utils/unified_universe.py`` 等调用点**零改动**。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

try:  # PyYAML 仅在 universe 加载时需要
    import yaml
except ImportError:  # pragma: no cover - 环境依赖
    yaml = None

# Router 主干提供 pair 时间框架模板（导入失败时用内置兜底）。
try:  # v1.1.5 主干优先；旧 v1.1.4 仅本地回退
    from global_portfolio_router_v1_1_5 import get_pair_config as _router_pair_config

    _ROUTER_CONFIG_AVAILABLE = True
except Exception:  # pragma: no cover
    try:
        from global_portfolio_router_v1_1_4 import get_pair_config as _router_pair_config

        _ROUTER_CONFIG_AVAILABLE = True
    except Exception:
        _router_pair_config = None
        _ROUTER_CONFIG_AVAILABLE = False

# ---------- 共享核（实现来源） ----------
from currency_strength import strength as _core
from currency_strength.strength import (
    CandleProvider,
    PairMomentum,
    StrengthReport,
    assert_consistency_subset as _core_assert_consistency_subset,
    compute_ccy_consistency as _core_compute_ccy_consistency,
    compute_pair_momentum as _core_compute_pair_momentum,
    consistency_pairs as _core_consistency_pairs,
    tf_momentum,
    zscore,
)
from currency_strength.strength.matrix import (
    _bucketize,
    _pair_trend,
    _true_range_atr,
    _weighted_mean,
)
from currency_strength.strength import matrix as _core_m

# 可调常量（与共享核默认值一致；env 覆盖见 enabled()/basket_weight()）
SHORT_TFS = _core_m.SHORT_TFS
LONG_TFS = _core_m.LONG_TFS
TF_GRANULARITY = _core_m.TF_GRANULARITY
MIN_PAIRS = _core_m.MIN_PAIRS
REQUIRED_CCY = _core_m.REQUIRED_CCY
CONSISTENCY_CCY = _core_m.CONSISTENCY_CCY
CONSISTENCY_PAIR_COUNT = _core_m.CONSISTENCY_PAIR_COUNT
DEFAULT_CONSISTENCY = _core_m.DEFAULT_CONSISTENCY
HALF_LIFE_SEC = _core_m.HALF_LIFE_SEC
CLIP_MULT_LOW, CLIP_MULT_HIGH = _core_m.CLIP_MULT_LOW, _core_m.CLIP_MULT_HIGH
CANDLE_COUNT = _core_m.CANDLE_COUNT
MIN_CANDLES = _core_m.MIN_CANDLES
DEFAULT_BASKET_WEIGHT = 0.15

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
STATE_PATH = LOG_DIR / "strength_28_state.json"
UNIVERSE_PATH = Path(os.environ.get("PAIRS_DATA_PATH", str(ROOT / "trading_data.yml")))


def _truthy(raw: Optional[str], default: bool) -> bool:
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "t", "yes", "y", "on")


def enabled() -> bool:
    """影子/观察层总开关：env 优先，默认开。"""
    return _truthy(os.environ.get("STRENGTH_28_ENABLED"), True)


def basket_weight() -> float:
    """篮子排序融合权重；0 = 只记录不参与排序。"""
    raw = os.environ.get("STRENGTH_28_BASKET_WEIGHT")
    try:
        w = float(raw) if raw not in (None, "") else DEFAULT_BASKET_WEIGHT
    except ValueError:
        w = DEFAULT_BASKET_WEIGHT
    return max(0.0, min(1.0, w))


# ---------- universe ----------
def _normalize(inst: str) -> Optional[str]:
    s = str(inst).strip().upper().replace("/", "").replace("_", "")
    if len(s) == 6 and s.isalpha():
        return f"{s[:3]}_{s[3:]}"
    return None


def _fallback_universe(path: Path) -> List[str]:
    if yaml is None or not path.exists():
        return []
    try:
        cfg = yaml.safe_load(path.read_text()) or {}
        raw = cfg.get("pairs") or []
    except Exception:
        return []
    out: List[str] = []
    for item in raw:
        inst = _normalize(item)
        if inst and inst not in out:
            out.append(inst)
    return out


def load_universe(path: Optional[str] = None) -> List[str]:
    """28 对 OANDA instrument 列表（EUR_USD 形式）。优先 Router 校验加载器。"""
    path = path or str(UNIVERSE_PATH)
    for _mod in ("global_portfolio_router_v1_1_5", "global_portfolio_router_v1_1_4"):
        try:
            mod = __import__(_mod, fromlist=["load_universe"])
            loaded = mod.load_universe()
            if loaded:
                return loaded
        except Exception:
            continue
    return _fallback_universe(Path(path))


# ---------- 模板配置 ----------
def pair_config(inst: str) -> Dict[str, Any]:
    slash = inst.replace("_", "/")
    if _ROUTER_CONFIG_AVAILABLE:
        try:
            return _router_pair_config(slash)
        except Exception:
            pass
    return {"primary": "H1", "confirm": ["H4"], "weights": {"H1": 0.4, "H4": 0.6}}


# ---------- 计算（转发共享核，注入项目 pair_config / universe） ----------
def compute_pair_momentum(inst: str, provider: CandleProvider) -> Optional[PairMomentum]:
    return _core_compute_pair_momentum(inst, provider, pair_config)


class TimeEma(_core.TimeEma):
    """项目默认把状态持久化到 ``STATE_PATH``（共享核默认纯内存）。"""

    def __init__(self, state_path: Path = STATE_PATH, half_life_sec: float = HALF_LIFE_SEC):
        super().__init__(state_path=state_path, half_life_sec=half_life_sec)


def consistency_pairs(universe: Optional[List[str]] = None) -> List[str]:
    return _core_consistency_pairs(list(universe) if universe is not None else load_universe())


def assert_consistency_subset(universe: Optional[List[str]] = None) -> bool:
    return _core_assert_consistency_subset(
        list(universe) if universe is not None else load_universe()
    )


def compute_ccy_consistency(pair_momentum, universe: Optional[List[str]] = None):
    return _core_compute_ccy_consistency(
        pair_momentum, list(universe) if universe is not None else load_universe()
    )


# ---------- 默认 provider（接入 runner 已验证的 OANDA 客户端） ----------
def default_provider(inst: str, tf: str) -> Optional[Dict[str, np.ndarray]]:
    """经 utils.trading_core.get_candles（complete bars，带重试）取数。"""
    try:
        from utils.trading_core import get_candles

        candles = get_candles(inst, tf, CANDLE_COUNT)
    except Exception as e:  # pragma: no cover - 网络/凭据环境相关
        print(f"[STRENGTH28] provider {inst} {tf} failed: {e}")
        return None
    if not candles:
        return None
    try:
        return {
            "h": np.array([float(c["mid"]["h"]) for c in candles]),
            "l": np.array([float(c["mid"]["l"]) for c in candles]),
            "c": np.array([float(c["mid"]["c"]) for c in candles]),
        }
    except Exception:
        return None


def build_report(
    provider: Optional[CandleProvider] = None,
    universe: Optional[List[str]] = None,
    ema: Optional[_core.TimeEma] = None,
    now: Optional[float] = None,
) -> StrengthReport:
    return _core.build_report(
        provider or default_provider,
        universe if universe is not None else load_universe(),
        pair_config=pair_config,
        ema=ema or TimeEma(),
        now=now,
    )


def append_record(record: Dict[str, Any]) -> Optional[Path]:
    """影子日志：按日期追加 JSONL（分析副产品，不参与交易决策）。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        day = record.get("ts", "")[:10].replace("-", "") or "unknown"
        path = LOG_DIR / f"strength_28_{day}.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return path
    except Exception as e:
        print(f"[STRENGTH28] append_record failed: {e}")
        return None


def safe_compute(
    provider: Optional[CandleProvider] = None,
    write_log: bool = True,
) -> Optional[StrengthReport]:
    """fail-safe 入口：异常或零可用数据返回 ``None``，调用方保持原行为。"""
    try:
        report = build_report(provider=provider)
        if report.pairs_done == 0:
            print("[STRENGTH28] no usable pair data this cycle → skipped (no change)")
            return None
        if write_log:
            append_record(report.to_record())
        return report
    except Exception as e:
        print(f"[STRENGTH28] safe_compute disabled this cycle: {type(e).__name__}: {e}")
        return None


def basket_multiplier(report: Optional[StrengthReport], inst: str, side: str) -> float:
    """供 _pick_global_basket 使用：0.5–1.5 截断的排序乘子；无报告/覆盖不全 → 1.0。"""
    return _core.basket_multiplier(report, inst, side, basket_weight())


def main() -> int:  # pragma: no cover - CLI 手动验证入口
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except Exception:
        pass
    report = safe_compute()
    if report is None:
        print("[STRENGTH28] no report (provider/credentials unavailable)")
        return 1
    print(report.ranking_lines())
    print(f"[STRENGTH28] pairs={report.pairs_done}/{report.pairs_total} "
          f"errors={len(report.errors)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
