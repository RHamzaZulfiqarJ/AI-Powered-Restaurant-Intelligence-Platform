"""Exponential reconnect backoff with jitter (pure, deterministic when given an RNG)."""

from __future__ import annotations

import random

from restaurant_ai.camera.config import ReconnectPolicy


def backoff_delay(attempt: int, policy: ReconnectPolicy, rng: random.Random | None = None) -> float:
    """Delay before reconnect ``attempt`` (1-based).

    ``initial * multiplier^(attempt-1)``, capped at ``max_delay_s``, then ± jitter.
    """
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    base = min(policy.initial_delay_s * policy.multiplier ** (attempt - 1), policy.max_delay_s)
    if policy.jitter == 0:
        return base
    rng = rng or random.Random()  # noqa: S311 - jitter, not cryptography
    return base * (1 + rng.uniform(-policy.jitter, policy.jitter))
