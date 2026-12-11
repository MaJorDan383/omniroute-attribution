"""Heikin-Ashi variants: five distinct mechanics, not five tunings of one.

The lab already had `ha_trend` - N consecutive bullish/bearish candles with no opposing
wick. That is one reading of a chart type that traders actually use four or five
different ways, and it was never tested against a benign control to see whether the
"clean candle" condition does any work at all.

Each variant below is a *different claim*, with the premise stated so it can fail:

  ha_trend      N clean candles in a row (the existing baseline, reproduced here so the
                comparison is like-for-like)
  ha_flip       enter on the first HA colour change only. The claim is that the *turn*
                carries the information and waiting for N confirms away the move.
  ha_wick       enter when a candle loses its lower wick (bullish) or upper wick
                (bearish). This is the "trend is gaining conviction" reading - the wick
                fading is the signal, not the colour.
  ha_body       enter when the HA body expands for two consecutive bars, ignoring wicks
                entirely. Tests whether body momentum alone is the mechanism.
  ha_control    N consecutive candles computed on RAW candles rather than Heikin-Ashi,
                everything else identical. This is the null: if ha_trend cannot beat
                its own raw-candle twin, the smoothing is decoration.

Causality: bar i uses only bars <= i. Heikin-Ashi open/close are recursive by
construction, so they are computed forward and never referenced ahead.
"""
from __future__ import annotations


def heikin(bars: list[dict]) -> dict:
    """Heikin-Ashi open/high/low/close series, computed once, forward-only."""
    n = len(bars)
    ha_o = [0.0] * n
    ha_h = [0.0] * n
    ha_l = [0.0] * n
    ha_c = [0.0] * n
    for i, b in enumerate(bars):
        ha_c[i] = (b["o"] + b["h"] + b["l"] + b["c"]) / 4.0
        ha_o[i] = ((b["o"] + b["c"]) / 2.0) if i == 0 else ((ha_o[i - 1] + ha_c[i - 1]) / 2.0)
        ha_h[i] = max(b["h"], ha_o[i], ha_c[i])
        ha_l[i] = min(b["l"], ha_o[i], ha_c[i])
    return {"o": ha_o, "h": ha_h, "l": ha_l, "c": ha_c}


def _clean(series: dict, i: int) -> int:
    """+1 a clean bullish candle, -1 a clean bearish one, 0 otherwise.

    "Clean" is the existing family's definition: the candle closed in its direction AND
    left no wick on the trailing side.
    """
    o, h, l, c = series["o"][i], series["h"][i], series["l"][i], series["c"][i]
    if c > o and l >= min(o, c):
        return 1
    if c < o and h <= max(o, c):
        return -1
    return 0


def fam_ha_trend(bars: list[dict], n: int = 3, **_):
    """Baseline: N clean candles in a row, flattened after two opposing ones."""
    series = heikin(bars)
    pos, bull, bear = [0] * len(bars), 0, 0
    for i in range(len(bars)):
        kind = _clean(series, i)
        bull = bull + 1 if kind > 0 else 0
        bear = bear + 1 if kind < 0 else 0
        prev = pos[i - 1] if i else 0
        if bull >= n:
            pos[i] = 1
        elif bear >= n:
            pos[i] = -1
        else:
            pos[i] = 0 if (prev == 1 and bear >= 2) or (prev == -1 and bull >= 2) else prev
    return pos


def fam_ha_control(bars: list[dict], n: int = 3, **_):
    """The null: the same rule on RAW candles. If Heikin-Ashi adds nothing, this matches."""
    raw = {"o": [b["o"] for b in bars], "h": [b["h"] for b in bars],
           "l": [b["l"] for b in bars], "c": [b["c"] for b in bars]}
    pos, bull, bear = [0] * len(bars), 0, 0
    for i in range(len(bars)):
        kind = _clean(raw, i)
        bull = bull + 1 if kind > 0 else 0
        bear = bear + 1 if kind < 0 else 0
        prev = pos[i - 1] if i else 0
        if bull >= n:
            pos[i] = 1
        elif bear >= n:
            pos[i] = -1
        else:
            pos[i] = 0 if (prev == 1 and bear >= 2) or (prev == -1 and bull >= 2) else prev
    return pos


def fam_ha_flip(bars: list[dict], max_bars: int = 0, **_):
    """Enter on the first colour change; stay until the colour flips back.

    The claim: the turn is the information, and waiting for consecutive candles arrives
    after most of the move. This trades far more often than ha_trend by construction.
    """
    series = heikin(bars)
    pos = [0] * len(bars)
    side, held = 0, 0
    for i in range(1, len(bars)):
        colour = 1 if series["c"][i] > series["o"][i] else (-1 if series["c"][i] < series["o"][i] else 0)
        if colour == 0:
            pos[i] = pos[i - 1]
            continue
        if side == 0:
            if colour != (1 if series["c"][i - 1] > series["o"][i - 1] else -1):
                side, held = colour, 0
        elif colour != side:
            side, held = colour, 0      # flip straight to the other side
        else:
            held += 1
            if max_bars and held >= max_bars:
                side, held = 0, 0
        pos[i] = side
    return pos


def fam_ha_wick(bars: list[dict], wlook: int = 20, thin: float = 0.25, **_):
    """Enter when the trailing wick thins, not when the colour changes.

    A bullish trend that is *gaining conviction* leaves less lower wick each bar. `thin`
    is the fraction of the trailing mean wick below which the wick counts as gone.
    """
    series = heikin(bars)
    n = len(bars)
    pos = [0] * n
    wicks_up, wicks_dn = [0.0] * n, [0.0] * n
    for i in range(n):
        o, h, l, c = series["o"][i], series["h"][i], series["l"][i], series["c"][i]
        body_lo, body_hi = min(o, c), max(o, c)
        wicks_up[i] = max(0.0, h - body_hi)     # upper wick
        wicks_dn[i] = max(0.0, body_lo - l)     # lower wick
    side = 0
    for i in range(wlook, n):
        lo_mean = sum(wicks_dn[i - wlook:i]) / wlook or 1e-9
        hi_mean = sum(wicks_up[i - wlook:i]) / wlook or 1e-9
        bullish = series["c"][i] > series["o"][i]
        bearish = series["c"][i] < series["o"][i]
        if side == 0:
            if bullish and wicks_dn[i] <= thin * lo_mean:
                side = 1
            elif bearish and wicks_up[i] <= thin * hi_mean:
                side = -1
        else:
            colour = 1 if bullish else (-1 if bearish else 0)
            if colour and colour != side:
                side = 0
        pos[i] = side
    return pos


def fam_ha_body(bars: list[dict], grow: float = 1.0, **_):
    """Enter when the HA body expands for two bars; ignore wicks entirely."""
    series = heikin(bars)
    n = len(bars)
    pos = [0] * n
    body = [abs(series["c"][i] - series["o"][i]) for i in range(n)]
    side = 0
    for i in range(2, n):
        bullish = series["c"][i] > series["o"][i]
        bearish = series["c"][i] < series["o"][i]
        growing = body[i] >= grow * body[i - 1] and body[i - 1] >= grow * body[i - 2]
        if side == 0:
            if bullish and growing:
                side = 1
            elif bearish and growing:
                side = -1
        else:
            colour = 1 if bullish else (-1 if bearish else 0)
            if colour and colour != side:
                side = 0
        pos[i] = side
    return pos


VARIANTS = {
    "ha_trend": (fam_ha_trend, {"n": 3}),
    "ha_control": (fam_ha_control, {"n": 3}),
    "ha_flip": (fam_ha_flip, {"max_bars": 0}),
    "ha_wick": (fam_ha_wick, {"wlook": 20, "thin": 0.25}),
    "ha_body": (fam_ha_body, {"grow": 1.0}),
}

# What to sweep for each variant. Bounded, and each knob changes the *claim*, not just a
# number: n is how much confirmation, max_bars whether the turn is held through chop,
# thin is how gone a wick must be, grow is how much expansion counts.
GRID = {
    "ha_trend": [{"n": v} for v in (1, 2, 3, 4, 5)],
    "ha_control": [{"n": v} for v in (1, 2, 3, 4, 5)],
    "ha_flip": [{"max_bars": v} for v in (0, 6, 12, 24)],
    "ha_wick": [{"thin": t} for t in (0.1, 0.25, 0.5)],
    "ha_body": [{"grow": g} for g in (0.8, 1.0, 1.3)],
}
