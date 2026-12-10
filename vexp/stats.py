"""Statistics for small, fixed sample sets. The point of vexp is to trade precision for speed on
purpose, so every number says how precise it is:

- `wilson(k, n)`: 95% Wilson interval for an accuracy (good at small n and near 0 / 1).
- `mcnemar(n01, n10)`: exact two-sided McNemar test for two runs on the SAME samples. Paired
  comparison uses only the samples that flipped, so it sees much smaller differences than comparing
  two independent accuracies.
- `cluster_bootstrap_delta(...)`: 95% CI of a paired accuracy difference that resamples whole groups
  (images, passages), for benches whose samples share a `group_key`: McNemar assumes independent
  samples, which questions on one image are not.
- `halfwidth(n)`: worst-case (p = 0.5) 95% half-width; `vexp budgets` prints it per budget so you
  know what difference each rung of the ladder can and cannot see.
"""
from __future__ import annotations

import math
import random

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


def cluster_bootstrap_delta(diffs: dict[str, list[int]], reps: int = 2000, seed: int = 0) -> dict:
    """diffs: group -> per-sample (B correct - A correct). 95% percentile CI of the mean difference,
    resampling groups with replacement. Ported from binbench minibench/metrics.py @7320e2a."""
    ids = sorted(diffs)
    if len(ids) < 2:
        return {"lo": None, "hi": None, "n_groups": len(ids)}
    rng = random.Random(seed)
    vals = []
    for _ in range(reps):
        d = [x for g in (rng.choice(ids) for _ in ids) for x in diffs[g]]
        vals.append(sum(d) / len(d))
    vals.sort()
    return {"lo": vals[int(0.025 * reps)], "hi": vals[int(0.975 * reps) - 1], "n_groups": len(ids), "reps": reps}
