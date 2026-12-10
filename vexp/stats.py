"""Statistics for small, fixed sample sets. The point of vexp is to trade precision for speed on
purpose, so every number says how precise it is:

- `wilson(k, n)`: 95% Wilson interval for an accuracy (good at small n and near 0 / 1).
- `mcnemar(n01, n10)`: exact two-sided McNemar test for two runs on the SAME samples. Paired
  comparison uses only the samples that flipped, so it sees much smaller differences than comparing
  two independent accuracies.
- `halfwidth(n)`: worst-case (p = 0.5) 95% half-width; `vexp budgets` prints it per budget so you
  know what difference each rung of the ladder can and cannot see.
"""
from __future__ import annotations

import math

Z95 = 1.959963984540054


def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def halfwidth(n: int, p: float = 0.5, z: float = Z95) -> float:
    return z * math.sqrt(p * (1 - p) / n) if n else 1.0


def mcnemar(n01: int, n10: int) -> float:
    """Exact two-sided p-value: under H0 each discordant sample flips either way with p = 1/2."""
    n = n01 + n10
    if n == 0:
        return 1.0
    k = min(n01, n10)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def min_significant_flips(alpha: float = 0.05) -> int:
    """Smallest number of one-directional flips (n01 = k, n10 = 0) with exact McNemar p < alpha."""
    k = 1
    while mcnemar(k, 0) >= alpha:
        k += 1
    return k


def verdict(p: float, n_disc: int) -> str:
    if n_disc == 0:
        return "identical on every sample"
    if p < 0.01:
        return "clear difference"
    if p < 0.05:
        return "likely difference"
    return "not distinguishable at this budget (go up the ladder)"
