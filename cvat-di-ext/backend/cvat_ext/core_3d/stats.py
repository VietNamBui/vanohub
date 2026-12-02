# SPDX-License-Identifier: MIT
"""
stats.py - Canonical statistical intervals and scoring metrics for 3D quality audit.
"""

from __future__ import annotations

import math


def wilson_interval(
    k: int | float,
    n: int | float,
    *,
    z: float = 1.959963984540054,
    clamp_unit: bool = True,
) -> tuple[float, float]:
    """Calculates Wilson score interval (lower, upper) for binomial successes k out of n trials."""
    if n <= 0:
        return (0.0, 0.0)
    count = float(k)
    total = float(n)
    if clamp_unit:
        count = max(0.0, min(count, total))
    p = count / total
    z2 = z * z
    denom = 1.0 + (z2 / total)
    center = (p + z2 / (2.0 * total)) / denom
    radicand = max(0.0, (p * (1.0 - p) + z2 / (4.0 * total)) / total)
    half = (z / denom) * math.sqrt(radicand)
    lower = max(0.0, center - half)
    upper = min(1.0, center + half) if clamp_unit else center + half
    return (lower, upper)


def linear_sum_assignment(cost_matrix: Any) -> tuple[np.ndarray, np.ndarray]:
    """Hungarian algorithm bipartite matching with greedy fallback when scipy is unavailable."""
    try:
        from scipy.optimize import linear_sum_assignment as _scipy_lsa
        return _scipy_lsa(cost_matrix)
    except (ImportError, AttributeError, Exception):
        import numpy as np
        cost = np.array(cost_matrix, copy=True)
        rows, cols = [], []
        for _ in range(min(cost.shape)):
            r, c = np.unravel_index(np.argmin(cost), cost.shape)
            if cost[r, c] == np.inf:
                break
            rows.append(int(r))
            cols.append(int(c))
            cost[r, :] = np.inf
            cost[:, c] = np.inf
        return np.array(rows, dtype=int), np.array(cols, dtype=int)


def wilson_lower_bound(
    k: int | float,
    n: int | float,
    *,
    z: float = 1.959963984540054,
) -> float:
    """Lower 95% Wilson confidence bound."""
    return wilson_interval(k, n, z=z)[0]
