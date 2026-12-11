"""EMA offset crossover: two EMAs a small fixed distance apart, long/short on the cross.

The owner's request (2026-12-05): "a 7 and 9 EMA offset crossover, try different offsets,
try 7 and 8, 7 and 9".

What this is, stated so it can be checked: two EMAs whose lengths differ by a small
offset O, and a position that flips when the fast line crosses the slow one. Three
mechanisms are separable and each is measured:

  * **length**  - the slow EMA's period (7, 9, 21, 50...) sets what "trend" means
  * **offset**  - the gap between fast and slow (1, 2, 3...). A 1-point offset crosses
                  constantly; a wide offset trades the regime, not the noise
  * **buffer**  - how far the fast line must clear the slow one to count as a cross. With
                  offset=1 this is the only thing standing between the rule and pure noise

Causality: a position on bar i is decided from bars <= i and filled at i+1's open by the
harness, same as every other family. A same-bar fill would fake the entire result.
"""
from __future__ import annotations


def fam_ema_offset(bars: list[dict], fast: int = 7, offset: int = 2, buffer: float = 0.0,
                   **_):
    """Flip long/short when EMA(fast) crosses EMA(fast + offset) by more than `buffer`.

    `buffer` is a fraction of price: the fast line must exceed the slow one by more than
    `buffer` x close for a long, and fall below by the same for a short. A zero buffer is
    a plain crossover, which on a 1-point offset is dominated by tick noise.
    """
    from .families import ema

    closes = [b["c"] for b in bars]
    fast_n = max(1, int(fast))
    slow_n = fast_n + max(1, int(offset))
    f, s = ema(closes, fast_n), ema(closes, slow_n)
    pos = [0] * len(bars)
    side = 0
    for i in range(1, len(bars)):
        band = buffer * closes[i]
        diff = f[i] - s[i]
        if diff > band:
            side = 1
        elif diff < -band:
            side = -1
        pos[i] = side
    return pos


# The pairs the owner named, plus the neighbourhood needed to see whether 7/9 is special
# or just one point on a slope.
PAIRS = [
    {"fast": 7, "offset": 2, "buffer": 0.0},   # 7 / 9  (the one asked for)
    {"fast": 7, "offset": 1, "buffer": 0.0},   # 7 / 8
    {"fast": 7, "offset": 3, "buffer": 0.0},   # 7 / 10
    {"fast": 5, "offset": 2, "buffer": 0.0},   # 5 / 7
    {"fast": 9, "offset": 2, "buffer": 0.0},   # 9 / 11
    {"fast": 8, "offset": 1, "buffer": 0.0},   # 8 / 9
    {"fast": 12, "offset": 2, "buffer": 0.0},  # 12 / 14
    {"fast": 21, "offset": 2, "buffer": 0.0},  # 21 / 23
    {"fast": 7, "offset": 2, "buffer": 0.0005},  # 7 / 9 with a 5bp buffer
    {"fast": 7, "offset": 2, "buffer": 0.001},
    {"fast": 7, "offset": 2, "buffer": 0.002},
    {"fast": 7, "offset": 1, "buffer": 0.001},   # 7 / 8 with a buffer: noise test
]
