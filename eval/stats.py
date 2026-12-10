"""Small, dependency-free statistics helpers for reporting benchmark results honestly.

With 30-50 questions a single question is worth 2-3 percentage points, so every accuracy is reported with a
confidence interval and every mode-vs-mode difference with an exact paired test. "A scored 96%, B scored 94%"
is not a finding when the intervals overlap by 15 points.
"""
from __future__ import annotations

import math
import statistics


def wilson_interval(successes: float, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a proportion, returned in percent. `successes` may be fractional
    (used when repeats are averaged per question)."""
    if n <= 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(100 * max(0.0, centre - half), 1), round(100 * min(1.0, centre + half), 1))


def mcnemar_exact(only_a: int, only_b: int) -> float:
    """Two-sided exact McNemar p-value from the discordant counts (questions only A got right / only B got right).
    Under 'no difference' each discordant question is a fair coin flip."""
    n = only_a + only_b
    if n == 0:
        return 1.0
    k = min(only_a, only_b)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / 2**n
    return round(min(1.0, 2 * tail), 4)


def mean_sd(values: list[float]) -> tuple[float, float]:
    if not values:
        return (0.0, 0.0)
    if len(values) == 1:
        return (round(values[0], 2), 0.0)
    return (round(statistics.mean(values), 2), round(statistics.stdev(values), 2))


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
