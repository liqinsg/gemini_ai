"""currency_strength — 共享实现核（零依赖，注入式）。

公开入口：
- ``currency_strength.strength``：28 对横截面强弱核（方案 §7-1）。
- ``currency_strength.scoring``：六分量综合打分核（方案 §7-4，待落地）。

历史 proposal 代码（``currency_strength.utils.composite_strength`` 等）保留为
**懒加载**，避免 ``import currency_strength`` 顶层即触发其依赖链
（否则任一子包 import 都会连带其 SyntaxError）。
"""
from typing import Any

__all__ = ["CompositeStrengthCalculator"]


def __getattr__(name: str) -> Any:
    if name == "CompositeStrengthCalculator":
        from currency_strength.utils.composite_strength import (
            CompositeStrengthCalculator,
        )

        return CompositeStrengthCalculator
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
