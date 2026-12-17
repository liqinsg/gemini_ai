"""统一 28 对 universe（2026-12-17）。

目的
----
让策略链路不再被「直盘 / 交叉盘」的静态 12 对白名单限制，而是把
``mc_data.yml``（Router 校验加载器）里的 **28 对**全部纳入统一的强弱打分与
全局篮子选择（``scheduled_runner_v3._pick_global_basket``）。

本模块只负责「universe 计算 + 报价货币分组派生」，**不直接下单**：

  - ``universe_28()``        → 28 对 OANDA instrument（``EUR_USD`` 形式）；
  - ``extra_pairs(existing)``→ 在 28 对中、但不在 ``existing`` 里的新增对；
  - ``quote_currencies``     → 按出现顺序去重后的报价货币；
  - ``missing_quote_groups`` → 已有交易对、但缺少报价货币分组的 ``(组名, 报价)``。

安全边界
--------
  - 任何异常由调用方吞掉（fail-safe）；本模块自身不抛。
  - 关闭开关 ``UNIFIED_28_ENABLED`` 时调用方根本不调用本模块 → 零行为变化。
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Tuple

try:  # 复用已在观察层验证的 Router 校验加载器
    from utils import strength_matrix_28 as _s28
except Exception:  # pragma: no cover - 环境依赖
    _s28 = None


def universe_28() -> List[str]:
    """28 对 OANDA instrument（``EUR_USD`` 形式）；不可用 → ``[]``。"""
    if _s28 is None:
        return []
    try:
        return [str(p) for p in _s28.load_universe()]
    except Exception:
        return []


def extra_pairs(existing: Iterable[str]) -> List[str]:
    """在 28 对 universe 中、但不在 ``existing`` 里的新增对（保持 universe 顺序）。"""
    seen = {str(p) for p in existing}
    return [p for p in universe_28() if p not in seen]


def quote_currencies(pairs: Iterable[str]) -> List[str]:
    """按出现顺序去重，返回每个交易对的报价货币（第二段）。"""
    out: List[str] = []
    for p in pairs:
        parts = str(p).split("_")
        if len(parts) != 2:
            continue
        q = parts[1]
        if q and q not in out:
            out.append(q)
    return out


def missing_quote_groups(
    pairs: Iterable[str], groups: Dict[str, dict]
) -> List[Tuple[str, str]]:
    """返回 ``(group_name, quote_ccy)``：有交易对、却缺少对应报价货币分组的项。

    组名 = 报价货币代码；tag_prefix 由调用方按 ``{QUOTE}-STRENGTH`` 统一派生，
    与既有 JPY/USD/CHF 组保持一致，从而复用同一条 tag 归属 / 敞口统计链路。
    """
    have = {
        str(cfg.get("quote_ccy"))
        for cfg in groups.values()
        if isinstance(cfg, dict) and cfg.get("quote_ccy")
    }
    return [(q, q) for q in quote_currencies(pairs) if q not in have]


def expand_universe(
    pairs: Iterable[str],
    groups: Dict[str, dict],
    tag_prefix_fmt: str = "{quote}-STRENGTH",
) -> Tuple[List[str], Dict[str, dict]]:
    """计算「统一 28 对」扩展结果（纯函数，不修改入参）。

    返回 ``(added_pairs, added_groups)``：
      - ``added_pairs``  — 需要追加进 STRENGTH_PAIRS 的对（保持 universe 顺序）；
      - ``added_groups`` — 需要新增的分组 ``{group_name: {quote_ccy, tag_prefix}}``，
        与既有 JPY/USD/CHF 组同构（tag_prefix 默认 ``{QUOTE}-STRENGTH``）。

    调用方（scheduled_runner_v3）负责真正写回 config / _strategy_groups；本函数
    只做纯计算，便于离线单测与回滚验证。
    """
    _pairs = [str(p) for p in pairs]
    added_pairs = extra_pairs(_pairs)
    missing = missing_quote_groups(_pairs + added_pairs, groups)
    added_groups = {
        _g: {
            "quote_ccy": _q,
            "tag_prefix": tag_prefix_fmt.format(quote=_q),
        }
        for _g, _q in missing
    }
    return added_pairs, added_groups
