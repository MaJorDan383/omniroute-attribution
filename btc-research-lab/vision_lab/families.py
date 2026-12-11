"""Rule families ported from the two referenced repos, on one executor.

Sources, and what was kept vs simplified:
  * je-suis-tm/quant-trading — "MACD Oscillator" (SMA cross flip), "Awesome
    Oscillator" (median-price EMA cross), "Bollinger Bands Pattern Recognition"
    (walking-the-band), "RSI Pattern Recognition" (30/70 reversion),
    "Parabolic SAR" (trend flip), "Heikin-Ashi" (trend candles).
  * aceri/tradingview_pinescript — used for cross-checking indicator
    definitions (AO, MultiRSI, linreg MACD); no strategy code is copied verbatim.

Every family is reduced to a target position per bar (-1/0/+1) decided on that
bar's close and executed at the next open, so all of them face identical fills,
fees and risk sizing. That is what makes their numbers comparable.
"""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right, insort

from . import alpha, costmodel, scalp


# ---------------------------------------------------------------- indicators
def sma(vals, n):
    out, s = [], 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        out.append(s / min(i + 1, n))
    return out


def ema(vals, n):
    k = 2 / (n + 1)
    out, e = [], vals[0]
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def rsi(vals, n=14):
    gains, losses = [], []
    out = [50.0] * len(vals)
    ag = al = 0.0
    for i in range(1, len(vals)):
        d = vals[i] - vals[i - 1]
        g, l = max(d, 0.0), max(-d, 0.0)
        gains.append(g)
        losses.append(l)
        if i < n:
            ag = sum(gains) / len(gains)
            al = sum(losses) / len(losses)
        else:
            ag = (ag * (n - 1) + g) / n
            al = (al * (n - 1) + l) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def dmi(bars, n=14):
    """Wilder's directional movement: +DI, -DI, ADX, and whether each bar is readable.

    Lead (huypq6/gtic-bot, ``app/strategy/strategies/adx_dmi.py``, found by the
    discovery sweep on 2026-12-05): the trend's *strength* is a separate reading
    from its direction. +DI/-DI say which way the market is being pushed, ADX says
    how hard, so a rule may take a direction signal only while ADX is high and sit
    out the sideways tape where a channel rule whipsaws.

    That is the question the SUPER Trend rule has never been asked. Its own record
    says the profit is a handful of enormous trends and it is flat the rest of the
    time, which is what chop looks like. A strength reading is the standard way to
    name that chop, so it is measured here as a gate arm on that rule rather than
    assumed to help or hurt.

    ``ready`` is returned beside the values because ADX needs ``2n`` bars to seed
    and a zero during warmup is not "weak trend", it is "no reading". A filter that
    could not tell those apart would hand the mirror arm every warmup bar.

    Causality: bar i's reading uses bars <= i only (a Wilder average of strictly
    prior movements), so the gate never reads the bar it is judging.
    """
    N = len(bars)
    plus_di = [0.0] * N
    minus_di = [0.0] * N
    adx = [0.0] * N
    ready = [False] * N
    n = max(1, int(n))
    if N < 2 * n + 2:
        return plus_di, minus_di, adx, ready
    tr = [0.0] * N
    up_dm = [0.0] * N
    dn_dm = [0.0] * N
    for i in range(1, N):
        h, l, prev_close = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        tr[i] = max(h - l, abs(h - prev_close), abs(l - prev_close))
        up = h - bars[i - 1]["h"]
        dn = bars[i - 1]["l"] - l
        up_dm[i] = up if (up > dn and up > 0) else 0.0
        dn_dm[i] = dn if (dn > up and dn > 0) else 0.0
    # Wilder's running sums, seeded on the first n movements and smoothed after.
    sum_tr = sum(tr[1:n + 1])
    sum_up = sum(up_dm[1:n + 1])
    sum_dn = sum(dn_dm[1:n + 1])
    dx = [0.0] * N
    for i in range(n, N):
        if i > n:
            sum_tr += tr[i] - sum_tr / n
            sum_up += up_dm[i] - sum_up / n
            sum_dn += dn_dm[i] - sum_dn / n
        p = 100.0 * sum_up / sum_tr if sum_tr else 0.0
        m = 100.0 * sum_dn / sum_tr if sum_tr else 0.0
        plus_di[i], minus_di[i] = p, m
        total = p + m
        dx[i] = 100.0 * abs(p - m) / total if total else 0.0
    level = sum(dx[n:2 * n]) / n
    adx[2 * n - 1] = level
    ready[2 * n - 1] = True
    for i in range(2 * n, N):
        level = (level * (n - 1) + dx[i]) / n
        adx[i] = level
        ready[i] = True
    return plus_di, minus_di, adx, ready


def rolling_sd(vals, n=20):
    """Rolling population standard deviation over the trailing ``n`` values.

    `stdev_bands` recomputes its window per bar, which is O(n * window) and was
    fine for the handful of families that used it. This one is O(n) with running
    sums, because the squeeze family changes its band width on *every* bar and
    compares that width with the previous bar's — on 192,000 bars of 15-minute
    tape the naive form would have dominated the run.
    """
    n = max(1, int(n))
    out, s, s2 = [], 0.0, 0.0
    for i, v in enumerate(vals):
        s += v
        s2 += v * v
        if i >= n:
            old = vals[i - n]
            s -= old
            s2 -= old * old
        k = min(i + 1, n)
        mean = s / k
        var = s2 / k - mean * mean
        out.append(math.sqrt(var) if var > 0 else 0.0)
    return out


def alma(vals, n=21, offset=0.85, sigma=6.0):
    """Arnaud Legoux moving average: a Gaussian-weighted mean biased to recent bars.

    The lab had no ALMA before this: every average here is an SMA or an EMA, and
    the difference is not cosmetic. An EMA's weights decay geometrically from the
    newest bar; ALMA's are a Gaussian bell whose *peak* sits at ``offset`` of the
    window (0.85 means the centre of mass is near the new end), so a single
    outlier a few bars back is discounted much harder than an EMA would while the
    average still lags less than an SMA. The squeeze lead is built entirely on
    ALMA bands, and a band that is not ALMA is a different band, so the indicator
    had to exist before the rule could be measured as written.

    Values before the window is full reuse the oldest bar, which is the same
    warm-up convention `sma` above uses; both settle well before any rule reads
    them.
    """
    n = max(1, int(n))
    if n == 1:
        return list(vals)
    # Weights are indexed OLDEST-FIRST, matching the reference ALMA definition: index 0
    # is the oldest bar in the window and n-1 the newest, so the Gaussian peak at
    # m = offset*(n-1) sits near the recent end when offset is 0.85.
    #
    # The original enumerated `j` as "bars back from the newest" while m counted from the
    # OLDEST bar, so with offset=0.85 the peak landed on the wrong end and the average
    # lagged MORE than an SMA: measured 2026-12-06 on a step from 100 to 110 the ALMA
    # read 100.002 where the SMA read 102.381. Every squeezebox cell measured before this
    # fix was measured on a band that was not the ALMA the lead describes.
    m = float(offset) * (n - 1)
    s = n / max(1e-9, float(sigma))
    raw = [math.exp(-((i - m) ** 2) / (2.0 * s * s)) for i in range(n)]
    tot = sum(raw) or 1.0
    w = [x / tot for x in raw]
    out = []
    for i in range(len(vals)):
        acc = 0.0
        for idx in range(n):                 # idx 0 = oldest bar in the window
            k = i - (n - 1 - idx)            # ... which sits n-1-idx bars back
            acc += w[idx] * (vals[k] if k >= 0 else vals[0])
        out.append(acc)
    return out


def stdev_bands(vals, n=20, k=2.0):
    mid, up, lo = [], [], []
    for i in range(len(vals)):
        w = vals[max(0, i - n + 1):i + 1]
        m = sum(w) / len(w)
        var = sum((x - m) ** 2 for x in w) / max(1, len(w) - 1)
        sd = math.sqrt(var)
        mid.append(m)
        up.append(m + k * sd)
        lo.append(m - k * sd)
    return mid, up, lo


def psar(bars, af0=0.02, step=0.02, afmax=0.2):
    """Standard Wilder / TradingView Parabolic SAR."""
    n = len(bars)
    out = [0] * n
    if n < 3:
        return out
    bull = bars[1]["c"] >= bars[0]["c"]
    af = af0
    ep = bars[1]["h"] if bull else bars[1]["l"]
    sar = bars[0]["l"] if bull else bars[0]["h"]
    for i in range(1, n):
        sar = sar + af * (ep - sar)
        if bull:
            if bars[i]["l"] < sar:
                bull, sar, ep, af = False, ep, bars[i]["l"], af0
            else:
                if bars[i]["h"] > ep:
                    ep, af = bars[i]["h"], min(af + step, afmax)
        else:
            if bars[i]["h"] > sar:
                bull, sar, ep, af = True, ep, bars[i]["h"], af0
            else:
                if bars[i]["l"] < ep:
                    ep, af = bars[i]["l"], min(af + step, afmax)
        out[i] = 1 if bull else -1
    return out


# ------------------------------------------------------------------ families
def fam_sma_cross(bars, fast=9, slow=21, **_):
    c = [b["c"] for b in bars]
    f, s = sma(c, fast), sma(c, slow)
    return [1 if f[i] >= s[i] else 0 for i in range(len(bars))]


def fam_ao_cross(bars, fast=5, slow=34, **_):
    med = [(b["h"] + b["l"]) / 2 for b in bars]
    f, s = ema(med, fast), ema(med, slow)
    return [1 if f[i] >= s[i] else 0 for i in range(len(bars))]


def fam_bb_walk(bars, n=20, k=2.0, confirm=3, **_):
    c = [b["c"] for b in bars]
    mid, up, lo = stdev_bands(c, n, k)
    pos, run_up, run_dn = [0] * len(bars), 0, 0
    for i in range(len(bars)):
        run_up = run_up + 1 if c[i] > up[i] else 0
        run_dn = run_dn + 1 if c[i] < lo[i] else 0
        if run_up >= confirm:
            pos[i] = 1
        elif run_dn >= confirm:
            pos[i] = -1
        elif pos[i - 1] if i else 0:
            prev = pos[i - 1]
            if (prev == 1 and c[i] < mid[i]) or (prev == -1 and c[i] > mid[i]):
                pos[i] = 0
            else:
                pos[i] = prev
    return pos


def fam_rsi_reversion(bars, n=14, low=30, high=70, **_):
    c = [b["c"] for b in bars]
    r = rsi(c, n)
    pos = [0] * len(bars)
    for i in range(1, len(bars)):
        if pos[i - 1] == 0:
            if r[i - 1] < low <= r[i]:
                pos[i] = 1
            elif r[i - 1] > high >= r[i]:
                pos[i] = -1
        else:
            prev = pos[i - 1]
            if (prev == 1 and r[i] > 50) or (prev == -1 and r[i] < 50):
                pos[i] = 0
            elif (prev == 1 and r[i] > high) or (prev == -1 and r[i] < low):
                pos[i] = 0
            else:
                pos[i] = prev
    return pos


def fam_ha_trend(bars, n=3, **_):
    """Heikin-Ashi trend: consecutive bullish/bearish candles with no opposing wick."""
    pos = [0] * len(bars)
    ha_o = ha_c = None
    bull = bear = 0
    for i, b in enumerate(bars):
        if ha_o is None:
            ha_c = (b["o"] + b["h"] + b["l"] + b["c"]) / 4
            ha_o = (b["o"] + b["c"]) / 2
        else:
            ha_c = (b["o"] + b["h"] + b["l"] + b["c"]) / 4
            ha_o = (ha_o + ha_c) / 2
        up = ha_c > ha_o and b["l"] >= min(ha_o, ha_c)
        dn = ha_c < ha_o and b["h"] <= max(ha_o, ha_c)
        bull = bull + 1 if up else 0
        bear = bear + 1 if dn else 0
        prev = pos[i - 1] if i else 0
        if bull >= n:
            pos[i] = 1
        elif bear >= n:
            pos[i] = -1
        else:
            pos[i] = 0 if (prev == 1 and bear >= 2) or (prev == -1 and bull >= 2) else prev
    return pos


def fam_psar(bars, **_):
    return psar(bars)


def fam_keltner_break(bars, n=20, mult=2.0, atr_n=20, arm="both", **_):
    """Keltner channel breakout: an EMA basis plus an ATR envelope, exit at the basis.

    Lead (queued 2026-12-08 as `keltner_breakout`): the band that matters is
    volatility-scaled, so the same rule keeps its meaning when the tape's ATR
    triples — a fixed-percent channel does not. The entry is a *close* outside the
    envelope (not a wick) and the exit is the basis, which is a different exit from
    every band family here: `bb_walk` rides the band and exits on a mid-line cross
    only after a run of closes, this one leaves on the first close back inside.

    The ATR length is separate from the EMA length on purpose: `n` sets how fast the
    basis follows price and `atr_n` how noisy the envelope is, and the lead's own
    script exposes them as two inputs. `arm="long"` is the literal lead (longs
    only); the symmetric perp version is the default because the mirror costs
    nothing to measure and the short side is a separate claim.
    """
    c = [b["c"] for b in bars]
    basis = alpha._ema(c, int(n))
    at = alpha._atr(bars, int(atr_n))
    N = len(bars)
    pos = [0] * N
    for i in range(N):
        prev = pos[i - 1] if i else 0
        if prev == 1:
            pos[i] = 0 if c[i] < basis[i] else 1
        elif prev == -1:
            pos[i] = 0 if c[i] > basis[i] else -1
        elif at[i] > 0:
            if c[i] > basis[i] + mult * at[i]:
                pos[i] = 1
            elif c[i] < basis[i] - mult * at[i] and arm != "long":
                pos[i] = -1
    return pos


def fam_macd_hist(bars, fast=12, slow=26, signal=9, arm="long", **_):
    """MACD histogram sign, not the line cross.

    Lead (queued 2026-12-08 as `macd_hist`): a line cross fires on the *first* bar the
    two averages touch, which is where a chopping tape whipsaws; the histogram
    (MACD minus its own signal line) only turns positive once the gap is widening, so
    the same trend is entered later and shaken out less. That is the whole claim and
    it is falsifiable: if the later entry does not pay for the missed move, this rule
    loses to `sma_cross` and says so.

    `arm="long"` is the lead as written (long while the histogram is positive, flat
    while it is negative). `arm="both"` is the mirror short, measured separately.
    Nothing is signalled inside the first `slow + signal` bars, where the EMAs are
    still seeded on a handful of points and the histogram means nothing.
    """
    c = [b["c"] for b in bars]
    N = len(bars)
    f = alpha._ema(c, int(fast))
    s = alpha._ema(c, int(slow))
    macd = [f[i] - s[i] for i in range(N)]
    sig = alpha._ema(macd, int(signal))
    warm = int(slow) + int(signal)
    pos = [0] * N
    for i in range(N):
        if i < warm:
            continue
        h = macd[i] - sig[i]
        if h > 0:
            pos[i] = 1
        elif h < 0 and arm == "both":
            pos[i] = -1
    return pos


def fam_donchian_trail(bars, n=20, trail_atr=3.0, atr_n=14, max_bars=0, **_):
    """Break an N-bar Donchian channel, then let a Chandelier ratchet be the exit.

    Lead (queued 2026-12-08 as `donchian_trail`): port the breakout rule that already
    sits in `alpha.py` into the family harness so its numbers are comparable with
    everything else here. The entry is a close through the highest high (lowest low)
    of the previous `n` bars; the only exit is a stop that follows the trade's own
    best close at `trail_atr` ATR and never loosens. No signal exit, no target.

    This is deliberately close to `trail_ride` — same exit machinery, different entry
    event (a rolling extreme rather than a band escape) — because the pair answers a
    question neither answers alone: whether the entry or the ride is where the money
    is. The channel is built from bars strictly before the break, so the level being
    broken cannot be the bar doing the breaking.
    """
    N = len(bars)
    c = [b["c"] for b in bars]
    hi = [b["h"] for b in bars]
    lo = [b["l"] for b in bars]
    at = alpha._atr(bars, int(atr_n))
    pos = [0] * N
    stop = peak = None
    age = 0
    for i in range(N):
        prev = pos[i - 1] if i else 0
        if prev == 0:
            if i >= n:
                if c[i] > max(hi[i - n:i]):
                    pos[i], peak, age = 1, c[i], 0
                    stop = c[i] - trail_atr * at[i]
                elif c[i] < min(lo[i - n:i]):
                    pos[i], peak, age = -1, c[i], 0
                    stop = c[i] + trail_atr * at[i]
            continue
        age += 1
        if prev == 1:
            peak = max(peak, c[i])
            stop = max(stop, peak - trail_atr * at[i])
            pos[i] = 0 if c[i] < stop else 1
        else:
            peak = min(peak, c[i])
            stop = min(stop, peak + trail_atr * at[i])
            pos[i] = 0 if c[i] > stop else -1
        if pos[i] == 0:
            stop = peak = None
        elif max_bars and age >= max_bars:
            pos[i] = 0
            stop = peak = None
    return pos


def fam_zscore_reversion(bars, n=48, z=2.0, exit_z=0.0, max_bars=0, **_):
    """Fade a statistical extreme in the price itself, not in an oscillator.

    Lead (queued 2026-12-08 as `zscore_reversion`): `rsi_reversion` measures momentum
    and can read "oversold" for a week while price keeps falling; a z-score of close
    against its own `n`-bar mean and standard deviation is the same question asked in
    price units, so the entry is by construction a fixed number of sigmas from fair
    value and the exit is the return to the mean.

    The opposite family to everything the leaderboard currently leads with, which is
    the point of measuring it: if the tape is trend, this should lose, and a rule that
    loses where it should is evidence the harness is not just fitting.
    """
    c = [b["c"] for b in bars]
    N = len(bars)
    m = sma(c, int(n))
    sd = rolling_sd(c, int(n))
    pos = [0] * N
    age = 0
    for i in range(N):
        prev = pos[i - 1] if i else 0
        if not sd[i]:
            pos[i] = prev
            continue
        zz = (c[i] - m[i]) / sd[i]
        if prev == 0:
            if zz <= -abs(z):
                pos[i], age = 1, 1
            elif zz >= abs(z):
                pos[i], age = -1, 1
            continue
        age += 1
        back = (prev == 1 and zz >= exit_z) or (prev == -1 and zz <= exit_z)
        if back or (max_bars and age > max_bars):
            pos[i] = 0
        else:
            pos[i] = prev
    return pos


def fam_shooting_star(bars, wick=2.0, body=0.5, max_bars=4, arm="short", **_):
    """A single rejection candle, held for a fixed number of bars.

    Lead (queued 2026-12-08, from the quant-trading candlestick collection): a candle
    whose upper wick is at least `wick` times its body and whose body is at most
    `body` of its own range is a rejection of the highs; the trade is the next bar and
    the exit is a fixed hold, not a signal. That is the one mechanism in this file
    that reads a *single bar* — every other family needs a level, a band or a run of
    bars first — so it is the cheapest possible entry and the honest test of whether
    a bar's shape carries anything by itself.

    `arm="both"` also takes the mirror (a lower wick of the same shape, a hammer). The
    default is the short the lead actually describes.
    """
    N = len(bars)
    pos = [0] * N
    until, want = -1, 0
    for i, b in enumerate(bars):
        if i <= until:
            pos[i] = want
            continue
        rng = b["h"] - b["l"]
        if rng <= 0:
            continue
        bodyv = abs(b["c"] - b["o"])
        upper = b["h"] - max(b["o"], b["c"])
        lower = min(b["o"], b["c"]) - b["l"]
        tiny = max(bodyv, rng * 1e-6)
        star = 0
        if bodyv <= body * rng and upper >= wick * tiny and upper >= 0.5 * rng:
            star = -1
        if arm == "both" and bodyv <= body * rng and lower >= wick * tiny \
                and lower >= 0.5 * rng and lower > upper:
            star = 1
        if star:
            want, until, pos[i] = star, i + int(max_bars) - 1, star
    return pos


def bar_strength(bars):
    """Where each bar closed inside its own range (0 = at the low, 1 = at the high).

    A bar that closes near its low sold off into the close; one that closes near its
    high was being bought. Dividing by the bar's own high-low strips volatility and
    trend scale out, so the reading means the same thing in a quiet week and in a
    crash. A zero-range bar has no side to close on and reads 0.5 (the middle).
    """
    out = []
    for b in bars:
        rng = b["h"] - b["l"]
        out.append((b["c"] - b["l"]) / rng if rng > 0 else 0.5)
    return out


def fam_ibs_reversion(bars, n=200, low=0.2, high=0.8, max_bars=12,
                      arm="both", trend="mean", **_):
    """Buy a weak close inside an uptrend, sell a strong close inside a downtrend.

    Lead (queued as `ibs_reversion`, from the internal-bar-strength literature:
    IBS = (close - low) / (high - low)): how a bar closed relative to its OWN range
    is a buy/sell imbalance reading that needs no level, no band and no run of
    candles. A close in the bottom fifth of the bar's range means the sellers won
    the bar; in an uptrend that is a pullback being handed to you rather than a
    breakdown, so the trade is the next bar and the exit is the mirror reading (a
    close back in the top fifth of the range) or a fixed hold.

    Every other family in this file reads a level, a band, a run of bars, volume or
    the clock. None reads where the bar closed inside itself, which is why this one
    is worth a cell of its own rather than another setting of `rsi_reversion`.

    `trend="mean"` is the filter and the whole argument: a weak close only counts
    while price sits above its `n`-bar mean, and the strong close only counts below
    it. `trend="off"` is the same rule with that filter deleted, queued as its own
    cell, so "the close-location reading pays by itself" is measured rather than
    assumed. `arm` isolates the two directions the same way.
    """
    N = len(bars)
    if N < 3:
        return [0] * N
    c = [b["c"] for b in bars]
    ib = bar_strength(bars)
    mean = sma(c, max(1, int(n))) if trend != "off" else None
    need = max(1, int(n))
    want_long = arm in ("long", "both")
    want_short = arm in ("short", "both")
    use_trend = trend != "off" and mean is not None
    pos = [0] * N
    entry_i = -1
    for i in range(1, N):
        prev = pos[i - 1]
        if prev:
            if max_bars and i - entry_i >= int(max_bars):
                pos[i] = 0
                entry_i = -1
            elif (prev == 1 and ib[i] >= high) or (prev == -1 and ib[i] <= low):
                pos[i] = 0
                entry_i = -1
            else:
                pos[i] = prev
            continue
        if use_trend and i < need:
            continue                    # the mean has not seen a full window yet
        above = c[i] >= mean[i] if use_trend else True
        if want_long and ib[i] <= low and (above or not use_trend):
            pos[i], entry_i = 1, i
        elif want_short and ib[i] >= high and ((not above) or not use_trend):
            pos[i], entry_i = -1, i
    return pos


def fam_streak_fade(bars, n=4, max_bars=8, arm="fade", **_):
    """Fade the bar a run of consecutive same-direction closes has just finished.

    Lead (in-house, proposed 2026-12-10 as `streak_fade`): every family in this file
    reads a level, a band, an indicator or a single bar's shape. None reads a RUN -
    how many bars in a row have closed the same way - and a run is the one object
    that measures pressure rather than position. Four consecutive higher closes on a
    15-minute chart is the market being bought for an hour; the claim is that the
    last buyer of that run is the one holding the bag, so the trade is AGAINST the
    run, entered on the bar that completes it.

    The exit is the run's own midpoint (the middle of the price span the run
    covered, not a fixed target), which is where a retracement of the impulse ends
    half the time; a hold of `max_bars` and a run of `n` in the opposite direction
    also close it. Entering only when the run reaches EXACTLY `n` - not `n` or more -
    is deliberate: a continuing run must not re-arm the same trade every bar, and a
    later run has to build from scratch.

    `arm="follow"` is the same trigger traded the other way: the control for whether
    any reading here is exhaustion or simply momentum. The canonical queue measures the
    declared setting (the fade) once per chart; the follow arm is a full rule on the
    same series and is measured the moment it is declared as its own family, so the
    two readings can be compared without arguing about which one is "the" rule.

    Frequency is the point: on the fast frames a four-close run happens many times a
    day, so this is the lab's scalp-frequency test of the one mechanism it has never
    read. If it loses, it loses to the same toll as every other fast rule, and that
    is a fact worth having too.
    """
    N = len(bars)
    if N < 3:
        return [0] * N
    c = [b["c"] for b in bars]
    n = max(2, int(n))
    cap = max(0, int(max_bars))
    fade = str(arm).lower() != "follow"
    pos = [0] * N
    side, age, anchor = 0, 0, 0.0
    run = 0                      # signed streak ending at this bar: +k up, -k down
    for i in range(1, N):
        step = 1 if c[i] > c[i - 1] else (-1 if c[i] < c[i - 1] else 0)
        if step == 0:
            run = 0
        elif step > 0:
            run = max(0, run) + 1
        else:
            run = min(0, run) - 1
        if not side:
            if abs(run) == n:
                want = -1 if run > 0 else 1
                side = want if fade else -want
                age = 0
                # the middle of the price span this run covered
                anchor = (c[i - n] + c[i]) / 2.0
            pos[i] = side
            continue
        age += 1
        done = bool(cap and age >= cap)
        if side < 0 and c[i] <= anchor:
            done = True
        elif side > 0 and c[i] >= anchor:
            done = True
        elif abs(run) >= n and ((side > 0 and run < 0) or (side < 0 and run > 0)):
            done = True          # the other side's run is in control now
        if done:
            side, anchor = 0, 0.0
        pos[i] = side
    return pos


def fam_vwap_dev(bars, dev=2.0, session_hours=24, max_bars=48, **_):
    """Fade a close that is `dev` sigma away from the session's own VWAP.

    Lead (queued 2026-12-08 as `vwap_deviation`): the one VWAP edge that replicated —
    price stretched far from the volume-weighted price of the session is priced by
    flow, not by value, and the trade is the snap back to the anchor.

    The difference from `vwap_reclaim` is the trigger and it is the whole claim:
    reclaim waits for a close back *through* the anchor (confirmation, later entry),
    this enters at the extreme itself (no confirmation, better price, worse hit
    rate). Both exist so the comparison can be measured instead of argued. The
    anchor is the per-session band from `session_vwap`, so a bar in an empty session
    (zero sigma) can never signal.
    """
    vwap, sd = session_vwap(bars, int(session_hours))
    c = [b["c"] for b in bars]
    N = len(bars)
    pos = [0] * N
    age = 0
    for i in range(N):
        prev = pos[i - 1] if i else 0
        if not sd[i] or not vwap[i]:
            pos[i] = prev
            continue
        zz = (c[i] - vwap[i]) / sd[i]
        if prev == 0:
            if zz <= -abs(dev):
                pos[i], age = 1, 1
            elif zz >= abs(dev):
                pos[i], age = -1, 1
            continue
        age += 1
        back = (prev == 1 and c[i] >= vwap[i]) or (prev == -1 and c[i] <= vwap[i])
        if back or (max_bars and age > max_bars):
            pos[i] = 0
        else:
            pos[i] = prev
    return pos


def fam_hour_drift(bars, look=21, share=0.125, arm="long", **_):
    """Hold only during the hours of the UTC day that have paid most lately.

    Proposed in-house 2026-12-09 (`btc_propose`): every rule in this lab reads a
    *price shape* — a channel, a band, a sweep, a candle. None of them reads the
    clock. BTC's intraday return pattern is not flat (the US afternoon and the
    Asian open carry different drift, and the pattern is what makes the "session"
    rules work at all), so the claim worth testing is that the shape of the day
    repeats: the hours that paid over the last few weeks are the hours to be long,
    and the rest of the day is rent.

    The rule is deliberately the plainest possible version of that claim. Each
    UTC day is split into the tape's own bar slots, and at the start of a day
    every *contiguous block* of ``share`` of the day is ranked by its mean return
    over the previous ``look`` days; the position is +1 through the best block
    and flat the rest of the day (``arm="short"`` holds -1 through the worst
    block instead, the mirror claim). A block, not a scatter of the best hours,
    because the published effect is a session — and because non-contiguous hours
    would trade in and out several times a day and pay the fees four times over,
    which would measure the toll rather than the claim. Ranking only ever reads
    days that have already closed, so no bar can know its own day's outcome.

    ``share`` is a fraction rather than a count so one setting means the same
    thing at every bar size (0.125 is three hours of a 24-hour day, or 36 bars of
    a 5-minute one). A daily bar has no within-day shape to trade — on a series
    whose slots are fewer than four, the rule stands aside rather than invent one.
    """
    N = len(bars)
    pos = [0] * N
    if N < 3:
        return pos
    t = [b["t"] for b in bars]
    # Bar length from the tape's opening bars only: the median of the whole series
    # would let a much later gap decide every earlier bar's slot, which is exactly
    # the kind of lookahead the causality check exists to catch.
    steps = {}
    for i in range(1, min(N, 49)):
        d = t[i] - t[i - 1]
        if d > 0:
            steps[d] = steps.get(d, 0) + 1
    if not steps:
        return pos
    step = max(steps.items(), key=lambda kv: (kv[1], -kv[0]))[0]
    period = int(round(86_400_000 / step))
    if period < 4:
        return pos
    hold = min(max(1, int(round(period * float(share)))), period - 1)
    c = [b["c"] for b in bars]
    r = [0.0] * N
    for i in range(1, N):
        if c[i - 1] > 0:
            r[i] = c[i] / c[i - 1] - 1.0
    day = [x // 86_400_000 for x in t]
    slot = [(x // step) % period for x in t]

    sums: dict[int, list[float]] = {}
    counts: dict[int, list[int]] = {}
    for i in range(N):
        d = day[i]
        col = sums.get(d)
        if col is None:
            col = sums[d] = [0.0] * period
            counts[d] = [0] * period
        col[slot[i]] += r[i]
        counts[d][slot[i]] += 1

    need = max(3, int(look) // 4)
    tot = [0.0] * period
    cnts = [0] * period
    hist: list[int] = []
    chosen: dict[int, tuple[int, int]] = {}   # day -> (best block start, worst start)
    for d in sorted(sums):
        if len(hist) >= 2:
            mean = [tot[s] / cnts[s] if cnts[s] >= need else None for s in range(period)]
            best, best_at, worst, worst_at = None, None, None, None
            for s0 in range(period):
                win = [mean[(s0 + j) % period] for j in range(hold)]
                if any(x is None for x in win):
                    continue
                m = sum(win) / hold
                if best is None or m > best:
                    best, best_at = m, s0
                if worst is None or m < worst:
                    worst, worst_at = m, s0
            if best_at is not None:
                chosen[d] = (best_at, worst_at)
        hist.append(d)
        for s in range(period):
            tot[s] += sums[d][s]
            cnts[s] += counts[d][s]
        while hist and d - hist[0] >= int(look):
            old = hist.pop(0)
            for s in range(period):
                tot[s] -= sums[old][s]
                cnts[s] -= counts[old][s]

    for i in range(N):
        pick = chosen.get(day[i])
        if pick is None:
            continue
        start = pick[0] if arm == "long" else pick[1]
        if (slot[i] - start) % period < hold:
            pos[i] = 1 if arm == "long" else -1
    return pos


def session_vwap(bars, session_hours=24):
    """Session-anchored VWAP and its sigma band, both causal.

    The anchor resets on every session boundary, so bar i's VWAP uses only bars
    from the current session up to and including i. Volume is required: a bar
    with no volume contributes nothing, and an empty session returns the bar's
    own close with a zero band (the caller then declines to signal) rather than a
    divide-by-zero VWAP that would look like a real level.
    """
    span = int(session_hours * 3_600_000)
    n = len(bars)
    vwap, sd = [0.0] * n, [0.0] * n
    anchor, pv, vv, pv2 = None, 0.0, 0.0, 0.0
    for i, b in enumerate(bars):
        sess = b["t"] // span
        if sess != anchor:
            anchor, pv, vv, pv2 = sess, 0.0, 0.0, 0.0
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        vol = max(b.get("v") or 0.0, 0.0)
        pv += tp * vol
        vv += vol
        pv2 += tp * tp * vol
        if vv > 0:
            w = pv / vv
            vwap[i] = w
            sd[i] = max(pv2 / vv - w * w, 0.0) ** 0.5
        else:
            vwap[i] = b["c"]
            sd[i] = 0.0
    return vwap, sd


def fam_vwap_reclaim(bars, dev=1.5, max_bars=24, exit_dev=0.0, session_hours=24, **_):
    """Reclaim the session VWAP after price was stretched below (and the mirror).

    Lead (The Secret Mindset, "VWAP has a hidden rule"): the push lower stops
    making ground and a candle turns up through VWAP and holds — the short side
    stops being the easy side. So: price must first have closed beyond
    ``dev`` sigma, and the entry is the *first* close back on the other side of
    VWAP. A poke that jumps the line and closes back through it (the same
    video's failure case) is what ``max_bars`` and the VWAP-cross exit are for:
    the position leaves on the first close back through the anchor.

    The band is per-session, so the anchor moves at midnight UTC and the level is
    whatever the day's own volume-weighted price is — never a look-ahead average.
    """
    n = len(bars)
    vwap, sd = session_vwap(bars, session_hours)
    pos = [0] * n
    side, held, stretched = 0, 0, 0
    for i in range(1, n):
        c = bars[i]["c"]
        if side == 0:
            if sd[i] > 0:
                if c < vwap[i] - dev * sd[i]:
                    stretched = 1
                elif c > vwap[i] + dev * sd[i]:
                    stretched = -1
            if stretched == 1 and c > vwap[i]:
                side, held, stretched = 1, 1, 0
            elif stretched == -1 and c < vwap[i]:
                side, held, stretched = -1, 1, 0
            pos[i] = side
            continue
        held += 1
        if side > 0:
            done = held >= max_bars or c < vwap[i] - exit_dev * sd[i]
        else:
            done = held >= max_bars or c > vwap[i] + exit_dev * sd[i]
        if done:
            side = 0
            pos[i] = 0
        else:
            pos[i] = side
    return pos


def fam_range_fade(bars, n=20, retest_bars=3, max_bars=32, confirm=False, **_):
    """Fade a breakout that closed back inside its range (the "acceptance" lead).

    Lead (The Secret Mindset, "I've day traded price action"): a breakout long is
    wrong once price returns inside the range and stays there — that is
    acceptance *of the range*, so the play is the retest of the old level from
    the inside, targeting the range height projected away from the break.

    Causality: the range is bars[i-n-1 : i-1], i.e. it ends on the bar *before*
    the poke, so the poke bar's own high cannot be inside the channel it is
    supposed to break. (The first version used a window that included the poke
    bar; `h > channel` was then mathematically impossible and the family never
    fired. The test suite pins this.)
    """
    N = len(bars)
    pos = [0] * N
    side, level, height, held = 0, 0.0, 0.0, 0
    armed, armed_level, armed_height, armed_left = 0, 0.0, 0.0, 0
    for i in range(n + 2, N):
        b = bars[i]
        win = bars[i - n - 1:i - 1]
        up = max(x["h"] for x in win)
        lo = min(x["l"] for x in win)
        if side == 0:
            if armed == 0:
                poke = bars[i - 1]
                if poke["h"] > up and poke["c"] < up:
                    armed, armed_level, armed_height = -1, up, up - lo
                    armed_left = retest_bars
                elif poke["l"] < lo and poke["c"] > lo:
                    armed, armed_level, armed_height = 1, lo, up - lo
                    armed_left = retest_bars
            else:
                armed_left -= 1
                touched = (b["h"] >= armed_level) if armed < 0 else (b["l"] <= armed_level)
                confirms = True
                if confirm:
                    confirms = ((b["c"] < bars[i - 1]["l"]) if armed < 0
                                else (b["c"] > bars[i - 1]["h"]))
                if touched and confirms:
                    side, level, height, held, armed = armed, armed_level, armed_height, 0, 0
                elif armed_left <= 0:
                    armed = 0
            pos[i] = side
            continue
        held += 1
        move = (b["c"] - level) * side
        # target is the range height projected away from the broken level; the
        # invalidation is half a range back through it (the setup stopped paying)
        if held >= max_bars or move >= height or move < -0.5 * height:
            side = 0
            pos[i] = 0
        else:
            pos[i] = side
    return pos


def vol_rank(bars, look=576, atr_len=14):
    """Percentile rank (0-1) of each bar's relative ATR within a trailing window.

    "Is volatility high right now?" is not answerable in absolute ATR dollars: on
    a $60k tape an ATR of $200 was extreme in 2023 and ordinary in 2025. The
    question the lab can actually answer is *how does this bar's ATR compare with
    its own recent past*, so the measure is relative ATR (ATR / close) ranked
    inside the last `look` bars, with the window ending on the bar being judged.

    Causal by construction: only bar i and earlier enter bar i's rank. The rolling
    window is kept as a sorted list so the whole series costs O(n log look)
    instead of O(n * look) — the naive version made a 144-cell sweep take minutes
    of pure ranking.

    Ties are scored at their *mid-rank*, which matters more than it sounds: a
    perfectly flat stretch has every value equal, and a plain "at or below" count
    scored that stretch as 1.0 — a dead tape reading as maximum volatility, which
    would let a high-volatility gate through exactly the bars it exists to refuse.
    A test pins this now.
    """
    atr = alpha._atr(bars, atr_len)
    n = len(bars)
    out = [1.0] * n
    win: list[float] = []
    rel = [atr[i] / bars[i]["c"] if bars[i]["c"] else 0.0 for i in range(n)]
    for i in range(n):
        v = rel[i]
        insort(win, v)
        if len(win) > look:
            win.pop(bisect_left(win, rel[i - look]))
        if i >= 30:
            lo, hi = bisect_left(win, v), bisect_right(win, v)
            out[i] = (lo + hi) / (2.0 * len(win))
    return out


def fam_trail_ride(bars, n=20, trail_atr=3.0, regime_len=0, max_bars=0, vol_gate=0.0,
                   vol_look=576, **_):
    """Break a channel, then let an ATR ratchet be the *only* exit.

    Lead (byttrade/free-crypto-trading-bot, ``tests/test_backtest.py``): the repo
    contributes no entry rule worth porting — its tests are a stop/exit *spec* —
    but the spec is the interesting part. Their trailing stop follows price at a
    fixed ATR distance and never loosens (``stop = max(stop, extreme - k*ATR)``),
    with a fixed stop, an optional take-profit, and no signal-based exit at all.
    Every other family in this file exits on a *signal* (a cross, a band, a
    midline); this one only ever exits because the ratchet caught price. That is
    a genuinely different failure mode: it cannot be shaken out by a signal flip
    and it cannot bank a target, so its edge is whatever survives the trail.

    Two deliberate differences from the repo:

    * the ratchet is evaluated on closes, not intrabar extremes, so a wick that
      pokes through the trail does not end the trade (`families.run` still owns
      the catastrophe stop, which is intrabar);
    * ``regime_len`` optionally gates a long to above its own EMA and a short to
      below it. Measured here 2026-12-02 on BTC 5m/15m: the ungated version
      grosses -0.016R a trade and the gated one +0.023R, so the gate is the only
      piece of this lead that carried information at scalp speed.

    * ``vol_gate`` optionally requires the bar to sit in the top slice of its own
      volatility history (`vol_rank`), which is the queued "only trade when
      realised vol is expanding" idea. Measured 2026-12-02 over a 144-cell grid
      on 5m/15m: it does convert the family from losing to *slightly* positive on
      15m (+0.035R at 0.85, best cell) by cutting the trade count in half — but
      no cell is positive in all six stretches and every winner trades about
      twice a day at most, so it improves the ride and does not make it a scalp.

    ``max_bars=0`` disables the time stop, which is what makes it a pure ride.
    """
    N = len(bars)
    atr = alpha._atr(bars, 14)
    ema_r = alpha._ema([b["c"] for b in bars], regime_len) if regime_len else [0.0] * N
    # Optional volatility gate (queued idea "regime_filter"): only take a break
    # while relative ATR sits in the top (1 - vol_gate) of its own trailing
    # window. `vol_gate=0` disables it, which is every earlier measurement.
    gate = vol_rank(bars, vol_look) if vol_gate else None
    up, dn = [None] * N, [None] * N
    for i in range(n, N):
        win = bars[i - n:i]                 # ends on the bar BEFORE the break
        up[i] = max(x["h"] for x in win)
        dn[i] = min(x["l"] for x in win)
    pos = [0] * N
    side, extreme, held = 0, 0.0, 0
    for i in range(n + 1, N):
        b = bars[i]
        c = b["c"]
        if side == 0:
            if up[i] is None or atr[i] <= 0:
                continue
            if gate is not None and gate[i] < vol_gate:
                continue
            long_ok = c > up[i] and (not regime_len or c > ema_r[i])
            short_ok = c < dn[i] and (not regime_len or c < ema_r[i])
            if long_ok:
                side, extreme, held = 1, c, 0
            elif short_ok:
                side, extreme, held = -1, c, 0
            pos[i] = side
            continue
        held += 1
        if side > 0:
            extreme = max(extreme, b["h"])
            done = (bool(max_bars) and held >= max_bars) or c < extreme - trail_atr * atr[i]
        else:
            extreme = min(extreme, b["l"])
            done = (bool(max_bars) and held >= max_bars) or c > extreme + trail_atr * atr[i]
        if done:
            side = 0
        pos[i] = side
    return pos


def fam_rsi_confirm(bars, n=14, high=70, low=30, exit_rsi=50, max_bars=24, **_):
    """An RSI extreme is not a signal until the next bar breaks the last one's low.

    Lead (PineTrades, "find accurate buy sell setups"): "we're not going to be
    automatically selling just because RSI becomes overbought." The video's point
    is that the oscillator marks *interest*, and the trigger is structural — a
    bearish candle closing below the previous candle's low (mirrored for a long).

    So the family is deliberately two-condition: bar i-1 is at an extreme, and
    bar i closes beyond bar i-1's low/high. That is the narrowest reading of the
    claim; it also means the family cannot fire on the oscillator alone, which is
    what the lead warns about.

    It exits on RSI returning to the neutral line or after ``max_bars`` bars —
    the same two-exit shape as the video (target the mid-line, time-stop if the
    move does not come).
    """
    c = [b["c"] for b in bars]
    r = rsi(c, n)
    pos = [0] * len(bars)
    side, held = 0, 0
    for i in range(1, len(bars)):
        if side == 0:
            if r[i - 1] >= high and c[i] < bars[i - 1]["l"]:
                side, held = -1, 0
            elif r[i - 1] <= low and c[i] > bars[i - 1]["h"]:
                side, held = 1, 0
        else:
            held += 1
            back = (r[i] <= exit_rsi) if side < 0 else (r[i] >= exit_rsi)
            if back or held >= max_bars:
                side = 0
        pos[i] = side
    return pos


def structure_levels(bars, m, N=None):
    """Confirmed swing high/low known at each bar, for a pivot width of ``m``.

    A pivot at bar ``j`` is only knowable once ``m`` bars have CLOSED to its
    right (and ``m`` to its left), so it enters the table at bar ``j + m``. The
    strict left test is what stops a flat tape from labelling every bar a swing.

    Returns four series of length ``N``: the last confirmed swing high/low as of
    each bar, and the one before it (the pair the HH/HL state reads). Pulled out
    of ``fam_swing_structure`` because that family now measures a rule whose
    structure is read on TWO scales, and both scales must come from exactly this
    code — a second copy is a second chance to get causality wrong.
    """
    N = len(bars) if N is None else int(N)
    hi, lo = [None] * N, [None] * N
    phi, plo = [None] * N, [None] * N
    last_hi = last_lo = prev_hi = prev_lo = None
    m = max(int(m), 1)
    for i in range(N):
        j = i - m                                   # bar that becomes confirmed now
        if j >= m:
            # A pivot must be *strictly* separated from the bars on its left and
            # no lower than the bars on its right. Equal-high bars on both sides
            # are not a swing — without the strict left test a perfectly flat
            # stretch made every bar a swing high at its own price, so the first
            # tick away from the flat line was reported as a structure break.
            left, right = bars[j - m:j], bars[j + 1:j + m + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    prev_hi, last_hi = last_hi, bars[j]["h"]
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    prev_lo, last_lo = last_lo, bars[j]["l"]
        hi[i], lo[i], phi[i], plo[i] = last_hi, last_lo, prev_hi, prev_lo
    return hi, lo, phi, plo


def fam_swing_structure(bars, n=5, max_bars=24, structure=False, exit_n=0, **_):
    """Break a *confirmed swing point*, not the recent N-bar range.

    Lead (AlgoAlpha, "Market Structure Swing Profiles"): structure is defined by
    swing points, and a break of the last confirmed swing high is a break of
    structure (BOS) — the market's own reference level — while the same move
    against an existing trend is a change of character (CHoCH). The claim worth
    measuring is the one that separates this from every channel family here: the
    level is an *old* point that price failed at, not the highest high of the
    last 20 bars, so it stays in place while price chops underneath it.

    Causality is the whole difficulty. A swing high at bar j is only knowable
    once ``n`` bars have closed to its right, so it enters the table at bar
    ``j + n`` and is used from there; the window used to confirm it ends on the
    confirming bar, which is closed. A decision on bar i fills at bar i+1's open
    in `run`.

    Entry is the first close beyond the level (the previous close still on the
    other side), so a position cannot be re-entered on the bar after its own
    exit. Exit is a close through the opposite confirmed swing — the structural
    flip — or ``max_bars`` as a time stop.

    ``structure=True`` is the video's actual distinction rather than a plain
    breakout: a long is only taken while the confirmed swings are still making
    higher highs *and* higher lows, a short only while they make lower highs and
    lower lows. That is the HH/HL state the indicator labels, and it is the one
    thing in the lead that a channel breakout cannot express.

    ``exit_n`` is the fourth reading, and it is the one no family in this file has
    ever had: **structure read on two scales at once**. Lead ("Mechanical Swing
    Structure — Master V1 | Francis Sir Concept", amitpatel17041994, TradingView
    3bT6dvdA, queued 2026-12-06 from the script library). The script is two
    independent structure engines in one pane — a fast *internal* one and a slow
    *external* one — and it says explicitly that they are computed independently
    and that the fast one is not nested inside the slow one. Translated into a
    tradeable rule, that is a rule whose entry level is a short-width swing and
    whose exit level is a wide-width swing: enter on the small structure turning,
    leave only when the big structure turns. Every other rule here reads one
    pivot width for both the entry and the exit, so it can only ever be "the same
    lens twice"; this one can be "zoom in to enter, zoom out to leave".

    ``exit_n=0`` is the control and every stored row: the exit uses the same
    width as the entry, i.e. the existing rule exactly. ``exit_n=m`` reads the
    entry level at width ``n`` and the exit level at width ``m`` from the SAME
    bar list by the SAME confirmed-pivot code (`structure_levels`), so the two
    scales cannot disagree about causality or about which swings exist. A width
    narrower than the entry width is refused rather than silently obeyed: an exit
    read on a finer scale than the entry would be a rule that enters on the big
    structure and leaves on the small one, which is the exact opposite claim and
    deserves its own name if it is ever measured.

    **Measured 2026-12-06** on BTC at Pionex costs, 2,000 days, a 2xATR stop,
    5-bar entry structure, no time stop, dollars a typical trade net of fees,
    funding and spread (re-runnable with ``experiment --family swing_structure
    --timeframe 120 --params n=5,max_bars=0,exit_n=20 --stop-atr 2``):

    * **the single lens makes $0.67** over 779 trades (2.7 a week), wins 4 of the
      6 stretches, 7.9% a year;
    * **an exit read on a 10-bar structure** makes **$2.43** over 525 trades, 4 of 6;
    * **an exit read on a 20-bar structure** makes **$6.93** over 338 trades (1.2 a
      week), wins **6 of 6**, 24.6% a year — the only cell in this family that
      clears the owner's bar;
    * **30 bars $5.95** over 259 trades and 4 of 6; **40 bars $5.63** over 252 and
      4 of 6; **60 bars, on the 3xATR stop, $2.44** and 4 of 6.

    So the second scale is not a detail: it is worth **ten times the identical
    rule's single lens**, it more than halves the trade count, and it is the
    difference between 4-of-6 and 6-of-6. But it is also a **spike, not a region**
    — one step either side of the 20-bar exit and two stretches go red — which is
    the honest caveat on the cell, and the reason the stability certificate the
    search prints for it was read with suspicion: that certificate walked only
    ``n``, ``structure`` and the stop, because this family's declared probe grid in
    the validation area does not yet name ``exit_n``. The ladder above is the
    surface that certificate should have walked.

    On the coins: the same cell earns **0.47 risk-units a trade on bitcoin, 0.17
    on ether (5 of 6 stretches) and 0.45 on solana (5 of 6)** — ether is the weak
    one, so this is not one tape's accident but it is visibly thinner there. The
    stop is a broad region where the exit width is not: 2xATR is the cell above,
    3xATR makes $4.90 and 6 of 6, 4xATR $4.40 and 6 of 6, 5xATR $4.06 and 6 of 6.
    """
    N = len(bars)
    pos = [0] * N
    entry_hi, entry_lo, prev_hi_s, prev_lo_s = structure_levels(bars, n, N)
    exit_w = int(exit_n or 0)
    if exit_w and exit_w >= int(n):
        exit_hi, exit_lo, _, _ = structure_levels(bars, exit_w, N)
    else:
        # The control: one lens for both legs, byte-identical to the rule as it
        # was measured before this knob existed.
        exit_hi, exit_lo = entry_hi, entry_lo
    armed_up, armed_dn = False, False
    side, held = 0, 0
    for i in range(N):
        last_hi, last_lo = entry_hi[i], entry_lo[i]
        prev_hi, prev_lo = prev_hi_s[i], prev_lo_s[i]
        c = bars[i]["c"]
        prev = bars[i - 1]["c"] if i else c
        # re-arm whenever price is back on the inside of a level
        if last_hi is not None and prev <= last_hi:
            armed_up = True
        if last_lo is not None and prev >= last_lo:
            armed_dn = True
        # The video's own filter: HH and HL is an uptrend, LH and LL a downtrend.
        # An unresolved comparison (one swing of the pair not yet confirmed) is
        # not a veto — it is unproven, and the level break stands on its own.
        trend_up = (not structure or prev_hi is None or prev_lo is None
                    or (last_hi > prev_hi and last_lo > prev_lo))
        trend_dn = (not structure or prev_hi is None or prev_lo is None
                    or (last_hi < prev_hi and last_lo < prev_lo))
        if side == 0:
            if last_hi is not None and armed_up and c > last_hi and trend_up:
                side, held, armed_up, armed_dn = 1, 0, False, False
            elif last_lo is not None and armed_dn and c < last_lo and trend_dn:
                side, held, armed_up, armed_dn = -1, 0, False, False
            pos[i] = side
            continue
        held += 1
        # The exit reads its own width, taken at this bar and no other.
        # ``max_bars=0`` is "no time stop", the same convention every other family
        # in this file uses, and it exists because the two-scale rule needs the
        # wide exit lens to be the ONLY exit: a clock that binds before the big
        # structure can turn would measure the clock, not the second scale. No
        # stored row was measured at 0 (they all ran at 6/12/24/48), so no measured
        # row is re-labelled by this.
        stop_lo, stop_hi = exit_lo[i], exit_hi[i]
        flip = (stop_lo is not None and c < stop_lo) if side > 0 \
            else (stop_hi is not None and c > stop_hi)
        if flip or (int(max_bars) and held >= int(max_bars)):
            side = 0
        pos[i] = side
    return pos


def fam_confluence_break(bars, n=5, arm="confluence", htf_tf="D", htf_pivot=5,
                         tol=0.5, exit_n=0, max_bars=0, **_):
    """Break a swing level only when a SLOWER frame's swing agrees on the same price.

    Lead (jacobegolding, "Adaptive Market Structure Pro V3.8", TradingView
    EPLJ6OlF, queued 2026-12-07 from the script library). The script's own text
    says what it is for: it reads confirmed swing highs and lows on three frames
    at once, and marks a **confluence** zone where a level from one frame sits on
    top of a level from another. Its claim is that such a level is worth more than
    either level alone, and the script's whole display rations attention to them.

    That claim is new to this file even though the *level* is not.
    `structure_levels` already produces the confirmed swings this family trades,
    and `swing_structure` already trades a break of them; what no family here has
    ever asked is whether a level **witnessed by a slower frame** is a different
    event from a level only the trading frame sees. So the witness is the arm and
    the identical break without it is the control:

      * ``arm="solo"`` — every break of a confirmed swing, no witness required.
        This is `swing_structure` on one lens re-derived here, and a test pins
        that the two agree bar for bar so this family cannot claim credit for the
        level it inherited;
      * ``arm="confluence"`` (the lead) — the break counts only when at least one
        of the slower frame's four most recent confirmed swings (two highs, two
        lows) sits within ``tol`` bar-ranges of the level being broken;
      * ``arm="apart"`` — the mirror: only breaks whose level no slower swing
        stands near. Without it a positive ``confluence`` reading could not be
        told apart from "traded fewer, larger levels", which is the attribution
        argument every filtered arm in this file rests on.

    Causality: a swing at bar j on either frame is knowable only once ``pivot``
    bars have CLOSED to its right, so it enters the table at ``j + pivot``;
    the slower frame's levels are joined through `_structure_mask`, so a trading
    bar only ever sees a slower bar that had already closed; the decision is taken
    on a close and `run` fills it at the next open. A gate that cannot be built
    (no slower frame above the trading frame, or too little history to confirm a
    swing on it) refuses rather than silently measuring the unfiltered rule.

    ``exit_n=0`` exits on a close through the opposite confirmed swing of the same
    width — the structural flip — and ``max_bars=0`` adds no clock.

    **Measured 2026-12-07** on BTC 4-hour bars at Pionex costs, 2,000 days, a 3xATR
    stop, dollars a typical trade net of fees, funding and spread. The witness is
    real on this frame and it is the only frame where it is:

    * **the witnessed break makes $3.77 a trade over 199 trades (about 0.7 a week),
      against $2.05 for the identical break with no witness (300 trades) and $1.90
      for the mirror — breaks whose level no slower swing stands near** (208
      trades). So the witness is worth $1.72 a trade against the control and $1.87
      against its own mirror, at a frequency close enough to the control's (0.71 vs
      0.73 a week) that "traded less often" cannot explain it: the mirror arm
      trades the same number of times as the lead and makes half the money.
    * **the tolerance is a slope, not a needle**, which is the knob the script
      itself thresholds: 0.25 bar-ranges makes $7.36 over 40 trades (0.15 a week,
      too few), 0.5 makes $2.16 over 87, 1.0 makes $3.40 over 129, 2.0 makes
      **$3.77** over 199, 4.0 makes $3.09 over 257. Every setting pays and the
      count rises with the tolerance as it must.
    * **the frame the witness is read on matters, and daily is the right one.** A
      weekly witness makes $1.79 over 73 trades and wins 3 of 6 stretches, against
      the daily arm's 4 of 6 — so the claim is specifically about a frame one
      notch slower, not about ever-larger witnesses.
    * **it does not survive being sped up.** On 1-hour bars the same tolerance
      makes minus one cent over 501 trades and wins 2 of 6, while the count of
      witnessed breaks collapses to 9 against 50 unwitnessed ones at tol=1.0. The
      4-hour frame is where the slower frame's swings are far enough from the noise
      to mean something; at 1 hour they are not.
    * **what it is not.** 199 trades at 0.7 a week and 10.8% a year is short of
      the owner's bar (20% a year), and the cross-asset reading is UNPROVEN:
      bitcoin +0.35 R a trade, ether +0.15, solana +0.20, with bitcoin winning 5 of
      6 stretches and neither alt reaching that. A wider entry structure (an 8-bar
      swing) makes $3.98 and wins 6 of 6 but its out-of-sample record decays to
      minus 0.57R on the newest slice, which is the fold record resting on old
      tape. So this is recorded as a measured effect — the witness is worth about
      two dollars a trade on 4-hour bars — and not as a rule for the owner.
    """
    N = len(bars)
    pos = [0] * N
    pv = max(1, int(n))
    if N < 2 * pv + 3:
        return pos
    mode = str(arm).lower()
    want_witness = mode.startswith("conflu") or mode.startswith("apart")
    # Witness evidence, aligned to the trading bars. Built before anything is
    # traded: a frame that cannot be built must refuse the arm, not fall through
    # to the control under the filtered arm's name.
    w_hi = w_lo = w_phi = w_plo = None
    if want_witness:
        src_ms = int(bars[1]["t"]) - int(bars[0]["t"]) if N > 1 else 0
        dst_ms = _frame_ms(htf_tf)
        if not src_ms or dst_ms is None or dst_ms <= src_ms:
            return pos
        htf = _resample(bars, dst_ms)
        hp = max(1, int(htf_pivot))
        if len(htf) < 2 * hp + 3:
            return pos
        h_hi, h_lo, h_phi, h_plo = structure_levels(htf, hp)
        w_hi = _structure_mask(bars, htf, h_hi)
        w_lo = _structure_mask(bars, htf, h_lo)
        w_phi = _structure_mask(bars, htf, h_phi)
        w_plo = _structure_mask(bars, htf, h_plo)
    entry_hi, entry_lo, prev_hi_s, prev_lo_s = structure_levels(bars, pv, N)
    exit_w = int(exit_n or 0)
    if exit_w and exit_w >= pv:
        exit_hi, exit_lo = structure_levels(bars, exit_w, N)[:2]
    else:
        exit_hi, exit_lo = entry_hi, entry_lo
    atr = alpha._atr(bars, 14)
    cap = max(0, int(max_bars))
    tol_f = max(0.0, float(tol))
    armed_up = armed_dn = False
    side, held = 0, 0

    def witnessed(level, i):
        """Is a slower-frame swing sitting within ``tol`` ranges of this level?"""
        band = tol_f * atr[i] if atr[i] > 0 else 0.0
        for series in (w_hi, w_lo, w_phi, w_plo):
            v = series[i]
            if v is not None and abs(v - level) <= band:
                return True
        return False

    for i in range(N):
        last_hi, last_lo = entry_hi[i], entry_lo[i]
        c = bars[i]["c"]
        prev = bars[i - 1]["c"] if i else c
        if last_hi is not None and prev <= last_hi:
            armed_up = True
        if last_lo is not None and prev >= last_lo:
            armed_dn = True
        if side == 0:
            if last_hi is not None and armed_up and c > last_hi:
                ok = True
                if want_witness:
                    seen = witnessed(last_hi, i)
                    ok = seen if mode.startswith("conflu") else not seen
                if ok:
                    side, held, armed_up, armed_dn = 1, 0, False, False
            elif last_lo is not None and armed_dn and c < last_lo:
                ok = True
                if want_witness:
                    seen = witnessed(last_lo, i)
                    ok = seen if mode.startswith("conflu") else not seen
                if ok:
                    side, held, armed_up, armed_dn = -1, 0, False, False
            pos[i] = side
            continue
        held += 1
        stop_lo, stop_hi = exit_lo[i], exit_hi[i]
        flip = (stop_lo is not None and c < stop_lo) if side > 0 \
            else (stop_hi is not None and c > stop_hi)
        if flip or (cap and held >= cap):
            side = 0
        pos[i] = side
    return pos


def vol_shelf_map(bars, i, look, bins, dev, min_touches):
    """Price shelves built only from bars[i-look:i], each labelled by its own history.

    Lead (Zeiierman, "Volume Reclaim Nodes" on TradingView): the informative level
    is not where volume merely piled up, but where price repeatedly arrived and
    was turned away. That is a rejection count, not a volume count, and it is what
    separates a shelf that acts as a wall from a shelf that is just a busy price.

    Each shelf is returned with the direction its history implies: ``+1`` when it
    has rejected from above more often (a break up through it is into open air),
    ``-1`` when it has rejected from below.

    Every bar in the window is closed relative to bar ``i``, so nothing here can
    see the future. Ties are not resolved by volume: a bin needs an actual
    rejection count to become a level, which is the whole claim.
    """
    win = bars[i - look:i]
    if len(win) < 20:
        return [], []
    lo = min(b["l"] for b in win)
    hi = max(b["h"] for b in win)
    if hi <= lo:
        return [], []
    width = (hi - lo) / bins
    vol = [0.0] * bins
    pv = [0.0] * bins
    visits = [0] * bins
    where = []
    prev = -1
    for b in win:
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        k = min(bins - 1, max(0, int((tp - lo) / width)))
        v = b.get("v") or 0.0
        vol[k] += v
        pv[k] += tp * v
        where.append(k)
        if k != prev:
            visits[k] += 1
        prev = k
    tot = sum(vol) or 1.0
    level = [pv[k] / vol[k] if vol[k] > 0 else None for k in range(bins)]
    rejected_above = [0] * bins      # high reached the level, close stayed under
    rejected_below = [0] * bins      # low reached the level, close stayed over
    for k, b in zip(where, win):
        lv = level[k]
        if lv is None:
            continue
        if b["h"] >= lv - dev and b["c"] < lv:
            rejected_above[k] += 1
        if b["l"] <= lv + dev and b["c"] > lv:
            rejected_below[k] += 1
    levels, kinds = [], []
    for k in range(bins):
        if level[k] is None or vol[k] / tot < 1.2 / bins or visits[k] < 3:
            continue
        above, below = rejected_above[k], rejected_below[k]
        if above >= min_touches and below >= min_touches:
            # A price the market bounced off in *both* directions is not a wall,
            # it is the middle of a range. Labelling it either way would make the
            # rule trade chop as if it were a breakout, so it is dropped. Measured
            # on the 5m sweep: without this the same level appeared twice with
            # opposite directions, and the nearest-level pick then chose the
            # label at random between two neighbouring bars.
            continue
        if above >= min_touches:
            levels.append(level[k])
            kinds.append(1)
        elif below >= min_touches:
            levels.append(level[k])
            kinds.append(-1)
    return levels, kinds


def fam_rel_volume(bars, mult=2.0, arm="follow", norm="tod", look=96,
                   days_look=20, max_bars=12, **_):
    """Trade a bar whose *volume* was anomalous for the clock, not for the tape.

    Lead (QuantNomad, "Relative Volume & Anomalies", TradingView UtVWRMwd, queued
    2026-12-05 from the script library). Its stated method is the whole idea:
    a raw volume spike is meaningless because crypto volume runs on a daily cycle
    — the same 1,000 contracts is a flood at 03:00 UTC and a trickle at 14:00 —
    so volume is *normalised against its own historical average* before it is
    called unusual. The script is the only lead in this file whose entire content
    is a normalisation, so the normalisation is what has to be measured.

    Two arms, differing in exactly one thing, which is the point:

    * ``norm="tod"`` (the lead) — the benchmark for bar i is the average volume of
      the *same UTC hour* over the last ``days_look`` days. This is the claim: the
      clock is the right baseline.
    * ``norm="flat"`` — the benchmark is a plain trailing average over ``look``
      bars. Same gate, same entries, same exits; only the definition of "average"
      changes. If the two arms measure the same, the time-of-day baseline buys
      nothing and the lead is a trailing-average filter in a calendar costume.

    ``arm`` is the second question the lead never asks. A volume anomaly says
    activity happened, not which way it goes, so both readings are run:
    ``"follow"`` takes the anomaly bar's own direction (close vs open) and
    ``"fade"`` takes the opposite. Both cannot be right; if they earn the same,
    the bar's direction carries no information and the family is a coin flip
    wearing a volume hat.

    ``mult=0`` is the control the family cannot do without (doctrine:
    reject-by-default): the identical direction rule on *every* bar, with the
    volume gate deleted. Whatever the gated arms earn above that is the gate's
    contribution, and nothing else.

    Causality: the benchmark for bar i is built only from bars strictly before i
    (the flat mean over ``bars[i-look:i]``; the time-of-day mean over the same
    clock hour on earlier days), so a bar never contributes to its own
    denominator — which would otherwise let one violent bar lower its own ratio.
    The decision is taken on bar i's close and `run` fills at the next open.

    Exits: the position is held for ``max_bars`` bars and then stood down, so a
    fresh anomaly is required to re-enter. There is no signal exit, because the
    lead has none — it marks conditions, it does not manage a position.
    """
    N = len(bars)
    pos = [0] * N
    if N < 3:
        return pos

    # --- the benchmark: one number per bar, from earlier bars only ------------
    bench = [None] * N
    if str(norm).lower() == "tod":
        want = max(1, int(days_look))
        hist: dict[int, list[tuple[int, float]]] = {}
        sums: dict[int, float] = {}
        for i in range(N):
            t = int(bars[i]["t"])
            bucket = (t // 3_600_000) % 24
            row = hist.setdefault(bucket, [])
            # Drop same-hour bars older than the lookback window, then average
            # what remains. The window is in days, not bars, because that is the
            # horizon the lead's "historical average" means.
            horizon = t - want * 86_400_000
            drop = 0
            while drop < len(row) and row[drop][0] < horizon:
                sums[bucket] -= row[drop][1]
                drop += 1
            if drop:
                del row[:drop]
            if row:
                bench[i] = sums[bucket] / len(row)
            v = float(bars[i].get("v") or 0.0)
            if v > 0:
                row.append((t, v))
                sums[bucket] = sums.get(bucket, 0.0) + v
    else:
        win = max(1, int(look))
        run = 0.0
        vals = [float(b.get("v") or 0.0) for b in bars]
        for i in range(N):
            if i >= 1:
                run += vals[i - 1]
                if i - 1 - win >= 0:
                    run -= vals[i - 1 - win]
                n_seen = min(i, win)
                if n_seen > 0 and run > 0:
                    bench[i] = run / n_seen
            # a zero benchmark (no volume yet) leaves the bar unjudged

    gated = float(mult) > 0
    fade = str(arm).lower().startswith("fade")
    side, held = 0, 0
    for i in range(1, N):
        if side == 0:
            if gated:
                b = bench[i]
                v = float(bars[i].get("v") or 0.0)
                # No benchmark means the bar cannot be judged unusual, and a bar
                # with no volume cannot be one. Refuse rather than trade it.
                if b is None or b <= 0 or v <= 0 or (v / b) < float(mult):
                    continue
            c, o = bars[i]["c"], bars[i]["o"]
            d = (1 if c > o else (-1 if c < o else 0)) * (-1 if fade else 1)
            if d:
                side, held = d, 0
        else:
            held += 1
            if held >= int(max_bars):
                side, held = 0, 0
        pos[i] = side
    return pos


def relative_volume(bars, look=480, cap=4.0):
    """Each bar's volume against a rolling **median** of the last ``look`` bars.

    The lead's own normalisation ("normalises volume against a rolling median,
    caps relative volume at News Spike Cap x median"). A median rather than a mean
    because one CPI candle inflates a mean for the rest of its window; the cap
    because an unweighted spike would otherwise dominate the next ``look`` bars of
    its own benchmark.

    ``cap <= 0`` means *no cap* rather than "weight everything at zero", the same
    convention `max_bars=0` (no time stop) and `mult=0` (gate off) use in this
    file. Without that reading the queue's own ``cap=0`` cell would be a silent
    no-op that measures nothing while looking like a measured setting.

    Causality: bar i's window is bars ``i-look .. i`` inclusive and the evicted
    ticket is ``i-look``, so bar i is in its own benchmark — a level, not a
    forecast. Nothing here reads a later bar.

    Measured, and the reason this is its own function: the first version of the
    window inserted the current volume and then popped the element equal to it,
    which leaves the multiset unchanged. The benchmark froze on the first ``look``
    bars: BTC 4-hour relative volume then read a mean of 0.61 and a minimum of 0.02
    on a 5.5-year tape that averages 1.25, which turned every later bar into a
    fabricated volume spike. `test_lead_volume_flow` now fails if the window stops
    following the tape.
    """
    n = len(bars)
    vols = [max(float(b.get("v") or 0.0), 0.0) for b in bars]
    win: list[float] = []
    out = [1.0] * n
    ceiling = float(cap) if float(cap) > 0 else float("inf")
    for i in range(n):
        insort(win, vols[i])
        if i >= int(look):
            win.pop(bisect_left(win, vols[i - int(look)]))
        if i >= 30 and win:
            med = win[len(win) // 2]
            out[i] = min(vols[i] / med, ceiling) if med > 0 else 0.0
    return out


def volume_pressure(bars, look=480, cap=4.0):
    """Signed, volume-weighted bar pressure — the PrismAlgoDev flow reading.

    Two parts, and both are the lead's own wording ("close location value and
    body-to-range ratio combined into a continuous polarity score", plus the
    median-relative volume weight in `relative_volume`):

    * polarity is *wick-aware*: where the close sits inside the bar's range
      (-1 at the low, +1 at the high), scaled up toward 1 as the body fills the
      range. A bar that closes on its high after a long lower wick reads positive
      even if it is red, which a "close vs open" rule cannot express.
    """
    n = len(bars)
    rel = relative_volume(bars, look, cap)
    out = [0.0] * n
    for i in range(n):
        rng = bars[i]["h"] - bars[i]["l"]
        if rng <= 0:
            continue
        clv = ((bars[i]["c"] - bars[i]["l"]) - (bars[i]["h"] - bars[i]["c"])) / rng
        body = abs(bars[i]["c"] - bars[i]["o"]) / rng
        out[i] = clv * (0.5 + 0.5 * body) * rel[i]
    return out


def fam_volume_flow(bars, arm="flow", smooth=9, look=480, cap=4.0, thresh=2.0,
                    rms_win=240, max_bars=0, **_):
    """Trade the sign of volume-weighted bar pressure, scaled by its own recent RMS.

    Lead (PrismAlgoDev, "Adaptive Volume Flow & Regime Matrix", TradingView
    lWltSlJS, queued 2026-12-07 by the discovery sweep). Its stated method is a
    pipeline, and each stage is a different object from anything already here:
    combine close-location and body-to-range into a continuous polarity, weight it
    by volume relative to a rolling **median** with the spikes capped, smooth it,
    then divide by its own rolling **root-mean-square** so the reading stays
    directional through a sustained trend instead of saturating, and read direction
    off the sign.

    Why that is not already measured here: `rel_volume` asks whether volume was
    *unusual* and takes the bar's own colour, which is a gate; `vwap_reclaim` and
    `vwap_range` fold volume into a price *level*. Neither turns volume into a
    signed pressure reading that can be compared against its own history.

    Three arms, each a complete rule on the same tape with the same exit, because
    otherwise a positive reading could be credited to the transform rather than to
    the volume:

    * ``arm="flow"`` — the lead. Long while the scaled reading is at or above
      ``thresh``, short at or below ``-thresh``, exit when it recovers through zero
      (the lead's own "release") or after ``max_bars``.
    * ``arm="price"`` — the identical smoothing, RMS scaling, thresholds and exit,
      with the volume weight and the wick-aware polarity **deleted**: polarity is
      the bar's own sign and relative volume is a constant. This is the control the
      claim cannot answer without. Whatever ``flow`` earns above this is what
      volume and the wick geometry are worth.
    * ``arm="fade"`` — the mirror, so a reading that merely follows the trend cannot
      be credited to flow rather than to the trend it sits inside.

    Measured 2026-12-07, dollars a typical trade net of fees, funding and spread
    (re-runnable with ``experiment --family volume_flow --timeframe 240 --params
    arm=flow,thresh=2.0``):

    * **4 hours, resting-limit entry / crossed exit.** The lead makes **$0.77** over
      294 trades (about one a week) and wins three of six stretches. Its own
      price-only control makes **$1.26** over 219 trades and wins **all six**. The
      mirror loses **52 cents**. Same ordering on the taker entry ($0.69 with three
      of six, against $1.21 with six of six) and at a half-threshold ($0.37 with
      three of six, against 9 cents with two).
    * **Across coins the ordering reverses, and that is the finding.** Cross-asset
      grading over the same 2,000 days, average profit per trade in risk units net
      of every cost (re-runnable with `crossval.validate("volume_flow", "240",
      params={"arm": "price", "thresh": 2.0})` for the control): bitcoin **0.069 for
      the lead against 0.117 for the control** — the control wins; ether **0.079
      against 0.053** — the lead wins; solana **0.104 against minus 0.026** — the
      lead wins decisively. Stretches won: 3 of 6 on bitcoin, 4 of 6 on ether, 4 of
      6 on solana for the lead. So the volume weighting *subtracts* on the coin this
      lab trades and *adds* on the two it does not. Neither arm is shippable: the
      lead grades **UNPROVEN** (no plateau at any of the three symbols) and the
      control, despite winning six of six stretches on bitcoin, grades **SPIKE** —
      one step along its own smoothing and the edge is gone.
    * **1 hour and faster: both long arms lose after costs.** One hour at a
      half-threshold is minus 28 cents a trade over 2,795 trades for the lead and
      minus 19 for the control — the usual fee wall rather than a finding about
      volume.

    So a signed, RMS-scaled pressure reading does make money on 4-hour bars, about a
    dollar a trade, and on bitcoin that money comes from the price transform with
    the volume weighting subtracted. The family ships with the control and the
    mirror beside it so the next reader cannot credit the wrong half — and so the
    cross-asset reversal, which is the only place volume helps, stays on the record.
    """
    n = len(bars)
    pos = [0] * n
    if n < 60:
        return pos
    mode = str(arm).lower()
    if mode == "price":
        # The control: the same transform on price alone. Volume weight removed and
        # the wick geometry removed together, so the arm differs from the lead in
        # exactly the two things the lead is *about*.
        raw = [1.0 if bars[i]["c"] > bars[i]["o"]
               else (-1.0 if bars[i]["c"] < bars[i]["o"] else 0.0) for i in range(n)]
    else:
        raw = volume_pressure(bars, look, cap)
    em = ema(raw, max(1, int(smooth)))
    span = max(2, int(rms_win))
    s2, flow = 0.0, [0.0] * n
    for i in range(n):
        s2 += em[i] * em[i]
        if i >= span:
            s2 -= em[i - span] * em[i - span]
        seen = min(i + 1, span)
        # `s2` is a running sum of squares and therefore cannot be negative in
        # exact arithmetic, but it is a float: on a tape where the reading is
        # constant, the add and the subtract of the same term do not cancel
        # exactly, and a reading of all zeros (the `cap=0` arm) leaves only that
        # rounding error. Raising a negative float to the 0.5 power yields a
        # *complex*, which then propagates into every comparison downstream and
        # crashes the run with a TypeError. Clamped, not hedged: a sum of squares
        # that has drifted below zero is zero.
        rms = (max(s2, 0.0) / seen) ** 0.5 if seen else 0.0
        flow[i] = em[i] / rms if rms > 1e-12 else 0.0
    sign = -1.0 if mode == "fade" else 1.0
    line = float(thresh)
    side, held = 0, 0
    for i in range(1, n):
        f = flow[i] * sign
        if side == 0:
            if f >= line:
                side, held = 1, 0
            elif f <= -line:
                side, held = -1, 0
        else:
            held += 1
            # The lead's release: the reading coming back through zero ends it.
            if (side > 0 and f <= 0) or (side < 0 and f >= 0):
                side, held = 0, 0
            elif max_bars and held >= int(max_bars):
                side, held = 0, 0
        pos[i] = side
    return pos


def fam_vol_shelves(bars, look=576, bins=30, refresh=12, min_touches=8, max_bars=12,
                    dev_atr=0.25, target_atr=0.0, **_):
    """Trade a close *through* a shelf that has been rejecting price.

    Entry is the first close beyond the nearest such shelf, in the direction the
    shelf's own history implies; exit is a close back through the shelf (the wall
    held after all), an optional ATR target, or ``max_bars``.

    The map is rebuilt every ``refresh`` bars rather than every bar: a shelf is a
    property of the last day or two of tape, and recomputing it per bar both costs
    a lot and lets a level flicker in and out of existence between neighbouring
    bars, which would fabricate entries out of bin-edge noise.

    Measured on BTC at Pionex costs before it was written here (scratch probes,
    2026-12-02): about 9-10 trades a day on 5m holding ~3 bars, grossing about
    +0.01R a trade and paying about 0.29R in fees — a clear loss. It is kept as a
    registered family anyway so the number is re-runnable rather than a scratch
    file, which is what "keep the failures" means.
    """
    N = len(bars)
    atr = alpha._atr(bars, 14)
    pos = [0] * N
    cache: dict[int, tuple[list, list]] = {}
    side, held, level, entry = 0, 0, 0.0, 0.0
    for i in range(look + 1, N):
        slot = i // refresh
        if slot not in cache:
            cache[slot] = vol_shelf_map(bars, i, look, bins, dev_atr * atr[i], min_touches)
            for old in [k for k in cache if k < slot - 2]:
                cache.pop(old, None)
        levels, kinds = cache[slot]
        c, pc = bars[i]["c"], bars[i - 1]["c"]
        if side == 0:
            best = None
            for lv, kd in zip(levels, kinds):
                crossed = (pc <= lv < c) if kd > 0 else (pc >= lv > c)
                if crossed and (best is None or abs(lv - c) < abs(best[0] - c)):
                    best = (lv, kd)
            if best:
                side, held, level, entry = best[1], 0, best[0], c
            pos[i] = side
            continue
        held += 1
        move = (c - entry) * side
        failed = (c < level) if side > 0 else (c > level)
        if failed or (bool(target_atr) and move >= target_atr * atr[i]) or held >= int(max_bars):
            side = 0
        pos[i] = side
    return pos


def fam_vol_squeeze(bars, n=20, look=96, q=0.25, max_bars=24, min_hold=1, **_):
    """Break a channel only while the tape is *compressed*, not merely quiet.

    The idea, and why it is not already here: every family in this file enters on
    a break of a level — a channel, a band, a shelf, a swing — and none of them
    asks what the tape looked like *before* the break. A break out of a squashed
    range is a different event from a break out of a wide one: the same dollar
    move covers more of the recent range, so the crowd that was fading the middle
    has to cover, and the stop that sits behind the range is close. That is the
    claim under test.

    The compression measure is deliberately the same one `vol_rank` uses, so the
    two families are comparable and this one does not smuggle in a new
    statistic: each bar's ATR relative to its own close, percentile-ranked inside
    the last ``look`` bars. ``q=0`` disables the gate and is the control arm — the
    identical breakout with the filter off — which is what makes the filter's
    contribution measurable instead of asserted (doctrine: reject-by-default).

    Entry is a close beyond the high/low of the previous ``n`` bars, taken only
    when the *previous* bar's rank is at or below ``q``. The rank of bar i-1 is
    used rather than bar i's own, because the breakout bar's own range is exactly
    what the filter is supposed to be describing before the move happened; a
    ranking that includes the breakout bar would let a violent bar qualify itself.

    Exit is a close back inside the channel (the break failed), ``max_bars``, or
    the catastrophe stop owned by `run`. ``min_hold`` suppresses an exit on the
    first bar after entry so a single wick back through the level cannot end a
    trade that the entry bar itself created.
    """
    N = len(bars)
    atr = alpha._atr(bars, 14)
    rank = vol_rank(bars, look) if q > 0 else None
    pos = [0] * N
    side, held, up_lv, dn_lv = 0, 0, 0.0, 0.0
    for i in range(n + 1, N):
        win = bars[i - n:i]
        hh = max(x["h"] for x in win)
        ll = min(x["l"] for x in win)
        c = bars[i]["c"]
        if side == 0:
            if atr[i] <= 0:
                continue
            # The gate reads the bar BEFORE the break (see docstring).
            if rank is not None and rank[i - 1] > q:
                continue
            if c > hh:
                side, held, up_lv, dn_lv = 1, 0, hh, ll
            elif c < ll:
                side, held, up_lv, dn_lv = -1, 0, hh, ll
        else:
            held += 1
            if held < int(min_hold):
                pos[i] = side
                continue
            failed = (c < up_lv) if side > 0 else (c > dn_lv)
            if failed or held >= int(max_bars):
                side = 0
        pos[i] = side
    return pos


def regime_readings(bars, htf):
    """Two readings of the slower frame, joined to the trading bars causally.

    Returns ``(adx, width)``, each a list aligned to ``bars`` whose values are
    either a float or ``None`` (that frame has not produced a reading yet). Both
    are joined through `_structure_mask`, so a trading bar only ever sees a
    slower bar that had already CLOSED.

    * ``adx`` — Wilder's trend-strength reading on the slower frame. It is the
      byttrade repo's own gate (``adx_below(20)``) and it answers "is this a
      trending tape or a drifting one";
    * ``width`` — the slower frame's Bollinger width, (upper - lower) / middle at
      ``n=20``, ``k=2``, which is the same repo's second gate
      (``bandwidth_below(0.20)``). It answers "is the tape quiet", which is a
      different question from "is it trending" and worth measuring separately:
      measured here, it is much the weaker of the two (see the family docstring).
    """
    closes = [b["c"] for b in htf]
    _plus, _minus, adx, ready = dmi(htf, 14)
    adx_al = [adx[i] if ready[i] else None for i in range(len(htf))]
    n, k = 20, 2.0
    width: list[float | None] = []
    for i in range(len(htf)):
        if i < n - 1:
            width.append(None)
            continue
        win = closes[i - n + 1:i + 1]
        m = sum(win) / n
        sd = (sum((x - m) ** 2 for x in win) / n) ** 0.5
        width.append((2.0 * k * sd) / m if m else None)
    return (_structure_mask(bars, htf, adx_al),
            _structure_mask(bars, htf, width))


def _sma_zscore(htf, length=75):
    """How far each higher-frame close sits from its own mean, in its own deviations.

    A third reading of the slower frame, beside `regime_readings`' trend strength
    and band width, and the one the `cloud_break` lead is built on: not "is the
    tape trending" but "has price already travelled away from its average".
    Standardised against the SAME window's standard deviation, so the reading is
    comparable across eras of very different volatility, and `None` until the
    window is full — an unseeded value may not be traded on by either gate arm.
    """
    n = int(length)
    closes = [b["c"] for b in htf]
    out: list[float | None] = []
    s = s2 = 0.0
    for i, c in enumerate(closes):
        s += c
        s2 += c * c
        if i >= n:
            old = closes[i - n]
            s -= old
            s2 -= old * old
        k = min(i + 1, n)
        if k < n:
            out.append(None)
            continue
        m = s / k
        var = s2 / k - m * m
        sd = math.sqrt(var) if var > 0 else 0.0
        out.append(((c - m) / sd) if sd > 0 else 0.0)
    return out


def fam_regime_break(bars, gate="off", measure="adx", thresh=20.0, regime_tf="D",
                     ema_n=20, atr_n=20, mult=2.0, trail_atr=5.0, max_bars=0, **_):
    """Break a channel, but only while the *slower* frame says the tape is quiet.

    Lead (byttrade/free-crypto-trading-bot, ``trend4h/`` — queued 2026-12-07 by the
    discovery sweep from ``trend4h/specs/``). The repo ships four specs that all
    share one structure no family in this file has ever had: the entry lives on the
    trading frame and the *permission to trade at all* comes from a different,
    slower frame. Its own gate is "Keltner(20, 20, 2) breakout on 4h **while
    daily ADX(14) is below 20**", with a 2xATR stop, a 5xATR ratchet and a 10xATR
    target. Read plainly, the claim is the opposite of every trend filter here: do
    not take the breakout of a channel while the market is already trending hard,
    because that is when a channel break is the end of the move rather than the
    start of one.

    Read that way, it makes sense, and it is a different question from `supertrend`'s
    higher-frame filters, which ask *which way* the slower trend points. This one
    asks *how much noise there is*, and it reads the answer on a frame four
    times slower, joined causally through `_structure_mask` (a trading bar sees
    only a slower bar that had already closed).

    Every knob is a comparison, not a constant copied from the repo:

    * ``gate`` — ``off`` is the identical channel and the identical ratchet with
      no slower-frame permission (the control every filter here is graded
      against). ``calm`` is the repo's claim: trade only while the slower reading
      is at or below the line. ``trend`` is its mirror, the same rule on the
      tape the repo says to avoid — without it a positive ``calm`` reading could
      not be told apart from "traded less often".
    * ``measure`` — ``adx`` or ``bbw``, the repo's two own gates. Measured
      below and emphatically not equivalent.
    * ``thresh`` — the line. Each measure states its own published default (20
      for ADX, 0.20 for band width) so a stored row always says which line it was
      graded on and never relies on a sentinel zero.
    * ``regime_tf`` — how much slower than the trading frame the reading is
      (``D`` is the repo's 4h/daily pair; ``240`` is one step).
    * ``ema_n``/``atr_n``/``mult`` — the channel. ``trail_atr`` is the ratchet,
      which is the repo's only exit; ``max_bars=0`` keeps that exactly.

    **Measured 2026-12-07** on BTC, 2,000 days, taker in and out, dollars a
    typical trade net of fees, funding and spread, on the cell that clears the
    owner's bar (1-hour bars, 2xATR stop, daily ADX gate at 20):

    * **$12.82 a trade over 237 trades, 0.83 a week, +304% over the test, money in
      all six stretches** (+$39, +$747, +$295, +$456, +$672, +$1,330). The
      same rule with the gate off makes **$0.89** over 970 trades and the mirror
      (`trend`, only trade while ADX is above 20) makes **minus $0.64** over 756.
      So the permission is not "trading less": it is the whole difference between
      a coin flip and a rule.
    * **The line is a broad region, not a spike.** 18 makes $13.17 (151 trades,
      six of six), 20 $12.82, 22 $8.04 (326, six of six), 25 $8.36 (443, five of
      six), 30 $4.47 (576, five of six), and even 15 — which nearly starves the
      rule at 64 trades — makes $12.12. So tightening the gate costs money
      smoothly instead of falling off a cliff.
    * **The ratchet is a region too.** 3xATR $0.91, 4x $3.89, 5x $12.82 (the
      repo's own), 6x $7.78, 8x $12.55. The one step that hurts is the tight
      trail, which cuts the long runs the rule is paid for.
    * **The channel is a region.** multiplier 1.5 $4.92, 2.0 $12.82, 2.5 $8.79,
      3.0 $12.78; ATR length 10 $8.32, 14 $9.51, 20 $12.82, 28 $4.15; the EMA
      basis 10 $10.20, 20 $12.82, 34 $12.57, 55 $14.39.
    * **The repo's second gate works too, and is weaker.** Daily band width below
      0.20 keeps 696 trades and makes **$6.33** a trade, also winning six of six
      stretches — half the ADX gate's money on three times the trades. Tightening
      it to 0.10 makes $11.74 but only three of six stretches; loosening to 0.30
      makes $2.53 and 0.40 $1.23. So both of the repo's published gates carry a
      real edge, the ADX one is the better of the two per trade, and the band
      width's own sweet spot is exactly where the repo put it.
    * **The slower frame must be a daily.** Reading the same ADX gate on 4-hour
      bars, one step above the trading frame, makes **$0.26** a trade over 450
      trades and three of six — a fiftieth of the daily gate's money. That
      is the measurement that says this is a *regime* filter and not a smoothing.
    * **Across coins**: ether **$9.45** a trade over 170 trades (five of six
      stretches), solana **$1.58** over 271 (four of six). Thinner on SOL, not a
      different tape.
    * **Across eras**: the last 500 days of the same tape make $13.32, the last
      750 $6.13, the last 1,000 $7.05, the last 1,250 $8.04, the last 1,500
      $14.66, the full 2,000 $12.82. On the full window the gate is worth
      $12.82 against $0.89 ungated; on the newest 1,000 days $7.05 against
      $1.07. Every window pays and every window pays more with the gate.
    * **Causality**: decisions on real 1-hour tape are unchanged when the future
      is truncated (pinned by a test), and the daily reading is joined only once
      that daily bar has closed.

    Caveat, stated because the gate reads it: a 5xATR ratchet on 1-hour bars holds
    a median of about two days, so this is a swing rule rather than a scalp, and
    its trade count (0.83 a week) sits inside the owner's range at the slow end.
    Three of the lab's own checks are less kind than the dollar figure, and all
    three are recorded rather than argued with:

    * **It is a fat-tail rule.** Remove each stretch's single best trade and only
      one of the six still pays (the lab's control, book-shuffling, keeps -0.209R
      against -0.379 for the same treatment applied to a random book). The first
      stretch is also its thinnest — 13 trades making $2.30 a trade — so "six of
      six" rests on a handful of very large runs rather than on a steady drip.
    * **The sample cannot yet prove it is not zero.** 237 trades at a standard
      error of 0.36 risk-units gives a t of 1.96 and a lower bound of 0.0006R:
      positive by a hair, and the lab's own reading is "indistinguishable from
      zero" — it would need about 886 trades to resolve.
    * **It is a search winner among thousands.** The deflated score against the
      7,592 configurations this lab has measured says the best-of-that-many
      explains it (probability 0.0005 against the 0.95 it asks). Within its own
      three settings it clears easily (0.98), so the edge is not a spike — but
      the number is still the top of a very wide search.

    What those three do not explain away is the comparison that is like-for-like:
    the identical channel, identical ratchet, identical stop and identical tape,
    with the daily permission switched off, makes $0.89 a trade over 970 trades,
    and the mirror arm makes minus $0.64 over 756. The permission is doing work
    that trading less often cannot do. Nothing here is shipped; the number is
    recorded for the validation area to grade across folds and symbols.
    """
    N = len(bars)
    if N < int(ema_n) + 2:
        return [0] * N
    closes = [b["c"] for b in bars]
    em = ema(closes, int(ema_n))
    at = alpha._atr(bars, int(atr_n))
    up = [em[i] + float(mult) * at[i] for i in range(N)]
    dn = [em[i] - float(mult) * at[i] for i in range(N)]
    allow = [True] * N
    if str(gate).lower() != "off":
        dst_ms = _frame_ms(regime_tf)
        src_ms = int(bars[1]["t"]) - int(bars[0]["t"]) if N > 1 else 0
        if not src_ms or dst_ms is None or dst_ms <= src_ms:
            # A gate that cannot be built must not silently become "off": that
            # would record the unfiltered rule under the filtered arm's name.
            return [0] * N
        htf = _resample(bars, dst_ms)
        if len(htf) < 40:
            return [0] * N
        adx_al, wid_al = regime_readings(bars, htf)
        is_adx = str(measure).lower().startswith("adx")
        series = adx_al if is_adx else wid_al
        # The line is always explicit: a threshold of 0 is the repo's own default
        # for its band-width gate would be indistinguishable from "unset", so the
        # measure owns its published value and a stored row never depends on a
        # sentinel. A bbw arm that passes 0 gets 0.20, not 0.0 (which would admit
        # nothing at all and look like a dead rule).
        line = float(thresh)
        if line <= 0:
            line = 20.0 if is_adx else 0.20
        elif not is_adx and line > 5.0:
            # A bbw arm handed an ADX-sized number by mistake would admit every
            # bar: that is the unfiltered rule wearing the gate's name.
            line = line / 100.0
        want_calm = str(gate).lower().startswith("calm")
        allow = [False if v is None else ((v <= line) if want_calm else (v > line))
                 for v in series]
    pos = [0] * N
    side, extreme, held = 0, 0.0, 0
    for i in range(int(ema_n) + 1, N):
        b, c = bars[i], bars[i]["c"]
        if side == 0:
            if at[i] <= 0 or not allow[i]:
                continue
            if c > up[i] and bars[i - 1]["c"] <= up[i - 1]:
                side, extreme, held = 1, c, 0
            elif c < dn[i] and bars[i - 1]["c"] >= dn[i - 1]:
                side, extreme, held = -1, c, 0
            pos[i] = side
            continue
        held += 1
        if side > 0:
            extreme = max(extreme, b["h"])
            done = (bool(max_bars) and held >= int(max_bars)) or c < extreme - float(trail_atr) * at[i]
        else:
            extreme = min(extreme, b["l"])
            done = (bool(max_bars) and held >= int(max_bars)) or c > extreme + float(trail_atr) * at[i]
        if done:
            side = 0
        pos[i] = side
    return pos



def fam_cloud_break(bars, arm="cloud", conv=9, base=26, span_b=52, shift=26,
                    gate="off", gate_tf="D", gate_len=75, gate_sigma=1.0,
                    trail_atr=5.0, max_bars=0, **_):
    """Break out of a *displaced* cloud, only while the slower frame sits near its own mean.

    Lead (byttrade/free-crypto-trading-bot, ``trend4h/specs/zmid1d_cloud4h.json`` —
    the third of that repo's four specs, and the only one this lab had never built;
    ``kc2_4h_adx1d`` is `regime_break`). Two things here are new to this file, and
    each is measured against its own control rather than credited:

    * **the object is a cloud, not a band.** Every other family here reads one
      line or one band around price. An Ichimoku cloud is two spans averaged and
      then *projected forward* ``shift`` bars, so the thing being broken today was
      drawn from prices that closed ``shift`` bars ago. That displacement is the
      whole mechanism: a band re-fits on the bar it acts on, a cloud does not,
      and ``arm="flat"`` is the identical two spans with the displacement deleted
      — the same geometry moved back to the current bar. If the cloud's forward
      projection is worth anything, the flat arm must lose it.

    * **the permission is distance, not direction and not strength.** `regime_break`
      asks "is the daily tape quiet" (ADX) and `supertrend`'s filters ask "which
      way is the slower trend" (structure, EMA). This lead asks a third question:
      is the daily close still *near its own average* — within ``gate_sigma``
      standard deviations of a ``gate_len``-bar SMA. Read plainly: take a channel
      break only while the slower frame has not already travelled far from its
      mean, because that is when a break is the start of a move rather than the
      last gasp of one. ``gate="near"`` is the lead's claim, ``gate="far"`` is
      its mirror (only when the daily close is already stretched), and
      ``gate="off"`` is the identical rule without a permission. Without the
      mirror a positive ``near`` reading could not be told apart from "traded
      less often" — the same attribution argument `regime_break` rests on.

    Causality: the spans use bars <= i, the cloud a trading bar compares against
    is the one that had already been *drawn* ``shift`` bars earlier (indexed at
    ``i - shift``, never ``i + shift``), and the daily permission is joined
    through `_structure_mask`, so a trading bar sees only a slower bar that had
    CLOSED. ``run`` fills every decision at the next open.

    ``arm="cloud"`` is the lead and ``arm="flat"`` its control; both carry the
    same exits — a close back inside the cloud, ``trail_atr`` as a ratchet from
    the best price since entry, ``max_bars`` as a time stop, or the catastrophe
    stop `run` owns.

    **Measured 2026-12-07** on BTC at Pionex costs, taker in and out, dollars a
    typical trade net of fees, funding and spread. The lead works on the frame the
    repo chose and fails on the one below it:

    * **4-hour bars, 3xATR stop — the lead makes $5.49 a trade over 110 trades and
      wins 5 of 6 stretches.** Every other part of the sentence is a real
      difference on that same tape, which is what makes it worth recording rather
      than dismissing: the identical rule with **no permission** makes **$1.36**
      over 232 trades and wins 3 of 6; the **mirror** (only when the daily close is
      already stretched, the tape the repo says to avoid) makes **minus $0.66**
      over 148 and wins 1 of 6; and the **identical two spans with the forward
      displacement deleted** make **$0.34** over 387 and win 2 of 6. So the
      permission is worth $4.13 a trade and the projection $5.15, and neither is
      "trading less often" — the mirror arm trades more often than the lead and
      loses.
    * **1-hour bars, 2xATR stop — the whole thing loses money.** The lead makes
      **minus $0.28** a trade over 501 trades and wins 1 of 6, the unfiltered rule
      **minus $0.35** over 1,147, and the mirror minus $0.31 over 672. On this tape
      the *flat* control is the best cell ($0.41 over 1,695), i.e. the displacement
      that pays on 4-hour bars costs money here. Recorded because it bounds the
      claim: this is a slow-frame rule, not a mechanism that survives being sped up,
      and the cost of the extra trades is the whole edge.
    * **Every knob is a region, not a spike.** On the 4-hour cell: the sigma line
      makes $6.55 at 0.5, $9.78 at 0.75, $5.49 at 1.0, $3.09 at 1.5, $1.59 at 2.0;
      the average's length $2.56 at 20, $4.07 at 50, $5.49 at 75, $9.55 at 100; the
      ratchet $6.01 at 3x, $4.69 at 4x, $5.49 at 5x, $5.00 at 6x, $4.84 at 8x; the
      displacement $1.92 at 0, $3.85 at 13, $5.49 at 26, $8.00 at 52; the stop
      $6.65 at 2x through $4.14 at 5x. Nothing falls off a cliff in any direction,
      and the displacement's own ladder is monotone upward — the projection is
      doing the work it is supposed to, and more of it pays more.
    * **What stops it is frequency, and it is not fixable by the exits.** 110
      trades in 2,000 days is **about two trades a month**, a fifth of the owner's
      floor. The repo's own time stop, added to lift the count, lifts it and
      destroys the money: 24 bars makes $3.21 over 156 trades and wins 4 of 6, 12
      bars $1.44 over 176 and 4 of 6. So the trades this rule needs to reach the
      bar are exactly the trades it cannot afford, and the honest verdict is
      **measured and rejected on frequency, not on edge**.

    Recorded, not adopted. Nothing here is a rule for the owner: it does not trade
    often enough, and trading it more often is what the numbers say not to do.
    """
    N = len(bars)
    pos = [0] * N
    cv, bs, sb = int(conv), int(base), int(span_b)
    if N < sb + int(shift) + 2 or min(cv, bs, sb) < 2:
        return pos
    hi = [b["h"] for b in bars]
    lo = [b["l"] for b in bars]
    # Tenkan / Kijun / Senkou B, as their own trailing extremes. Written as an O(n)
    # running window rather than a per-bar min() so a 2,000-day 1-hour series does
    # not pay three window scans per bar.
    def _mid(n):
        out = [0.0] * N
        for i in range(N):
            w = min(i + 1, n)
            out[i] = 0.5 * (max(hi[i - w + 1:i + 1]) + min(lo[i - w + 1:i + 1]))
        return out
    tenkan, kijun, senkou_b = _mid(cv), _mid(bs), _mid(sb)
    # Span A is the average of the two faster spans, Span B its own; the cloud is
    # their min/max, drawn `shift` bars ahead. `arm="flat"` reads the pair at the
    # current bar instead of the displaced one — the identical two spans with the
    # projection deleted, which is the control the displacement cannot answer for
    # itself.
    lag = int(shift) if str(arm).lower().startswith("cloud") else 0
    up = [0.0] * N
    dn = [0.0] * N
    for i in range(N):
        j = i - lag
        if j < 0:
            up[i], dn[i] = 0.0, 0.0
            continue
        a, b_ = 0.5 * (tenkan[j] + kijun[j]), senkou_b[j]
        up[i], dn[i] = max(a, b_), min(a, b_)
    allow = [True] * N
    if str(gate).lower() != "off":
        dst_ms = _frame_ms(gate_tf)
        src_ms = int(bars[1]["t"]) - int(bars[0]["t"]) if N > 1 else 0
        # A gate that cannot be built must not silently become "off": that would
        # record the unfiltered rule under the filtered arm's name.
        if not src_ms or dst_ms is None or dst_ms <= src_ms:
            return [0] * N
        htf = _resample(bars, dst_ms)
        if len(htf) < int(gate_len) + 2:
            return [0] * N
        z = _sma_zscore(htf, int(gate_len))
        want_near = str(gate).lower().startswith("near")
        allow = [False if v is None else ((abs(v) <= float(gate_sigma)) if want_near
                                          else (abs(v) > float(gate_sigma)))
                 for v in _structure_mask(bars, htf, z)]
    atr = alpha._atr(bars, 14)
    side, extreme, held = 0, 0.0, 0
    start = max(sb, lag) + 1
    for i in range(start, N):
        b, c = bars[i], bars[i]["c"]
        if up[i] <= 0.0 or dn[i] <= 0.0:
            pos[i] = side
            continue
        if side == 0:
            if not allow[i]:
                pos[i] = 0
                continue
            prev = bars[i - 1]["c"]
            if c > up[i] and prev <= up[i - 1]:
                side, extreme, held = 1, c, 0
            elif c < dn[i] and prev >= dn[i - 1]:
                side, extreme, held = -1, c, 0
            pos[i] = side
            continue
        held += 1
        # Two exits, both the lead's own: a close back inside the cloud (the break
        # failing) and the ATR ratchet off the best price seen since entry, which
        # is what banks a run the cloud alone would have given back.
        if side > 0:
            extreme = max(extreme, b["h"])
            done = c < dn[i]
            if trail_atr and atr[i] > 0:
                done = done or (c < extreme - float(trail_atr) * atr[i])
        else:
            extreme = min(extreme, b["l"])
            done = c > up[i]
            if trail_atr and atr[i] > 0:
                done = done or (c > extreme + float(trail_atr) * atr[i])
        done = done or (bool(max_bars) and held >= int(max_bars))
        if done:
            side = 0
        pos[i] = side
    return pos


def fam_liquidity_sweep(bars, pivot=5, vol_mult=0.0, vlook=20, max_bars=12, **_):
    """Fade a *liquidity sweep* of a confirmed swing, gated on the sweep's volume.

    Lead (Jos-ProTrader, "Volume Map + (Window) & Liquidity Taken [JPT]"): price
    runs a previous swing high, takes the stops resting beyond it, and closes back
    underneath. The claim is that the sweep has *consumed* the liquidity that was
    sitting there, so the next move is away from the level — and that the signal
    is only worth taking when the sweep bar carries above-average volume.

    This family is deliberately the fade. `swing_structure` in the same table
    takes the identical poke and goes *with* it, so the two make a matched pair on
    one event: if either measured positive the event would be tradeable, and if
    both are negative the event is not profitable at this cost in either
    direction. That is a stronger statement than one arm alone could make.

    ``vol_mult`` is the knob that carries the lead's actual argument. At 0 the
    gate is off and the family is the plain sweep fade — which is the control arm
    the gate is judged against, not a default of convenience. Above 0 a sweep only
    counts when its own volume is at least ``vol_mult`` times the trailing
    ``vlook``-bar average, and that average ends on the bar *before* the sweep so
    the sweep bar cannot inflate its own baseline.

    Causality: a swing high at bar j is only knowable once ``pivot`` bars have
    closed to its right, so it enters the table at ``j + pivot`` and is used from
    there. A pivot needs a strictly higher high than the bars on its left (equal
    highs on both sides would make every bar of a flat stretch its own swing).
    The decision is taken on a close and `run` fills it at the next open.

    Exit is a close back through the level the sweep reclaimed (the sweep failed),
    ``max_bars`` as a time stop, or the catastrophe stop owned by `run`.
    """
    N = len(bars)
    pos = [0] * N
    last_hi = last_lo = None
    side, held, level = 0, 0, 0.0

    # Trailing volume average, causal: the window for bar i ends on bar i-1, so a
    # quiet tape cannot be made to look busy by the very bar being judged.
    vavg = [0.0] * N
    run_v = 0.0
    for i in range(N):
        w = min(i, int(vlook))
        vavg[i] = (run_v / w) if w else 0.0
        run_v += bars[i]["v"]
        if i >= vlook:
            run_v -= bars[i - vlook]["v"]

    for i in range(N):
        j = i - pivot
        if j >= pivot:
            left_b = bars[j - pivot:j]
            right_b = bars[j + 1:j + pivot + 1]
            if right_b:
                if bars[j]["h"] > max(x["h"] for x in left_b) \
                        and bars[j]["h"] >= max(x["h"] for x in right_b):
                    last_hi = bars[j]["h"]
                if bars[j]["l"] < min(x["l"] for x in left_b) \
                        and bars[j]["l"] <= min(x["l"] for x in right_b):
                    last_lo = bars[j]["l"]
        b = bars[i]
        c = b["c"]
        if side != 0:
            held += 1
            failed = (c > level) if side < 0 else (c < level)
            if failed or held >= int(max_bars):
                side = 0
            pos[i] = side
            continue
        swept, lvl = 0, 0.0
        if last_hi is not None and b["h"] > last_hi and c < last_hi:
            swept, lvl = -1, last_hi        # stops above were taken, price refused it
        elif last_lo is not None and b["l"] < last_lo and c > last_lo:
            swept, lvl = 1, last_lo
        if swept:
            if vol_mult > 0 and vavg[i] > 0 and b["v"] < vol_mult * vavg[i]:
                pos[i] = 0                  # the gate's own refusal, not a trade
                continue
            side, held, level = swept, 0, lvl
        pos[i] = side
    return pos


def _confirmed_pivots(bars, m):
    """Every confirmed swing ``(bar_index, price, +1|-1)`` in the order it became known.

    The SAME strictness as `structure_levels` (strictly above the bars to the left,
    no lower than the bars to the right), yielded once per confirmation bar
    ``j + m`` rather than kept as a last-and-previous pair.

    `_swing_pivots` is deliberately not reused here: it maintains an *alternating*
    zigzag, so a second high at the same price REPLACES the first instead of
    adding to it, which is exactly the event a pool of equal highs is made of.
    What has to stay identical is the pivot test, not the bookkeeping — so a test
    pins that every pivot `_swing_pivots` keeps also appears in this stream, and
    that this stream is a superset only where two turns of the same kind arrive.
    """
    m = max(int(m), 1)
    N = len(bars)
    out = []
    for i in range(N):
        j = i - m
        if j < m or j + m > N - 1:
            continue
        left, right = bars[j - m:j], bars[j + 1:j + m + 1]
        if not right:
            continue
        b = bars[j]
        if b["h"] > max(x["h"] for x in left) and b["h"] >= max(x["h"] for x in right):
            out.append((j, b["h"], 1))
        if b["l"] < min(x["l"] for x in left) and b["l"] <= min(x["l"] for x in right):
            out.append((j, b["l"], -1))
    return out


def fam_pool_sweep(bars, pivot=5, min_pool=2, tol_atr=0.15, levels=5, arm="pool",
                   max_bars=12, **_):
    """Sweep an EQUAL-HIGHS / EQUAL-LOWS POOL of levels, not one stale swing.

    Lead (Viprasol, "Viprasol Liquidity & Zone Master", TradingView Vf8kwQz5,
    queued 2026-12-08 by the discovery sweep, whose own text is unusually
    complete — it is an indicator, and it states the object it adds): "a new swing
    within 0.15 x ATR(14) of an active level is merged into one pool, drawn
    thicker and tagged EQH / EQL. Sweeps of a pool are labelled EQH SWEPT / EQL
    SWEPT."

    Why that is a different event from every sweep this file already trades. Four
    families fade or take a single confirmed swing (`liquidity_sweep`,
    `swing_structure`, `sr_break`, `order_block`), and each of them treats one
    swing high as one level. A pool is the case the single-level rules throw away:
    two or three highs at the SAME price, which is where a cluster of stops sits
    and where the crowd's own line was drawn twice. The lead's claim is that the
    pool, not the swing, is the level that matters — so it is measured as an arm
    and the pooling is deleted for the control, never assumed:

    * ``arm="pool"``   — the lead: only levels built from ``min_pool`` or more
      merged swings count, and the trade is the fade of the sweep (wick through
      the pool's outer price, close back inside it: the stops above were taken
      and price refused the level).
    * ``arm="single"`` — the identical sweep, the identical exits, with the merge
      deleted: every confirmed swing is its own level and one swing is enough.
      This is the arm the pooling has to beat, and it is not the same rule as
      ``min_pool=1``: at ``min_pool=1`` every level is *eligible*, but nearby ones
      still MERGE, so the price a sweep has to clear is the pool's outer edge
      rather than the single swing's own high. The two differ and the suite pins
      that they differ, because "pooling switched off" has to mean off.
    * ``arm="take"``   — the mirror: the same pools, entered on a close THROUGH
      the level (the lead's own second ending, "taken"). It answers the opposite
      hypothesis — that a pool being cleared is a break to follow, not a level to
      fade — and a positive reading on the fade that this arm matches would be
      measuring "price moved", not "the level held".

    Causality, which is the whole difficulty of a pool. A swing at bar ``j`` is
    knowable only once ``pivot`` bars have closed to its right, so it enters the
    pool table at ``j + pivot`` and is used from there. The sweep test on bar ``i``
    therefore runs BEFORE that bar's own confirmation is applied, so no level can
    be created and swept by the same bar. A pool's price is the outer price
    (highest high, lowest low) as the script states, its age is the age of the
    level it merged into, and a level ends the moment it is swept or taken, so
    the same pool cannot be traded twice. `run` fills the decision at bar i+1's
    open.

    Exits are the level failing (a close back through the pool's outer price
    against the position), ``max_bars`` as a time stop, and `run`'s catastrophe
    stop. ``levels`` is the script's own five-per-side memory.

    The ATR tolerance is the lead's definition, not a knob invented here: 0.15 of
    the current ATR is what makes two highs "equal", and the queue walks both sides
    of it so a pool count that only exists at one tolerance cannot pass for a
    plateau.

    **Measured 2026-12-08** on BTC, 2,000 days, at Pionex costs, dollars a typical
    trade net of fees, funding and spread, a resting entry and a crossed exit
    (re-runnable with ``experiment --family pool_sweep --timeframe 120 --params
    arm=take,min_pool=2,tol_atr=0.3,max_bars=12``):

    * **The pooling is real, and it points the other way from the lead's own
      label.** On 2-hour bars the merge-deleted control loses $0.14 a trade over
      1,722 trades (1 of 6 stretches positive); the pool arm entered as the script
      labels "taken" — a close THROUGH the level — makes **$0.87 a trade over 486
      trades, 5 of 6 stretches, +42%** with a 10% worst drawdown. Fading the sweep,
      the arm the script's "EQH SWEPT" label implies, **loses $0.37 a trade** over
      475 trades and holds 1 of 6. So the pool carries information, and it is the
      information that the stop cluster is being cleared, not that the level holds.
    * **It does not clear the owner's bar.** +42% over five and a half years is
      about 7% a year on trades under a dollar, so this is a real edge too small to
      ship yet — recorded as measured, not promoted.
    * The tightest tolerance is the strongest cell and the only 6-of-6 one: 0.1 x
      ATR makes **$1.54 a trade over 185 trades**, but that is 0.65 a week and +28%
      over the whole test, so trading less buys consistency, not speed.
    * "Equal" behaves like a region rather than a spike: 0.1, 0.15, 0.3 and 0.5 all
      pay on BTC ($1.54, $0.94, $0.87, $0.79 a trade). The same 2-hour cell also
      pays on ETH (+$0.62) and SOL (+$1.34).
    * On 1-hour bars the same rule at the lead's own 0.15 tolerance is negative
      (-$0.37 a trade, 2 of 6 stretches), so this is a 2-hour rule and is
      reported as one.
    """
    N = len(bars)
    pos = [0] * N
    if N < 3:
        return pos
    atr = alpha._atr(bars, 14)
    pv = max(int(pivot), 1)
    tol_f = max(0.0, float(tol_atr))
    cap_levels = max(1, int(levels))
    merge = str(arm).lower() != "single"
    need = max(1, int(min_pool)) if merge else 1
    follow = str(arm).lower() == "take"

    # Pivot confirmations indexed by the bar at which they become knowable.
    pending: dict[int, list] = {}
    for j, px, kind in _confirmed_pivots(bars, pv):
        pending.setdefault(j + pv, []).append((px, kind))

    # Each active level: [outer_price, merges]. Newest last, so the oldest is the
    # one dropped when the memory is full.
    hi_lv: list[list] = []
    lo_lv: list[list] = []

    def place(table, px, tol, up):
        """Merge ``px`` into a level within ``tol``, else add it as a new one."""
        if merge:
            for row in table:
                if abs(px - row[0]) <= tol:
                    # The pool's price is the OUTER price, exactly as the script
                    # draws it: a sweep has to clear every high (or low) in it.
                    row[0] = max(row[0], px) if up else min(row[0], px)
                    row[1] += 1
                    return
        table.append([px, 1])
        while len(table) > cap_levels:
            table.pop(0)

    side, held, level = 0, 0, 0.0
    for i in range(N):
        b = bars[i]
        c = b["c"]
        a = atr[i]
        if side != 0:
            held += 1
            failed = (c > level) if side < 0 else (c < level)
            if failed or held >= int(max_bars):
                side, held = 0, 0
            pos[i] = side
        else:
            best = None                     # (price, side, table, row)
            if a > 0:
                for row in hi_lv:
                    if row[1] < need:
                        continue
                    px = row[0]
                    hit = (c > px) if follow else (b["h"] > px and c < px)
                    if hit and (best is None or abs(px - c) < abs(best[0] - c)):
                        best = (px, 1 if follow else -1, hi_lv, row)
                for row in lo_lv:
                    if row[1] < need:
                        continue
                    px = row[0]
                    hit = (c < px) if follow else (b["l"] < px and c > px)
                    if hit and (best is None or abs(px - c) < abs(best[0] - c)):
                        best = (px, -1 if follow else 1, lo_lv, row)
            if best is not None:
                level, side, held = best[0], best[1], 0
                # A level ends when it is swept or taken; the trade is its last use.
                if best[3] in best[2]:
                    best[2].remove(best[3])
            pos[i] = side
        # Confirmations learnable at this bar's close, applied AFTER the decision,
        # so no level can be created and swept by the same bar.
        for px, kind in pending.get(i, ()):
            if kind > 0:
                place(hi_lv, px, tol_f * a, True)
            else:
                place(lo_lv, px, tol_f * a, False)
    return pos


def fam_trap_share(bars, pivot=5, arm="fade", share_min=0.5, levels=5,
                   tol_atr=0.15, max_bars=12, **_):
    """Trade a swept swing by HOW MUCH of the sweep bar sat beyond the level.

    Leads (TradingView library, both found by the 2026-12-09 discovery sweep):
    "Liquidity Trap Profiler [AxeAlgo]" (3SpCJnpg) and "Sweep Lab: Session
    Liquidity & Outcome Stats" (azlDPnMT). Both authors make the same argument,
    and it is one this file has never tested: a pierce of a level is two
    different events depending on *where inside the candle the volume traded*.
    A thin wick through the level tested nothing; a candle that spent most of
    its range beyond the level and still closed back inside had real
    participation and rejected it — the script's word is a *trap*, and the
    traders caught beyond the level are the fuel for the move back.

    Why this is not `liquidity_sweep` re-run. That family gates the identical
    poke on the bar's TOTAL volume against its trailing average. Total volume
    cannot tell the two candles apart: a bar that traded 3x its average but
    spent 5% of its range beyond the level and a bar at 1x average that spent
    70% of its range there look the same to `vol_mult`. The share is a
    different measurement of the same event, so a positive reading here says
    something `vol_mult` could not have said.

    The share is read off the bar's own geometry rather than a lower-timeframe
    profile, because only OHLCV is cached: for an upside pierce it is
    ``(high - level) / (high - low)``, clipped to one. That is the same linear
    assumption every volume-at-price estimate without intrabar data makes; it
    is stated here so the number is not read as a tick-precision profile.

    * ``arm="fade"`` — the lead: a pierce that closes back inside, with at least
      ``share_min`` of the range beyond the level, is shorted. Exit is a close
      back through the level, ``max_bars``, or `run`'s catastrophe stop.
    * ``arm="take"`` — the mirror on the identical event: a bar that closes
      BEYOND the level with the same heavy participation, taken with it. A
      positive fade that this arm also matches would only be saying "price
      moved", so the two are always read together.
    * ``share_min=0`` is the control cell, not a default of convenience: it is
      the plain sweep fade (or take) with the share gate deleted, which is what
      the share has to beat before the geometry explains anything.

    ``levels`` is the per-side memory of confirmed swings, ``tol_atr`` the
    minimum poke in ATRs (so a one-tick graze is not an event), and a level is
    consumed by the trade it produces, so the same swing cannot pay twice.

    Causality: a swing at bar ``j`` is knowable only at ``j + pivot``, so it
    enters the table then, after that bar's own decision; the decision is taken
    on a close and `run` fills it at the next open.

    **Measured 2026-12-09** on BTC at Pionex costs, 2,000 days, 80% of equity as
    margin at 10x, dollars a typical trade net of fees, funding and spread:

    * **The share gate does not help, and the rule loses.** On 2-hour bars the
      gated fade (share >= 0.5) loses $1.24 a trade over 803 trades and holds
      1 of 6 stretches; the control with the gate deleted (share 0) does
      slightly *better* per trade at -$1.15 over 871 trades, still 1 of 6. The
      geometry is not what was wrong with the sweep fade — removing it changed
      nothing in the right direction.
    * **The mirror loses too.** "Take" the same heavy pierce with the move:
      -$3.46 a trade over 289 trades, 0 of 6 stretches. So the event is not
      tradeable in either direction at these costs.
    * **4-hour bars are the same story, worse on consistency:** -$3.31 a trade
      over 302 trades, 0 of 6. On 1-hour bars the fade does +0.03R per trade
      before the bill, but 1,020 trades carry $2,154 of fees against a $1,000
      account, so the account is wiped: the signal is real enough to be
      non-random and far too small to pay for its own turnover.
    * Conclusion recorded as a rejection: sweeping a level is a frequent event,
      and at 2 hours the rule's gross take is $9.41 a trade against a bill of
      $10.65 (fees, funding, spread) — about 0.03R of risk per round trip. The
      edge the scripts claim is real enough to be visible and smaller than its
      own turnover, so no setting of the share gate can rescue it. What would:
      fewer, larger trades — a slower frame or a filter that removes trades
      without removing the dollars, which is the opposite of what a trap filter
      does.
    """
    N = len(bars)
    pos = [0] * N
    if N < 3:
        return pos
    atr = alpha._atr(bars, 14)
    pv = max(int(pivot), 1)
    tol_f = max(0.0, float(tol_atr))
    cap = max(1, int(levels))
    sh_min = min(max(float(share_min), 0.0), 1.0)
    follow = str(arm).lower() in ("take", "break", "follow")

    pending: dict[int, list] = {}
    for j, px, kind in _confirmed_pivots(bars, pv):
        pending.setdefault(j + pv, []).append((px, kind))

    hi_lv: list[float] = []
    lo_lv: list[float] = []

    def place(table, px):
        table.append(px)
        while len(table) > cap:
            table.pop(0)

    side, held, level = 0, 0, 0.0
    for i in range(N):
        b = bars[i]
        c = b["c"]
        a = atr[i]
        if side != 0:
            held += 1
            failed = (c > level) if side < 0 else (c < level)
            if failed or held >= int(max_bars):
                side, held = 0, 0
            pos[i] = side
        else:
            best = None                      # (price, side, table it came from)
            rng = b["h"] - b["l"]
            if a > 0 and rng > 0:
                for table, up in ((hi_lv, True), (lo_lv, False)):
                    for px in table:
                        if up:
                            if b["h"] <= px:
                                continue
                            beyond = b["h"] - px
                            closed_ok = (c > px) if follow else (c < px)
                            sgn = 1 if follow else -1
                        else:
                            if b["l"] >= px:
                                continue
                            beyond = px - b["l"]
                            closed_ok = (c < px) if follow else (c > px)
                            sgn = -1 if follow else 1
                        if beyond < tol_f * a:
                            continue
                        if beyond / rng + 1e-12 < sh_min:
                            continue
                        if not closed_ok:
                            continue
                        if best is None or abs(px - c) < abs(best[0] - c):
                            best = (px, sgn, table)
            if best is not None:
                level, side, held = best[0], best[1], 0
                # The level is consumed by the trade it produced.
                if best[0] in best[2]:
                    best[2].remove(best[0])
            pos[i] = side
        # Confirmations learnable at this bar's close, applied AFTER the decision.
        for px, kind in pending.get(i, ()):
            if kind > 0:
                place(hi_lv, px)
            else:
                place(lo_lv, px)
    return pos


def fam_grid_fade(bars, anchor=240, step_atr=2.0, target_atr=0.0, max_bars=48, **_):
    """Buy a *fixed step* below a slow mean, sell a *fixed step* above it.

    Lead: sanmaxdev/twingrid-binance (queued as a discovery lead, 2026-12-03). Its
    live bot places a base order when price is displaced from a reference and adds
    safety orders at a step that scales with ATR, taking profit at a fixed dollar
    target. Reduced to what one target-position series can express, the mechanism
    being tested is the part that is not a trend follower and not a level break:

      * the entry trigger is a *distance from a slow anchor* (mean ± step×ATR),
        not a band touch, not a swing, not a breakout — a grid buys weakness
        relative to its own average and sells strength relative to it;
      * the exit is a *fixed profit target* (``target_atr``), which is the only
        exit shape in this file that is not "the move failed" or "time ran out".
        A grid's whole economics is many small wins against a few full stops, so
        the win rate is expected to be high and the average win tiny. That is
        precisely the profile a 0.10% round trip destroys, which is why it is
        worth measuring rather than assuming.

    ``target_atr=0`` is the control arm: the same entries, exited only when price
    returns to the anchor. Without it the target would be an unmeasured filter —
    the two cells differ in one knob, so whatever the target adds is attributable.

    Causality: the anchor is the SMA of closes up to and including bar i, the ATR
    is Wilder's over bars up to i, and the decision on bar i fills at bar i+1's
    open in `run`. Nothing here reads a later bar.
    """
    N = len(bars)
    c = [b["c"] for b in bars]
    atr = alpha._atr(bars, 14)
    sma_anchor = sma(c, int(anchor))
    pos = [0] * N
    side, held, entry = 0, 0, 0.0
    step = float(step_atr)
    target = float(target_atr)
    # A grid buys once at its step and takes its profit once; it does not re-buy
    # the same displaced bar it just closed on. Without this latch a tape that
    # stays displaced produced a close and a re-open on every single bar — an
    # entry fee per bar for no new information, which is what the cost model would
    # charge for and a live grid would never do. A side re-arms when price is back
    # inside the band, or when it has fallen a further full step out: that second
    # case is the grid's safety order, reduced to one position series instead of
    # a ladder.
    armed_long = armed_short = True
    for i in range(1, N):
        a = atr[i]
        if a <= 0:
            pos[i] = side
            continue
        base = sma_anchor[i]
        lo_band, hi_band = base - step * a, base + step * a
        if c[i] > lo_band or c[i] <= lo_band - step * a:
            armed_long = True
        if c[i] < hi_band or c[i] >= hi_band + step * a:
            armed_short = True
        if side == 0:
            if c[i] <= lo_band and armed_long:
                side, held, entry = 1, 0, c[i]
                armed_long = False
            elif c[i] >= hi_band and armed_short:
                side, held, entry = -1, 0, c[i]
                armed_short = False
        else:
            held += 1
            move = (c[i] - entry) * side
            if target > 0 and move >= target * a:
                side = 0                      # the grid's profit target
            elif target <= 0 and ((side > 0 and c[i] >= base) or (side < 0 and c[i] <= base)):
                side = 0                      # control: back to the anchor
            elif held >= int(max_bars):
                side = 0
        pos[i] = side
    return pos


def fam_order_block(bars, pivot=5, block=20, retest=True, retest_bars=6, max_bars=24,
                    origin="both", gate="off", gate_tf="240", gate_pivot=5, **_):
    """Break a confirmed swing, but only *after* price comes back to the origin candle.

    Lead (Kelly Carter, "Demand Supply & Order Block Pro", TradingView lXOmwB9g).
    The script marks a structure break, then searches backwards for the last
    opposite candle before it and paints that candle's range as an order block.
    The tradeable claim is not the break — every channel and swing family here
    already measures that — it is that the break is only worth taking when price
    returns to that candle first, because the orders that produced the down
    candle were filled there and are presumed absorbed on the retest.

    So the two arms differ in exactly one thing and that is the point of the
    family:

      * ``retest=True`` (the lead) — a break only *arms* a trade; the entry waits
        for a bar whose range reaches into the origin candle's range and closes
        back out of it on the trade's side. A break that never comes back is
        never traded, and that is counted as a signal, not an error.
      * ``retest=False`` (the control) — the identical break, the identical
        levels, the identical exits, entered on the break's own close. Without
        this arm the family would only answer "does breaking structure pay",
        which ``swing_structure`` already answers, and the retest would be an
        unmeasured filter bolted onto a rule.

    ``origin`` is the second claim, and it arrived with the second script that
    describes the same object (Thomas-Sterling, "Order Block, Demand & Supply
    Pro + BOS CHoCH", TradingView nIUVQWge, queued 2026-12-05). That script splits
    the break into two things this family had always treated as one:

      * a **break of structure** (BOS) — a break in the same direction as the
        structure already in force, i.e. the trend continuing; and
      * a **change of character** (CHoCH) — a break *against* that direction,
        i.e. the trend reversing.

    Both scripts paint a block after either, but the reason to prefer one is a
    claim nobody had measured here: a block left behind by a continuation is
    supposed to be defended by a trend still in progress, while a block left
    behind by a reversal is only a guess that the new direction holds. The state
    is read the way the script reads it — the direction of the last confirmed
    break, updated by every break whether or not it is traded — and the three
    settings are complete rules, so a difference is attributable to the split:

      * ``origin="both"`` (control, and the default) — every break is eligible,
        which is the rule every earlier row was measured under;
      * ``origin="bos"`` — only breaks that continue the established direction;
      * ``origin="choch"`` — only breaks that reverse it.

    A break arriving while no structure is yet in force has no direction to
    continue or reverse, so the two filtered arms sit it out (and still record
    it as the state that later breaks are judged against).

    Causality: a swing at bar j is confirmed at ``j + pivot`` and used from
    there; the origin candle is at or before the break bar; the retest decision
    is taken on a close and filled at the next open in `run`. Nothing reads a
    later bar.

    Exit is a close through the opposite confirmed swing (the structural flip) or
    ``max_bars`` as a time stop; the catastrophe stop belongs to `run`.

    ``gate`` is the higher-timeframe structure filter, carried unchanged from
    `fam_supertrend` so the two rules are asked the identical question: ``off``
    (the default, and the rule every stored row was measured under), ``aligned``
    (trade only with the higher frame's state), ``counter`` (only against it) and
    ``neutral`` (only while structure is broken and unconfirmed). It arrived with
    a queued order, not a new idea: the 4h continuation block was the only cell in
    this family that paid ($0.95 a trade over 98 trades) and it failed the bar on
    two counts of the same shape — the money sat in the newest stretches, and it
    held only 1 of 6 stretches once each stretch's best trades were removed — so
    the open question was whether a slower trend read rescues it on faster frames
    where there are enough trades to matter.

    Measured 2026-12-05 on BTC over 2,000 days, taker both legs, a 3xATR stop, at
    the `origin="bos"` setting that paid on 4h, dollars per trade net of fees,
    funding and spread — 15m: base **-0.45** (2,139 trades), aligned **-0.69**,
    counter **-0.95**; 30m: base -0.68, aligned -0.79, counter -1.06; 1h: base
    -0.66, aligned -0.50, counter -1.38. On 4h the filter cannot be built at all
    (a 4h bar has no slower 4h read of itself), which is why the 4h cell is
    recorded with the gate off. So **the filter does not rescue the rule**: it
    trims the loss on 1h by a third and still loses twice the money per trade
    that trading nothing would, and `counter` — the arm the claim says should be
    wrong — loses more than the base everywhere, which is the one consistent
    reading in the table: the trend state carries direction, but the block entry
    it is bolted onto does not.

    **The queued follow-up, measured (2026-12-06).** The open question was whether
    the 4-hour continuation block survives on faster frames once a slower trend
    read is bolted on, and whether a maker entry — the arm this cell was never
    graded on — changes the answer. BTC, 2,000 days, 3xATR stop, maker entry /
    taker exit, dollars a trade net of every cost:

    * the **4-hour continuation block without a filter** makes **$1.04** over 98
      trades and wins two of six stretches; with the daily structure gate
      `aligned` it makes **$0.31** over 66 and still two of six;
    * on faster frames the filter finds no rule either — 1h **minus $0.00** (221
      trades, one of six) against **minus $0.55** unfiltered, 30m **minus $0.80**
      against **minus $0.57**, 15m **minus $0.74** against **minus $0.44**.

    So a maker entry does not rescue it and the daily trend filter does not
    either: the only cell that pays anything is the 4-hour block trading about
    once a week, and it rests on two of six stretches, which is a good half-year
    rather than a rule. Recorded and closed — four charts, two arms, one answer.
    """
    N = len(bars)
    if origin not in ("both", "bos", "choch"):
        # Named, not silently coerced: an unknown arm would otherwise behave as
        # `both` and its row would claim to measure a split it never applied.
        raise ValueError("origin must be both/bos/choch, got %r" % (origin,))
    if str(gate).lower() not in ("off", "aligned", "counter", "neutral"):
        # Same reason as `origin`: a typo would otherwise fall through to the
        # base rule and record it under a filter's name.
        raise ValueError("gate must be off/aligned/counter/neutral, got %r" % (gate,))
    gate = str(gate).lower()
    pos = [0] * N
    last_hi = last_lo = None
    side, held = 0, 0
    trend = 0                           # direction of the last confirmed break
    pending = None                      # {"dir", "lo", "hi", "age"} while waiting
    for i in range(N):
        j = i - pivot
        if j >= pivot:
            left, right = bars[j - pivot:j], bars[j + 1:j + pivot + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi = bars[j]["h"]
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo = bars[j]["l"]
        b = bars[i]
        c = b["c"]
        prev = bars[i - 1]["c"] if i else c
        if side != 0:
            held += 1
            flip = (last_lo is not None and c < last_lo) if side > 0 \
                else (last_hi is not None and c > last_hi)
            if flip or held >= int(max_bars):
                side = 0
            pos[i] = side
            continue
        # A break that armed a trade but has not been retested yet. The wait is
        # bounded and the zone can be invalidated: a close through the far side
        # of the origin candle means the block failed, so the signal dies rather
        # than waits for a level that is no longer there.
        if pending is not None:
            pending["age"] += 1
            d, zlo, zhi = pending["dir"], pending["lo"], pending["hi"]
            reached = b["l"] <= zhi and b["h"] >= zlo
            held_zone = (c >= zhi) if d > 0 else (c <= zlo)
            if reached and held_zone:
                side, held, pending = d, 0, None
                pos[i] = side
                continue
            failed = (c < zlo) if d > 0 else (c > zhi)
            if failed or pending["age"] >= int(retest_bars):
                pending = None
            pos[i] = 0
            continue
        # New structure break. "Break" is a close beyond the level with the
        # previous close still on the other side, so a stretch that sits above
        # the level for twenty bars does not re-enter every bar.
        d = 0
        if last_hi is not None and prev <= last_hi < c:
            d = 1
        elif last_lo is not None and prev >= last_lo > c:
            d = -1
        if not d:
            pos[i] = 0
            continue
        # Which kind of break was this? The state is the direction of the last
        # confirmed break, and it is updated by every break whether or not that
        # break is traded — the script reads structure off the chart, not off its
        # own positions, so a skipped CHoCH still turns the trend.
        kind = "first" if trend == 0 else ("bos" if d == trend else "choch")
        trend = d
        if origin != "both" and kind != origin:
            pos[i] = 0
            continue
        # The origin candle: the last opposite candle before the break, searched
        # back over a bounded window. For a long break that is the last down
        # candle, and its range is the block price is expected to revisit.
        blk = None
        for k in range(i - 1, max(-1, i - 1 - int(block)), -1):
            x = bars[k]
            if (d > 0 and x["c"] < x["o"]) or (d < 0 and x["c"] > x["o"]):
                blk = (x["l"], x["h"])
                break
        if blk is None:
            pos[i] = 0
            continue
        if not retest:
            side, held = d, 0            # control arm: take the break itself
            pos[i] = side
            continue
        pending = {"dir": d, "lo": blk[0], "hi": blk[1], "age": 0}
        pos[i] = 0
    if str(gate).lower() == "off":
        return pos
    # The higher-timeframe structure gate, identical to the one `fam_supertrend`
    # and `fam_trend_zones` carry: four readings of one control (off is the base
    # rule, so every stored row keeps its meaning), applied to holding rather than
    # only to entries, joined causally off a resample of the SAME bars.
    src_ms = int(bars[1]["t"]) - int(bars[0]["t"]) if N > 1 else 0
    dst_ms = _frame_ms(gate_tf)
    if not src_ms or dst_ms is None or dst_ms <= src_ms:
        # A gate that cannot be built must not silently become "off": an unbuilt
        # filter returning the unfiltered series would record the base rule under
        # the filtered arm's name.
        return [0] * N
    htf = _resample(bars, dst_ms)
    if len(htf) < 2 * int(gate_pivot) + 3:
        return [0] * N
    return _apply_gate(pos, _structure_mask(bars, htf,
                                            _structure_state(htf, int(gate_pivot))),
                       str(gate).lower())


def fam_choch_sweep(bars, n=5, window=12, arm="both", max_bars=12, **_):
    """Change of character, then a wick sweep, then the break to continuation.

    Lead (LuxAlgo, "Not every liquidity sweep is..." — video aPsGPQfOclo, queued
    2026-12-03 from its subtitles): *"when a change of character occurs and a
    wick-based sweep happens, a signal should occur when that actual break occurs
    to the continuation."* That is a three-part claim, and until now this lab has
    only ever measured the parts separately — `swing_structure` trades a structure
    break, `liquidity_sweep` fades a sweep. The video's argument is that neither
    is a signal alone: the sweep says the resting orders were taken, and the
    change of character says the trend that owned those orders has flipped, so the
    trade is the *continuation* through the sweep candle rather than the sweep.

    ``arm`` is the one knob that carries the claim, and each of its four settings
    is a complete rule so a difference is attributable to the missing part:

      * ``both`` (the lead) — a change of character inside ``window`` bars
        followed by a wick sweep in the *same* direction, entered on the first
        close beyond that sweep candle's extreme;
      * ``choch`` — the change-of-character break alone, no sweep required, which
        is the break ``swing_structure`` would take with its trend filter off;
      * ``sweep`` — the sweep-then-break alone, with no trend state required,
        which is ``liquidity_sweep`` entered on the continuation instead of faded;
      * ``break`` — the plain confirmed-swing break that all three sit on.

    Conventions, unchanged from the rest of this file. A swing at bar j is only
    known once ``n`` bars have closed to its right, so it enters the table at
    ``j + n``; the strict-left test keeps a flat stretch from making every bar its
    own swing. A "break" is a close beyond the level with the previous close still
    on the other side, so a tape that sits above the level does not re-enter every
    bar. Everything is decided on a close and filled at the next open by `run`.

    Measured on BTC at Pionex costs before it was written here (scratch probes,
    2026-12-03): the combined arm is *worse* than its own halves on every frame —
    see the registry row for the numbers.
    """
    N = len(bars)
    pos = [0] * N
    last_hi = last_lo = None
    trend = 0
    armed_up = armed_dn = False
    # The CHoCH: direction and the bar it happened on. Only the most recent one
    # can arm a trade, and `window` bounds how stale it may be — a flip an hour
    # ago is not context for a sweep now.
    choch_dir, choch_bar = 0, -10 ** 9
    # The sweep: direction and the extreme its close recovered from. A long sweep
    # is a wick under a confirmed swing low that closed back above it, and the
    # continuation is the close beyond that candle's own high.
    sweep_dir, sweep_bar, sweep_lvl = 0, -10 ** 9, 0.0
    side, held = 0, 0
    for i in range(N):
        j = i - n
        if j >= n:
            left, right = bars[j - n:j], bars[j + 1:j + n + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi = bars[j]["h"]
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo = bars[j]["l"]
        b = bars[i]
        c = b["c"]
        prev = bars[i - 1]["c"] if i else c
        if last_hi is not None and prev <= last_hi:
            armed_up = True
        if last_lo is not None and prev >= last_lo:
            armed_dn = True

        broke_up = last_hi is not None and armed_up and c > last_hi
        broke_dn = last_lo is not None and armed_dn and c < last_lo
        if broke_up:
            if trend < 0:
                choch_dir, choch_bar = 1, i      # the flip, not just a break
            trend = 1
            armed_up = False
        elif broke_dn:
            if trend > 0:
                choch_dir, choch_bar = -1, i
            trend = -1
            armed_dn = False

        if last_hi is not None and b["h"] > last_hi and c < last_hi:
            sweep_dir, sweep_bar, sweep_lvl = -1, i, b["l"]
        elif last_lo is not None and b["l"] < last_lo and c > last_lo:
            sweep_dir, sweep_bar, sweep_lvl = 1, i, b["h"]

        if side == 0:
            take = 0
            if arm == "break":
                take = 1 if broke_up else (-1 if broke_dn else 0)
            elif arm == "choch":
                if choch_bar == i and choch_dir:
                    take = choch_dir
            elif arm == "sweep":
                if sweep_bar < i:
                    if sweep_dir > 0 and prev <= sweep_lvl < c:
                        take = 1
                    elif sweep_dir < 0 and prev >= sweep_lvl > c:
                        take = -1
            else:                                   # "both" — the lead
                recent = i - choch_bar <= int(window)
                if recent and choch_dir > 0 and sweep_dir > 0 \
                        and i > sweep_bar and prev <= sweep_lvl < c:
                    take = 1
                elif recent and choch_dir < 0 and sweep_dir < 0 \
                        and i > sweep_bar and prev >= sweep_lvl > c:
                    take = -1
            if take:
                side, held = take, 0
            pos[i] = side
            continue
        held += 1
        flip = (last_lo is not None and c < last_lo) if side > 0 \
            else (last_hi is not None and c > last_hi)
        if flip or held >= int(max_bars):
            side = 0
        pos[i] = side
    return pos


def fam_gmma(bars, arm="avg", max_bars=24, **_):
    """Two *clusters* of averages decide the trend state, not one line crossing another.

    Lead (MarkitTick, "Guppy Multiple Moving Average", TradingView xqoCO5vx):
    six short-term exponential averages (3, 5, 8, 10, 12, 15) and six long-term
    ones (30, 35, 40, 45, 50, 60). The author's own statement of what makes the
    idea not just another moving-average pair is the one worth measuring: *"A
    single moving average, or a pair of them, reduces trend to one line crossing
    another. The Guppy approach looks at two whole clusters of averages
    instead."* The indicator reads the state a second way too — the groups have
    to clear each other completely rather than merely average higher.

    So the family is one rule with three settings, and every one of them is a
    complete rule so a difference is attributable to the missing part:

      * ``avg`` (the lead's default, "Group Average") — bull while the mean of
        the six short averages sits above the mean of the six long ones, bear
        while it sits below. Twelve lines, one comparison;
      * ``full`` (the lead's "Full Group") — bull only when *every* short
        average is above *every* long average, bear only when every short is
        below; while the clusters overlap the previous state is held, which is
        the author's explicit choice rather than a fall-through to zero;
      * ``pair`` — the control, and the reason this family can answer anything.
        The identical twelve averages, the identical tape and the identical
        exits, with the state decided by ONE line out of each cluster: the middle
        of the short group against the middle of the long group. That is the
        reduction the lead says its indicator avoids, so if the clusters do not
        beat this arm, the extra ten lines carry no information and the family is
        a moving-average cross wearing a ribbon.

    A signal is a *change* of state, which is the lead's own definition: "A BULL
    signal occurs when the state becomes bull after not being bull." Entry is
    taken on that close and filled at the next open by `run`; the trade ends on
    the opposite change, ``max_bars``, or the catastrophe stop `run` owns. A
    position that is time-stopped out does not re-enter until the state changes
    again — otherwise the time stop would silently become a re-entry timer.

    Not measured here, and named rather than implied: the lead's optional ADX
    filter, its higher-timeframe confirmation, its price smoothing, and its
    fixed 1/2/3-stop profit targets. Each is a filter on top of the state, and
    the claim under test is the state itself; a filter bolted on unmeasured is
    what "reject-by-default" exists to prevent.

    Causality: every average is a plain exponential average of closes so far, so
    bar i's state uses bars <= i only, and the hold-through-overlap branch is a
    forward-running state, not a peek at the next bar.
    """
    SHORT = (3, 5, 8, 10, 12, 15)
    LONG = (30, 35, 40, 45, 50, 60)
    N = len(bars)
    pos = [0] * N
    closes = [b["c"] for b in bars]
    em = {n: ema(closes, n) for n in SHORT + LONG}
    warm = max(LONG)
    side, held, state = 0, 0, 0
    for i in range(N):
        if i < warm:
            pos[i] = 0
            continue
        if arm == "pair":
            # One line out of each cluster: the group's middle member.
            st = 1 if em[10][i] > em[45][i] else -1
        elif arm == "full":
            s_lo = min(em[n][i] for n in SHORT)
            s_hi = max(em[n][i] for n in SHORT)
            l_lo = min(em[n][i] for n in LONG)
            l_hi = max(em[n][i] for n in LONG)
            if s_lo > l_hi:
                st = 1
            elif s_hi < l_lo:
                st = -1
            else:
                st = state          # the author's hold-through-overlap
        else:
            st = 1 if (sum(em[n][i] for n in SHORT) > sum(em[n][i] for n in LONG)) else -1
        changed = (st != 0 and st != state)
        if side != 0:
            held += 1
            if (st != 0 and st != side) or held >= int(max_bars):
                side = 0
        if side == 0 and changed:
            side, held = st, 0
        pos[i] = side
        state = st
    return pos


def sweep_grade_events(bars, pivot=5, look=200, min_hist=20):
    """Every sweep with the grade it earned and the reference set it earned it from.

    Yields one dict per sweep *event* on the tape, in bar order, with:

      * ``i``, ``dir``, ``level`` — where and which way the sweep fired;
      * ``feats`` — ``(depth, close_back_inside, volume_ratio)``;
      * ``score`` — the sweep's mean rank on those three measures against
        ``hist``, the strictly-earlier reference set, in [0, 1];
      * ``hist_n`` — how many earlier sweeps that reference set held.

    This exists as its own function for one reason: the family's whole claim is
    that the *grade* describes the outcome, and a grade is only a grade if it was
    computed from sweeps that came before it. Yielding ``hist_n`` alongside the
    score makes "the sweep being judged was not in its own reference set" a
    measured fact on the real tape instead of a promise in a docstring — and it
    is the number the report needs to say how long the filter took to warm up.
    """
    N = len(bars)
    atr = alpha._atr(bars, 14) if N else []
    last_hi = last_lo = None
    hist: list[tuple[float, float, float]] = []

    # Trailing volume average ending on the bar BEFORE the one being judged.
    vavg = [0.0] * N
    run_v = 0.0
    for i in range(N):
        w = min(i, 20)
        vavg[i] = (run_v / w) if w else 0.0
        run_v += bars[i]["v"]
        if i >= 20:
            run_v -= bars[i - 20]["v"]

    for i in range(N):
        j = i - pivot
        if j >= pivot:
            left_b = bars[j - pivot:j]
            right_b = bars[j + 1:j + pivot + 1]
            if right_b:
                if bars[j]["h"] > max(x["h"] for x in left_b) \
                        and bars[j]["h"] >= max(x["h"] for x in right_b):
                    last_hi = bars[j]["h"]
                if bars[j]["l"] < min(x["l"] for x in left_b) \
                        and bars[j]["l"] <= min(x["l"] for x in right_b):
                    last_lo = bars[j]["l"]
        b = bars[i]
        c = b["c"]
        a = atr[i]
        swept, lvl = 0, 0.0
        if last_hi is not None and b["h"] > last_hi and c < last_hi:
            swept, lvl = -1, last_hi
        elif last_lo is not None and b["l"] < last_lo and c > last_lo:
            swept, lvl = 1, last_lo
        if not swept or a <= 0 or vavg[i] <= 0:
            continue
        depth = (b["h"] - lvl) / a if swept < 0 else (lvl - b["l"]) / a
        back = (lvl - c) / a if swept < 0 else (c - lvl) / a
        feats = (depth, back, b["v"] / vavg[i])
        score = (sum(sum(1 for h in hist if h[k] < feats[k]) / float(len(hist))
                     for k in range(3)) / 3.0) if hist else 0.0
        yield {"i": i, "dir": swept, "level": lvl, "feats": feats,
               "score": score, "hist_n": len(hist)}
        # Recorded only after the grade is issued: a sweep can never see itself.
        hist.append(feats)
        if len(hist) > int(look):
            hist.pop(0)


def fam_sweep_grade(bars, pivot=5, look=200, arm="top", max_bars=12, min_hist=20, **_):
    """Fade a liquidity sweep only when the sweep's own *print* grades highly.

    Lead (tradewsamet, "Liquidity Sweep Grade Map", TradingView 4I5opuyE, queued
    2026-12-03): every sweep tool draws all sweeps the same way, but a wick that
    pokes a level by one tick on thin volume is not the same event as a deep run
    through it on a volume spike. The script scores each sweep three ways — how
    far through the level it ran (``depth``), how firmly it closed back inside
    (``close``), and how heavy its volume was (``vol``) — ranks each against the
    chart's own recent sweeps in terciles, and grades the sweep A/B/C. The claim
    worth measuring is that the grade describes the *outcome*: high-graded sweeps
    hold their extreme, low-graded ones get retaken.

    That is one variable with a free control, so the family is three arms on the
    identical tape, identical level, identical 1-ATR-scale exits:

      * ``off`` — the control, and the arm every verdict rests on. Every sweep is
        faded with no grading at all. This is the same geometry as
        `liquidity_sweep` with its volume gate off, so it doubles as a self-check
        that this implementation reproduces that family's number;
      * ``top`` — only sweeps whose mean rank across the three measurements is in
        the best third of the *trailing* distribution (the lead's A grade);
      * ``bottom`` — only the worst third (the lead's C grade).

    If the grading carries information, ``top`` must beat ``off`` and ``off`` must
    beat ``bottom``. A family that only measured ``top`` could not tell a real
    grade from "trading less often".

    Causality, and the reason ``min_hist`` exists: rank is computed against the
    ``look`` most recent *earlier* sweeps only, and the sweep being judged is
    appended to that history only after the decision is made, so no sweep can
    grade itself. Until ``min_hist`` earlier sweeps exist the ranking is
    meaningless and the graded arms stand down rather than trade on noise. A
    consequence worth pinning in a test: on a tape where every sweep measures
    identically, every rank is 0.0 — the score is 0.0, never 1.0 — so ``top``
    refuses everything instead of tie-breaking itself into the best third.

    Entry, exit and stop are deliberately identical to `liquidity_sweep`: a close
    back through the reclaimed level ends the trade, ``max_bars`` is the time
    stop, and `run` owns the catastrophe stop.
    """
    N = len(bars)
    pos = [0] * N
    side, held, level = 0, 0, 0.0
    arm = str(arm).lower()

    # The grade for each sweep, and the reference set it came from, are produced
    # by `sweep_grade_events` — one implementation, so the test that pins "a sweep
    # cannot grade itself" inspects the same code the family runs. Grades are
    # computed for every sweep on the tape whether or not a position was open, so
    # index them and walk every bar: a bar with no sweep still has to advance the
    # hold, or the position series silently drops trades on quiet bars.
    events = {ev["i"]: ev for ev in
              sweep_grade_events(bars, pivot=pivot, look=look, min_hist=min_hist)}
    for i in range(N):
        c = bars[i]["c"]
        if side != 0:
            held += 1
            failed = (c > level) if side < 0 else (c < level)
            if failed or held >= int(max_bars):
                side = 0
            pos[i] = side
            continue
        ev = events.get(i)
        if ev is None:
            pos[i] = 0
            continue
        take = True
        if arm in ("top", "bottom"):
            if ev["hist_n"] < int(min_hist):
                take = False          # no honest distribution yet: stand down
            elif arm == "top":
                take = ev["score"] >= 2.0 / 3.0
            else:
                take = ev["score"] <= 1.0 / 3.0
        if take:
            side, held, level = ev["dir"], 0, ev["level"]
        pos[i] = side
    return pos


def _fib_depth(swing_key: int, lo: float = 10.0, hi: float = 90.0) -> float:
    """A reproducible 'arbitrary' retracement depth for the control arm.

    The lead's own measurement design is the reason this exists: it scores each
    Fibonacci level against five lines at *random* depths of the same swing. A
    control drawn from a fixed seed per swing keeps the whole experiment
    re-runnable (the same key always gives the same line) while staying
    uncorrelated with the ratio being tested. Without this arm the family would
    be "does buying a pullback work", which every mean-reversion family here
    already answers; with it the question is the lead's own: does 61.8% hold
    more often than an arbitrary line.
    """
    x = (int(swing_key) * 2654435761) % 4294967296
    return lo + (hi - lo) * (x / 4294967296.0)


def _session_offset(epoch: int, k: int, salt: int = 0) -> int:
    """A fixed pseudo-random bar offset inside session ``k``, for the control arm.

    Deterministic so the control is re-runnable: the same session index always
    draws the same bar, which keeps a measured cell comparable across reruns
    instead of moving under a fresh seed. ``salt`` gives an independent draw
    (used for the direction), from the same generator.
    """
    x = (int(k) * 2654435761 + 1013904223 + int(salt) * 40503) % 4294967296
    return int((x / 4294967296.0) * max(1, int(epoch))) % max(1, int(epoch))


def fam_session_map(bars, arm="long", barrier="map", epoch=16, look=200,
                    max_bars=0, **_):
    """Enter at a session's open toward the trailing median 'distribution' distance.

    Lead (lucymatos, "OHLC StatMap - Volatility Regime", TradingView tkgnkk3Q).
    Every candle opens, moves one way, moves the other, and closes somewhere.
    Measured over hundreds of past candles two distances recur, both from the
    open: *manipulation* (how far price ran AGAINST the candle's final direction —
    the shake-out) and *distribution* (how far it then ran WITH it — the real
    move). The author's routine: treat moves out to the manipulation line as
    noise, and use the median distribution line as a first target.

    One position series can express that: at each session open (``epoch`` bars),
    put the stop at the trailing median manipulation distance and the target at
    the trailing median distribution distance. On BTC 15m those medians are 0.25%
    and 0.88% of price — a 3.5:1 payoff — so a coin-flip entry would READ as
    profitable gross. Three control arms exist because of exactly that:

      * ``long`` / ``short`` — the routine in one direction. Run both and compare:
        if the two earn the same, the map is describing the *shape* of the tape
        (from an arbitrary point it runs further one way than the other) and
        carries no direction. No single arm could show that.
      * ``random`` — same barriers, same session boundaries, but the entry bar
        inside the session and its direction are both drawn from a fixed seed, so
        the question becomes "does the open mean anything" rather than "does
        buying work".

    ``barrier`` is the second control: ``map`` takes the stop and target from the
    trailing medians, ``atr`` takes a fixed 1-ATR stop and 3.5-ATR target — the
    same asymmetric shape with none of the statistics. If the two agree, the
    trailing distribution adds nothing a constant multiple of ATR did not already
    have, and the family is an ATR barrier trade in a statistics costume.

    Causality: the medians at session k come only from sessions that closed
    *before* it, and a session's own geometry enters the history at the boundary
    after its last bar, so no session sets its own levels. The decision is taken
    on a close and `run` fills at the next open.

    Exits: target, stop, the session's last bar, or ``max_bars``. A position is
    never carried across a boundary, because the lead's levels are drawn per
    candle and replaced by the next one. A bar that reaches both barriers is
    booked as the stop (pessimistic).
    """
    N = len(bars)
    epoch = max(2, int(epoch))
    look = max(20, int(look))
    cap = max(0, int(max_bars))
    atr = alpha._atr(bars, 14)
    arm = str(arm).lower()
    seeded = arm.startswith("rand")
    side = -1 if arm.startswith("short") else 1
    use_map = str(barrier).lower().startswith("map")

    pos = [0] * N
    hist_m, hist_d = [], []          # completed sessions' geometry, % of price
    e_start = 0
    hi = lo = 0.0
    live, target, stop, entry_i = 0, 0.0, 0.0, 0
    for i in range(N):
        if i % epoch == 0:
            # Bank the session that just closed. Appended at the boundary *after*
            # its last bar, so it can never inform its own levels.
            if hi > 0:
                o0 = bars[e_start]["o"]
                if o0 > 0:
                    up = bars[i - 1]["c"] >= o0
                    hist_m.append((((o0 - lo) if up else (hi - o0)) / o0) * 100.0)
                    hist_d.append((((hi - o0) if up else (o0 - lo)) / o0) * 100.0)
                    if len(hist_m) > look:
                        hist_m.pop(0)
                        hist_d.pop(0)
            e_start, hi, lo = i, bars[i]["h"], bars[i]["l"]
            live, target, stop = 0, 0.0, 0.0
        b = bars[i]
        hi, lo = max(hi, b["h"]), min(lo, b["l"])

        if live != 0:
            won = b["h"] >= target if live > 0 else b["l"] <= target
            lost = b["l"] <= stop if live > 0 else b["h"] >= stop
            timed = bool(cap and i - entry_i >= cap) or (i % epoch == epoch - 1)
            if lost or won or timed:
                live = 0
            pos[i] = live
            continue

        k = i // epoch
        at_start = (i % epoch == 0)
        if seeded:
            # The control fires on its own seeded bar (never bar 0, so it is not
            # secretly trading the open) and its own seeded direction.
            off = _session_offset(epoch, k, 0)
            fire = off > 0 and (i % epoch == off)
            d = 1 if _session_offset(epoch, k, 1) >= epoch // 2 else -1
        else:
            fire, d = at_start, side
        if not fire:
            pos[i] = 0
            continue
        if len(hist_m) < 20 and use_map:
            pos[i] = 0
            continue                  # no honest trailing distribution yet
        o = b["c"] if seeded else bars[e_start]["o"]
        if use_map:
            srt_m, srt_d = sorted(hist_m), sorted(hist_d)
            stp = srt_m[len(srt_m) // 2] / 100.0 * o
            tgt = srt_d[len(srt_d) // 2] / 100.0 * o
        else:
            a = atr[i]
            if a <= 0:
                pos[i] = 0
                continue
            stp, tgt = 1.0 * a, 3.5 * a
        if tgt <= 0 or stp <= 0:
            pos[i] = 0
            continue
        live, entry_i = d, i
        target, stop = o + d * tgt, o - d * stp
        pos[i] = live
    return pos


def fam_fib_retrace(bars, swing=5, depth=61.8, random_depth=False, tol=0.25,
                    max_bars=24, **_):
    """Buy a retracement to a named Fibonacci depth and take one ATR.

    Lead (MAlphaCore, "M-Alpha-Fibonacci Check", TradingView bsyWy3RX): after a
    confirmed swing, price that pulls back to a Fibonacci level (38.2 / 50 /
    61.8 / 78.6) continues in the direction of the swing, so the level is an
    entry. The author published the honest half of this — on 19 coins at 15m/1h/
    4h, 61.8% held 46.9% and 48.8% of the time against 45.6% and 46.5% for
    random lines in the same swings, i.e. nothing — and the script exists to keep
    that score rather than draw arrows.

    That claim is exactly what this family measures, in the only form a scalp
    can express it: the same confirmed swing, the same touch rule, the same
    one-ATR target and one-ATR stop, and only the *depth* differs. `random_depth`
    draws the line from a seeded value between 10% and 90% of the same swing, so
    the control differs in one thing: which line was chosen.

    Causality: a swing at bar j is only knowable once `swing` bars have closed to
    its right, so it enters at j + swing. The touch is judged on a close (the bar
    must reach the level and close back on the swing's side of it), and `run`
    fills it at the next open. The lead's own precondition is kept: price must
    first be at least half an ATR away from the level before a touch counts, so a
    tape that drifts into the level is not a retracement.

    Exits are deliberately the lead's symmetry rather than a trailing rule: one
    ATR of profit, one ATR of loss, `max_bars` as a time stop, and the
    catastrophe stop owned by `run`. A bar that reaches both the target and the
    stop is booked as the stop (pessimistic).

    **Measured again 2026-12-08** because a second queued lead (Nambou_Signals,
    "Nambou Fibonacci Odds: Does Price Respect the Golden Ratio?", TradingView
    qYrLvygC) asks this family's exact question and states its own answer from
    6,368 pullbacks on eight markets: "the golden ratio stops price about as often
    as any level around it". On BTC over 2,000 days at Pionex costs, dollars a
    typical trade net of fees, funding and spread (re-runnable with ``experiment
    --family fib_retrace --timeframe 240 --params depth=61.8``):

    * the 61.8 line loses **3 cents** a trade over 521 trades (3 of 6 stretches);
      an arbitrary line in the same swing (`random_depth`) loses **7 cents** over
      456 (2 of 6). On 1-hour bars: 11 cents against 42 cents, 3 of 6 against 0
      of 6.
    * So the ratio is not nothing — it beats an arbitrary line on both frames —
      but it does not beat the costs, and the lead's own conclusion survives the
      test here. The depth ladder agrees it is not a spike worth chasing: 38.2%
      makes 2 cents and 50% half a cent a trade on the same frame.
    * Recorded as measured and rejected, on both lead's evidence and this lab's.
    """
    N = len(bars)
    atr = alpha._atr(bars, 14)
    pos = [0] * N
    last_hi = last_lo = None
    hi_i = lo_i = -1
    traded_key = None
    arm_key = None
    left_level = False
    side, held = 0, 0
    target = stop = 0.0
    for i in range(N):
        j = i - swing
        if j >= swing:
            left, right = bars[j - swing:j], bars[j + 1:j + swing + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi, hi_i = bars[j]["h"], j
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo, lo_i = bars[j]["l"], j
        b = bars[i]
        a = atr[i]
        if a <= 0:
            pos[i] = side
            continue
        # The live leg is the last confirmed swing, read against the one before it:
        # an up-leg is a confirmed low followed by a confirmed high.
        leg, key, p1, p2 = 0, None, 0.0, 0.0
        if last_hi is not None and last_lo is not None and hi_i != lo_i \
                and last_hi > last_lo:
            if hi_i > lo_i:
                leg, key, p1, p2 = 1, hi_i, last_lo, last_hi
            elif lo_i > hi_i:
                leg, key, p1, p2 = -1, lo_i, last_hi, last_lo
        if leg and key != arm_key:
            left_level = False          # a new swing is a new level to be earned
            arm_key = key
        if side != 0:
            held += 1
            won = b["h"] >= target if side > 0 else b["l"] <= target
            lost = b["l"] <= stop if side > 0 else b["h"] >= stop
            if lost or won or held >= int(max_bars):
                side = 0
            pos[i] = side
            continue
        if not leg:
            pos[i] = 0
            continue
        span = abs(p2 - p1)
        if span <= 0:
            pos[i] = 0
            continue
        d = _fib_depth(key) if random_depth else float(depth)
        if leg == 1:
            level = p2 - (d / 100.0) * span
            if b["c"] >= level + 0.5 * a:
                left_level = True
            touch = left_level and b["l"] <= level + tol * a and b["c"] >= level
        else:
            level = p2 + (d / 100.0) * span
            if b["c"] <= level - 0.5 * a:
                left_level = True
            touch = left_level and b["h"] >= level - tol * a and b["c"] <= level
        if touch and key != traded_key:
            side, held, traded_key = leg, 0, key
            target, stop = ((level + a, level - a) if leg == 1
                            else (level - a, level + a))
        pos[i] = side
    return pos


def _swing_pivots(bars, m):
    """Alternating confirmed swing pivots ``[(bar_index, price, +1|-1), ...]``.

    A pivot at bar ``j`` becomes knowable only once ``m`` bars have closed to its
    right, so it is appended when the loop reaches ``j + m`` — the same causal
    rule `structure_levels` follows, and the reason a harmonic pattern can be
    walked four pivots deep without ever seeing a bar that had not closed.

    Two pivots of the same kind in a row cannot both be structure, so the list is
    kept alternating: a higher high after a high replaces it, a lower low after a
    low replaces it. That is the zigzag reading every harmonic pattern is drawn
    on, and without it a runaway trend would offer five consecutive highs as an
    ``X-A-B-C`` where three of them are the same turn.

    The strictness matches `structure_levels` exactly (strict on the left, no
    lower on the right), because a second definition of "a swing" inside one file
    is a second chance to disagree with the rule the rest of the lab trades. The
    one difference is that a bar which manages to be both (a spike above the
    window's highs and below its lows) appends both, and the alternation rule
    then keeps them: the pattern test below reads prices, not kinds, so that pair
    is simply two pivots three dollars apart and not a pattern.
    """
    out = []
    m = max(int(m), 1)
    N = len(bars)
    for i in range(N):
        j = i - m
        if j < m or j + m > N - 1:
            continue
        left, right = bars[j - m:j], bars[j + 1:j + m + 1]
        if not right:
            continue
        b = bars[j]
        if b["h"] > max(x["h"] for x in left) and b["h"] >= max(x["h"] for x in right):
            if out and out[-1][2] > 0:
                if b["h"] >= out[-1][1]:
                    out[-1] = (j, b["h"], 1)
            else:
                out.append((j, b["h"], 1))
        if b["l"] < min(x["l"] for x in left) and b["l"] <= min(x["l"] for x in right):
            if out and out[-1][2] < 0:
                if b["l"] <= out[-1][1]:
                    out[-1] = (j, b["l"], -1)
            else:
                out.append((j, b["l"], -1))
    return out


# The three ratio sets the lead publishes, each a Gartley-family definition:
# B = AB/XA, C = BC/AB, and D = how far the trade retraces XA.
HARMONIC_FAMILIES = {
    # Flexible Gartley, the script's own default preset.
    "gartley": {"b": (0.550, 0.705), "c": (0.382, 0.886), "d": (0.740, 0.840)},
    # Strict Gartley: B = 0.618 and D = 0.786, both with a +/-3% relative tolerance.
    "strict": {"b": (0.599, 0.637), "c": (0.382, 0.886), "d": (0.762, 0.810)},
    # Bat: a shallower B and a deeper D. A different pattern, not a tuning knob.
    "bat": {"b": (0.382, 0.500), "c": (0.382, 0.886), "d": (0.859, 0.913)},
}


def fam_harmonic(bars, pivot=5, family="gartley", arm="zone", ratios="on",
                 random_d=None, target="near", stop_buf=0.25, wait=5,
                 max_bars=0, **_):
    """Buy a five-point harmonic pattern's reversal at its last leg, or do not.

    Lead (WillyAlgoTrader, "Harmonic Gartley Engine [WillyAlgoTrader]",
    TradingView pEpn66Lv, queued 2026-12-08 by the discovery sweep). The published
    description states the model completely: four confirmed swing points X, A, B,
    C locate a *potential reversal zone* for D by three ratios of absolute leg
    lengths — ``B = AB/XA``, ``C = BC/AB`` and ``D = AD/XA`` — and a confirmed D
    is where the trade is taken, with targets measured from D back toward A.

    What is new to this file is the object, not the retracement. `fib_retrace`
    reads ONE confirmed swing and buys a named depth of it; `swing_structure`
    reads a level and buys its break. This family needs **four** alternating
    confirmed pivots agreeing on two independent ratio windows before a zone
    exists at all, so it cannot fire on a tape that merely pulled back to a
    Fibonacci line: the pullback has to *belong to a shape*. The lead's own honest
    admission is why the entry is measured two ways and neither is assumed —
    "D often looks like the perfect entry on a finished chart; live, price has
    already moved by the time D confirms":

    * ``arm="zone"`` — the first bar whose range overlaps the computed zone, i.e.
      the earliest a live trader could act.
    * ``arm="confirm"`` — wait up to ``wait`` bars for a close above both the
      touch bar's high and the zone's near edge (the mirror for a short), which is
      the script's own reaction test. What this arm keeps over ``zone`` is what
      waiting to see the zone respond is worth; what it loses is the delay.

    Two controls, each a complete rule on the same tape with the same exit, so the
    geometry cannot take credit for something else:

    * ``random_d=<seed>`` — every ratio test and every exit identical, but the D
      line is drawn at a seeded pseudo-random depth of the same XA leg
      (`_fib_depth`, the generator `fib_retrace` already uses for its own
      control). If 0.786 is special the lead must beat its own arbitrary line; if
      it does not, the pattern is "buy a pullback" wearing a name.
    * ``ratios="off"`` — deletes the B and C windows and leaves the identical D
      retracement of the identical XA leg. The only reading that can say whether
      requiring ``B = 0.618`` adds anything over the last leg's depth.

    Exits are the lead's own ladder rather than a trailing rule, because the
    ladder is what the script trades: ``target="near"`` takes TP1 at 0.382 of the
    D-to-A leg, ``"mid"`` TP2 at 0.618, ``"far"`` TP3 at A. The one exit this
    family does own is the script's own **invalidation**: a close beyond X kills
    the structure, so a watched zone is disarmed and an open position is closed
    rather than held through the level the pattern is defined by. ``max_bars=0``
    is "no clock", the convention every family in this file uses; a non-zero value
    adds the time stop the owner's objective imposes.

    ``stop_buf`` is the lead's own risk placement and it is not decoration. The
    script puts the stop ``0.25 x ATR`` beyond D — just outside the zone the
    pattern says must hold — and the whole geometry is built around that: a target
    0.382 of the way back to A is a *short* distance, so it only pays when the
    risk beside it is shorter still. ``run``'s ATR stop is a catastrophe stop, and
    with a 3xATR stop beside a TP1 that sits inside one ATR the measured payoff is
    inverted by construction (measured: 420 trades on BTC 15m, 55.7% wins, losing
    $1.14 a trade). ``stop_buf>0`` puts the stop where the lead puts it, and
    ``stop_buf=0`` hands the exit back to `run` alone — the control that measures
    whether the lead's placement is the part that matters.

    A setup the close has already carried past A is not a trade — the script skips
    it, and so does this family: the whole target ladder would sit behind the
    entry, and booking a "win" that was already banked before the fill is exactly
    the fabricated result `reject-by-default` exists to refuse.

    **Measured 2026-12-08** on BTC at Pionex costs, 2,000 days, the lead's own
    stop, TP1 target, dollars a typical trade net of fees, funding and spread
    (re-runnable with ``experiment --family harmonic --timeframe 60 --params
    pivot=5,family=gartley,arm=zone,target=near,stop_buf=0.25``):

    * **15 minutes — minus $1.04 over 407 trades (1.4 a week), winning 0 of 6
      stretches.** 48.6% of trades win; the fee bill alone is $0.60 against a
      typical gross of $0.77 on 1h and the median hold is a single bar, so the
      pattern fires into a move that has already happened.
    * **1 hour — plus $0.17 over 96 trades (0.34 a week), 2 of 6 stretches, +1.6%
      over the two years.** That is 0.8% a year, and its own random-depth control
      loses $0.80 and its ratios-deleted control loses $0.35, so the shape is
      doing something — it is just doing about two dollars a year.
    * **4 hours — plus $0.41 over 19 trades, 3 of 6.** Too few trades to grade;
      its random-depth control makes $0.27 on 30 trades, i.e. the "edge" is not
      separable from an arbitrary line at this sample.

    The neighbourhood agrees rather than contradicting: on 15m every pivot width
    (3/4/5) and both ratio sets sit within a cent of zero, and on 1h the best cell
    in the whole ladder is the *strict* Gartley at a 5-bar pivot — $0.20+ a trade
    over 21 trades, which is not a sample. So the lead's own honest caveat is the
    finding: "D often looks like the perfect entry on a finished chart; live,
    price has already moved by the time D confirms." **Recorded as measured and
    rejected**, not shipped — 0.8% a year is two orders of magnitude short of the
    owner's 20%.

    Causality: every pivot used on bar ``i`` was confirmed at or before ``i``, the
    zone is computed from those pivots only, the entry is judged on bar ``i``'s own
    range and close, and `run` fills it at the next open.
    """
    N = len(bars)
    piv = _swing_pivots(bars, pivot)
    atr = alpha._atr(bars, 14)
    # Walk the pivot table forward alongside the bars: a pivot confirmed on bar
    # `j + pivot` is invisible to every bar before it.
    ready_at: dict[int, int] = {}
    for k, (j, _px, _kind) in enumerate(piv):
        at = j + max(int(pivot), 1)
        ready_at[at] = k + 1
    fam = HARMONIC_FAMILIES.get(str(family)) or HARMONIC_FAMILIES["gartley"]
    use_ratios = str(ratios).lower() not in ("off", "false", "0")
    pick = {"near": 0.382, "mid": 0.618, "far": 1.0}.get(str(target))
    if pick is None:
        raise ValueError("target must be 'near', 'mid' or 'far', got %r" % (target,))
    side, held = 0, 0
    target_px = 0.0
    x_level = 0.0
    mine_stop = 0.0
    watch = None          # an armed zone waiting for its reaction close
    traded_key = -1       # the C pivot that has already produced a trade
    seen = 0              # confirmed pivots visible as of the current bar
    pos = [0] * N
    for i in range(N):
        if i in ready_at:
            seen = max(seen, ready_at[i])
        b = bars[i]
        # ---- an open position: target, invalidation, its own stop, the clock ---
        if side != 0:
            held += 1
            won = b["h"] >= target_px if side > 0 else b["l"] <= target_px
            broke = b["c"] < x_level if side > 0 else b["c"] > x_level
            hit = (b["l"] <= mine_stop) if side > 0 else (b["h"] >= mine_stop)
            if won or broke or (mine_stop and hit) or (int(max_bars) and held >= int(max_bars)):
                side = 0
            pos[i] = side
            continue
        # ---- an armed watch, waiting for the zone to respond -----------------
        if watch is not None:
            watch["left"] -= 1
            if watch["dir"] > 0:
                responded = b["c"] > max(watch["touch_h"], watch["zone_hi"])
                dead = b["c"] < watch["x"]
            else:
                responded = b["c"] < min(watch["touch_l"], watch["zone_lo"])
                dead = b["c"] > watch["x"]
            if responded:
                side, held = watch["dir"], 0
                target_px, x_level = watch["target"], watch["x"]
                mine_stop = watch["stop"]
                traded_key = watch["key"]
                watch = None
            elif dead or watch["left"] <= 0:
                watch = None
            pos[i] = side
            continue
        # ---- a shape in the last four confirmed pivots -----------------------
        if seen < 4:
            pos[i] = 0
            continue
        x, a, bb, c = piv[seen - 4], piv[seen - 3], piv[seen - 2], piv[seen - 1]
        # The list alternates by construction, so the shape is X-A-B-C in one of
        # the two orientations. A bullish Gartley starts from a LOW (X low, A high,
        # B low, C high) and D is a retracement back DOWN into the zone, so the
        # trade is long; a bearish one is the mirror, and the trade is short.
        direction = 1 if x[2] < 0 else -1
        xa = abs(a[1] - x[1])
        ab = abs(bb[1] - a[1])
        if xa <= 0 or ab <= 0:
            pos[i] = 0
            continue
        if use_ratios:
            b_ratio = ab / xa
            c_ratio = abs(c[1] - bb[1]) / ab
            if not (fam["b"][0] <= b_ratio <= fam["b"][1]):
                pos[i] = 0
                continue
            if not (fam["c"][0] <= c_ratio <= fam["c"][1]):
                pos[i] = 0
                continue
        if c[0] == traded_key:
            pos[i] = 0
            continue
        depth = (_fib_depth(c[0]) / 100.0 if random_d is not None
                 else (fam["d"][0] + fam["d"][1]) / 2.0)
        # D sits on the X-A line, `depth` of the way back from A toward X, and the
        # zone is the width of the published window around it.
        d_center = a[1] + depth * (x[1] - a[1])
        half = (fam["d"][1] - fam["d"][0]) / 2.0 * xa
        zone_hi, zone_lo = d_center + half, d_center - half
        # The close has already carried this setup past A: the target ladder is
        # behind the entry and the script skips it, so this family does too.
        if direction > 0 and b["c"] >= a[1]:
            pos[i] = 0
            continue
        if direction < 0 and b["c"] <= a[1]:
            pos[i] = 0
            continue
        if not (b["l"] <= zone_hi and b["h"] >= zone_lo):
            pos[i] = 0
            continue
        hop = abs(a[1] - d_center)
        tgt = d_center + pick * hop * direction
        # The lead's own stop: a quarter of a bar's swing beyond D, i.e. just
        # outside the zone the pattern says must hold. `stop_buf=0` leaves the
        # exit entirely to `run`'s catastrophe stop, which is the control.
        sl = (d_center - stop_buf * atr[i]) if direction > 0 else (d_center + stop_buf * atr[i])
        if not str(arm).lower().startswith("conf"):
            side, held = direction, 0
            target_px, x_level = tgt, x[1]
            mine_stop = sl if float(stop_buf) > 0 else 0.0
            traded_key = c[0]
            pos[i] = side
            continue
        watch = {"key": c[0], "dir": direction, "touch_h": b["h"], "touch_l": b["l"],
                 "zone_hi": zone_hi, "zone_lo": zone_lo, "left": max(1, int(wait)),
                 "target": tgt, "x": x[1],
                 "stop": (sl if float(stop_buf) > 0 else 0.0)}
        pos[i] = 0
    return pos

def poly_read(bars, lens, deg=2, reanchor=256):
    """Rolling least-squares price trend, read as a slope and a fit quality.

    The lead (Julien_Exe, "Adaptive Polynomial Trend Finder", TradingView
    K7vqwfrh, queued 2026-12-06 from the script library) does not draw a straight
    trendline over a fixed period. It searches many window lengths and polynomial
    degrees for the fit that explains price best, keeps the winner, and reads the
    trend from *how that curve is bending* — an accelerating trend curves, a
    stalling one flattens. Two parts of that are separable and both are measured:

      * **curvature** — a degree-2 fit against a degree-1 fit of the same window.
        ``deg=1`` is the control: the identical windows, the identical selection,
        a straight line. Any edge the quadratic keeps above this one came from the
        bend and not from being a regression channel.
      * **length selection** — the best-fitting window among `lens` (the lead's
        search) against a single fixed window. ``pick=False`` is the control, and
        it uses the SHORTEST window of the set, so the comparison is not "search
        vs. a length I chose after seeing the answer".

    Returns two series, both uniform length ``len(bars)``:

      * ``slope`` — the fitted line's slope at the newest bar of the window, as a
        fraction of that bar's close. This is the direction, and it is read from
        bars <= i only.
      * ``r2`` — the fraction of the window's variance the fit explains, in 0..1.
        This is the "confidence" the lead ranks its candidates by.

    Arithmetic: the normal equations are solved in closed form from partial sums
    of ``k**p * y`` (the window is translated to a centred t in closed form), so a
    bar costs O(1) additions rather than L. Float drift is bounded by re-summing
    the window exactly every `reanchor` bars — measured 2026-12-06 against
    `numpy.linalg.lstsq` on 12,031 BTC 4h bars: slope agrees to a relative 2e-5 at
    length 160 and 5e-3 at length 20, R-squared to 2e-6, and the sign of the slope
    disagreed on 0 of 12,011 bars. An empty or too-short window reads slope 0 and
    R-squared 0, which is a flat reading rather than a guess.

    Causality: bar i's window ends at bar i and every partial sum is updated from
    bars <= i, so nothing here can see the future. `run` fills at the next open.
    """
    n = len(bars)
    closes = [float(b["c"]) for b in bars]
    slope = [0.0] * n
    r2 = [0.0] * n
    deg = 2 if int(deg) == 2 else 1
    for L in sorted({int(x) for x in lens if int(x) >= 4}):
        h = (L - 1) / 2.0
        bed = sum(((k - h) ** 2 for k in range(L)))
        cee = sum(((k - h) ** 4 for k in range(L)))
        det = L * cee - bed * bed if deg == 2 else 0.0
        s0 = su = suu = sy2 = 0.0
        anchor = -1
        for i in range(n):
            if i >= L - 1 and i - anchor > reanchor:
                lo = i - L + 1
                s0 = su = suu = sy2 = 0.0
                for k in range(lo, i + 1):
                    y = closes[k]
                    s0 += y
                    su += k * y
                    suu += k * k * y
                    sy2 += y * y
                anchor = i
            else:
                y = closes[i]
                s0 += y
                su += i * y
                suu += i * i * y
                sy2 += y * y
                j = i - L
                if j >= 0:
                    z = closes[j]
                    s0 -= z
                    su -= j * z
                    suu -= j * j * z
                    sy2 -= z * z
            if i < L - 1:
                continue
            centre = (i - L + 1) + h
            s_ty = su - centre * s0
            s_tot = sy2 - s0 * s0 / L
            if deg == 1:
                c1 = s_ty / bed
                slope[i] = c1
                if s_tot > 1e-12:
                    r2[i] = min(1.0, max(0.0, c1 * s_ty / s_tot))
                continue
            s_t2y = suu - 2.0 * centre * su + centre * centre * s0
            c0 = (s0 * cee - bed * s_t2y) / det
            c1 = s_ty / bed
            c2 = (L * s_t2y - bed * s0) / det
            slope[i] = c1 + 2.0 * c2 * h          # d(price)/dk at the newest bar
            if s_tot > 1e-12:
                ssreg = c0 * s0 + c1 * s_ty + c2 * s_t2y - s0 * s0 / L
                r2[i] = min(1.0, max(0.0, ssreg / s_tot))
    return slope, r2


def fam_poly_trend(bars, arm="both", short=20, long=80, pick=True, deg=2, r2_min=0.0,
                   max_bars=0, **_):
    """Trade the direction of a rolling polynomial fit; test its bend and its search.

    Lead (Julien_Exe, "Adaptive Polynomial Trend Finder", TradingView K7vqwfrh,
    queued 2026-12-06 from the script library). The published claim is that
    conventional regression is not enough: the script explores thousands of
    length-and-degree combinations, keeps the fit that explains price best, and
    reads the trend from the winning curve — including whether it is accelerating
    or decelerating. The tradeable question is whether that read beats the two
    things it is built out of, so the family carries both controls:

    * ``deg`` — 2 is the lead's curved fit, 1 is the *identical* windows, the
      identical selection, and a straight line. A positive ``deg=2`` reading that
      ``deg=1`` does not reproduce is curvature; anything else is a regression
      channel, which ``holdout_channel`` already measures.
    * ``pick`` — True keeps the best-fitting of the two windows (the lead's
      search). False holds ``short`` alone, so "the search pays" is measured
      rather than assumed, and it is measured against the window a search would
      have defaulted to rather than against a length chosen after the fact.
    * ``arm`` — which side of the read is taken:
        - ``both`` (the rule) — long on a positive slope, short on a negative one;
        - ``long`` / ``short`` — only one side of it, which says whether the rule
          is really two claims wearing one name;
        - ``counter`` — the mirror, long on a negative slope. Without it a
          positive reading could not be told apart from "price reverts".
    * ``r2_min`` — the lead's confidence floor: a window whose fit explains less
      than this share of the move is treated as no signal. 0.0 keeps everything.

    Exit is the read turning against the position, or ``max_bars`` as a time
    stop. ``r2_min`` is the lead's confidence floor and it gates *entries* only: a
    bar whose fit explains too little cannot open a position, but never cuts one
    short. That separation is not stylistic — measured 2026-12-06 on the first
    draft of this family, which let the floor cut, a 0.5 floor took MORE trades
    than no floor at all (each cut booking a second round trip and a second
    commission), so a cutting version would have reported a filter that adds cost
    as a filter that reduces it.

    Measured 2026-12-06 on BTC at Pionex costs, dollars a trade net of fees,
    funding and spread (``experiment --family poly_trend --timeframe 240
    --params arm=both,deg=1,pick=1``) — and the answer is that the bend costs
    money. On 4-hour bars the straight line makes **72 cents** a trade over 454
    trades and wins money in 4 of the 6 stretches of history; the same rule with
    the curve makes **10 cents** over 1,013 trades and wins only 3. On 1-hour bars
    both lose, the curve worse (**minus 19 cents** over 4,191 trades and no stretch
    positive, against minus 12 cents over 2,074 and 2 of 6). A curved fit follows
    the recent bend of a move, which on this tape is the part that reverses. The
    straight line's best cell is a wide 8xATR stop at **$1.27** a trade, but it
    trades under once a week and returns 5% a year, so neither arm clears the
    owner's bar and nothing here is shipped.
    """
    N = len(bars)
    pos = [0] * N
    # Two window lengths, named as two knobs rather than one list so the stability
    # probe can step each of them (a list is not a walkable axis). Ordered so the
    # shorter one is always the `pick=False` baseline: a grid that swaps the pair
    # would otherwise make the control the long window and the comparison upside
    # down.
    lo_n, hi_n = sorted((int(short), int(long)))
    lengths = sorted({x for x in (lo_n, hi_n) if x >= 4}) or [20]
    # One pass per window length. Reading all lengths into one merged array and
    # then re-deriving the winner would silently keep whichever length was written
    # last, so the selection is made here from the per-length reads.
    reads = [poly_read(bars, [L], deg=deg) for L in lengths]
    short_idx = lengths.index(lo_n) if lo_n in lengths else 0
    mode = str(arm).lower()
    floor = float(r2_min)
    side, held = 0, 0
    for i in range(N):
        # The selected window: the one whose fit explains this bar's window best.
        # `pick=False` holds the shortest window, the length a search would have
        # defaulted to, so a search can only be credited above its own baseline.
        bi = short_idx
        if pick and len(reads) > 1:
            for j in range(len(reads)):
                if reads[j][1][i] > reads[bi][1][i]:
                    bi = j
        s, q = reads[bi][0][i], reads[bi][1][i]
        # The rule's own direction, read without the confidence floor. The floor
        # then decides whether a position may be *opened*, never whether it may be
        # held — the same separation `fam_supertrend`'s entry filters use, and for
        # the same measured reason: a filter that cuts turns one round trip into
        # two and pays a second commission for it. Measured 2026-12-06 on the first
        # draft of this family, which did cut: a 0.5 floor admitted MORE trades than
        # no floor at all, exactly the defect the test now pins.
        if s == 0.0:
            direction = 0
        elif mode == "counter":
            direction = -1 if s > 0 else 1        # the mirror: fade the read
        elif mode == "long":
            direction = 1 if s > 0 else 0         # only the long side of it
        elif mode == "short":
            direction = -1 if s < 0 else 0        # only the short side
        else:
            direction = 1 if s > 0 else -1
        if side == 0:
            if direction and q >= floor:
                side, held = direction, 0
        else:
            held += 1
            if direction == 0 or direction != side:
                side, held = direction, 0
            elif max_bars and held >= int(max_bars):
                side, held = 0, 0
        pos[i] = side
    return pos


def _kalman_gain(qr: float) -> float:
    """Steady-state gain of the scalar Kalman filter below, for a fixed qr.

    Run to convergence rather than approximated: the control arm's memory length
    is derived from it, so an approximation would make the two arms different
    rules and the comparison would measure the arithmetic instead of the idea.
    """
    p = 1.0
    for _ in range(2000):
        p += qr
        k = p / (p + 1.0)
        p *= (1.0 - k)
    return k


def drift_series(bars, vol_look=96, qr=0.05, arm="kalman"):
    """Per-bar drift estimate of the return, in units of its own recent noise.

    Two arms, and the second exists so the first can be judged:

      * ``kalman`` — update ``x += k * (z - x)`` with the steady-state gain ``k``
        implied by ``qr``. A new reading takes part of the gap and the rest is
        carried, which is the lead's claim: noisy ticks get discounted by the
        filter itself, clean trends are followed;
      * ``mean`` — a plain average of the last ``round(1/k)`` readings. Same
        information, same memory length, no filter. If the Kalman arm does not
        beat this on the same tape, the filter is re-weighting a window that a
        window was already good enough for, and the lead's mechanism adds nothing.

    ``z`` is each bar's log return divided by the dispersion of the last
    ``vol_look`` returns, so a quiet tape and a violent one are put on one scale;
    that normalisation is shared by both arms and is not part of the claim.
    """
    c = [b["c"] for b in bars]
    n = len(c)
    # Returns computed once, then a rolling mean and sum-of-squares: recomputing
    # the window per bar made a 192,000-bar 15-minute frame take minutes, and this
    # family is queued on every frame.
    r = [0.0] * n
    for i in range(1, n):
        if c[i - 1] > 0 and c[i] > 0:
            r[i] = math.log(c[i] / c[i - 1])
    look = max(10, int(vol_look))
    z = [0.0] * n
    s1 = s2 = 0.0
    for i in range(n):
        s1 += r[i]
        s2 += r[i] * r[i]
        if i >= look:
            s1 -= r[i - look]
            s2 -= r[i - look] * r[i - look]
        cnt = min(i + 1, look)
        if i < 30 or cnt < 10:
            continue
        m = s1 / cnt
        var = (s2 - cnt * m * m) / (cnt - 1)
        sd = var ** 0.5 if var > 0 else 0.0
        z[i] = (r[i] / sd) if sd > 1e-12 else 0.0
    drift = [0.0] * n
    if str(arm).lower().startswith("mean"):
        m = max(1, int(round(1.0 / _kalman_gain(qr))))
        run = 0.0
        for i in range(n):
            run += z[i]
            if i >= m:
                run -= z[i - m]
            drift[i] = run / min(i + 1, m)
        return drift
    x, p = 0.0, 1.0
    for i in range(n):
        p += qr
        k = p / (p + 1.0)
        x += k * (z[i] - x)
        p *= (1.0 - k)
        drift[i] = x
    return drift


def fam_drift_trend(bars, arm="kalman", qr=0.05, horizon=8, thresh=0.58,
                    exit_thresh=0.50, vol_look=96, max_bars=48, **_):
    """Trade the *filtered drift* of price, not a moving-average cross.

    Lead (RafaelZioni, "Quant Drift Kelly Options", TradingView QlRvZ1gJ): the
    author's own statement of why his read is different is that price returns are
    mostly noise, so a Kalman filter is used to track the underlying drift and it
    "adjusts how much it trusts new data" — shrinking its gain when returns are
    noisy and reacting quickly when a trend is clean. That drift is then turned
    into a probability that the next move is up, and a trade is taken only while
    conviction clears a threshold.

    The claim is measurable only against a control that has the same memory, so
    the family always measures both arms on the same tape: ``kalman`` is the
    filter, ``mean`` is a plain average over the filter's own steady-state memory.
    Anything the filter earns beyond that arm came from the *weighting*, not from
    looking further back or smoothing more.

    Stated plainly because it bounds the result: the conviction number this rule
    acts on is not a forecast of the trade's edge. It is the drift estimate scaled
    by the square root of ``horizon`` and pushed through a normal CDF, which is a
    symmetric statement about direction with no view on how far price travels
    relative to the stop. A rule that wins with it is winning on direction, and
    its measured result includes the exit, so the exit is measured like the entry.

    Causal by construction: bar i's drift uses only returns from bars <= i, the
    noise scale uses the same window, and the position series is decided on the
    close and filled at the next open by `run`. ``max_bars`` is the only exit
    that is not a conviction change, and a time-stopped trade does not re-enter
    until conviction clears a threshold again.
    """
    drift = drift_series(bars, vol_look=vol_look, qr=qr, arm=arm)
    n = len(bars)
    pos = [0] * n
    side, held = 0, 0
    root = math.sqrt(max(1.0, float(horizon)))
    hi, lo_t = float(thresh), 1.0 - float(thresh)
    exit_hi, exit_lo = float(exit_thresh), 1.0 - float(exit_thresh)
    for i in range(n):
        # p_up = Phi(drift * sqrt(h)). Note drift is signed, so p_up >= hi is a
        # long signal and p_up <= 1-hi a short one, symmetrically.
        p_up = 0.5 * (1.0 + math.erf((drift[i] * root) / math.sqrt(2.0)))
        if side != 0:
            held += 1
            faded = exit_lo <= p_up <= exit_hi
            flipped = (side > 0 and p_up < lo_t) or (side < 0 and p_up > hi)
            if faded or flipped or held >= int(max_bars):
                side = 0
        if side == 0:
            if p_up >= hi:
                side, held = 1, 0
            elif p_up <= lo_t:
                side, held = -1, 0
        pos[i] = side
    return pos


def _frame_ms(tf):
    """Bar spacing in milliseconds for a timeframe name, or None if unknown."""
    return {"1": 60_000, "5": 300_000, "15": 900_000, "30": 1_800_000,
            "60": 3_600_000, "120": 7_200_000, "240": 14_400_000,
            "D": 86_400_000, "W": 604_800_000, "M": 2_592_000_000}.get(str(tf))


def _resample(bars, dst_ms):
    """Aggregate bars into ``dst_ms`` buckets aligned to the epoch.

    Each output bar carries ``close_t`` — the moment it is complete. Nothing may
    read it before then; that field is the whole reason the join below is written
    by hand instead of merged on the open time.
    """
    out, cur = [], None
    for b in bars:
        bucket = (int(b["t"]) // dst_ms) * dst_ms
        if cur is None or cur["t"] != bucket:
            if cur is not None:
                cur["close_t"] = cur["t"] + dst_ms
                out.append(cur)
            cur = {"t": bucket, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
        else:
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
    if cur is not None:
        cur["close_t"] = cur["t"] + dst_ms
        out.append(cur)
    return out


def _structure_state(htf, pivot=5):
    """Three-state market structure on the higher frame: +1, -1, 0 or *unknown*.

    A swing high is confirmed only once ``pivot`` bars have closed to its right,
    and enters the table on that confirming bar. The state then follows the
    script's own rule: a close through the last confirmed swing against the
    current state breaks it, and a break is *neutral*, not a flip. Only a close
    through the swing on the other side starts a new trend.

    ``None`` is a fourth value and it is not neutral. Before both a swing high
    and a swing low have been confirmed there is no structure to read at all, and
    a reader that called that "broken" would let the neutral arm claim the first
    stretch of a series where it had simply seen nothing — a flat or monotone
    tape with no pivots in it would read as permanently broken rather than
    unreadable. Unknown is therefore its own answer and no gate arm may trade on
    it.
    """
    n = len(htf)
    out: list[int | None] = [None] * n
    last_hi = last_lo = None
    for j in range(n):
        k = j - pivot
        if k >= pivot and k + pivot < n:
            left, right = htf[k - pivot:k], htf[k + 1:k + pivot + 1]
            if htf[k]["h"] > max(x["h"] for x in left) and \
                    htf[k]["h"] >= max(x["h"] for x in right):
                last_hi = htf[k]["h"]
            if htf[k]["l"] < min(x["l"] for x in left) and \
                    htf[k]["l"] <= min(x["l"] for x in right):
                last_lo = htf[k]["l"]
        if last_hi is None or last_lo is None:
            out[j] = None                      # nothing to read yet
            continue
        c = htf[j]["c"]
        prev = out[j - 1] if j else None
        broke = ((prev == 1 and c < last_lo) or (prev == -1 and c > last_hi))
        if prev == 1:
            out[j] = 0 if broke else 1
        elif prev == -1:
            out[j] = 0 if broke else -1
        elif c > last_hi:
            out[j] = 1
        elif c < last_lo:
            out[j] = -1
        else:
            out[j] = 0
    return out


def _structure_mask(bars, htf, state):
    """For each trading bar, the higher-frame state it was ALLOWED to know."""
    out, j = [], -1
    for b in bars:
        t = int(b["t"])
        while j + 1 < len(htf) and htf[j + 1]["close_t"] <= t:
            j += 1
        out.append(state[j] if j >= 0 else None)
    return out


def _gate_allows(gate, direction, state):
    """Whether a ``gate`` arm may hold a ``direction`` position in ``state``."""
    if state is None:
        return False                # no reading: nothing may be traded on it
    if gate == "aligned":
        return direction == state
    if gate == "counter":
        return direction == -state
    if gate == "neutral":
        return state == 0
    return True


def _apply_gate(signal, mask, gate):
    """Hold a position only on bars the higher-frame state allows.

    The filter is applied to *holding*, not just to entries. A gate that only
    delayed entries would leave the position running through bars whose state it
    would have refused, and any edge credited to the filter would partly belong
    to tape it never permitted — the same attribution error as an unfilled
    control. So a disallowed bar closes the position, and the rule re-enters on
    the next bar the gate permits.
    """
    pos = [0] * len(signal)
    side = 0
    for i, d in enumerate(signal):
        if side and not _gate_allows(gate, side, mask[i]):
            side = 0
        if d == 0:
            side = 0
        elif not side and _gate_allows(gate, d, mask[i]):
            side = d
        pos[i] = side
    return pos


def _apply_strength(signal, adx, ready, threshold, want_strong, hold=False):
    """Trade only on bars whose trend-strength reading allows it.

    Two readings, and the difference between them is the whole cost of a filter:

    * ``hold=False`` (the lead's own meaning — its table says "ADX < adx_min ->
      **no entry**"): an allowed bar may open a position, and the rule's own exit
      (the band flip, or the time stop) is what closes it. A position keeps running
      through tape the filter would have refused to open, so the filter selects
      *trades*, not bars;
    * ``hold=True``: the stricter reading, where a refused bar closes the position
      and the rule re-enters on the next allowed one. This is how the structure
      gate is applied, and it is measured separately because it can also cut a trend
      short — a filter that ends positions pays a second commission for every cut,
      and that cost is a number, not an opinion.

    ``want_strong`` is the lead's claim (ADX at or above the line); False is its
    mirror (only on low-ADX tape), so a positive reading can be attributed to the
    *strength* of the trend rather than to trading less often — the same
    attribution argument the structure gate's `counter` arm rests on.

    A bar whose ADX has not seeded yet is unreadable and may not open a position.
    Without that, the mirror arm would take every warmup bar and the two arms would
    differ by warmup length as well as by strength.
    """
    pos = [0] * len(signal)
    side = 0
    for i, d in enumerate(signal):
        ok = bool(ready[i]) and ((adx[i] >= threshold) is bool(want_strong))
        if hold and side and not ok:
            side = 0                    # the reading dropped away: flatten
        if d != side:
            # The rule itself asked for a different exposure. Leaving a position is
            # always allowed — the rule owns the exit — and a new one may open only
            # on a bar the reading permits.
            side = 0
            if d != 0 and ok:
                side = d
        pos[i] = side
    return pos


def _ema_trend_mask(bars, htf, ema_len=50):
    """The higher frame's own trend, as each trading bar was allowed to know it.

    +1 when that frame closed at or above its EMA, -1 below, 0 while the average
    has not seeded yet. Joined through `_structure_mask`, the same causal walk the
    structure gate uses, so a trading bar sees only a higher bar that had already
    CLOSED — one join implementation, two filters, and no way for them to disagree
    about when a higher bar became knowable.

    0 is not "neutral": it is *no reading*, and no arm may trade on it. A gate that
    treated it as a direction would hand the unseeded first `ema_len` higher bars of
    every series to whichever side happened to open there.
    """
    closes = [b["c"] for b in htf]
    k = 2.0 / (float(ema_len) + 1.0)
    trend, e = [], None
    for i, c in enumerate(closes):
        e = c if e is None else e + k * (c - e)
        trend.append(0 if i < int(ema_len) else (1 if c >= e else -1))
    return _structure_mask(bars, htf, trend)


def _apply_htf_ema(signal, mask, mode, hold=False):
    """Hold a position only while the higher frame's EMA agrees (or disagrees).

    Two readings of the same filter, and the difference is the whole cost of it:

    * ``hold=False`` (the lead's own meaning — its table says the ribbon cross is
      taken *only while* the slower frame agrees, and its ATR trail is what closes
      the trade): an allowed bar may open a position and the rule's own exit closes
      it. The filter selects *trades*, not bars;
    * ``hold=True``: the stricter reading — a refused bar closes the position and the
      rule re-enters on the next allowed one. This is how the structure gate is
      applied, and it is measured separately because it pays a second commission for
      every cut, which is a number and not an opinion.

    `mode="with"` is the lead's claim (trade the direction the slower trend points);
    `mode="against"` is its mirror, the control without which a positive reading
    could not be told apart from "traded less often".
    """
    want = 1 if str(mode).lower().startswith("with") else -1
    pos, side = [0] * len(signal), 0
    for i, d in enumerate(signal):
        m = mask[i]
        ok = m in (1, -1) and (m * want) == 1
        if hold and side and not ok:
            side = 0                    # the slower trend turned: flatten
        if d == 0:
            side = 0
        elif d != side:
            side = 0
            if ok and (d * want) == 1:
                side = d
        pos[i] = side
    return pos


def _hour_of_day(bars):
    """Each bar's own clock, in UTC hours (0.0-24.0), from its timestamp.

    A bar is "inside" a window when its own timestamp is, which is the convention
    the lead's own engine uses: TradingView's ``time`` for a bar is its OPEN, so a
    09:30-11:00 window on 15-minute bars admits the 09:30 bar whose close is 09:45
    and rejects the 11:00 bar whose close is 11:15. Stated because the alternative
    (reading the close's clock) would move every boundary by one bar and make the
    window and the bar that fills it disagree.
    """
    return [((int(b["t"]) % 86_400_000) / 3_600_000.0) for b in bars]


def _in_window(hours, i, start, end):
    """Was bar ``i``'s own clock inside [start, end) UTC? Wraps past midnight."""
    h = hours[i]
    if start <= end:
        return start <= h < end
    return h >= start or h < end           # a window that crosses 00:00 UTC


def _apply_window(signal, hours, mode, start, end, flat=False):
    """Let a position OPEN only inside (or only outside) a fixed window of the day.

    Two readings of one control, because a positive reading on a clock filter can
    always be "it traded fewer bars" rather than "the hours it kept were better":

    * ``mode="in"`` — the lead's own reading: a signal fires and a position opens
      only while the clock is inside the window. The rule's own exit still runs at
      any hour, so a trade taken at 10:45 is not evicted at 11:00 by the clock;
    * ``mode="out"`` — the mirror: the identical rule, opening only OUTSIDE the
      window. If both pay about the same, the window is selecting trade count, not
      information, and the reading says nothing about the hour of the day.

    ``flat=True`` adds the lead's other switch, "close open trades when the window
    ends" (on by default in the script). It ends a position on the first bar
    outside the window and re-enters on the next bar inside it that still agrees
    with the rule, so it pays a second commission for every cut — which is the
    reason it is measured as its own arm rather than assumed to be an improvement.

    Exits are never filtered, in either arm: the rule owns them, and a filter that
    also blocked exits would keep a position through bars its own author would
    have closed.
    """
    want = str(mode).lower()
    if want not in ("in", "out"):
        # A typo must not become the mirror in silence: "inn" read as "not in"
        # would record the opposite arm under the claim's name, which is the same
        # class of defect as a filter that fails open. Exact match, not a prefix:
        # a prefix test accepts every misspelling that happens to start with "in".
        raise ValueError("session must be off/in/out, got %r" % (mode,))
    start, end = float(start), float(end)
    if not (0.0 <= start < 24.0 and 0.0 < end <= 24.0):
        raise ValueError("session hours must be UTC hours in [0, 24), got %r-%r"
                         % (start, end))
    if start == end:
        # A zero-length window admits nothing, so the "in" arm would be a rule that
        # never trades and the "out" arm the whole tape. That is a measurement of
        # nothing wearing a filter's name.
        raise ValueError("session window %r-%r is empty" % (start, end))
    pos, side = [0] * len(signal), 0
    for i, d in enumerate(signal):
        inside = _in_window(hours, i, start, end)
        ok = inside if want.startswith("in") else not inside
        if flat and side and not ok:
            side = 0                    # the clock ends the trade
        if d != side:
            side = 0                    # leaving is always allowed
            if d != 0 and ok:
                side = d
        pos[i] = side
    return pos


def _entry_loc_ok(mode, loc, i, direction, q):
    """Did the bar that opened the trade close where the lead says it must?

    Lead ([The Secret Mindset], backlog idea
    ``yt_secret_mindset_copy_this_2_ema_scalping_2``, video wqfur7J3Pt8, queued
    2026-12-05 from its subtitles): *"if the breakout candle closes in the top
    quarter of its own range, buyers finished the candle in control, and I can use
    it."* The claim is about the *entry bar*, so it belongs on a rule whose entry
    is a breakout — and the rule this lab leads with is exactly that, so it is
    measured here rather than as a family of its own: everything else about the
    trade (band, ratchet, exits, the catastrophe stop) is held fixed, which is the
    only way the difference can be attributed to the candle.

    Four readings of one control, and the mirror is not decoration:

    * ``off`` — the rule exactly as every stored row was measured;
    * ``strong`` — the opening bar must have closed in the strong ``q`` of its own
      range, measured on the trade's side (a long needs a close near the high, a
      short near the low). This is the lead's reading;
    * ``weak`` — the mirror: the close must be in the *other* part of the range.
      If trading the quiet closes pays too, the filter is measuring which bars
      happen to precede trends, not whether the candle showed control;
    * ``mid`` — the middle band, which is the arm that trades a similar number of
      bars as ``strong`` without claiming any direction. A positive reading here
      would say the effect is the act of waiting, not the location.

    A refused bar does not close a position (the rule owns the exit) and does not
    kill the trend — the next bar of the same state is tested again, which is what
    a trader watching for a strong close would do. That re-tests each bar of a
    trend, so the arm legitimately takes more trades than the base rule; the trade
    count sits beside every reading for that reason.

    Measured 2026-12-05 on BTC, maker entry / taker exit, a 5xATR stop, dollars
    per trade net of fees, funding and spread, at the rule's passing 6x band, on
    the registry's own full-history rows (re-runnable with ``experiment --family
    supertrend --timeframe 15 --params entry_loc=strong,loc_q=0.75``):

    * **15 minutes, 2,000 days.** Base **$1.39** over 1,452 trades, six of six
      stretches positive. The lead's own quarter (``strong``, 0.75) **$1.36** over
      1,664 trades, five of six. Loosened to 0.60 **$1.51** over 1,678 trades,
      five of six — and the registry stamps that row ``lucky``. The mirror
      (``weak``, 0.75) **$0.98** over 1,570 trades, five of six. The undirected
      ``mid`` band **$1.29** over 1,652 trades, four of six.
    * **1 hour, 1,500 days.** Base **$5.07** over 364 trades, six of six. The
      lead's quarter **$4.41** over 406 trades, six of six. Mirror **$3.96**, mid
      **$3.66** — on the frame where a trade is worth the most money the filter
      simply costs about 70 cents a trade.

    So the claim is **not supported on the rule it would be bolted onto**. At the
    lead's own quarter the 15-minute edge is unchanged ($1.36 against $1.39) and
    the arm gives up a stretch of history; the only setting that beats the base
    needs the quarter loosened to 0.60, and even there its own mirror keeps 73%
    of what it makes — so most of what looks like "the candle showed control" is
    the act of entering on a different set of bars, not a reading of who won the
    bar. Recorded, not adopted.
    """
    mode = str(mode).lower()
    if mode == "off":
        return True
    if loc is None:
        return False                      # a mode was asked for with no series: refuse
    q = float(q)
    if not 0.0 < q < 1.0:
        raise ValueError("loc_q must be a share inside (0, 1), got %r" % (q,))
    x = loc[i] if direction > 0 else (1.0 - loc[i])
    if mode == "strong":
        return x >= q
    if mode == "weak":
        return x <= (1.0 - q)
    if mode == "mid":
        return (1.0 - q) < x < q
    raise ValueError("entry_loc must be off/strong/weak/mid, got %r" % (mode,))


def trend_band(bars, mult=3.0, n=10, ratchet=True, widths=None):
    """The trailing ATR band and the trend state it implies.

    One implementation, two rules: the SuperTrend family measures the *ratchet*
    with this band, and the zone family below measures what a *pullback into a
    confirmed swing* is worth on the identical band. Written once so the two
    cannot drift apart — and pinned by a test that the band arm of the zone
    family reproduces the SuperTrend rule's positions exactly, on synthetic tape
    and on the real one.

    ``ratchet=False`` deletes the one-sided memory (the band floats freely),
    which is the SuperTrend family's own control arm.

    ``widths`` is an optional per-bar band width, in the same ATR multiples as
    ``mult``. It exists so a rule can let the band breathe without touching
    anything else — the ratchet, the flip test and the exit are all identical,
    and only the distance from the bar's midpoint changes. `None` (the default)
    is the fixed-width band every stored row was measured on. The list is read at
    index ``i`` and may only be built from bars <= i (see `fam_supertrend`'s
    ``adapt``), so passing one cannot introduce a lookahead.

    Causality: bar i's bands use bars <= i, and the flip test compares bar i's
    close against the *previous* bar's final band, which was itself fixed at
    that bar's close.
    """
    N = len(bars)
    atr = alpha._atr(bars, int(n))
    lo_band = [0.0] * N
    hi_band = [0.0] * N
    mid = 0.5 * (bars[0]["h"] + bars[0]["l"])
    w0 = mult if widths is None else widths[0]
    lo_band[0] = mid - w0 * atr[0]
    hi_band[0] = mid + w0 * atr[0]
    state = [1] * N
    for i in range(1, N):
        b = bars[i]
        hl2 = 0.5 * (b["h"] + b["l"])
        w = mult if widths is None else widths[i]
        raw_lo = hl2 - w * atr[i]
        raw_hi = hl2 + w * atr[i]
        if ratchet:
            prev_lo, prev_hi = lo_band[i - 1], hi_band[i - 1]
            # Never loosen while the previous close held above/below the band.
            lo_band[i] = max(raw_lo, prev_lo) if bars[i - 1]["c"] > prev_lo else raw_lo
            hi_band[i] = min(raw_hi, prev_hi) if bars[i - 1]["c"] < prev_hi else raw_hi
        else:
            lo_band[i], hi_band[i] = raw_lo, raw_hi
        prev = state[i - 1]
        if prev == 1 and b["c"] < lo_band[i - 1]:
            state[i] = -1
        elif prev == -1 and b["c"] > hi_band[i - 1]:
            state[i] = 1
        else:
            state[i] = prev
    return state, atr


def fam_trend_zones(bars, arm="zone", mult=3.0, n=10, pivot=10, tol=0.5,
                    max_bars=0, gate="off", gate_tf="240", gate_pivot=5, **_):
    """Wait for price to come back to a confirmed swing inside a live trend.

    Lead (getphantomflow, "Clean Trend & Key Areas [Lite]", TradingView yu2vNtdA,
    queued 2026-12-04 from the script library). The script draws two things and
    its own text says what each is for:

      * a **causal trailing trend band** — an ATR band that "flips only on bar
        close" and never repaints. That is the same geometry the SuperTrend family
        here already measures, so the band is not the claim;
      * the **most recent confirmed swing demand and supply areas**, drawn so the
        trader can see where buyers or sellers last stepped in.

    The claim is the pair: hold the trend from the band, but *enter on the
    pullback into the zone* rather than on the flip. That is a real question
    nothing in this file answers, because every other rule here enters at its own
    signal bar, and the alternative it is being compared with is exactly what
    SuperTrend does.

    So `arm` is one variable and both readings are complete rules on the same
    band, the same ATR, the same swing detector and the same exit:

      * ``arm="zone"`` (the lead) — the band says the direction and the entry
        waits for price to trade back into the last confirmed swing low (long) or
        high (short) and close on the trend's side of it. One entry per zone.
      * ``arm="flip"`` — the identical band entered on the flip bar. This is the
        SuperTrend rule, re-derived here, and a test pins that it reproduces that
        family's positions bar for bar: without it, a positive zone reading could
        be credited to the band and not to the waiting.

    The exit is the band flip in both arms — that is what "the trend is over"
    means for this rule — plus an optional ``max_bars`` time stop, after which the
    rule stands down until the band flips again so a stopped-out trade is not
    re-opened on the same trend. The difference between the arms is therefore the
    entry, which is the only thing the lead adds.

    Causality: the band is `trend_band` above (bar i uses bars <= i, flip tested
    against bar i-1's final band). A swing at bar j is confirmed only once
    ``pivot`` bars have closed to its right, so it enters the table at j + pivot
    and is tradable from there; the entry test reads bar i's own high/low and
    close; `run` fills at bar i+1's open. Nothing reads a later bar.

    ``gate`` is the same higher-timeframe structure filter the SuperTrend family
    carries, applied to *holding*, and left off by default so the stored base
    rule keeps its meaning.
    """
    N = len(bars)
    pos = [0] * N
    pv = max(1, int(pivot))
    if N < max(int(n) + 2, 2 * pv + 3):
        return pos
    state, atr = trend_band(bars, mult, n)
    want_zone = str(arm).lower().startswith("zone")
    tol_f = max(0.0, float(tol))
    cap = max(0, int(max_bars))
    last_hi = last_lo = None
    hi_key = lo_key = -1
    used_hi = used_lo = -1        # a zone is a level, not a doorway: one entry each
    side, held, stand_aside = 0, 0, None
    for i in range(1, N):
        j = i - pv
        if j >= pv:
            left, right = bars[j - pv:j], bars[j + 1:j + pv + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi, hi_key = bars[j]["h"], j
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo, lo_key = bars[j]["l"], j
        b = bars[i]
        a = atr[i]
        if a <= 0:
            pos[i] = side
            continue
        d = state[i]
        if stand_aside is not None:
            if d != stand_aside:
                stand_aside = None
            else:
                pos[i] = side          # stopped out: wait for a fresh flip
                continue
        if side != 0:
            held += 1
            if d != side:
                # the band flipped: the trend this position was in is over
                if want_zone:
                    side, held = 0, 0
                else:
                    side, held = d, 0   # the flip arm reverses, as SuperTrend does
            elif cap and held >= cap:
                stand_aside, side, held = d, 0, 0
        if side == 0 and d:
            take = False
            if not want_zone:
                take = True
            elif d > 0 and last_lo is not None and lo_key != used_lo:
                if b["l"] <= last_lo + tol_f * a and b["c"] >= last_lo:
                    take = True
                    used_lo = lo_key
            elif d < 0 and last_hi is not None and hi_key != used_hi:
                if b["h"] >= last_hi - tol_f * a and b["c"] <= last_hi:
                    take = True
                    used_hi = hi_key
            if take:
                side, held = d, 0
        pos[i] = side
    if str(gate).lower() == "off":
        return pos
    src_ms = int(bars[1]["t"]) - int(bars[0]["t"]) if N > 1 else 0
    dst_ms = _frame_ms(gate_tf)
    if not src_ms or dst_ms is None or dst_ms <= src_ms:
        # A gate that cannot be built must not silently become "off".
        return [0] * N
    htf = _resample(bars, dst_ms)
    if len(htf) < 2 * int(gate_pivot) + 3:
        return [0] * N
    return _apply_gate(pos, _structure_mask(bars, htf,
                                            _structure_state(htf, int(gate_pivot))),
                       str(gate).lower())


def _adapt_widths(bars, base, arm, gain, line, adx_n=14):
    """A per-bar band width in ATR multiples, from Wilder's ADX reading.

    Lead (Kelly_Carter12, "VZ SELF-AWARE TREND SYSTEM PRO MAX", TradingView
    BTUXf6xL, queued 2026-12-07 from the script library): its own text says the
    adaptive mode "adjusts the ATR multiplier according to ADX conditions rather
    than relying on a completely fixed multiplier". Every other band family in
    this file holds its width constant, so that is the one mechanism the script
    has that this lab had never measured.

    The mapping is deliberately the simplest monotone one, because the script
    does not publish its formula and a hand-tuned curve would be a fit rather
    than a test. ``line`` is Wilder's own "trending" reading (25): below it the
    tape is being pushed weakly, at zero it is dead calm, and at or above it the
    width is ``base`` unchanged. Between the two the width is scaled by
    ``gain``:

      * ``arm="tight"`` — a *narrower* band on quiet tape (``base * (1 - gain*f)``),
        which is the reading that a silent market needs a closer trigger;
      * ``arm="wide"`` — the mirror, a wider band on quiet tape. Without it a
        positive ``tight`` reading could not be told apart from "a band of a
        different average width", which is a constant, not an adaptation.

    ``f`` runs from 1.0 at ADX 0 to 0.0 at ``line``, so a strongly trending bar
    always gets exactly ``base`` and the arm can only change the quiet half.

    Causality: `dmi` is Wilder's running average of strictly prior movements, and
    ``ready`` is False until it has seeded — a warmup bar gets ``base`` rather
    than a reading it has not earned. Bar i's width uses bars <= i only.
    """
    _p, _m, adx, ready = dmi(bars, int(adx_n))
    out = []
    mode = str(arm).lower()
    if not mode.startswith(("tight", "wide")):
        raise ValueError("adapt must be off/tight/wide, got %r" % (arm,))
    if not (0.0 < float(gain) <= 1.0):
        # Above 1 the band would cross zero (or invert) on quiet tape, which is a
        # different rule wearing this one's name; refused rather than clamped.
        raise ValueError("adapt_gain must be in (0, 1], got %r" % (gain,))
    up = mode.startswith("wide")
    for i in range(len(bars)):
        if not ready[i] or line <= 0:
            out.append(base)
            continue
        frac = max(0.0, min(1.0, 1.0 - adx[i] / float(line)))
        out.append(base * (1.0 + gain * frac) if up else base * (1.0 - gain * frac))
    return out


def fam_supertrend(bars, mult=3.0, n=10, arm="supertrend", max_bars=0,
                   trail_atr=0.0,
                   gate="off", gate_tf="240", gate_pivot=5,
                   strength="off", strength_n=14, strength_min=25.0,
                   strength_hold=False, entry_loc="off", loc_q=0.75,
                   htf_ema="off", htf_ema_tf="240", htf_ema_len=50,
                   htf_ema_hold=False, session="off", session_from=13.5,
                   session_to=15.0, session_flat=False,
                   adapt="off", adapt_gain=0.15, adapt_line=25.0, **_):
    """Follow the ATR band, and test the *ratchet* the lead is built on.

    Lead (GOLD_HUNTER_SIGNALS, "SuperTrend Pro | Buy & Sell Signals", TradingView
    FY7bncWH, queued 2026-12-04 from the script library): a trend is read from an
    ATR band around the bar's midpoint, price above the band is a bull state and
    below it a bear state, and the trade is the state — "follow the trend, trade
    with discipline". That description alone is a channel flip, which this lab has
    already measured (`bb_walk`, `vol_squeeze`), so the part worth testing is the
    one the script actually adds and every SuperTrend implementation shares: once
    price has closed above the band, the band **stops falling** — it ratchets up
    behind the trend and never loosens again until the state flips. That ratchet
    is the claim: it is supposed to keep a position in a run that a floating band
    would have shaken it out of.

    So the family carries the ratchet as an arm, not a constant:

    * ``arm="supertrend"`` — the lead, with the one-sided ratchet applied to both
      bands;
    * ``arm="band"`` — the *identical* bands, the identical flip test and the
      identical exits, with the ratchet deleted. This is the control the lead
      cannot answer without: any result the ratcheted arm earns above this one came
      from the ratchet and not from being an ATR channel rule.

    Stated plainly because it bounds the comparison: with its memory removed the
    band sits a full ``mult`` ATR away from a midpoint that is itself inside the
    bar, so a close gets through it only on an unusually large bar. The control is
    therefore not merely "the same rule, less often" — it is a rule that only fires
    on violent bars. On BTC 15 minutes over 2,000 days at a 3x band it took 1,313
    trades against the ratcheted arm's 4,931, and on a monotone synthetic trend it
    took one where the ratcheted arm took one too (both follow a clean run); the
    recorded trade count beside each measurement is what says how far apart the two
    arms are on real tape.

    The catalogue text for the script is all there is of the published rule — its
    code is open-source on TradingView but the page serves no source to a reader —
    so the constants are the standard SuperTrend ones (ATR length 10, multiplier
    3) and they are measured rather than trusted.

    Measured 2026-12-05 on the ATR length, which was the one constant this family
    never swept: every stored row sat at 10, so before today the length was an
    assumption. On BTC 15m over 2,000 days at the passing 6x band and a 5xATR
    stop, maker entry / taker exit, dollars a trade net of fees, funding and
    spread: length 5 makes **$0.03**, 7 makes **$0.63**, 10 makes **$1.39**,
    14 makes **$0.82**, 20 makes **$1.17**, 30 makes **$0.35**. Every length
    still pays and every one keeps at least 3 of the 6 stretches of history
    positive, so the length is a broad region rather than a spike resting on the
    number the script happens to ship - and the shipped 10 is the best point in
    it. That is the opposite of what the band width does (one step off 6 and the
    edge thins to cents), which is why the width is the setting that needs care
    and the length is not.

    Causality: bar i's bands use bars <= i, and the flip test compares bar i's
    close against the *previous* bar's final band, which was itself fixed at that
    bar's close. `run` fills the decision at the next open. ``max_bars=0`` keeps
    the lead as published (the state is the only exit); a non-zero value adds the
    time stop the scalp objective imposes and stands the rule down until the band
    flips again, so a stopped-out trend is not re-entered on the same bar.

    ``gate`` is the higher-timeframe direction filter (queued lead
    src_tradingview_multi_timeframe_structure_perpwick, "Multi Timeframe Structure
    PerpWick"). That script adds no band: it reads market structure in three
    states, where a close through the last confirmed swing turns the state
    Bullish, and the FIRST break against an existing trend reads ``neutral``
    rather than flipping the other way. The three states are the point — "trend
    broken, no new trend confirmed" is a tape no rule in this file can name,
    because they are all either long or short or flat. So the gate is four
    readings of one control, never a tuning knob:

    * ``gate="off"`` — the base rule exactly as measured before, so every stored
      row keeps its meaning and the gate is judged against its own control;
    * ``gate="aligned"`` — trade only in the same direction as the higher frame's
      state (the lead's own reading, "trade with the trend");
    * ``gate="counter"`` — trade only against that state;
    * ``gate="neutral"`` — trade only while structure is broken and unconfirmed.

    Causality: the higher frame is resampled from the SAME bar list (never a
    second download, so the two frames cannot disagree about the price), a swing
    is used only once ``gate_pivot`` bars have closed to its right, and a higher
    bar is visible to a trading bar only after that higher bar has CLOSED — walked
    forward, never merged on time.

    ``strength`` is the second filter, and it reads the other thing a trend can be
    said to have: not direction but *force*. Lead (huypq6/gtic-bot,
    ``app/strategy/strategies/adx_dmi.py``, queued 2026-12-05 by the discovery
    sweep — the same repo whose abstract base class was correctly closed as
    not-a-rule, this time the strategy file inside it): Wilder's ADX measures how
    hard the market is being pushed, independently of which way, so a trend rule
    may take its flips only while the reading says the tape is trending and sit
    out the sideways bars where a channel rule whipsaws. That is a plausible answer
    to this family's known weakness — its record says the profit is a few enormous
    trends and it is flat elsewhere — so it is measured, not assumed:

    * ``strength="off"`` — the base rule exactly as stored, the control;
    * ``strength="strong"`` — hold only on bars whose ADX is at or above
      ``strength_min`` (the lead's claim; 25 is Wilder's own "trending" line and
      the value the lead ships);
    * ``strength="weak"`` — hold only on bars below that line. This is the control
      the claim cannot answer without: if trading *less* is what pays, the mirror
      pays too and the reading says nothing about strength.

    Measured 2026-12-05, BTC 15m over 2,000 days at 6x band and a 5xATR stop,
    maker entry / taker exit, dollars per trade net of fees, funding and spread:
    the base rule makes **$1.39**; the lead's claim (strong, 25) makes **$0.95**
    and loses two of the six stretches; its mirror (weak, 25) makes **$1.09** and
    keeps all six. At a 30 threshold the same pair reads $1.43 strong against
    $1.90 weak. So **the filter does not do what the lead says — the arm it is
    supposed to exclude pays more than the arm it keeps**, on both thresholds and
    on every step between them (24 through 32: strong runs $0.69-$1.43, weak
    $1.21-$1.94). The one thing it reliably buys is a quieter book: strong at 30
    cuts the worst stretch-run fall from 26.3% to 20.2%. Recorded, not adopted —
    a filter whose mirror wins is measuring the act of trading less, not trend
    strength.

    ``strength_hold`` decides whether a refused bar may end a position, so the same
    filter is measured two ways: ``False`` (default) is the lead's own wording, "no
    entry" — the trade runs to the rule's own exit; ``True`` also cuts the position
    when the reading drops away. The second version can end a trend early and pays a
    commission for every cut, and that difference is a number here rather than an
    opinion: measured 2026-12-05 on the same tape, cutting on the reading takes the
    rule from 1,613 trades to **3,982** and from $0.95 a trade to **minus $0.18**,
    losing every one of the six stretches. The mirror cut is identical in size
    (3,978 trades, minus $0.21), which is what a second commission per trend looks
    like — so the filter is measured as an entry condition only, which is the lead's
    own reading, and the cut is recorded as the thing not to do.

    **The trading-window filter: measured, and the mirror wins.** Lead
    (MonicaPropTraderz, "AlgoPro V1 Strategy | PropTraderz", TradingView 0yGCusUU,
    queued 2026-12-06 from the script library). Its script is a SuperTrend-style
    band with the ordinary MACD/EMA/HMA/Donchian confirmations bolted on — every
    one of those is a mechanism this family has already measured, and none of them
    paid — plus one thing no rule in this file has ever had: it only trades inside
    up to three windows of the day the trader types ("only the New York open"), and
    by default closes anything still open when a window ends. That clock is the
    only part of the script this lab had never tested, so it is the only part
    measured, applied to the rule this lab already trusts. ``session_from`` and
    ``session_to`` are UTC hours, read off each bar's own timestamp, and the
    window follows the script's convention: a 13:30-16:00 window admits the 13:30
    bar, whose close is 13:45, and refuses the 16:00 bar.

    Six cells, BTC at Pionex costs on the rule's own cost arm (maker entry /
    taker exit), dollars a typical trade net of fees, funding and spread:

    * **1 hour, 6x band, 3xATR stop, 1,500 days.** The rule unfiltered makes
      **$8.14** and wins all six stretches. Trading only the New York open
      (13:30-16:00 UTC) makes **$4.06** over 494 trades and wins five of six —
      the filter costs half the money and one stretch. Its **mirror**, the identical
      rule opening only OUTSIDE that window, makes **$7.40** over 533 trades and
      wins **all six**. The same pair at a European morning window (07:00-10:00)
      reads **$4.45** inside against **$6.68** outside, five stretches against six.
      So on the frame where this rule is worth the most, the hours the lead says to
      avoid are the hours that pay, and its window is the worse half of one book.
    * **15 minutes, 6x band, 5xATR stop, 400 days.** Inside **$0.94** over 1,403
      trades against the unfiltered **$1.36**; the mirror **$0.80** over 1,654. Both
      arms sit far below the rule and both lose stretches, so at this speed the
      clock only partitions the tape.
    * **The script's own close-at-window-end switch is the worst cell in the
      family.** On the 1-hour frame it turns $4.06 into **minus $0.25** a trade over
      2,035 trades and loses **every one** of the six stretches: cutting a trend at
      16:00 and re-entering on the next bar the window allows pays a second
      commission per day and takes the position out of exactly the runs this rule
      lives on.

    Recorded, not adopted. The honest summary is that "only trade the New York
    open" is not a reading of the tape — its own mirror, trading the other twenty
    hours of the day, does at least as well on every frame tested, and clearly
    better on the frame that matters. This is the same trap every filter on this
    family has fallen into, and the first one where the mirror does not merely
    match the claim but beats it.

    The gate is applied to holding, so it can cut a trend short as well as start it
    late — which is the honest cost of a filter and the reason its trade count is
    reported beside every reading.

    ``htf_ema`` is the third higher-frame filter, and the one this family was
    missing: not *structure* (swings broken or held) but a *trend average* on a
    slower chart. Lead (rishabfinances, "Khajanchi Smart EMA Trades", TradingView
    9A7gY5A1, queued 2026-12-05 from the script library): a 9/21 EMA ribbon is
    taken only while a slower chart's own average agrees, and the script ships that
    read as a 21-bar average on the 1-hour chart, non-repainting. Four readings of
    one control, joined on the same causal walk as the structure gate (a trading bar
    sees only a higher bar that had already CLOSED):

    * ``off`` — the rule exactly as every stored row was measured;
    * ``with`` — hold only while the slower average points the trade's way (the
      lead's claim);
    * ``against`` — hold only against it. The mirror, without which a positive
      reading could not be told apart from "traded fewer bars";
    * ``htf_ema_hold`` — whether a refused bar may *cut* a position, or may only
      refuse an entry (the lead's own wording, and the default). The difference is
      a second commission per cut.

    Measured 2026-12-06 on BTC at Pionex costs, maker entry / taker exit, dollars a
    trade net of fees, funding and spread (re-runnable with ``experiment --family
    supertrend --timeframe 60 --params htf_ema=with,htf_ema_tf=D``):

    * **15 minutes, 6x band, 5xATR stop.** Base **$1.39** over 1,452 trades, six of
      six stretches positive. With a 1-hour average (the lead's own four-times-slower
      frame, 21 bars): **$1.69** over 839 trades but only four of six stretches. Its
      mirror **$0.23** over 832 trades and three of six — so the filter beats its
      mirror by a factor of seven on the same number of trades, which is the one
      thing no earlier filter on this family could claim. It pays for that by
      reshuffling the book rather than by dropping half of it: the filtered arm
      loses the first stretch — the unfiltered rule's best, +$2.26 a trade — and the
      fourth, while turning the 2025 stretch from a loss (-$0.92) into a win
      (+$0.33). The newest stretch loses money on both arms, less so filtered (minus
      43 cents a trade against minus 88), so the recent weakness is the tape rather
      than the filter.
    * **1 hour, 6x band, 3xATR stop** (the strongest robustness record in the lab:
      $8.19 a trade, six of six). Without the filter **$8.19** over 463 trades; with
      a daily average **$5.90** over 182 trades and four of six; its mirror **$3.30**
      over 164 and four of six; the cutting version **$6.66** over 180 and four of
      six. At the 5xATR stop the same pair reads $4.45 filtered against $2.10 for
      the mirror.

    **So the filter is real and it is not free.** On every pair it beats its own
    mirror by a factor of two or more, which is the first higher-frame filter here
    to do that — the structure gate's aligned arm beat neither its counter arm nor
    the base rule. But on every pair it also costs the rule most of its trades and a
    third of its consistency, and the 1-hour cell (the one the owner's bar is about)
    loses $2.29 a typical trade against the unfiltered rule while still standing on
    only four of six stretches. Recorded, not adopted: the honest summary is that
    "only trade with the slower trend" removes the losing half of this rule and a
    good part of the winning half with it, and the trade-off is now a number rather
    than an opinion.

    **The 1-hour cell, measured properly (2026-12-06).** That cell is the strongest
    result this lab has — $8.14 a typical trade, 1.6 trades a week, 33% a year,
    money in all six stretches of its 5.5 years — so it was asked the questions its
    own summary had left open, all on BTC 1h, 1,500 days, 6x band, 10-bar ATR, a
    3xATR stop, maker entry / taker exit, dollars a trade net of fees, funding and
    spread:

    * **The band width is a cliff on one side and a paying range on the other, on
      the fill the headline is quoted on.** The earlier ladder was taken on the
      generous maker entry (a resting limit that fills as soon as the price touches
      it); the cell itself is quoted on the strict one (a limit that only fills when
      price trades through it). Re-measured on the strict entry over the same 1,500
      days and 3xATR stop, the width reads: **$1.46** at 4, **$4.65** at 5, **$7.32**
      at 5.5, **$11.29** at 5.75, **$11.87** at 6, **$9.56** at 6.25, **$4.97** at
      6.5, **$2.73** at 7 and **$2.86** at 8 a trade. Two notches down to 4 is the
      edge gone (a tenth of the centre's money) on both fills, so the cliff is real
      and is not a fill artefact. Every width from 5 to 8 makes money, though the two
      widest (7 and 8) win only four of the six stretches, so the rule is not a needle
      either — but the money swings fourfold across those paying neighbours and the
      worst of them keeps a quarter of the centre's edge, which is a range that pays
      rather than the smooth plateau the stability test asks for. (The 5.0, 5.5, 6.5,
      7.0 and 8.0 cells were re-measured on 2026-12-07 as the tape extended, which is
      why those readings moved and the 5.75/6.25 ones — last measured a day earlier —
      did not. Each is the newest row at its own width.)
    * **The ATR length is a broad region.** 5 bars makes **$3.42** (512 trades,
      four of six), 7 makes **$10.08** (428, six of six), 10 makes **$11.87**, 14
      makes **$8.19** (418, six of six), 20 makes **$3.07** (412, six of six) and
      30 makes **$3.72** (395, six of six), all on the strict entry. Every length
      pays and none loses a stretch in risk terms, so the number the script ships is
      not load bearing the way the width is.
    * **The ratchet is the whole rule.** The identical bands with the ratchet
      deleted make **minus $2.13** over 104 trades and win one of six stretches, on
      the same strict entry. Nothing here is an ATR channel flip.
    * **Exit and stop changes cost consistency, not money.** A 16-bar time stop
      makes **$0.22** over 421 trades and wins three of six; a 2xATR stop makes
      **$6.18** over 521 trades (five of six) and a 4xATR stop **$7.21** over 387
      (six of six).
    * **No higher-frame filter improves it.** The daily 50-bar EMA read `with`
      makes **$5.90** over 182 trades and wins four of six; its mirror `against`
      **$3.29** over 164 and four of six; the daily three-state structure gate
      `aligned` makes **$9.88** over 171 but wins only four of six. Each one lifts
      the dollars a trade on the trades it keeps and breaks the record that made
      this cell worth having (six of six), so the honest reading is that the
      unfiltered rule is the one to trade and these filters are a way of buying a
      bigger average with a worse record.
    * **Across coins, on its own cost arm.** Over the same 1,500 days the same
      1-hour settings gain 0.47 risk-units a trade on bitcoin, 0.09 on ether and
      0.27 on solana after costs, with ether winning four of six stretches and
      solana six of six. So the rule is not bitcoin-only — the weaker reading is
      the one with the thinner moves, not a different tape.
    * **Caveat, stated because the gate reads it:** this cell's history carries 41
      competing settings, and its best reading is not distinguishable from the best
      of 41 by luck (the search test asks for 95% confidence and gets 45%). What
      the six-of-six record, the four forward slices, and the neighbourhood above
      do establish is that the money is not one era's accident; what they cannot do
      is rule out that the lab found a good setting among 41.

    Not measured here, and named rather than implied: the DI cross itself (this
    family's direction comes from the band, not from +DI/-DI) and the lead's price
    smoothing. Those would be a different rule, and one experiment changes one
    thing.

    **Verification pass, 2026-12-07 - the 15-minute cell the owner's report leads
    with does not survive it.** The brief asked for four things: an out-of-sample
    check, the same rule on ether and solana, a parameter neighbourhood rather than
    a point, and whether a higher-timeframe filter helps. All four were run on BTC
    at Pionex costs, maker entry / taker exit, dollars a trade net of fees, funding
    and spread. Three of the four are bad news, and the fourth changes which cell
    is the one to trust:

    * **The band width is a quarter-step-wide needle, not a cliff.** On BTC 15m,
      5xATR stop, 2,000 days, the typical trade made **minus $0.14** at width 5.0,
      **$0.11** at 5.5, **$0.39** at 5.75, **$1.30** at 6.0, **$0.44** at 6.25,
      **minus $0.05** at 6.5 and **$0.51** at 7.0. The stretch record swings the
      same way: width 6 wins five of six stretches in money and six of six in
      per-risk terms, and a quarter step either side drops to three of six. So the
      headline is the single best point of a search over a continuous constant, and
      it is not a setting a live rule could be nudged near. The stability probe
      only ever stepped whole units (5 -> 6 -> 7), which is why it read width 7 as a
      paying neighbour and never saw the hole between them.
    * **Averaging several band widths does not rescue it.** Three widths voted two
      of three (5/6/7) makes **$0.07** a trade and three of six stretches;
      5.5/6.0/6.5 makes **$0.09** and five of six; 4/6/8 makes **$0.08** and five of
      six. Every consensus version is positive and steadier than the needle, and
      every one gives up most of the money, which is the honest shape of a rule
      whose edge lives at one constant.
    * **An honest resting limit removes the last stretch.** Crediting a limit that
      merely *touches* the price (the lab's default, and the optimistic one - see
      ``maker_fill`` in `run`) makes **$1.34** a trade and money in **six of six**
      stretches. Requiring the bar to trade *through* the limit, i.e. actually
      consuming the queue, makes **$1.30** and money in **five of six**: the final
      stretch goes from **+$0.72** a trade to **minus $0.23**. The money is
      essentially unchanged, so this is not a fee artifact - it is one stretch
      flipping sign, which is exactly the kind of "six of six" that a fill
      assumption can buy.
    * **The 1-hour cell is the plateau, and it passes the same four questions.** On
      BTC 1h, 1,500 days, 6x band, 10-bar ATR, 3xATR stop, *through* fill:
      **$11.87** a typical trade over **418 trades (1.5 a week)**, **+496%** over
      the test, **+38.6% a year**, money in **six of six** stretches (+$3.22,
      +$15.48, +$15.31, +$17.20, +$3.05, +$18.77). Its band width is a real
      region: widths 5.0, 5.5, 6.0, 6.5, 7.0 and 8.0 make $4.65, $7.32, $11.87,
      $4.97, $2.73 and $2.86 a trade, and **five of those six pay in all six
      stretches**. Its out-of-sample record is **+0.489R over 242 trades, positive
      in all four** forward slices, with the newest slice still at +0.278R, i.e.
      past half its average edge. And the same settings on ether and solana make
      **$1.35** and **$2.14** a typical trade over the same 1,500 days - thinner,
      but not a different tape.
    * **No higher-frame filter improves the 1-hour cell; two of them damage it.**
      Against the $11.87 base: a daily 50-bar average read "with" makes **$5.90**
      over 182 trades (six of six stretches), its mirror "against" **$3.41** (five
      of six), the daily three-state structure gate "aligned" **$10.36** over 167
      trades but only **four of six** stretches, the same gate at 4-hour resolution
      **$3.09** over 467 (five of six), and the 4-hour "counter" arm **minus
      $0.14**. Every filter that lifts the average breaks the all-six record, so
      the unfiltered rule stays the one to trade and the filters are a way of
      buying a bigger average with a worse record - the same verdict the earlier
      pass reached, now confirmed on the honest fill.
    * **Caveat, unchanged and still the binding one.** The search that produced
      these cells is thousands of measurements wide, so the best of them cannot be
      shown to beat the best of that many by luck (the search test asks for 95%
      confidence and gets about 0%). What the six-of-six record in money, the four
      forward slices and the width region do establish is that the 1-hour money is
      not one era's accident. What they cannot do is rule out that the lab found a
      good setting among many.

    Read together: the cell to trust is **supertrend on 1-hour bars**, not the
    15-minute one. The 15-minute result is a better-looking number produced by a
    quarter-step constant and an optimistic fill, and this lab's report should stop
    leading with it.

    **The exit, measured 2026-12-07 - and the band flip wins twice.** Every cell in
    this family has always exited on the band flip and nothing else, so the exit
    was the one part of the rule still taken from the lead rather than measured.
    The byttrade repo's own supertrend spec ships both alternatives - a 10xATR
    profit target and a 5xATR ratchet - and both are now measured on the identical
    entries, BTC 1h, 1,500 days, 6x band, 10-bar ATR, a 3xATR stop, maker entry /
    taker exit, dollars a typical trade net of fees, funding and spread:

    * **A fixed profit target takes almost all of it.** Banking a trade at a fixed
      multiple of the bar's own ATR makes **$0.04** at 4x, **$0.98** at 6x,
      **$2.72** at 8x, **$2.65** at 10x (the repo's own), **$1.94** at 12x and
      **$2.47** at 16x, against **$11.87** for the rule as it stands. The best
      target keeps a quarter of the money and wins 4 of 6 stretches instead of 6.
      This is the honest shape of a trend-following rule: its profit is a handful
      of very long runs, and a target truncates exactly those. No setting near the
      repo's own rescues it, so the answer is a direction and not a dial.
    * **A trailing ratchet from the best price is worse, and gets worse as it
      tightens.** 1.5xATR makes **minus $0.30**, 2x minus $0.15, 3x minus $0.29,
      4x $0.09, 5x (the repo's own) **$1.18**, 6x $2.09, 8x $5.44, 10x $7.10,
      12x $6.45, 16x $5.88. Every one of them is below riding the flip, and the
      money climbs monotonically as the ratchet is loosened toward "no ratchet"
      - which is what a filter that only ever ends a position earlier must do when
      the position was worth more than the drawdown it avoided.
    * **The ratchet is not useless, only unprofitable.** A 24xATR ratchet fires 11
      times in 2,000 days and takes the rule from 418 trades to 497, catching a
      57% giveback on the 2021 run. That is the trade the owner is being offered:
      the drawdown insurance costs about a fifth of the profit, and no setting
      inside any plausible range pays for itself.

    So the rule to trade is the one this lab already trusted: ride the band until
    it flips. The exit is no longer an assumption copied from a published script -
    it is the winner of a measured comparison against both alternatives the same
    script offered.

    **The adaptive width: measured 2026-12-07, and it is the first filter on this
    family that improves the record instead of trading consistency for a bigger
    average.** Lead (Kelly_Carter12, "VZ SELF-AWARE TREND SYSTEM PRO MAX",
    TradingView BTUXf6xL, queued from the script library the same day): a
    SuperTrend band whose multiplier is adjusted by ADX rather than held fixed.
    ``arm="band"`` is the control for the ratchet; ``adapt`` is the control for
    the width, and it is measured three ways on BTC 1h, 1,500 days, 6x band,
    10-bar ATR, a 3xATR stop, maker entry / taker exit, dollars a typical trade
    net of fees, funding and spread:

    * **the base rule** (fixed 6x) makes **$11.87** over 418 trades, **6 of 6**
      stretches;
    * **``adapt="tight"`` at gain 0.10-0.15** — the band narrows by up to 10-15%
      on quiet tape — makes **$14.86** over 425 trades and **$14.68** over 429,
      both **6 of 6** stretches, and cuts the worst drawdown from 18.5% to
      **13.9%**. That is more money, the same record, and a fifth less pain;
    * **``adapt="wide"``** (the mirror: a wider band on quiet tape) makes
      **$10.79** at gain 0.15 and **$8.34** at 0.50 — worse than the fixed band
      on both readings. The mirror losing is what makes the tight arm a claim
      about the *reading* rather than about trading less.

    Two controls decide whether the gain is the ADX reading at all. A **constant
    band of the same average width** (5.92x) makes **$10.13** and **6 of 6**:
    most of the improvement is simply a slightly narrower band, not the clock.
    The residual — about $4.70 a trade — is what the adaptation itself is worth,
    and it is the number to trust least: the **same width series shifted 2,000
    bars in time** (identical widths, wrong bars) makes **$11.70**, i.e. it
    recovers three-quarters of the gain from widths attached to the wrong tape.
    So the honest reading is that the *level* of the width is what pays and the
    ADX timing adds a modest, not fully separable amount. Recorded with that
    caveat rather than adopted as a mechanism.

    The sweep is a region, not a spike, on the frame that matters: base 6.0 with
    tight gains 0.10 / 0.15 / 0.25 / 0.35 / 0.50 makes $14.86 / $14.68 / $12.35
    / $9.40 / $10.24, every one of them 6 of 6; base 7.0 pays at $5.35 / $7.41
    against the fixed $2.73; and base 5.0's 0.50 arm collapses to $0.82 and 4 of
    6, which is the cliff the adaptive arm is meant to avoid and does at the
    centre. On **15 minutes**, where the fixed band makes $1.29 and 5 of 6, the
    tight arm at 0.15 makes **$1.12** but wins only **4 of 6** and every other
    adaptive arm is below the fixed rule: the mechanism does not rescue the frame
    whose edge lives at one quarter step, and the report should not read it as
    doing so.

    **Across coins, on the window all three share** (the breadth gate clips every
    symbol to the shortest common history, 1-hour bars, the rule's own cost arm),
    the adaptive arm is not a bitcoin-only effect but it is not uniform either.
    Per risk-unit after costs, fixed → adaptive: bitcoin **0.54 → 0.59**, ether
    **0.120 → 0.118** (flat), solana **0.20 → 0.22**. The stretch record moves
    the other way in the right direction — ether **4 → 5** of 6, solana **3 → 5**,
    bitcoin **5 → 5** on this shorter window. Both configs still come back
    `UNPROVEN` from the breadth gate, because neither can be shown to beat the
    best of thousands of measured settings by luck; that verdict is the same for
    the base rule and is the standing caveat on every cell in this family.
    Nothing here is promoted to the live rule on the strength of one frame.
    """
    N = len(bars)
    pos = [0] * N
    if N < n + 2:
        return pos
    # One band implementation, shared with `fam_trend_zones` so the zone lead is
    # graded on exactly the trend this family measures rather than a near copy.
    # `arm="band"` deletes the ratchet, which is this family's own control.
    widths = None
    if str(adapt).lower() != "off":
        widths = _adapt_widths(bars, mult, str(adapt).lower(),
                               float(adapt_gain), float(adapt_line))
    state, _atr = trend_band(bars, mult, n,
                             ratchet=str(arm).lower().startswith("super"),
                             widths=widths)
    # Where in its own range the entry bar closed. Read once per bar so the entry
    # test below is a comparison rather than an inline formula, and flipped for a
    # short so 1.0 always means "the side that opened the trade won the bar".
    loc = None
    if str(entry_loc).lower() != "off":
        loc = [0.5] * N
        for i, b in enumerate(bars):
            rng = (b["h"] - b["l"])
            loc[i] = ((b["c"] - b["l"]) / rng) if rng > 0 else 0.5
    side, held, stand_aside = 0, 0, None
    # The best price since entry, for the optional trailing exit (`trail_atr`>0).
    # Kept beside `side` so a ratchet that fires is reset on the same bar a new
    # position opens, exactly like `extreme` in the channel families.
    extreme = 0.0
    for i in range(1, N):
        direction = state[i]
        if stand_aside is not None:
            if direction != stand_aside:
                stand_aside = None
            else:
                continue                    # stopped out: wait for a fresh flip
        if side == 0:
            # The entry filter, applied to the OPENING bar only. The rule owns the
            # exit, so a filter here selects trades, never cuts one short — the
            # attribution the strength gate above taught us to demand.
            if direction and not _entry_loc_ok(entry_loc, loc, i, direction, loc_q):
                side, held = 0, 0
            else:
                side, held = direction, 0
                extreme = bars[i]["c"]
        else:
            held += 1
            # The trailing exit, when asked for. The band flip is this rule's own
            # exit and stays in place: `trail_atr` can only end a position EARLIER,
            # so the arm being measured is "bank the run as it retraces" against
            # "ride it until the band flips", and the difference is attributable.
            # A long leaves when price closes `trail_atr` ATRs off the highest high
            # since entry; a short mirrors that on the lowest low. The trigger is a
            # close on both sides so a single wick cannot end a trend that the
            # flip test itself would have survived, and a trailed-out position
            # stands aside until the band flips, exactly like the time stop.
            if trail_atr:
                if side > 0:
                    extreme = max(extreme, bars[i]["h"])
                    if bars[i]["c"] < extreme - float(trail_atr) * _atr[i]:
                        stand_aside, side, held = direction, 0, 0
                        pos[i] = 0
                        continue
                else:
                    extreme = min(extreme, bars[i]["l"])
                    if bars[i]["c"] > extreme + float(trail_atr) * _atr[i]:
                        stand_aside, side, held = direction, 0, 0
                        pos[i] = 0
                        continue
            if direction == 0:
                side, held = 0, 0         # the rule's own exit, never filtered
            elif direction != side:
                # The flip bar IS the entry for this rule, so the entry filter has
                # to be applied here as well as below; before this the check only
                # guarded the very first position and every filtered arm measured
                # the base rule back (identical trades, identical dollars).
                if _entry_loc_ok(entry_loc, loc, i, direction, loc_q):
                    side, held = direction, 0
                    extreme = bars[i]["c"]      # a flip opens a NEW position
                else:
                    side, held = 0, 0
            elif max_bars and held >= int(max_bars):
                stand_aside, side = direction, 0
                continue
        pos[i] = side
    # The trend-strength gate (queued lead: huypq6/gtic-bot `adx_dmi.py`, found by
    # the discovery sweep 2026-12-05). Three readings of one control, exactly like
    # the structure gate below: `strong` is the lead's claim (take the band's
    # direction only while ADX says the trend is strong), `weak` is its mirror (the
    # same rule on low-ADX tape), and `off` — the default and every stored row —
    # is the rule exactly as measured before. Without the mirror a positive
    # reading could not be told apart from "traded less often".
    if str(strength).lower() != "off":
        _plus, _minus, adx_series, ready = dmi(bars, int(strength_n))
        pos = _apply_strength(pos, adx_series, ready, float(strength_min),
                              str(strength).lower().startswith("strong"),
                              hold=bool(strength_hold))
    src_ms = int(bars[1]["t"]) - int(bars[0]["t"]) if N > 1 else 0
    # The trading-window filter (queued lead src_tradingview_algopro_v1_strategy_proptraderz,
    # "AlgoPro V1 Strategy | PropTraderz", TradingView 0yGCusUU, queued 2026-12-06
    # from the script library). Its script is a SuperTrend-style band with the
    # ordinary MACD/EMA/HMA/Donchian confirmations bolted on — every one of which
    # this family has already measured and none of which paid — plus one thing no
    # rule in this file has ever had: it only trades inside up to three windows of
    # the day that the trader types ("only the New York open"), and closes anything
    # still open when a window ends. That clock is the lead, so it is the only part
    # measured here, applied to the rule this lab already trusts rather than to a
    # reimplementation of the script's confirmations.
    if str(session).lower() != "off":
        pos = _apply_window(pos, _hour_of_day(bars), str(session).lower(),
                            float(session_from), float(session_to),
                            flat=bool(session_flat))
    # The higher-frame EMA gate (queued lead src_tradingview_khajanchi_smart_ema_trades).
    # Measured before the structure gate because it is a *different* claim about the
    # same tape: not "which way is structure pointing" but "which way is the slower
    # average pointing", and the lead's own default reads that on the 1-hour chart.
    if str(htf_ema).lower() != "off":
        dst_ms = _frame_ms(htf_ema_tf)
        # A filter that cannot be built must not silently become "off": an unbuilt
        # filter returning the unfiltered series would record the base rule under the
        # filtered arm's name. No positions is the honest refusal (same rule as below).
        if not src_ms or dst_ms is None or dst_ms <= src_ms:
            return [0] * N
        htf_e = _resample(bars, dst_ms)
        if len(htf_e) < int(htf_ema_len) + 2:
            return [0] * N
        pos = _apply_htf_ema(pos, _ema_trend_mask(bars, htf_e, int(htf_ema_len)),
                             str(htf_ema).lower(), hold=bool(htf_ema_hold))
    if str(gate).lower() == "off":
        return pos
    dst_ms = _frame_ms(gate_tf)
    if not src_ms or dst_ms is None or dst_ms <= src_ms:
        # A gate that cannot be built must not silently become "off": an unbuilt
        # filter returning the unfiltered series would record the base rule under
        # the filtered arm's name. No positions is the honest refusal.
        return [0] * N
    htf = _resample(bars, dst_ms)
    if len(htf) < 2 * int(gate_pivot) + 3:
        return [0] * N
    return _apply_gate(pos, _structure_mask(bars, htf,
                                            _structure_state(htf, int(gate_pivot))),
                       str(gate).lower())



def fam_ema_channel(bars, length=200, arm="pullback", touch=1, topq=0.0, flips=0,
                    flip_look=20, max_bars=0, **_):
    """Trade the FIRST pullback into a corridor built from EMA(highs) and EMA(lows).

    Lead (The Secret Mindset, "Copy This 2-EMA Scalping Strategy", YouTube
    wqfur7J3Pt8, queued 2026-12-05 from its subtitles). Its setup is unusual among
    moving-average rules, which is why it is worth a family rather than a knob:
    the two lines are EMA(200) of the **highs** and EMA(200) of the **lows**, so
    they are a corridor with real width rather than a crossover that fires on a
    fraction of a tick. The video's rules, in its own order:

    1. the corridor is an area price must *escape*, not a line it may touch — only
       a close outside the whole corridor means "somebody won";
    2. above the corridor hunt longs, below it hunt shorts, inside it there is no
       trade at all;
    3. the entry is the **first pullback** back into the corridor after the escape
       ("first touch is the setup, second touch is a coin flip"), taken on a
       trigger close back in the breakout's direction;
    4. skip a session where the corridor was crossed two or more times in the last
       20 bars ("the market has no owner");
    5. the escape candle must close in the top (bottom) quarter of its own range.

    Two arms, differing in exactly one thing, which is the point:

    * ``arm="escape"`` — the control: enter on the escape bar itself and hold while
      price stays outside. This is every channel rule this file already had, and
      whatever the lead earns above it is what waiting for the pullback is worth.
    * ``arm="pullback"`` (the lead) — the identical corridor, the identical escape
      test, the identical exit; only the entry waits.

    ``touch`` picks which return to take, so claim 3 is measured rather than
    quoted: 1 is the video's own setup, 2 is the return it calls a coin flip. On
    BTC 120m the second return makes $3.52 a trade against the first's $8.51, which
    is the one place this lab agrees with the video.

    ``topq`` and ``flips`` are claims 5 and 4, each measured at 0 (off) beside the
    value the lead names. They gate the SETUP rather than a single bar: a setup is
    live from its escape until price closes back inside, so a refused escape does
    not leave a stale regime behind for the filters to be evaluated against (my
    first two prototypes did, and every filtered cell came back byte-identical to
    the unfiltered one — a filter that can never fire is not a measurement).

    Causality: the corridor on bar i is EMA(highs)/EMA(lows) of bars <= i, an
    escape is decided on bar i's close against bar i's own lines, and a trigger is
    a later close through the arming bar's extreme. `run` fills every decision at
    the next open. Nothing here reads a later bar.
    """
    N = len(bars)
    pos = [0] * N
    length = max(5, int(length))
    if N < length + 5:
        return pos
    up = ema([b["h"] for b in bars], length)
    dn = ema([b["l"] for b in bars], length)

    def state(i):
        c = bars[i]["c"]
        return 1 if c > up[i] else (-1 if c < dn[i] else 0)

    def arm_ok(i: int, cur_st: int, chop: bool) -> bool:
        """May this escape start a tradeable setup? Claims 5 and 4, in one place."""
        if chop:
            return False
        if not topq:
            return True
        rng = bars[i]["h"] - bars[i]["l"]
        if rng <= 0:
            return True
        where = (bars[i]["c"] - bars[i]["l"]) / rng
        return (where >= float(topq)) if cur_st > 0 else ((1.0 - where) >= float(topq))

    side = held = 0
    regime = 0          # +-1 while a corridor escape is live, 0 when there is none
    epi = 0             # returns to the corridor seen inside this setup
    in_epi = False      # currently inside one, so a touch is counted once
    trig = 0            # +-1 once the arming bar has set a trigger price
    trig_px = None
    hist: list[int] = []

    for i in range(1, N):
        prev_st, cur_st = state(i - 1), state(i)
        hist.append(cur_st)
        if len(hist) > int(flip_look):
            hist.pop(0)
        chop = bool(flips) and sum(1 for a, b in zip(hist, hist[1:]) if a * b < 0) \
            >= int(flips)

        # ---- the setup lifecycle: a close back inside ends it, so every escape
        # is judged on its own bar rather than inheriting a stale direction.
        if regime and cur_st == 0:
            regime, epi, in_epi, trig, trig_px = 0, 0, False, 0, None
        elif regime and cur_st == -regime:
            # Price crossed straight through the corridor to the far side without a
            # close inside it: that is a new escape in the new direction, not the
            # tail of the old one. Without this the stale direction would keep
            # taking trades the other way until some bar happened to close inside.
            regime, epi, in_epi, trig, trig_px = \
                (cur_st, 0, False, 0, None) if arm_ok(i, cur_st, chop) \
                else (0, 0, False, 0, None)
        elif regime == 0 and prev_st == 0 and cur_st != 0:
            if arm_ok(i, cur_st, chop):
                regime, epi, in_epi, trig, trig_px = cur_st, 0, False, 0, None

        if side != 0:
            held += 1
            far = dn[i] if side > 0 else up[i]
            if (side > 0 and bars[i]["c"] < far) or (side < 0 and bars[i]["c"] > far) \
                    or (max_bars and held >= int(max_bars)):
                side, held = 0, 0
            pos[i] = side
            continue
        held = 0

        if regime == 0:
            pos[i] = 0
            continue

        if arm == "escape":
            if prev_st == 0 and cur_st == regime:
                side, held = regime, 0
        else:
            near = up[i] if regime > 0 else dn[i]
            touched = (bars[i]["l"] <= near) if regime > 0 else (bars[i]["h"] >= near)
            if cur_st == regime and touched:
                if not in_epi:                  # one more return to the corridor
                    epi += 1
                    in_epi = True
                    if epi == int(touch):
                        trig = regime
                        trig_px = bars[i]["h"] if regime > 0 else bars[i]["l"]
                        if (regime > 0 and bars[i]["c"] > trig_px) or \
                           (regime < 0 and bars[i]["c"] < trig_px):
                            side, held, trig, trig_px = regime, 0, 0, None
            else:
                in_epi = False
            if trig and side == 0:
                if (trig > 0 and bars[i]["c"] > trig_px) or \
                   (trig < 0 and bars[i]["c"] < trig_px):
                    side, held, trig, trig_px = trig, 0, 0, None
                elif cur_st != trig:
                    # price is on the wrong side of the corridor: the setup the
                    # trigger belonged to is gone (a close back inside already
                    # cleared `trig` above, so this is the through-crossing case)
                    trig, trig_px = 0, None
        pos[i] = side
    return pos


def fam_ribbon_retest(bars, look=20, arm="retest", tide="on", wait=15, slope=5,
                      exit_mode="state", max_bars=0, **_):
    """Buy the pullback to a breakout level, only while a ribbon says there is a tide.

    Lead (blitz_algo, "Tidemark | Guppy Ribbon Breakout Retest Strategy",
    TradingView sxiVz08F, queued 2026-12-07 by the discovery sweep). Three ideas
    stacked, and the family is built so each can be charged separately:

    1. **the tide** — twelve exponential averages in two groups (short 3-15, long
       30-60). Rising means the short group sits above the long group *and* the
       long group is itself sloping up; falling is the mirror; anything else is
       "slack" and there are no new setups. This is the same ribbon `fam_gmma`
       reads, and deliberately so: the state is not the claim here, the entry is.
    2. **the tidemark** — a close beyond the prior ``look``-bar extreme, taken
       only in the tide's direction, fixes a *price* that has to prove itself.
    3. **the retest** — within ``wait`` bars price must come back to that level
       AND print a candle that closes back on the breakout side, in the right
       half of its own range. Only then is the trade taken.

    Two controls, each a complete rule on the same tape with the same exit, so a
    positive reading cannot be credited to the wrong part:

    * ``arm="break"`` — enter on the breakout close itself and hold while the
      level holds. This is every channel rule this file already has; whatever the
      retest arm earns above it is what *waiting for the level to be tested* is
      worth, which is the one question the script's own description never asks.
    * ``tide="off"`` — the identical breakout-and-retest with the ribbon deleted.
      Without it the tide could take the credit for a geometry that would have
      paid on its own, and `fam_gmma` already showed the ribbon's state is worth
      little on its own tape.

    ``exit_mode`` is the rule's exit, and the default is ``state``: a position is
    closed by a breakout the other way — which, when the tide is being read, is
    exactly the lead's "if the ribbon groups swap sides, the trade closes", because
    a short breakout cannot arm while the tide is rising. The ATR stop `run` owns
    is the other hazard. That is the lead's structure: its invalidation is a stop
    behind the pullback extreme, not a close through the level.

    ``exit_mode="level"`` is queued beside it, because the choice is not obvious
    and only a measurement settles it: hold while price stays on the breakout side
    of the level and close when it closes back through. It reads well and behaves
    badly, because the entry fills AT the level, so a close-back-through test is a
    stop with zero distance. Measured on BTC 4h it turned 77 trades into a 0% win
    rate and minus 35 cents a trade — a fact about that exit, not about the lead.

    A third reading — hold with no reversal exit at all — is deliberately *not*
    offered. A position series has no exit in that arm, so the run records zero
    completed trades and the cell would look like "the rule never fires" rather
    than "the exit was removed". A knob whose absence cannot be measured through
    this harness is not a knob; it is a misleading row.

    Not measured here, and named rather than implied: the lead's two-stage exit
    (half at 1R, the rest at 3R, then break-even plus a ribbon trail) and its
    ATR-bounded stop (0.8-3 ATR behind the pullback, trades needing more than 3
    ATR skipped). The first needs a partial-exit model `families.run` does not
    have — a position series cannot express "half closed" — and the second is the
    stop `run` already owns, so it is swept on the stop axis rather than rebuilt.
    Crediting either to this family without measuring it is what
    "reject-by-default" exists to stop.

    Causality: every average on bar i uses bars <= i; the breakout level is the
    highest high of bars ``i-look .. i-1``, so the bar being tested is never part
    of its own level; the decision is taken on bar i's close and ``run`` fills it
    at the next open. Nothing here reads a later bar.

    Measured 2026-12-07 on BTC over 2,000 days at Pionex costs, maker entry /
    taker exit, a 3xATR stop, dollars per trade net of fees, funding and spread:

    * **4 hours, the shipped 20-bar level.** The retest arm makes **minus 43 cents**
      over 108 trades and wins 3 of 6 stretches; taking the breakout itself makes
      **+$2.69** over 192 trades and wins 4 of 6. So on this tape the lead's own
      central idea — wait for the level to be *tested* — loses to the plain break
      by more than three dollars a trade. That is the finding, and it is not a
      matter of the ribbon: both arms run with the tide on.
    * **the ribbon is worth something, but the retest still loses.** Deleting the
      tide costs the retest arm from 108 trades to 125 and from minus 43 cents to
      +$1.05; it costs the breakout arm from $2.69 to $1.96. The ribbon is a real
      filter on the breakout (+73 cents) and an *improvement* on the retest in
      dollars per trade while losing money — which is what a filter that mostly
      removes trades looks like when the remainder is still negative.
    * **the level length matters more than the author's 20.** At 4 hours the retest
      arm reads +$2.25 at a 10-bar level, minus 43 cents at 20, and **+$5.71 over
      89 trades with 5 of 6 stretches** at 40. The 40-bar cell is the best number
      this family produced and it is exactly the cell the search went looking for,
      so it is recorded and NOT treated as the rule: a single configuration that
      only pays at a neighbour of the shipped setting is a spike, and the doctrine
      refuses to ship one. Its 89 trades are prose after costs, not a plan.
    * **the patience is not the problem.** Waiting 8 bars reads +$2.65 against
      +$0.43 at 30, so a shorter patience helps on 4 hours; on 1 hour the ordering
      reverses. Neither change turns the retest arm above the breakout arm.
    * **the four-hour frame is the only one that pays.** At 1 hour the retest arm
      is a coin flip (minus 60 cents over 247 trades, 1 of 6 stretches) and at 15
      and 5 minutes every arm loses, which is the same fee wall every fast family
      in this file hits.

    Verdict: measured and rejected as an *improvement*. The breakout it is built on
    already exists here and pays better at both the shipped setting and its
    neighbour; what the lead adds — the retest and the ribbon — does not survive
    being charged for itself. Recorded, not shipped.
    """
    SHORT = (3, 5, 8, 10, 12, 15)
    LONG = (30, 35, 40, 45, 50, 60)
    N = len(bars)
    pos = [0] * N
    look = max(2, int(look))
    sl = max(1, int(slope))
    wait = max(1, int(wait))
    mode = str(exit_mode)
    if mode not in ("state", "level"):
        return pos              # an unbuildable exit must not become a known one
    warm = max(LONG) + sl + 1
    if N < warm + look + 2:
        return pos
    closes = [b["c"] for b in bars]
    s_em = [ema(closes, n) for n in SHORT]
    l_em = [ema(closes, n) for n in LONG]
    # +1 rising tide, -1 falling, 0 slack. Read on closes only.
    tide_state = [0] * N
    for i in range(sl, N):
        sa = sum(e[i] for e in s_em) / len(s_em)
        la = sum(e[i] for e in l_em) / len(l_em)
        la_prev = sum(e[i - sl] for e in l_em) / len(l_em)
        if sa > la and la > la_prev:
            tide_state[i] = 1
        elif sa < la and la < la_prev:
            tide_state[i] = -1
        else:
            tide_state[i] = 0

    cap = max(0, int(max_bars))
    side, held, level = 0, 0, 0.0
    pend_dir, pend_lv, pend_age = 0, 0.0, 0
    for i in range(warm, N):
        b = bars[i]
        h, l, c = b["h"], b["l"], b["c"]
        prev = bars[i - 1]["c"]
        st = tide_state[i]
        use_tide = (tide != "off")

        # The breakout is read on EVERY bar, in or out of a position, because it
        # is also the exit: a breakout the other way is the setup that reverses
        # the trade. Reading it only when flat is what left the ribbon-free arm
        # holding one position for 20 years on the first draft of this family.
        hi = max(x["h"] for x in bars[i - look:i])
        lo = min(x["l"] for x in bars[i - look:i])
        d, lvx = 0, 0.0
        if (not use_tide or st == 1) and prev <= hi < c:
            d, lvx = 1, hi
        elif (not use_tide or st == -1) and prev >= lo > c:
            d, lvx = -1, lo

        if side != 0:
            held += 1
            if mode == "level":
                out = (c < level) if side > 0 else (c > level)
            elif mode == "state":
                # the opposite setup IS the ribbon swap when the tide is read
                # (a short breakout only exists while the tide is falling), and
                # it is the plain reversal when the ribbon is deleted.
                out = bool(d) and d == -side
            else:
                out = False
            if out or (cap and held >= cap):
                side = 0
            pos[i] = side
            continue

        # an armed tidemark waiting for its reclaim candle
        if pend_dir:
            pend_age += 1
            touched = (l <= pend_lv) if pend_dir > 0 else (h >= pend_lv)
            rng = h - l
            where = ((c - l) / rng) if rng > 0 else 0.5
            kept = (c >= pend_lv and where >= 0.5) if pend_dir > 0 else \
                   (c <= pend_lv and (1.0 - where) >= 0.5)
            if touched and kept:
                side, held, level = pend_dir, 0, pend_lv
                pend_dir = 0
                pos[i] = side
                continue
            # cancelled by a close straight through the level, a ribbon SWAP (not
            # slack -- the lead calls slack "no new setups", not a cancellation),
            # or a timeout.
            gone = (c < pend_lv) if pend_dir > 0 else (c > pend_lv)
            swapped = use_tide and st == -pend_dir
            if gone or swapped or pend_age >= wait:
                pend_dir = 0
            pos[i] = 0
            continue

        if not d:
            pos[i] = 0
            continue
        if arm == "break":
            side, held, level = d, 0, lvx
        else:
            pend_dir, pend_lv, pend_age = d, lvx, 0
        pos[i] = side
    return pos


def fam_vwap_range(bars, arm="retest", gate=True, eq=20, mem=100, width=4.0, wait=12,
                   tol=0.25, target_r=1.5, max_bars=48, life=480, **_):
    """Break a volume-weighted range, then buy the retest of the broken edge.

    Lead (Zyroman's "VWAP Range Breakout", demonstrated by PineTrades in video
    4k8u3Nldl24, queued 2026-12-04 from its subtitles). The indicator draws a
    *fixed* range — a volume-weighted centre with a half-width taken from how far
    price typically strays from a rolling VWAP — and holds those two prices still
    until a whole candle clears an edge. The trade is not the break: it is the
    pullback to the broken edge, where the same candle must close back on the
    breakout side and (the lead's own extra filter) above the range's anchored
    VWAP. Stop under the retest low, target at 1.5x that risk.

    Every part of that is a knob, and both controls are complete rules on the
    same tape, because otherwise a positive reading could be credited to the part
    that produced it by accident:

      * ``arm="retest"`` (the lead) vs ``arm="break"`` — the identical band, the
        identical whole-candle clearance, entered on the breaking bar's own close
        instead of waiting for the pullback. This is the one question the video
        never asks: does waiting for the retest add anything to the break?
      * ``gate=True`` vs ``gate=False`` — whether the retest candle also has to
        close beyond the anchored VWAP. The video changes a display setting to
        read this at a glance; here it is a measured filter.

    Causality: the centre is the trailing ``eq``-bar volume-weighted price and
    the half-width is ``width`` x the trailing mean absolute deviation of close
    from that VWAP over ``mem`` bars, both ending on the bar being judged; the
    range-anchored VWAP starts at the bar the range was formed and accumulates
    only closed bars. A decision on bar i fills at bar i+1's open in `run`.

    Exits: the position leaves on a close back through the broken edge (the
    retest failed), at ``target_r`` x the risk taken, or after ``max_bars``. The
    intrabar target and stop are read from the bar's own high/low and booked
    pessimistically as the stop when a bar reaches both, the same convention
    `session_map` uses; `run` still flattens at the next open, so a barrier hit
    inside a bar is realised one bar late — uniformly across arms, never in one
    arm's favour. A band that is never cleared goes stale after ``life`` bars and
    is re-formed, because a level price has left is not a level.
    """
    N = len(bars)
    pos = [0] * N
    eq, mem = max(2, int(eq)), max(10, int(mem))
    if N < max(eq, mem) + 5:
        return pos

    tp = [(b["h"] + b["l"] + b["c"]) / 3.0 for b in bars]
    vol = [max(b.get("v") or 0.0, 0.0) for b in bars]
    # Trailing volume-weighted price over `eq` bars, window ending on bar i.
    vwap = [0.0] * N
    pv = vv = 0.0
    for i in range(N):
        pv += tp[i] * vol[i]
        vv += vol[i]
        if i >= eq:
            pv -= tp[i - eq] * vol[i - eq]
            vv -= vol[i - eq]
        vwap[i] = (pv / vv) if vv > 1e-12 else bars[i]["c"]
    # Trailing mean absolute distance of the close from that VWAP: the lead's
    # "deviation memory", which is what sets the range's width.
    devs = [0.0] * N
    absdev = [abs(bars[i]["c"] - vwap[i]) for i in range(N)]
    s = 0.0
    for i in range(N):
        s += absdev[i]
        if i >= mem:
            s -= absdev[i - mem]
        devs[i] = s / min(i + 1, mem)

    w = float(width)
    want_gate = bool(gate)
    mode = str(arm)
    max_hold = max(1, int(max_bars))
    life_n = max(1, int(life))
    wait_n = max(1, int(wait))
    tol_f = max(0.0, float(tol))
    tgt_r = float(target_r)

    side, held = 0, 0
    ctr = upper = lower = dev = 0.0
    band_i = -1
    av_pv = av_vv = 0.0                 # range-anchored VWAP accumulator
    armed, armed_left, armed_hi, armed_lo, armed_dev = 0, 0, 0.0, 0.0, 0.0
    entry = stop = target = 0.0
    # Has price closed inside the current band since it was drawn? A clearance
    # only counts as a break when it is a transition out of the band.
    inside_seen = False
    # The broken edge the position is judged against, on BOTH arms. Without it the
    # retest arm would carry a structural exit the break arm does not have, and the
    # two would differ in the exit as well as the entry — the comparison the family
    # exists to make would be two rules, not one change.
    exit_lvl = 0.0

    def form(i: int) -> bool:
        """Freeze a range on bar i, guaranteeing bar i itself sits inside it."""
        nonlocal ctr, upper, lower, dev, band_i, av_pv, av_vv
        d = devs[i]
        if d <= 0:
            return False
        ctr = vwap[i]
        half = w * d
        half = max(half, bars[i]["h"] - ctr, ctr - bars[i]["l"])
        if half <= 0:
            return False
        dev, upper, lower, band_i = d, ctr + half, ctr - half, i
        av_pv, av_vv = tp[i] * vol[i], vol[i]
        return True

    def enter(i: int, direction: int, ref_stop: float, level: float) -> None:
        nonlocal side, held, entry, stop, target, exit_lvl
        side, held, entry = direction, 0, bars[i]["c"]
        stop = ref_stop
        exit_lvl = level
        risk = (entry - stop) * direction
        target = (entry + direction * tgt_r * risk) if (tgt_r > 0 and risk > 0) else 0.0

    for i in range(N):
        b = bars[i]
        c = b["c"]
        if band_i >= 0:
            av_pv += tp[i] * vol[i]
            av_vv += vol[i]

        if side != 0:
            held += 1
            if side > 0:
                hit_s, hit_t = b["l"] <= stop, (target > 0 and b["h"] >= target)
                failed = c < exit_lvl
            else:
                hit_s, hit_t = b["h"] >= stop, (target > 0 and b["l"] <= target)
                failed = c > exit_lvl
            # both barriers inside one bar: the bar does not say which came
            # first, so the stop is booked (reject-by-default). A close back
            # through the broken edge is the retest failing, and it is applied to
            # both arms so the entry is the only difference between them.
            if hit_s or hit_t or failed or held >= max_hold:
                side = 0
            pos[i] = side
            continue

        if armed != 0:
            armed_left -= 1
            if armed_left < 0:
                armed = 0
            else:
                lvl, tol_px = (armed_hi if armed > 0 else armed_lo), tol_f * armed_dev
                avwap = (av_pv / av_vv) if av_vv > 1e-12 else c
                # "Comes into the area" is a reach, not an exact touch: the wick
                # must get within `tol` of the broken edge, and the close must come
                # back on the breakout side. A first version required the low to
                # land *inside* a narrow two-sided zone, which rejected every
                # retest that dipped a little past the level — the exact case the
                # lead's "small margin above or below your line" describes — and
                # the arm never fired on any of the 36 settings measured that way.
                # How far past the level the wick went is not filtered: the stop
                # sits at that low, so a deep undercut costs real money on the row.
                if armed > 0:
                    near = b["l"] <= lvl + tol_px
                    back = c > lvl
                    ok_gate = (c > avwap) if want_gate else True
                    if near and back and ok_gate:
                        enter(i, 1, b["l"], lvl)
                        armed = 0
                else:
                    near = b["h"] >= lvl - tol_px
                    back = c < lvl
                    ok_gate = (c < avwap) if want_gate else True
                    if near and back and ok_gate:
                        enter(i, -1, b["h"], lvl)
                        armed = 0
            if side != 0:
                pos[i] = side
                continue

        if band_i < 0:
            form(i)
            pos[i] = 0
            continue

        if i - band_i > life_n:
            form(i)                       # stale: a level price left is not a level
            pos[i] = 0
            continue

        # A whole candle clears an edge — the lead's confirmation rule, and the
        # reason the band can be held still: a wick through it is not a break.
        # A break also has to follow a close back INSIDE the band. Without that
        # latch a tape that keeps running away re-clears the freshly drawn band on
        # every bar — the new band is drawn around the break bar, so the very next
        # bar is outside it by construction — and the break arm re-entered six
        # times in a row on a single 15-minute move, paying an entry fee each time
        # for no new information. The indicator draws one circle per boundary.
        broke, lvl, ref = 0, 0.0, 0.0
        if inside_seen and b["l"] > upper:
            broke, lvl, ref = 1, upper, b["l"]
        elif inside_seen and b["h"] < lower:
            broke, lvl, ref = -1, lower, b["h"]
        if broke == 0:
            if lower <= c <= upper:
                inside_seen = True
            pos[i] = 0
            continue

        old_dev = dev
        inside_seen = False
        form(i)                           # the indicator draws a new range here
        if mode == "break":
            enter(i, broke, ref, lvl)
        else:
            armed, armed_left, armed_dev = broke, wait_n, old_dev
            if broke > 0:
                armed_hi, armed_lo = lvl, 0.0
            else:
                armed_hi, armed_lo = 0.0, lvl
        pos[i] = side
    return pos


def fam_wyckoff_break(bars, pivot=5, look=30, ar_atr=2.0, arm="wyckoff", max_bars=12,
                      range_life=120, **_):
    """Sell the breakdown of a *Wyckoff distribution range* after a failed upthrust.

    Lead (kingshukghosh71, "Wyckoff Distribution Schematic", TradingView OTLOriik,
    queued 2026-12-04 from the script library). Its own description is a finite
    state machine walked event by event: PSY -> BC -> AR -> ST -> range building
    -> UTAD -> Test -> LPSY -> SOW -> Phase E breakdown, with every event declared
    only once the swing that forms it is confirmed. Stripped to what a position
    series can carry on a scalp cadence, the two events that are actually a
    mechanism — and that no other family here uses — are:

      * **the range.** A buying climax (``BC``) is a confirmed swing high that is
        the highest high of the ``look`` bars before it; the automatic reaction
        (``AR``) is the first confirmed swing low at least ``ar_atr`` ATR below it.
        Those two prices are the range the whole schematic is drawn around. Every
        other family in this file trades a *single* level — a band, a swing, a
        shelf. This one needs both boundaries before it has a rule at all.
      * **the failed upthrust.** ``UTAD`` is a bar that pokes above the range top
        and closes back inside it: the last attempt to mark the range up. The
        lead's claim is that a breakdown below the range is only the markdown if
        that upthrust has already failed.

    ``arm`` is therefore the entire test, and each setting is a complete rule:

      * ``wyckoff`` (the lead) — the range, the upthrust required, then a close
        below the range low;
      * ``breakdown`` (the control) — the identical range, the identical
        breakdown close, entered whether or not an upthrust happened. Without this
        arm the family would only answer "does selling a range break pay", which
        `range_fade` and `swing_structure` already answer, and the upthrust would
        be an unmeasured filter bolted onto a rule.

    Causality: a swing at bar j is confirmed at ``j + pivot`` and used from there;
    the range is defined only by swings confirmed after the climax; the breakdown
    is a *fresh* close through the range low (the previous close still inside), so
    a tape that sits below the level does not re-enter every bar. The decision is
    taken on a close and `run` fills it at the next open. ``range_life`` bars after
    the climax the range is stale and the state machine resets — a range price has
    long left is not a level.

    Exit is a close back inside the range (the breakdown failed) or ``max_bars`` as
    a time stop; the catastrophe stop belongs to `run`.

    Measured on BTC at Pionex costs before it was written here, then recorded
    through `research.run_one` on 2026-12-04 (2,000 days, both arms, five frames):
    nowhere does it reach the scalp bar. Re-run any stored row with its own
    timeframe/params, e.g. 15m `arm="wyckoff"`/`stop=5`, which is the cell quoted
    in the report.
    """
    N = len(bars)
    pos = [0] * N
    if N < max(int(look), int(pivot)) + 3:
        return pos
    atr = alpha._atr(bars, 14)
    stage = 0                   # 0 idle, 1 climax seen, 2 range defined
    bc_hi, bc_bar = 0.0, -1
    ar_lo = 0.0
    utad = False
    side, held = 0, 0
    last_hi = last_lo = None
    for i in range(N):
        j = i - pivot
        hi_conf = lo_conf = False
        if j >= pivot:
            left, right = bars[j - pivot:j], bars[j + 1:j + pivot + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi, hi_conf = bars[j]["h"], True
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo, lo_conf = bars[j]["l"], True
        b = bars[i]
        c = b["c"]
        a = atr[i]
        if a <= 0:
            pos[i] = side
            continue
        if side != 0:
            held += 1
            back_inside = c > ar_lo
            if back_inside or held >= int(max_bars):
                side = 0
                stage = 0           # the range was used up; wait for a new climax
            pos[i] = side
            continue
        if stage == 0:
            if hi_conf and j >= int(look) and \
                    bars[j]["h"] >= max(x["h"] for x in bars[j - int(look):j]):
                stage, bc_hi, bc_bar, utad = 1, bars[j]["h"], j, False
            pos[i] = 0
            continue
        if stage == 1:
            # the climax is invalidated if price closes above it, or goes stale
            if c > bc_hi or (i - bc_bar) > int(range_life):
                stage = 0
            elif lo_conf and last_lo is not None and j > bc_bar \
                    and last_lo <= bc_hi - float(ar_atr) * a:
                stage, ar_lo, utad = 2, last_lo, False
            pos[i] = 0
            continue
        # --- stage 2: a range exists -------------------------------------------
        if c > bc_hi or (i - bc_bar) > int(range_life):
            stage = 0               # resolved upward, or stale: no rule left
            pos[i] = 0
            continue
        if b["h"] > bc_hi and c < bc_hi:
            utad = True             # the failed upthrust
        prev_c = bars[i - 1]["c"] if i else c
        fresh_break = prev_c >= ar_lo and c < ar_lo
        if fresh_break and (arm != "wyckoff" or utad):
            side, held = -1, 0
            pos[i] = side
            continue
        pos[i] = 0
    return pos


def fam_holdout_channel(bars, fit=100, test=30, width=2.0, arm="break",
                        slope=True, r2_min=0.0, r2_max=1.0, max_bars=24, **_):
    """Trade a channel fitted on past bars and projected, untested, onto the next ones.

    Lead (itamardrori_, "Tested Regression Channel [ITA]", TradingView PCaVNM6q,
    queued 2026-12-04 from the script library). Every band family in this file
    re-fits itself on the bar it acts on, so its edge can only ever be one bar
    wide. This one freezes a least-squares line on the last ``fit`` bars, projects
    it forward through ``test`` bars that were deliberately left out of the fit,
    and puts the edges at ``width`` standard deviations of the fit's own residuals.
    The mechanism being measured is therefore *how far price can be trusted to
    revert to a trend it has already left* — measured on bars the line never saw,
    which is the only arm where that question has an answer.

    The lead's published finding is deliberately kept as the family's own knob
    rather than a footnote: on 40 US stocks it reported that *cleaner* fits held
    price the LEAST (inside at the end in 35% of tests when the fit explained 0.6
    or more of the range, 54% below 0.3). ``r2_min``/``r2_max`` gate on the fit's
    own explanatory power, so that claim is a measured cell here rather than a
    sentence taken from a talk.

    ``slope=False`` is the control the whole family exists to have: the identical
    width, the identical hold-out windows, and the line held FLAT at the fit mean.
    The one thing that differs is whether the straight line leans. Without it a
    positive reading could be credited to the slope when a static band would have
    produced it.

    ``arm`` is the direction, and both sides are stated because a frozen band can
    be read two ways: ``break`` takes the close through an edge (the channel is
    holding a trend and the edge is the last cheap entry), ``fade`` takes an edge
    touch that closed back inside (the edge is a wall). Each is a complete rule on
    the same level, so the two are a matched pair rather than a parameter.

    Causality: the fit for the window starting at bar ``s`` uses only closes up to
    ``s-1``, the projections are arithmetic on that fit, and a decision on bar i
    fills at bar i+1's open in `run`. Nothing here reads a later bar.
    """
    N = len(bars)
    c = [b["c"] for b in bars]
    pos = [0] * N
    fit = max(8, int(fit))
    test = max(1, int(test))
    if N < fit + test + 2:
        return pos

    width = float(width)
    lo_r2, hi_r2 = float(r2_min), float(r2_max)
    want_slope = bool(slope)

    # One fit per hold-out window, projected through bars it never saw. Stored
    # per bar so the position loop below is a plain scan and the arithmetic
    # cannot depend on where the loop happens to be.
    mid = [None] * N
    upper = [None] * N
    lower = [None] * N
    keep = [False] * N
    start = fit
    # The last window is allowed to be partial. Requiring a full `test` bars of
    # room dropped the newest bars from the channel entirely, which is exactly
    # where a live signal comes from: on a 206-bar tape the last 16 bars carried
    # no fit at all and the rule could never have fired near the right edge. A
    # partial window is still causal — its fit ends before the window opens.
    while start < N:
        win = c[start - fit:start]
        n = len(win)
        xbar = (n - 1) / 2.0
        ybar = sum(win) / n
        sxx = sum((k - xbar) ** 2 for k in range(n))
        sxy = sum((k - xbar) * (win[k] - ybar) for k in range(n))
        b = (sxy / sxx) if (want_slope and sxx > 0) else 0.0
        a = ybar - b * xbar
        resid = [win[k] - (a + b * k) for k in range(n)]
        sd = math.sqrt(sum(r * r for r in resid) / n)
        sst = sum((v - ybar) ** 2 for v in win)
        sse = sum(r * r for r in resid)
        r2 = (1.0 - sse / sst) if sst > 0 else 0.0
        ok = (r2 >= lo_r2) and (r2 <= hi_r2)
        for j in range(start, min(N, start + test)):
            line = a + b * (j - (start - fit))
            mid[j] = line
            upper[j] = line + width * sd
            lower[j] = line - width * sd
            keep[j] = ok
        start += test

    mode = str(arm)
    side, held = 0, 0
    for i in range(2, N):
        if mid[i] is None or mid[i - 1] is None or not keep[i]:
            # No fit on this bar (warm-up or a gate on the fit's quality): a held
            # position is still managed by the time stop, never abandoned in limbo.
            if side:
                held += 1
                if held >= int(max_bars):
                    side = 0
            pos[i] = side
            continue
        prev, cur = c[i - 1], c[i]
        hi, lo, line = upper[i], lower[i], mid[i]

        if side != 0:
            held += 1
            if mode == "fade":
                done = (cur >= line) if side > 0 else (cur <= line)
            else:
                # A break arm leaves when the close crosses back through the line
                # it broke — the same level, read as failed.
                done = (prev >= line > cur) if side > 0 else (prev <= line < cur)
            if done or held >= int(max_bars):
                side = 0
            pos[i] = side
            continue

        if mode == "fade":
            # An edge touched and rejected: the wick went past, the body did not.
            if bars[i]["h"] >= hi and cur < hi and cur > line:
                side, held = -1, 0
            elif bars[i]["l"] <= lo and cur > lo and cur < line:
                side, held = 1, 0
        else:
            # A close through an edge, the previous close still inside it.
            if prev <= hi < cur:
                side, held = 1, 0
            elif prev >= lo > cur:
                side, held = -1, 0
        pos[i] = side
    return pos


def fam_pivot_break(bars, fast=21, slow=50, r1=0.382, arm="both", max_bars=0, **_):
    """Buy a Fibonacci-pivot breakout, but only while a faster trend agrees.

    Lead (jayneshkasliwal1, "EMA Crossover + Fibonacci Pivot Breakout [Intraday]",
    TradingView bssdHj7j, queued 2026-12-04 from the script library; its front
    page was renamed to "Crude Oil Breakout Trend Rider" in the same session). The
    author states the mechanism exactly: "a crossover on its own fires many times
    in a sideways market. Here, a crossover only becomes a trade once price has
    actually broken out of the day's pivot range." Daily Fibonacci pivots come
    from the previous day's high/low/close — P = (H+L+C)/3 and
    R1/S1 = P +/- 0.382 x (H-L) — and the trade is the first close through R1
    after a fast EMA has crossed above a slow one. One trade per crossover, and
    the position is always flat by the end of the session.

    The lead's whole claim is that the two conditions together beat either alone,
    so both halves are complete rules on the identical tape:

      * ``arm="both"``   — the lead: pivot breakout, allowed only while the fast
        EMA is above the slow one (below it for shorts), one trade per crossover;
      * ``arm="pivot"``  — the identical breakout and exits with the EMA
        requirement deleted; the level re-arms when price closes back inside it,
        so this is the "price action alone" reading of the same event;
      * ``arm="ema"``    — the crossover alone, long while fast > slow. Without it
        a positive reading could be credited to the pivot level when a plain
        moving-average state would have produced it.

    Adaptation to a 24/7 perpetual: the lead's "session" is the UTC day used to
    build the pivots. A position is closed on the last bar of its day, so the
    rule never carries risk through the level roll. That decision is taken on
    that bar's close and fills at the next open — the first bar of the new day —
    because every family here is a target-position series filled at the next
    open by `run`. The one-bar overrun is identical on all three arms.

    Causality: a day's pivots are banked only when the first bar of the NEXT day
    opens, so a bar can never see its own session's high or low. The EMAs are
    recursive from bar 0. A decision on bar i fills at bar i+1's open in `run`.
    """
    N = len(bars)
    pos = [0] * N
    fast, slow = max(2, int(fast)), max(3, int(slow))
    if slow <= fast or N < slow + 3:
        return pos
    mode = str(arm).lower()
    mult = float(r1)
    cap = max(0, int(max_bars))
    closes = [b["c"] for b in bars]
    ef, es = ema(closes, fast), ema(closes, slow)
    days = [int(b["t"]) // 86_400_000 for b in bars]
    last_of_day = [(i + 1 >= N) or (days[i + 1] != days[i]) for i in range(N)]

    r_up = r_dn = None          # levels of the live day; None until a day completes
    d_h = d_l = d_c = 0.0
    cur_day = days[0] if N else 0
    if N:
        d_h, d_l, d_c = bars[0]["h"], bars[0]["l"], bars[0]["c"]
    armed, traded, side, held = 0, 0, 0, 0
    for i in range(N):
        b = bars[i]
        if i > 0 and days[i] != cur_day:
            # Bank the session that just closed: its high/low/close are final at
            # this point, so the new day's pivots cannot leak the new day's own
            # range into the level it is judged against. The levels are known
            # before this bar trades, so the bar itself is evaluated below —
            # otherwise the first bar of every session could never be the
            # breakout, and on a 96-bar day that is a quarter-hour of tape the
            # rule silently refused.
            p = (d_h + d_l + d_c) / 3.0
            span = d_h - d_l
            r_up, r_dn = p + mult * span, p - mult * span
            cur_day = days[i]
            d_h, d_l, d_c = b["h"], b["l"], b["c"]
            armed, traded, side, held = 0, 0, 0, 0
        else:
            d_h, d_l, d_c = max(d_h, b["h"]), min(d_l, b["l"]), b["c"]
        c = b["c"]
        up, dn = ef[i], es[i]

        if mode == "ema":
            # The crossover alone. Always in the market, one side per EMA state.
            side = 1 if up > dn else -1
            pos[i] = 0 if last_of_day[i] else side
            continue

        crossed_up = i > 0 and ef[i - 1] <= es[i - 1] and up > dn
        crossed_dn = i > 0 and ef[i - 1] >= es[i - 1] and up < dn
        if crossed_up:
            armed, traded = 1, 0
        elif crossed_dn:
            armed, traded = -1, 0
        if up <= dn and armed > 0:
            armed = 0               # the crossover state ended without a trigger
        if up >= dn and armed < 0:
            armed = 0

        if r_up is None:
            pos[i] = 0
            continue

        allow_long = (mode != "both") or (armed > 0 and up > dn)
        allow_short = (mode != "both") or (armed < 0 and up < dn)

        if side != 0:
            held += 1
            if cap and held >= cap:
                side = 0
            pos[i] = 0 if last_of_day[i] else side
            continue

        if traded and mode != "both":
            # The level rule re-arms only once price has closed back inside the
            # range. The lead's own arm does not: one trade per crossover.
            if (traded > 0 and c < r_up) or (traded < 0 and c > r_dn):
                traded = 0
        if not traded:
            if allow_long and c > r_up:
                side, held, traded = 1, 0, 1
            elif allow_short and c < r_dn:
                side, held, traded = -1, 0, -1
        pos[i] = 0 if last_of_day[i] else side
    return pos


def fam_sr_break(bars, pivot=5, body=0.42, atr_mult=0.0, vol_mult=0.0, arm="break",
                 max_bars=48, retest_bars=6, **_):
    """Break a confirmed swing level only with a *body*, then flip the level.

    Lead (win1081402, "SR Breakout & Imbalance Pro [W.AIgo]", TradingView
    HKV2Go6X, queued 2026-12-04 from the script library). Its own description
    names four gates on a breakout, and two of them are things no family in this
    file measures:

      * **the body break ratio** — the script requires the part of the candle
        body that closes outside a zone, divided by the body, to exceed a floor
        (0.42 on its 15-minute tier). A long wick that closes back inside the
        zone is therefore *not* a break, and this lab has never once tested that
        distinction: every level family here fires on any close beyond a level.
      * **the one-shot flip** — a qualifying break turns resistance into support.
        The level does not disappear; it becomes the trade's invalidation, and a
        close back through it kills the position instead of waiting for a stop.

    `body` is the entire test, so `body=0` is the control arm: the identical
    levels, the identical exits, and a plain close through the level with the
    anti-wick requirement deleted. Without it a positive reading could be
    credited to the gate when a bare level break would have produced it.

    `arm` states which side of the flip is traded, and both are complete rules
    because the script offers both readings:

      * ``break`` — take the qualifying break's own close (the momentum read);
      * ``retest`` — the break only *arms* a trade; the entry waits for price to
        return to the flipped level and close back on the breakout side within
        ``retest_bars`` bars (the pullback read).

    `atr_mult` and `vol_mult` are the script's other two gates, left at 0 (off)
    by default and swept as their own cells: the true range of the breaking bar
    must exceed `atr_mult` times the 14-bar average, and its volume must exceed
    `vol_mult` times a 20-bar average. They are measured separately so the body
    gate is not credited with what a volatility or volume filter did.

    Causality: a swing at bar j is confirmed at ``j + pivot`` and used from
    there; the volume average's window ends on the breaking bar; the decision is
    taken on a close and `run` fills it at the next open. Nothing reads a later
    bar.

    Measured on BTC at Pionex costs before it was written here, then recorded
    through `research.run_one` on 2026-12-04 (2,000 days, both arms, the gate on
    and off, four frames). The gate is worth real money on the one hour and the
    retest never is: 1 hour, 48-bar time stop, $1.4 a trade lost and 1,271 trades
    with the gate off (-1.7% over the whole test), +$0.58 a trade on 838 trades
    with the gate on (+48.3%); the retest arm of that identical rule makes -4.2%.
    Nothing reaches the owner's bar, because the cells that are most consistent
    are far too slow: 4 hours with the gate off makes $1.43 a trade on 426 trades
    (about one and a half a week) winning 5 of 6 stretches, which is 9% a year,
    and the gate costs it a stretch rather than adding one.
    """
    N = len(bars)
    pos = [0] * N
    pv = max(1, int(pivot))
    if N < pv * 2 + 3:
        return pos
    atr = alpha._atr(bars, 14)
    vs = sma([b.get("v") or 0.0 for b in bars], 20)
    cap = max(0, int(max_bars))
    last_hi = last_lo = None
    side, held, level = 0, 0, 0.0
    pend_dir, pend_lv, pend_age = 0, 0.0, 0

    for i in range(N):
        j = i - pv
        if j >= pv:
            left, right = bars[j - pv:j], bars[j + 1:j + pv + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi = bars[j]["h"]
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo = bars[j]["l"]

        b = bars[i]
        o, h, l, c = b["o"], b["h"], b["l"], b["c"]
        prev = bars[i - 1]["c"] if i else c
        a = atr[i]
        if a <= 0:
            pos[i] = side
            continue

        if side != 0:
            held += 1
            # the flipped level is the invalidation, not a stop: a close back
            # through the level the break converted is the break failing
            failed = (c < level) if side > 0 else (c > level)
            if failed or (cap and held >= cap):
                side = 0
            pos[i] = side
            continue

        # a break that armed a retest but has not been given one yet
        if pend_dir:
            pend_age += 1
            touched = l <= pend_lv <= h
            kept = (c >= pend_lv) if pend_dir > 0 else (c <= pend_lv)
            if touched and kept:
                side, held, level = pend_dir, 0, pend_lv
                pend_dir = 0
                pos[i] = side
                continue
            gone = (c < pend_lv) if pend_dir > 0 else (c > pend_lv)
            if gone or pend_age >= int(retest_bars):
                pend_dir = 0
            pos[i] = 0
            continue

        d, lvx = 0, 0.0
        if last_hi is not None and prev <= last_hi < c:
            d, lvx = 1, last_hi
        elif last_lo is not None and prev >= last_lo > c:
            d, lvx = -1, last_lo
        if not d:
            pos[i] = 0
            continue

        # gate 1 — body break ratio: how much of this candle's body closed
        # beyond the level. A doji has no body to measure, so it scores 0 and is
        # refused by any gated arm rather than being handed a free pass.
        rng = (c - o) if d > 0 else (o - c)
        out = (c - lvx) if d > 0 else (lvx - c)
        frac = (out / rng) if rng > 1e-12 else 0.0
        if body > 0 and frac < float(body):
            pos[i] = 0
            continue
        # gate 2 — true-range expansion against the trailing average
        tr = max(h - l, abs(h - prev), abs(l - prev))
        if atr_mult > 0 and tr < float(atr_mult) * a:
            pos[i] = 0
            continue
        # gate 3 — relative volume
        if vol_mult > 0 and (b.get("v") or 0.0) < float(vol_mult) * vs[i]:
            pos[i] = 0
            continue

        if str(arm).lower() == "retest":
            pend_dir, pend_lv, pend_age = d, lvx, 0
            pos[i] = 0
        else:
            side, held, level = d, 0, lvx
            pos[i] = side
    return pos


def fam_fvg(bars, arm="fill", min_atr=0.5, wait=24, max_bars=48, pivot=5,
            entry="edge", align="off", ema_n=20, slow_n=50, **_):
    """Trade the *empty* zone a fast move leaves behind, not the move itself.

    Lead (two queued TradingView scripts, 2026-12-05: "Order Block Intelligence",
    egFOVCVL, and "Price Action SMC Flow Ultimate BORSA 321", 8WUfQ1Ch). Both are
    built on the same object and neither is about a level: when price travels far
    enough, fast enough, the candles leave a **hole** — a price range that no
    trade occurred in, because bar one's high sits below bar three's low. The
    scripts call it an imbalance or a fair value gap and the claim is always the
    same two-part one: the hole is unfinished business, price comes back to it,
    and the hole then acts as support (for a gap left going up) or resistance
    (going down).

    Every family in this file trades a *level*: a swing, a band, a channel, a
    shelf, a previous candle's range. None of them can express a hole, because a
    hole is not a price anyone traded at — it is the absence of trading. That is
    why this is a new family and not a parameter on `order_block`: the order block
    is the last opposite candle *before* the move (a range that was traded
    through), the gap is the range between the candles *after* it (a range that
    was skipped). They are different objects and a rule cannot be both.

    So the family carries the two readings of that object as complete rules, and
    the control is the one the scripts never test:

      * ``arm="fill"`` (the lead) — the gap *arms* a trade. Nothing is entered
        until price trades back into the hole and closes back out of it on the
        side the move came from (the level held). A gap price never returns to is
        never traded, and that is counted as a signal, not an error.
      * ``arm="displacement"`` (the control) — the identical gap, the identical
        zone, the identical exits, entered on the bar the gap formed. This is
        "follow the impulse": if the fill arm cannot beat it, then waiting for the
        retrace added nothing and the whole SMC story is decoration on momentum.
        Without this arm a positive reading could be credited to the imbalance
        when a jump in price would have produced it.

    `min_atr` is the one size gate and it is the honest part of the claim: a gap
    a tick wide is noise, not an imbalance. The zone must be at least `min_atr`
    times the bar's average true range to arm anything. `min_atr=0` is the
    ungated control and is measured as its own cell.

    Causality: a gap is detected from bars i-2, i-1 and i and is therefore
    readable at bar i's close; the level held is decided on a close; `run` fills
    the decision at the next open. A gap that is closed through before it is
    filled is dead rather than pending, and one that is never revisited expires
    after `wait` bars. `max_bars` is the time stop from entry; the catastrophe
    stop belongs to `run`.

    **The 2026-12-07 lead added two knobs, and both are the script's own ideas**
    ("Fair Value Gap (FVG) - Filtered & Clean", Aleksin_Aleksandar, kCslacLV):

    * ``entry`` — ``"edge"`` is the rule as it was measured: the trade arms when
      price reaches the far edge of the hole. ``"mid"`` is the script's
      *consequent encroachment* line, the 50% of the zone, and it is a different
      rule rather than a tolerance: the fill is a better price by half the hole
      and the stop is half a hole further away, so both the reward and the risk
      move. The script draws the line and never says which side of it to enter on,
      so both readings are measured.
    * ``align`` — the script's EMA 20 / EMA 50 trend filter, read on the trading
      frame and joined at the bar that makes the decision (never later). ``off``
      is the control; ``on`` permits a long only while the fast average is above
      the slow one, and refuses a flat pair outright. Measured on and off so a
      reading can be attributed to the filter rather than to trading less often —
      the rule every other filter in this file is judged by.

    **Measured 2026-12-07: neither of the lead's two readings pays, and the one it
    does not mention is the only one that made money.** BTC, 2,000 days, Pionex
    costs (fees, funding, spread), dollars a typical trade net:

    * its **50% midline** entry is worse than the far edge at every setting: on a
      4h chart $0.92 at the edge against minus $0.03 at the midline with a 2xATR
      stop, $0.69 against $0.03 at 3x, and on the retrace arm minus $1.45 over 143
      trades. It fills deeper, which is a better price but a wider risk, and on
      this tape the wider risk costs more than the better price pays.
    * its **EMA20/50 filter** changes almost nothing: $1.02 against $0.92 on 4h
      with a 2x stop (234 trades against 252), $0.67 against $0.69 at 3x, and on the
      retrace arm it is worse ($2.12 against $3.16). A filter that removes 7% of
      the trades and 2% of the money is decoration, not a condition.
    * what the script never tests is the impulse itself: entering on the bar the
      hole appears, with the same exits, makes **$3.16 a trade over 328 trades
      (1.1 a week) and won money in all six stretches on the primary cut, 5 of 6
      when the boundaries are re-cut** — although at 13.8% a year it is too slow
      for the owner's bar. So the hole is a real object on this tape, and the part
      of the story that pays is the move that leaves it, not the trip back to it.
    """
    N = len(bars)
    pos = [0] * N
    if N < 4:
        return pos
    atr = alpha._atr(bars, 14)
    gate = max(0.0, float(min_atr))
    wait_n = max(1, int(wait))
    cap = max(0, int(max_bars))
    mode = str(arm).lower()
    # The 2026-12-07 lead's two own readings: where inside the hole the entry
    # sits (its 50% "consequent encroachment" midline instead of the far edge),
    # and whether the trade is only permitted while two EMAs on the trading frame
    # agree with it. Both are optional and both default to the rule as it was
    # measured, so every stored row keeps its meaning.
    fill_at = str(entry).lower()
    use_mid = fill_at.startswith("mid")
    if use_mid and mode.startswith("displacement"):
        # The impulse arm enters on the bar the hole appeared, so there is no
        # "where inside the zone" to choose: `entry` is not a knob of that rule.
        # Refused rather than ignored, because ignoring it would record the same
        # trades twice under two names and the second name would read as new
        # evidence. Same convention as a gate that cannot be built.
        return pos
    permits = str(align).lower()
    fast_e = slow_e = None
    if permits not in ("off", ""):
        closes = [b["c"] for b in bars]
        fast_e = ema(closes, int(ema_n))
        slow_e = ema(closes, int(slow_n))

    def aligned(d, i):
        """The lead's EMA20/50 filter, read on the bar that makes the decision."""
        if fast_e is None or slow_e is None or i >= len(fast_e):
            return True
        spread = fast_e[i] - slow_e[i]
        if abs(spread) <= 0.0:
            return False            # no separation: the script draws nothing
        return (spread > 0) if d > 0 else (spread < 0)

    side, held, stop_at = 0, 0, 0.0
    # An armed gap: direction, the two edges of the hole, and its age.
    armed, armed_left, zlo, zhi = 0, 0, 0.0, 0.0

    for i in range(N):
        b = bars[i]
        c = b["c"]

        if side != 0:
            held += 1
            # The gap failing is the invalidation: a close back through the side
            # the trade is defending means the hole was not support after all.
            failed = (c < stop_at) if side > 0 else (c > stop_at)
            if failed or (cap and held >= cap):
                side = 0
            pos[i] = side
            continue

        # ---- an armed gap waiting for price to come back to it
        if armed:
            armed_left -= 1
            # The zone must still be reachable: a close through the far edge is
            # the move continuing without us, and the setup dies with it.
            dead = (c < zlo) if armed > 0 else (c > zhi)
            kept = (c >= zlo) if armed > 0 else (c <= zhi)
            if use_mid:
                # The lead's 50% line: the trade is armed by price reaching the
                # middle of the hole, not its far edge. A deeper fill is a better
                # price and a wider risk, so this is a different rule, not a
                # rounding of the same one.
                mid = (zlo + zhi) / 2.0
                reached = b["l"] <= mid if armed > 0 else b["h"] >= mid
            else:
                reached = b["l"] <= zhi and b["h"] >= zlo
            if reached and kept and aligned(armed, i):
                side, held = armed, 0
                # Invalidation is the far edge of the hole, the price at which the
                # gap stops being a level and becomes a memory.
                stop_at = zlo if armed > 0 else zhi
                armed = 0
                pos[i] = side
                continue
            if dead or armed_left <= 0:
                armed = 0
            pos[i] = 0
            continue

        # ---- detect a hole left by bars i-2 .. i
        if i < 2:
            pos[i] = 0
            continue
        a = atr[i]
        if a <= 0:
            pos[i] = 0
            continue
        b0, b2 = bars[i - 2], bars[i]
        d, g_lo, g_hi = 0, 0.0, 0.0
        if b2["l"] > b0["h"]:                 # travelled up, leaving a hole below
            d, g_lo, g_hi = 1, b0["h"], b2["l"]
        elif b2["h"] < b0["l"]:               # travelled down, leaving a hole above
            d, g_lo, g_hi = -1, b2["h"], b0["l"]
        if not d:
            pos[i] = 0
            continue
        if gate and (g_hi - g_lo) < gate * a:
            pos[i] = 0
            continue

        if mode.startswith("displacement"):
            # The control: take the impulse at the bar the hole appeared, defending
            # the same far edge the fill arm would have defended.
            if not aligned(d, i):
                pos[i] = 0
                continue
            side, held = d, 0
            stop_at = g_lo if d > 0 else g_hi
            pos[i] = side
            continue

        armed, armed_left, zlo, zhi = d, wait_n, g_lo, g_hi
        pos[i] = 0
    return pos


def fam_session_sweep(bars, arm="fade", reject=True, start_h=0, asia_end_h=8,
                      flatten_h=21, sl_buf_atr=0.1, tp_r=2.0, min_range_atr=0.0,
                      max_bars=0, **_):
    """Fade a sweep of a *fixed UTC session range* — but only when the sweep fails.

    Lead (huypq6/gtic-bot, `app/strategy/strategies/ict_po3.py` v3 and v4, read
    from the repo on 2026-12-05 when the queued `strategy/base.py` row turned out
    to be an abstract interface with no rule in it): a day has a life cycle. One
    session builds a range — the author takes Asia, 00:00-08:00 UTC — the next
    session *sweeps* it, running the stops resting beyond one edge, and then
    reverses into the real move. The trade is the reversal: a wick through the
    range's high followed by a close back inside is a short.

    The author's own v4 note is what makes this measurable rather than another
    channel fade. On real data he found **54% of v3's "sweeps" were candles
    closing outside the range** — genuine breakouts — so v3 was fading the trend
    on more than half its days. His fix is the `reject` knob, and it is the one
    thing in the script this lab has never had: every sweep family here
    (`liquidity_sweep`, `sweep_grade`, `range_fade`) judges the poke against a
    *swing high*, which is a level formed by price structure; this one judges it
    against a level **formed by a clock**, and then asks whether the candle's own
    close rejected it. A session range is a place where orders were left
    overnight; a swing high is a place where price turned. They are different
    objects even when they land on the same price.

    Three arms, all complete rules on the same tape, because the claim is
    two-part and each half needs its own control:

      * ``arm="fade", reject=True`` — the lead (v4). Only a sweep that closes
        back inside the range is faded.
      * ``arm="fade", reject=False`` — the author's own v3, which fades every
        poke. If v4 beats v3 the difference is the rejection filter and nothing
        else; if they are equal, the filter he rebuilt the model around buys
        nothing.
      * ``arm="break", reject=True`` — the *mirror*: the identical sweep, taken
        WITH the break instead of against it. This is what the author never
        tests, and it is the question that decides whether the event is a level
        at all. If both directions lose, the range carries no information and no
        exit can rescue it; if one wins and the other loses by about as much, the
        "edge" is just the payoff shape.

    Exits are the lead's: the stop sits just beyond the sweep extreme (the price
    where the sweep stops being a sweep and becomes the breakout v4 warns about),
    the target is ``tp_r`` times that risk, the position is force-closed at
    ``flatten_h``, and ``max_bars`` adds the lab's usual time stop. A bar that
    reaches both barriers is booked as the stop, the pessimistic reading
    `session_map` also uses.

    ``min_range_atr`` refuses a session whose range was too narrow to be anybody's
    stop map — a two-dollar Asia range is not a level, it is a quiet night. At 0
    it is off and is measured as its own cell, so the gate is judged against the
    rule it filters.

    Causality: the range is built only from bars that closed inside the range
    window, is final at the first bar at or after ``asia_end_h``, and a sweep is
    read on a close, with `run` filling at the next open. One decision per
    session — a session whose range was swept and rejected does not re-arm after
    its first exit, because re-entering the same sweep is the same trade twice.
    """
    N = len(bars)
    pos = [0] * N
    if N < 20:
        return pos
    atr = alpha._atr(bars, 14)
    fade = not str(arm).lower().startswith("break")
    want_reject = bool(reject)
    s_h, r_end, f_end = int(start_h), int(asia_end_h), int(flatten_h)
    if not (0 <= s_h < r_end <= f_end <= 24):
        return pos
    cap = max(0, int(max_bars))
    buf = max(0.0, float(sl_buf_atr))
    tp = float(tp_r)
    floor = max(0.0, float(min_range_atr))

    side, held, stop, target, entry_i = 0, 0, 0.0, 0.0, 0
    day = None
    r_hi = r_lo = 0.0
    have_range, traded = False, False

    for i in range(N):
        b = bars[i]
        t = int(b["t"])
        d = t // 86_400_000
        hour = (t // 3_600_000) % 24
        if d != day:
            # A new UTC day: the levels the last one was drawn from are about to
            # be replaced, so nothing carries over.
            day, r_hi, r_lo, have_range, traded = d, 0.0, 0.0, False, False

        if side != 0:
            held += 1
            won = bool(target) and (b["h"] >= target if side > 0 else b["l"] <= target)
            lost = (b["l"] <= stop) if side > 0 else (b["h"] >= stop)
            shut = hour >= f_end or hour < s_h
            if won or lost or shut or (cap and held >= cap):
                side = 0
            pos[i] = side
            continue

        if s_h <= hour < r_end:
            # Build the range only from bars that had closed inside the window.
            if not have_range:
                r_hi, r_lo, have_range = b["h"], b["l"], True
            else:
                r_hi, r_lo = max(r_hi, b["h"]), min(r_lo, b["l"])
            pos[i] = 0
            continue

        if hour >= f_end or not have_range or traded:
            pos[i] = 0
            continue

        a = atr[i]
        if a <= 0:
            pos[i] = 0
            continue
        if floor and (r_hi - r_lo) < floor * a:
            # The gate's own refusal. Counted as this session's decision so a
            # refused range is not retried all afternoon.
            traded = True
            pos[i] = 0
            continue

        # Two events, and which one an arm takes is the whole comparison:
        #   * a *rejection* — poked through an edge and closed back inside;
        #   * a *breakout* — poked through an edge and closed outside it.
        # The fade arm takes rejections (the lead's v4), and at `reject=False`
        # takes both (the lead's v3). The break arm takes ONLY the breakouts,
        # which is exactly the set v4 throws away — so if v4 beats v3 it is
        # because those breakouts were losing money being faded.
        poke_up = b["h"] > r_hi
        poke_dn = b["l"] < r_lo
        if not (poke_up or poke_dn):
            pos[i] = 0
            continue
        up = poke_up and not poke_dn
        if poke_up and poke_dn:
            # Both edges taken in one bar: the bar says nothing about which side
            # was swept first, so it is not a readable rejection. The session is
            # not consumed: a later bar can still show a legible sweep.
            pos[i] = 0
            continue
        rejected = (b["c"] < r_hi) if up else (b["c"] > r_lo)
        if fade:
            fire = rejected or not want_reject
        else:
            fire = not rejected
        if not fire:
            pos[i] = 0
            continue
        if fade:
            direction = -1 if up else 1
            stop_px = (max(b["h"], r_hi) + buf * a) if up else (min(b["l"], r_lo) - buf * a)
        else:
            direction = 1 if up else -1
            stop_px = (min(b["l"], r_lo) - buf * a) if up else (max(b["h"], r_hi) + buf * a)

        entry = b["c"]
        risk = (entry - stop_px) * direction
        if risk <= 0:
            # A sweep whose own extreme is already through the close is not a
            # setup with a knowable risk; refusing beats inventing one.
            traded = True
            pos[i] = 0
            continue
        side, held, stop, target, entry_i = direction, 0, stop_px, \
            (entry + direction * tp * risk if tp > 0 else 0.0), i
        traded = True
        pos[i] = side
    return pos


def fam_crt(bars, arm="crt", target="far", outside=False, window=1, max_bars=0,
            candles_tf="D", **_):
    """Sweep the previous candle's range, then trade the candle that reverses into it.

    Lead (LunqFX, "CRT Candle Range Theory Screener, Sweep & Targets",
    TradingView 4KmeCfV4, queued 2026-12-07 from the script library, whose own
    description states the whole model): Candle Range Theory is a **three-candle**
    read. Candle 1 sets a range — its own high and low, nothing more. Candle 2
    runs one side of that range and closes back inside it; the liquidity beyond
    the range has been taken and the move failed to hold. Candle 3 is then
    expected to travel back through the range, first to its midpoint and then to
    the opposite side. The script's own settlement rules are exactly that target
    ladder plus the two ways a CRT dies: a candle closing beyond the sweep extreme
    is VOID, and the target window (one candle by default, the classic rule)
    running out is EXPIRED.

    **Why this is a new object, not a parameter.** Every level family in this file
    draws its level from several bars or from a clock: `range_fade` from an
    ``n``-bar channel, `session_sweep` from a fixed UTC session, every other sweep
    from a confirmed *swing* high or low — a turn that only becomes knowable
    several bars later. Here the level is **one candle**, the candle immediately
    before the sweep, and the sweep must happen on the very next candle. That is
    the tightest possible causal level: knowable at that candle's close, with no
    pivot confirmation lag at all. A one-bar range and a confirmed swing are
    different objects even when they sit on the same price, so a result here
    cannot be inherited from any existing row.

    ``candles_tf`` is the frame the three candles are drawn on, and it is not
    decoration — it is the model. The script reads its candles on a slower chart
    (4H and Daily by default) while the trader watches a *lower* one, which is the
    only reading under which a three-candle model is a setup rather than an
    every-bar event: at the trading frame's own grain the same geometry fires on
    nearly every bar and, measured 2026-12-07 on BTC 4h, takes 2,930 trades that
    lose a cent each. The candles are built from the trading bars themselves
    (`_resample`, nothing requested from the future) and joined through
    `close_t`, so a trading bar only ever sees a candle that had already CLOSED.
    A ``candles_tf`` that is not strictly slower than the tape refuses (no
    positions) rather than grading an every-bar version under the model's name.

    ``arm`` is the whole test, because the script's own author warns that most
    "sweeps" are not sweeps at all:

      * ``arm="crt"`` — the lead: candle 2 pokes beyond candle 1's range and closes
        back inside it. The trade is at the *reverse* side of the range.
      * ``arm="break"`` — the **mirror**: candle 2 pokes beyond candle 1's range and
        closes *outside* it. This is the set the CRT rule throws away, traded with
        the break instead of against it. It is the control the model cannot be
        graded without: if the close-back-inside candles and the close-outside
        candles pay the same, then the "rejection" carries no information and the
        rule is only a directionless bet on a one-candle range.

    ``target`` is the script's own target ladder, and it is one knob only:

      * ``"far"`` — the opposite side of candle 1 (the script's FAR SIDE). This is
        the default because it is the claim in its strongest form;
      * ``"mid"`` — candle 1's 50% line (the script's 50% ✓), the first target it
        names and a strictly closer one.

    ``outside`` refuses a candle 2 that took out *both* sides of candle 1 — the
    script's "ignore outside candles" default. Such a candle does not say which
    side was really taken, so it is the same reject-by-default rule this file
    applies to a bar that swept both edges of a session range.

    ``window`` is the settlement window in candles, counted from the entry (the
    script ships 1: candle 3 itself gets the whole job) and ``max_bars`` adds the
    lab's usual time stop on top. Both exits are read on closes; `run` fills them
    at the next open, so a position cannot be opened on the candle that decided it.

    Causality: the decision at candle ``j`` reads only candles ``j-1`` and ``j``,
    both closed; the sweep extreme and both targets are fixed from those two
    candles at that moment and never move. The mask only admits a candle on trading
    bars at or after its own ``close_t``. A test truncates the tape to prove it.

    **Measured 2026-12-07 on BTC at Pionex costs, 2,000 days (4h) / 1,500 days
    (1h), a 3xATR stop, maker entry / taker exit, dollars a typical trade net of
    fees, funding and spread.** The model is a coin flip after costs, and the
    rejection that the lead is entirely about is worth nothing:

    * **4-hour bars, candles on the daily frame** (the reading the script itself
      describes): the CRT makes **minus 16 cents** a trade over 513 trades (1.8 a
      week) and wins 2 of the 6 stretches. Dropping its own "ignore outside
      candles" default makes **minus 5 cents** over 599; the **mirror** — the same
      pokes that closed OUTSIDE the range, taken with the break — makes **minus 10
      cents** over 645. All three are the same number to within noise, which is the
      answer to the model's central claim: the close-back-inside rejection carries
      no information here.
    * **its own target ladder is not the problem, and cannot rescue it.** The
      nearer midpoint target makes **minus 22 cents** over 577 and wins **0 of 6**;
      widening the settlement window to two candles makes minus 6 cents.
    * **1-hour bars** make minus 11 cents over 596 with one stretch positive;
      **15-minute bars with the candles on 4 hours** make minus 98% of the account
      over 3,540 trades and win none.
    * **the gross edge is the finding, and it is zero.** On 4h the rule earns
      +0.0008R a trade before the 0.0168R it costs to trade — a 22-to-1 ratio of
      costs to edge. Nothing about the exits can fix a setup whose raw signal is
      flat; that is what a three-candle range model looks like on a tape where a
      one-candle range is mostly noise.
    * **a caveat worth keeping.** The traded frame here is the frame the candles
      are built from, at two grains (4h and 1h); what was NOT tested is the
      script's own working practice of drawing 4H/Daily candles and executing on a
      15-minute chart with an intra-candle entry rule of the trader's own devising.
      That is a different experiment with an extra unmeasured degree of freedom,
      and this row does not claim it.
    """
    N = len(bars)
    pos = [0] * N
    if N < 4:
        return pos
    src_ms = int(bars[1]["t"]) - int(bars[0]["t"]) if N > 1 else 0
    dst_ms = _frame_ms(candles_tf)
    if not src_ms or dst_ms is None or dst_ms <= src_ms:
        return pos                     # the model needs candles slower than the tape
    htf = _resample(bars, dst_ms)
    # Two candles are all the model needs (candle 1 draws the range, candle 2
    # sweeps it). The old floor of four silently refused the first three candles of
    # every series — measured 2026-12-07 on a 60-bar probe, the same tape gave one
    # trade at 96 bars and none at 60 — which read as "no setups" rather than "the
    # family has not warmed up yet".
    if len(htf) < 2:
        return pos
    fade = not str(arm).lower().startswith("break")
    want_far = not str(target).lower().startswith("mid")
    skip_outside = bool(outside)
    win = max(1, int(window))
    cap = max(0, int(max_bars))

    # Step 1 — find the setups on the CANDLE frame. A CRT is decided when candle 2
    # closes, so an entry is stamped with that candle's `close_t` and the prices the
    # two candles fixed: the target (candle 1's far side or midpoint), the sweep
    # extreme (the void), and the deadline (the window, in candles).
    #
    # **The exits are evaluated on the TRADING bars, not on candles**, and that is
    # the script's own instruction — "use a chart timeframe lower than both CRT
    # timeframes", i.e. the levels are drawn on the slow chart and watched on the
    # fast one. It also decides whether the `target` knob exists at all: with the
    # entry, target and time-stop all read at a candle close they resolve on the
    # SAME candle, so `mid` and `far` returned the identical 677 trades and the
    # identical dollars on 2026-12-07 — a knob that measured nothing. On the lower
    # frame the midpoint and the far side are different prices reached on different
    # bars, which is what the script's own 50% / FAR SIDE ladder is for.
    entries: list[dict] = []
    for j in range(1, len(htf)):
        cj, c1 = htf[j], htf[j - 1]
        r_hi, r_lo = c1["h"], c1["l"]
        if r_hi <= r_lo:
            continue
        c = cj["c"]
        swept_dn, swept_up = cj["l"] < r_lo, cj["h"] > r_hi
        if skip_outside and swept_dn and swept_up:
            continue                   # took both sides: says nothing about which
        inside = r_lo <= c <= r_hi
        direction = 0
        if fade:
            # the lead: poked a side and CLOSED BACK INSIDE the range
            if swept_dn and inside:
                direction = 1
            elif swept_up and inside:
                direction = -1
        else:
            # the mirror: poked a side and CLOSED OUTSIDE it (a genuine break)
            if swept_up and c > r_hi:
                direction = 1
            elif swept_dn and c < r_lo:
                direction = -1
        if not direction:
            continue
        if fade:
            tgt = (r_hi if direction > 0 else r_lo) if want_far \
                else (r_hi + r_lo) / 2.0
            sweep_ext = cj["l"] if direction > 0 else cj["h"]
            fail_lvl = 0.0
        else:
            # Same geometry, opposite side: the break arm's void is a close back
            # INSIDE the range it just left, and its target is the range's own
            # height projected from the closing price, so the two arms are asked
            # for the same distance and the same invalidation on the same tape.
            width = r_hi - r_lo
            sweep_ext = cj["l"] if direction > 0 else cj["h"]
            fail_lvl = r_hi if direction > 0 else r_lo
            tgt = c + direction * width
        end_j = min(j + win, len(htf) - 1)
        entries.append({"t": cj["close_t"], "dir": direction, "tgt": tgt,
                        "void": sweep_ext, "fail": fail_lvl,
                        "end_t": htf[end_j]["close_t"]})

    # Step 2 — walk the trading bars. An entry fires on the first bar at or after
    # the deciding candle's close (never on the candle that produced it), and the
    # position ends when a bar REACHES the target, CLOSES past the void level, or
    # the window's last candle closes. Target on the reach and void on the close is
    # the script's own wording for each; a bar that does both is booked as the
    # void, the pessimistic reading. One position at a time, and a setup that was
    # already consumed is never re-entered after its own exit.
    side, held, cur = 0, 0, None
    k = 0
    for i, b in enumerate(bars):
        t = int(b["t"])
        if side != 0:
            held += 1
            if side > 0:
                won = b["h"] >= cur["tgt"]
                voided = (b["c"] <= cur["void"]) if fade else (b["c"] < cur["fail"])
            else:
                won = b["l"] <= cur["tgt"]
                voided = (b["c"] >= cur["void"]) if fade else (b["c"] > cur["fail"])
            if voided or won or t >= cur["end_t"] or (cap and held >= cap):
                side, cur = 0, None
            pos[i] = side
            # Consume the setups this bar's clock has already passed, whether or
            # not one is taken: a setup whose window has closed is not a trade
            # that is still waiting for a flat book.
            while k < len(entries) and entries[k]["t"] <= t:
                k += 1
            continue
        while k < len(entries) and entries[k]["t"] <= t:
            e = entries[k]
            k += 1
            if e["end_t"] <= t:
                continue               # its window closed before we were flat
            cur, side, held = e, e["dir"], 0
            pos[i] = side
            break
    return pos


def fam_dealing_range(bars, src="swing", lo=30.0, hi=70.0, swing=10, look=100,
                      exit_at=50.0, arm="fade", max_bars=24, range_life=200,
                      **_):
    """Buy the bottom slice of a dealing range and take the middle; the lead's mirror
    arm buys the top slice expecting strength to continue.

    Lead (VaultX_Trader, "PREMIUM & DISCOUNT ZONES ULTIMATE | ADVANCED DEALING
    RANGE", TradingView gYmRTLvu, queued 2026-12-05 from the script library). It
    draws a *dealing range* — a high and a low that bound where price is currently
    doing business — and slices it with percentage lines: the bottom slice is
    "discount" (its default 0-30%), the top is "premium" (70-100%), and the middle
    is equilibrium at 50%. Its claim is directional: price in discount is a buying
    area, price in premium is a selling area, and equilibrium is the reference the
    trade is measured against.

    Every other level family in this file trades a *single* line — a moving average,
    a swing, a shelf, a band edge. This one is the only one that needs both
    boundaries before it has a rule at all, and its entry is a position *inside* a
    range rather than a break of a level. That is the part worth measuring.

    ``src`` is the range itself, and the script offers both readings as equals:

      * ``swing`` (its default) — the last confirmed swing high and swing low bound
        the range. A swing at bar j is only knowable at ``j + swing``, and a range
        whose newest swing is older than ``range_life`` bars is treated as gone
        (price has long left the business it described), so the rule stands down
        rather than trading a level from a hundred bars ago;
      * ``look`` — the highest high and lowest low of the last ``look`` bars. This
        window always contains the current bar, so price is *always* inside the
        range and the zone it sits in decides which side to take.

    ``arm`` is the direction the zones are read in, and both are complete rules with
    the exits each reading implies:

      * ``fade`` (the lead) — long in discount, short in premium, closed at
        ``exit_at`` (equilibrium, 50%, by default: the middle of the range is the
        lead's own reference level);
      * ``trend`` (the mirror) — long in premium, short in discount, held to the
        time stop. The lead calls premium a place to sell; if premium is instead
        where strength lives, this is the arm that collects it. Without this arm a
        positive fade reading could not be told apart from "buying dips pays",
        which `rsi_reversion`, `bb_walk` and `fib_retrace` already answer.

    Entries are *fresh crossings* into the zone (the previous close was outside it),
    so a tape that sits in discount for fifty bars is one trade and not fifty, and a
    time stop does not immediately re-fire on the same setup.

    Causality: the range on bar i is built from bars <= i only (a swing needs
    ``swing`` closed bars to its right before it counts, exactly as every other
    swing family here), the decision is taken on bar i's close, and `run` fills it
    at the next open. Nothing on bar i's row reads a later bar.

    Exits beyond the above are the time stop (``max_bars``, 0 = none) and the
    catastrophe stop owned by `run`.

    Measured on BTC at Pionex costs before it was written here, then recorded
    through `research.run_one` on 2026-12-05.
    """
    N = len(bars)
    pos = [0] * N
    pv = max(1, int(swing))
    lk = max(pv * 2 + 2, int(look))
    if N < lk + 4:
        return pos

    # --- pass 1: the dealing range known at each bar's close --------------------
    band: list = [None] * N
    last_hi = last_lo = None
    hi_i = lo_i = -1
    swing_src = not str(src).lower().startswith("look")
    for i in range(N):
        j = i - pv
        if j >= pv and swing_src:
            left, right = bars[j - pv:j], bars[j + 1:j + pv + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi, hi_i = bars[j]["h"], j
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo, lo_i = bars[j]["l"], j
        if swing_src:
            if last_hi is None or last_lo is None:
                continue
            if i - hi_i > int(range_life) or i - lo_i > int(range_life):
                continue
            rh, rl = last_hi, last_lo
        else:
            if i < lk - 1:
                continue
            win = bars[i - lk + 1:i + 1]
            rh = max(x["h"] for x in win)
            rl = min(x["l"] for x in win)
        if rh > rl:
            band[i] = (rl, rh)

    # --- pass 2: the rule ------------------------------------------------------
    lo_b, hi_b = float(lo) / 100.0, float(hi) / 100.0
    if lo_b > hi_b:
        lo_b, hi_b = hi_b, lo_b
    ex = float(exit_at) / 100.0
    cap = max(0, int(max_bars))
    fade = not str(arm).lower().startswith("trend")
    side, held = 0, 0
    prev_p = None
    for i in range(N):
        bd = band[i]
        c = bars[i]["c"]
        p = None
        if bd is not None:
            rl, rh = bd
            p = (c - rl) / (rh - rl)
        if side != 0:
            held += 1
            done = False
            if fade and p is not None:
                # the lead's target: back to the middle of the range
                done = (p >= ex) if side > 0 else (p <= ex)
            if done or (cap and held >= cap):
                side = 0
            pos[i] = side
            prev_p = p
            continue
        if p is not None and prev_p is not None:
            if fade:
                long_now = prev_p > lo_b >= p
                short_now = prev_p < hi_b <= p
            else:
                long_now = prev_p < hi_b <= p
                short_now = prev_p > lo_b >= p
            if long_now:
                side, held = 1, 0
            elif short_now:
                side, held = -1, 0
        pos[i] = side
        prev_p = p
    return pos

def _day_profiles(bars, bins=24):
    """Volume profile of every completed UTC day, keyed by its day number.

    One pass, so a 2,000-day 1-hour tape costs 48,000 bar reads rather than a
    profile per bar. A bar's volume is spread evenly across the price bins its own
    high-low range touches, which is the only reading that does not invent a price
    the bar never traded at.

    The grid resolution is ``bins`` across the day's PRICE RANGE, not its bar
    count. My first draft capped it at ``len(idx)`` and measured the same levels
    at bins 12, 36 and 48 on 4-hour bars: a day there is six bars, so the cap
    pinned every profile at six bins and the knob was inert — the same
    "certificate for a knob it never moved" defect this lab has paid for twice.
    Six 4-hour bars still span a full day's range and still locate a price where
    most of the volume changed hands.

    A day with fewer than four bars is skipped rather than profiled: a three-bar
    stub (a venue outage, the first day of a series) has no shape, and giving it
    three nodes would manufacture levels out of noise. On daily bars that rule
    stands the family down entirely — one bar is not a profile — so the rule is
    only measurable at 4 hours and faster, and the daily series correctly records
    "no trades" rather than inventing three nodes from one candle.
    """
    days: dict[int, list[int]] = {}
    for i, b in enumerate(bars):
        days.setdefault(int(b["t"]) // 86_400_000, []).append(i)
    out: dict[int, dict] = {}
    for d, idx in days.items():
        if len(idx) < 4:
            continue
        lo = min(bars[i]["l"] for i in idx)
        hi = max(bars[i]["h"] for i in idx)
        if hi <= lo:
            continue
        nb = max(3, min(int(bins), 60))
        w = (hi - lo) / nb
        vol = [0.0] * nb
        for i in idx:
            b = bars[i]
            v = max(float(b.get("v") or 0.0), 0.0)
            a = int((b["l"] - lo) / w)
            z = int((b["h"] - lo) / w)
            a = min(max(a, 0), nb - 1)
            z = min(max(z, 0), nb - 1)
            span = z - a + 1
            for k in range(a, z + 1):
                vol[k] += v / span
        out[d] = {"lo": lo, "hi": hi, "w": w, "vol": vol, "nb": nb, "n": len(idx)}
    return out


def _poc_levels(prof, poc="volume"):
    """The three value nodes of one day: (high, mid, low), each at a real price.

    The lead splits the day's range into thirds and marks the point of control of
    each — the price where the most volume actually changed hands in that third.
    ``poc="third"`` is the control: the same three levels taken from the *centre*
    of each third, so the rule, the exits and the day framework are identical and
    the only thing removed is the volume weighting that decides where inside the
    third the level sits.
    """
    lo, hi, nb, vol = prof["lo"], prof["hi"], prof["nb"], prof["vol"]
    span = hi - lo
    cent = [lo + (k + 0.5) * (span / nb) for k in range(nb)]
    picked = []
    for t in range(3):                      # low, mid, high third
        a, z = t * span / 3.0, (t + 1) * span / 3.0
        member = [k for k in range(nb) if a - 1e-12 <= cent[k] - lo <= z + 1e-12]
        if str(poc).lower().startswith("third") or not member:
            picked.append(lo + (a + z) / 2.0)
            continue
        best = max(member, key=lambda k: (vol[k], -k))
        picked.append(cent[best])
    return picked[2], picked[1], picked[0]   # (high node, mid node, low node)


def fam_prior_poc(bars, arm="bounce", poc="volume", bins=24, max_bars=12, **_):
    """Trade the previous UTC day's *value nodes* — where yesterday's volume sat.

    Lead (Niko-picasso369, "enigma unlocked price action", TradingView DqhjMBk9,
    queued 2026-12-08 by the discovery sweep). The script's own description: it
    plots the previous day's high, middle and low Point of Control and calls the
    three "prior daily value nodes"; price placement against them is the whole
    directional read — above the high node is the premium side of yesterday's
    business, below the low node is discount, the middle node is equilibrium.

    Why that is not already in this file. Every level here is built from *this*
    tape: a confirmed swing (`structure_levels`), a shelf (`vol_shelves`), a
    current-session VWAP (`session_vwap`), a clock window (`session_sweep`). A
    previous-day value node is the one object that is (a) fixed for the whole
    following day, (b) volume-weighted rather than price-structure-weighted, and
    (c) replaced on a clock instead of on a new pivot. `dealing_range` is the
    nearest relative, and its `look` arm is a rolling window rather than one
    completed day.

    Three arms, each a complete rule on the same levels with the same exits:

      * ``arm="bounce"`` — the lead read as a value reclaim: buy when a close
        climbs back above the previous day's LOW node (price was in discount and
        has re-entered value), sell when a close loses the HIGH node. Target is
        the middle node — the equilibrium the script draws — and the trade ends
        early if the level is lost again.
      * ``arm="fade"`` — the same nodes read as a boundary: a poke beyond the low
        node that closes back above it is a long (the sweep failed), the mirror at
        the high node. Same target, same end-if-level-lost.
      * ``arm="break"`` — the mirror hypothesis: a close through the high node is
        strength to follow, through the low node weakness. No target (the script
        draws none), so it rides to the time stop.

    ``poc="third"`` is the control the volume weighting has to beat: the same
    three-level geometry taken from the centres of the day's thirds. If the two
    earn the same, the rule is "three evenly spaced lines off yesterday's range"
    and the volume profile adds nothing.

    Causality: a day's profile is built only from bars that closed inside that day
    and is used from the first bar of the *next* day, so no bar can trade levels
    its own volume helped place. Levels are held for exactly one day — a gap in the
    series (the previous day has no profile) stands the rule down rather than
    trading a level from two days ago, and any open position is flattened at the
    first bar of a new day, because the script's levels are redrawn there. The
    decision is taken on bar i's close and `run` fills it at the next open.

    Exits: the middle node (bounce/fade), the level failing, ``max_bars`` as a
    time stop, the day boundary, and `run`'s catastrophe stop. ``max_bars`` can
    only bind on a frame where a day holds more bars than the clock: on 4-hour
    bars a day is six bars, so every clock from 6 upward reads identically. That
    is a consequence of the rule's own one-day life, not an inert knob, and the
    queue steps it at 0/2/4/6 so the values it proposes can actually bite.

    **Measured 2026-12-08** on BTC, 2,000 days, at Pionex costs, dollars a typical
    trade net of fees, funding and spread (re-runnable with ``experiment --family
    prior_poc --timeframe 240 --params arm=break,poc=volume,bins=24,max_bars=12``):

    * **No arm clears the bar, and the ones that come closest are the ones whose
      levels carry least information.** On 4-hour bars the break-follow arm makes
      nothing a trade (net -0.0% over 1,367 trades, 2 of 6 stretches); its
      volume-deleted control is *worse* (-7 cents, 2 of 6), so the profile is not
      the problem — the geometry is. The value-reclaim arm the script's "premium /
      discount" read implies loses 25 cents a trade and the boundary fade 21
      cents, and on 1-hour bars every arm is worse again (bounce -32 cents, fade
      -29, break -20).
    * **The volume profile earns less than its own absence on two of three arms.**
      Break-follow: profile -0.0 vs centre-of-third -7 cents. Bounce: -25 vs -31
      cents. Fade: -21 vs -23 cents. The profile is worth two to six cents a trade
      and the costs at this frequency are 21 cents, so nothing here is close — the
      same conclusion `vol_shelves` reached for shelf maps.
    * **It does not travel.** The best cell (break-follow, 4h) reads +0.027R on
      BTC, +0.019 ether, +0.023 solana and is graded UNPROVEN, with positive
      stretches in 3 of 6, 3 of 6 and 4 of 6 — a coin flip on every coin.
    * Recorded as measured and rejected. The one thing worth keeping is the
      negative result: "yesterday's value area" is a level this lab can now test
      against any future lead that claims it, and it is measurably not a rule.
    """
    N = len(bars)
    pos = [0] * N
    if N < 8:
        return pos
    arm = str(arm).lower()
    if arm not in ("bounce", "fade", "break"):
        arm = "bounce"
    profiles = _day_profiles(bars, bins)
    if not profiles:
        return pos
    lvls = {d: _poc_levels(p, poc) for d, p in profiles.items()}
    cap = max(0, int(max_bars))

    side, held, target, level = 0, 0, 0.0, 0.0
    day = None
    spent: set = set()          # (day, side) already traded, so one entry per level
    for i in range(N):
        b = bars[i]
        d = int(b["t"]) // 86_400_000
        if d != day:
            # The script redraws its levels at the day boundary; nothing carries.
            day, side, held, target, level = d, 0, 0, 0.0, 0.0
        lv = lvls.get(d - 1)
        c = b["c"]
        if side != 0:
            held += 1
            failed = (c < level) if side > 0 else (c > level)
            won = bool(target) and ((c >= target) if side > 0 else (c <= target))
            if failed or won or (cap and held >= cap):
                side, held = 0, 0
            pos[i] = side
            continue
        if lv is None:
            pos[i] = 0
            continue
        hi_lv, mid_lv, lo_lv = lv
        prev_c = bars[i - 1]["c"] if i else c
        want = 0
        if arm == "bounce":
            if prev_c <= lo_lv < c and (day, 1) not in spent:
                want, level, target = 1, lo_lv, mid_lv
            elif prev_c >= hi_lv > c and (day, -1) not in spent:
                want, level, target = -1, hi_lv, mid_lv
        elif arm == "fade":
            if b["l"] < lo_lv and c > lo_lv and (day, 1) not in spent:
                want, level, target = 1, lo_lv, mid_lv
            elif b["h"] > hi_lv and c < hi_lv and (day, -1) not in spent:
                want, level, target = -1, hi_lv, mid_lv
        else:
            if prev_c <= hi_lv < c and (day, 1) not in spent:
                want, level, target = 1, hi_lv, 0.0
            elif prev_c >= lo_lv > c and (day, -1) not in spent:
                want, level, target = -1, lo_lv, 0.0
        if want:
            side, held, spent = want, 0, spent | {(day, want)}
            pos[i] = side
            continue
        pos[i] = 0
    return pos


# The smallest share of a *typical* period that a completed prior period must
# carry before its high and low may be traded. This exists for one reason: the
# first period of a series is a stub (two bars, not twenty-four), and drawing a
# level from it would place a false tight range at the very start of every tape.
# It is a constant and not a parameter on purpose — `fam_prior_extreme` has three
# real knobs and the surface probe has to be able to move all of them, so a
# warm-up guard that shares an argument with a knob would let a probe certify
# levels it never armed.
PRIOR_PERIOD_WARMUP = 0.5


def _period_key(t, period):
    """The number of the calendar period a timestamp falls in, on a fixed clock.

    `period="D"` is the UTC day. `period="W"` is the week that starts Monday
    00:00 UTC, which is the week TradingView draws and the one a trader reading
    "previous week high" is looking at: epoch day 0 (1970-01-01) was a Thursday,
    so Monday is day 4 and `(day + 3) // 7` steps at the Monday boundary and not
    at the epoch's own Thursday one.

    An unknown period raises rather than falling back to daily: a typo would
    otherwise be recorded under the name of a period the rule never read.
    """
    p = str(period).upper()
    if p == "D":
        return int(t) // 86_400_000
    if p == "W":
        return (int(t) // 86_400_000 + 3) // 7
    raise ValueError("period must be D or W, got %r" % (period,))


def _period_extremes(bars, period):
    """Every completed period's high and low, keyed by the period's number.

    One pass, and it is a *closed-bar* object by construction: a period's entry
    is built only from bars inside that period, and the rule below only ever
    reads the entry for the period BEFORE the bar being judged, so a level can
    never be placed by the day it trades in.
    """
    out: dict[int, dict] = {}
    for b in bars:
        k = _period_key(b["t"], period)
        row = out.get(k)
        if row is None:
            out[k] = {"hi": b["h"], "lo": b["l"], "n": 1}
        else:
            if b["h"] > row["hi"]:
                row["hi"] = b["h"]
            if b["l"] < row["lo"]:
                row["lo"] = b["l"]
            row["n"] += 1
    return out


def fam_prior_extreme(bars, period="D", arm="sweep", align="on", max_bars=24, **_):
    """Trade the PREVIOUS day's or week's high-and-low line, fixed for a whole period.

    Lead (FibAlgo, "Previous Day and Week High-Low Outcome Record", TradingView
    FYIHt6Ta, queued 2026-12-08 by the discovery sweep). The script is honest
    about being a record rather than a signal: it draws PDH/PDL below a day and
    PWH/PWL below a week, then at each period's close tags what that period did at
    each line — *Swept* if it went beyond the level and closed back inside, *
    Broke* if it closed beyond it — and counts the split against a fair coin. Its
    whole purpose is the question this family measures: does a period's extreme
    line behave like a level, and does the *sweep* of it mean anything different
    from the *break* of it.

    **Why this is a new object here, and not `range_fade` with a bigger `n`.**
    Every channel rule in this file draws a level that slides: `range_fade` reads
    an `n`-bar high that is recomputed on every bar, so the level a poke is judged
    against moves with the tape. A previous-period extreme is the opposite object:
    it is **fixed for the entire following period** and only ever replaced on a
    clock. That fixity is the whole claim — a price where yesterday's stops were
    left and where the crowd's line was drawn is a level precisely because it does
    not move. `prior_poc` is the nearest relative and it is a different line
    (yesterday's volume-weighted value, not its extreme).

    Two arms, each a complete rule on the same level, the same exits and the same
    tape, because the script's own two labels are opposite hypotheses:

      * ``arm="sweep"`` — a bar takes out the level's high (or low) and closes back
        inside it: the stops beyond were taken and the level held, so the trade is
        away from it. This is the script's *Swept* read as a level that holds.
      * ``arm="break"`` — a close through the level with the previous close still on
        the other side: the script's *Broke*. This is the **mirror**, and the
        family cannot answer its own question without it. If the two arms earn the
        same money, "the level held" is a story about a coin flip; if the break
        pays, the line is a level and the direction of the trade at it is the
        opposite of what the sweeps imply.

    ``align="off"`` is the **control**, and it deletes exactly one thing: the
    clock. The level becomes the highest high (lowest low) of the last ``span``
    bars, recomputed on every bar, where ``span`` is the number of bars a completed
    period actually holds on this tape. Same arms, same exits, same entry triggers
    — only the fixity of the line is gone. If the fixed line earns the same as the
    sliding one, the "previous day high" is a rolling 24-bar extreme with a
    calendar costume, and every existing channel rule here already measures that.

    Causality. A period's high and low are built only from bars inside that
    period, and a bar in period ``p`` only ever reads period ``p - 1``, which had
    already closed. The prior period must have carried at least
    `PRIOR_PERIOD_WARMUP` of the tape's typical period length, so the first,
    partial period of a series stands the rule down instead of drawing a false
    tight range from two bars. That floor is a **warm-up guard and not a knob**:
    it is a constant here rather than a parameter so the surface probe cannot
    certify a rule whose armed levels it never moved. One trade per level per side
    (a swept level has been spent), and any position is flattened at the period
    boundary because that is the moment the level it was taken against ceases to
    exist. The decision is taken on a bar's close and `run` fills it at the next
    open.

    Exits are the level itself — a close back through it against the position is
    the level failing — ``max_bars`` as a time stop, the period boundary, and
    `run`'s catastrophe stop. No profit target: the two arms must share one payoff
    shape or the comparison would be measuring the exits.

    **Measured 2026-12-08 on BTC over 2,000 days at Pionex costs**, dollars a
    typical trade net of fees, funding and spread (re-runnable with ``experiment
    --family prior_extreme --timeframe 120 --params period=W,arm=break,align=on,max_bars=24``).
    The lead's own two labels turn out to be worth very different things, and the
    difference is the finding:

    * **Yesterday's line is not a level, in either direction.** On 2-hour bars the
      daily sweep makes minus 10 cents a trade over 1,278 trades (4.5 a week, 2 of
      6 stretches) and the daily break minus 10 cents over 1,289 (2 of 6). On
      4-hour bars both are within 2 cents of zero with 2 of 6. A level touched by
      nearly every day cannot be an edge on a tape that trades it 4-5 times a week.
    * **Last week's line is a level, and it pays on the BREAK, not the sweep.** 2h,
      weekly: the break makes **79 cents a trade over 240 trades (0.84 a week, 4 of
      6 stretches, +19%, 7% worst drawdown)**; the sweep — the script's "Swept"
      label read as a level that held — makes minus 10 cents over 246. On 4h the
      break makes 47 cents (4 of 6) and the sweep 59 cents (2 of 6), so the two
      frames disagree on the sweep and agree on the break being the money.
    * **The clock is doing the work, not the number.** The same triggers on a
      rolling 84-bar extreme (a week of 2h bars, recomputed every bar) make 34
      cents against the fixed line's 79 — the fixed level keeps better than twice
      what its own sliding length keeps, so "last week's high" is not "an 84-bar
      high" with a calendar costume.
    * **It is not a plateau, and that is the honest caveat.** The one-step probe
      finds the daily period at minus a cent and the sweep arm at minus 0.7 cents,
      so 2 of 7 neighbours lose and the worst keeps none of the centre's edge. It
      also runs at **0.84 trades a week** — under the owner's 0.5-to-20 band at
      the slow end — and at 3.2% a year it is nowhere near the 20% bar. Recorded as
      measured and rejected, with the two readings worth keeping: the weekly break
      is a real level effect and the daily line is not.
    * Across coins the same cell reads +0.124R on bitcoin (5 of 6 stretches, the
      only 5-of-6 of the three), +0.194 ether and +0.078 solana, graded UNPROVEN
      because bitcoin's own fold count caps it.
    """
    N = len(bars)
    pos = [0] * N
    if N < 8:
        return pos
    arm = str(arm).lower()
    if arm not in ("sweep", "break"):
        raise ValueError("arm must be sweep or break, got %r" % (arm,))
    p = str(period).upper()
    if p not in ("D", "W"):
        raise ValueError("period must be D or W, got %r" % (period,))
    fixed = str(align).lower() != "off"
    cap = max(0, int(max_bars))
    share = PRIOR_PERIOD_WARMUP

    ext = _period_extremes(bars, p)
    # The typical length of a completed period on THIS tape, in bars. A weekly
    # level on a 1-hour series is 168 bars; on 4-hour bars it is 42. Both the
    # warm-up floor and the sliding control's own window read from it, so neither
    # is a number invented for one frame.
    have = sorted(v["n"] for v in ext.values() if v["n"] >= 2)
    span = have[len(have) // 2] if have else 0
    if span < 2:
        return pos

    # Sliding extreme for the control: the highest high of the previous `span`
    # bars, ending on bar i-1. Never reads bar i.
    slide_hi = [0.0] * N
    slide_lo = [0.0] * N
    if not fixed:
        for i in range(1, N):
            a = max(0, i - span)
            w = bars[a:i]
            slide_hi[i] = max(x["h"] for x in w)
            slide_lo[i] = min(x["l"] for x in w)

    side, held, level = 0, 0, 0.0
    spent_hi, spent_lo = False, False
    cur_period = None
    for i in range(N):
        b = bars[i]
        c = b["c"]
        k = _period_key(b["t"], p)
        if k != cur_period:
            # A new period: the line it was drawn from is replaced here, so
            # nothing carries across the boundary and every level is fresh.
            cur_period, side, held = k, 0, 0
            spent_hi, spent_lo = False, False
        if side != 0:
            held += 1
            failed = (c < level) if side > 0 else (c > level)
            if failed or (cap and held >= cap):
                side, held = 0, 0
            pos[i] = side
            continue
        if fixed:
            prev = ext.get(k - 1)
            if prev is None or prev["n"] < max(2, share * span):
                pos[i] = 0           # no honest completed period to draw from
                continue
            hi_lv, lo_lv = prev["hi"], prev["lo"]
        else:
            hi_lv, lo_lv = slide_hi[i], slide_lo[i]
            if hi_lv <= 0 or lo_lv <= 0:
                pos[i] = 0
                continue
        prev_c = bars[i - 1]["c"] if i else c
        want, lvl = 0, 0.0
        if arm == "sweep":
            if not spent_hi and b["h"] > hi_lv and c < hi_lv:
                want, lvl, spent_hi = -1, hi_lv, True
            elif not spent_lo and b["l"] < lo_lv and c > lo_lv:
                want, lvl, spent_lo = 1, lo_lv, True
        else:
            if not spent_hi and prev_c <= hi_lv < c:
                want, lvl, spent_hi = 1, hi_lv, True
            elif not spent_lo and prev_c >= lo_lv > c:
                want, lvl, spent_lo = -1, lo_lv, True
        if want:
            side, held, level = want, 0, lvl
            pos[i] = side
            continue
        pos[i] = 0
    return pos


def fam_displacement_zone(bars, arm="zone", disp_atr=0.5, body=0.5, look=10,
                          zone_age=240, max_bars=24, fvg=False, **_):
    """Buy a return to the last opposite candle before a move — validated by SIZE.

    Lead (Viprasol, "Viprasol Institutional Order Blocks Levels", TradingView
    bCWKppa2, queued 2026-12-08 by the discovery sweep). Its own definition is
    sharp and it is not the one this file already trades: *"Here an order block is
    defined by the move it started. The zone is the last opposite candle before
    the move, and it only counts when the move away from it is large (measured in
    ATR) and, in the default mode, made of strong-bodied candles."*

    **What that adds to `order_block`.** The family already here finds its origin
    candle the same way — search back for the last opposite candle — but it only
    looks after a **break of a confirmed swing**, so structure decides when a zone
    exists. This lead says structure is not needed at all: a zone exists wherever
    a move was big enough, whether or not any swing broke, and a move that crosses
    a swing level while being *small* is not a displacement at all. That is the
    difference between "price broke a line" (which `swing_structure`, `sr_break`
    and `order_block` already measure) and "price moved with force" (which nothing
    here measures). `fvg` is the other neighbour and it is a different object
    again: a gap is a price nobody traded, and the script's own text says a fair
    value gap is a *tag* on a displacement zone, not its definition.

    Three arms, each a complete rule on the same tape, the same exits and the same
    entry trigger, so a difference is attributable to the one thing that changed:

      * ``arm="zone"`` — the lead. A zone exists only where the move away from the
        origin candle cleared ``disp_atr`` x ATR and its candles had bodies of at
        least ``body`` of their range. The trade is the return: price comes back
        into the zone and closes back out on the zone's side, i.e. the zone held.
      * ``arm="raw"`` — **the control**, and it deletes exactly one thing: the size
        requirement. The move is still required (consecutive same-direction
        candles), the origin search is identical, the exits are identical, only
        the ATR floor and the body floor are gone. So "the move was big" is
        charged against "a move happened", which is the only comparison that can
        tell a displacement zone from a zone drawn at every bar.
      * ``arm="anti"`` — **the mirror**: the identical zones, entered on the close
        that *fails* them (a break of the zone instead of a hold of it). If this
        earns what the lead earns, "the zone held" is a story about the tape
        moving, and the direction carries nothing.

    ``fvg=True`` is the script's own optional narrowing — keep only zones whose
    displacement left a three-candle fair value gap — and is measured as its own
    setting so the tag is charged rather than assumed to help.

    Causality. A zone is created by the move that *confirmed* it and is therefore
    known only at that move's last bar close; entries are read from the next bar
    on. The origin candle is at or before the run, the ATR is the standard
    trailing one, and `run` fills every decision at the next open. A zone is
    spent the first time it is traded, and it dies when a close goes beyond its
    far edge (the script's own invalidation) or after ``zone_age`` bars.

    Exits are the zone failing (a close beyond the far edge), ``max_bars`` as a
    time stop, and `run`'s catastrophe stop. No profit target, so the three arms
    share one payoff shape.

    **Measured 2026-12-08 on BTC over 2,000 days at Pionex costs**, dollars a
    typical trade net of fees, funding and spread (re-runnable with ``experiment
    --family displacement_zone --timeframe 240 --params arm=zone,disp_atr=0.5,body=0.5,max_bars=24``).
    The lead's central sentence is false on this tape, and the way it fails is
    monotone rather than noisy:

    * **Requiring the move to be big makes the rule worse, in proportion to how
      big.** 4h, the lead's own numbers: the displacement floor at 0 makes minus 9
      cents a trade, at 0.25 minus 3, at the script's own 0.5 minus 27, and at a
      full ATR minus 50. The strong-candle floor does the same: 0.3 makes +3 cents
      and 0.7 makes minus 78 with **0 of 6 stretches**. So the ordering is not
      "the gate does not help" but "the gate is the edge" — every unit of it
      removes money, which is what a rule whose claim is inverted looks like.
    * **What does pay is the same zone book with the size floor deleted
      (`arm="raw"`).** 4h: **45 cents a trade over 655 trades (2.3 a week), +29.6%
      over 2,000 days, 4 of 6 stretches, 20% worst drawdown.** That is the control
      the claim is charged against, and it beats the lead by 72 cents a trade —
      so "a move happened and price came back" carries information here and "the
      move was a displacement" throws it away.
    * **It does not survive the neighbourhood either.** The probe walks 11
      one-step neighbours of the lead: 7 lose money, the ATR floor and the body
      floor both fall off, and the only two that pay are the raw arm (+4.6 cents)
      and the mirror (+5.4). Recorded as measured and rejected.
    * **Across coins the raw book does not travel:** +0.075R on bitcoin (5 of 6
      stretches) but -0.002 ether (2 of 6) and +0.022 solana (3 of 6), graded
      UNPROVEN. So even the paying arm is a bitcoin reading, and the family's
      verdict is a rejection on the lead's own terms rather than a promotion of
      its control.
    """
    N = len(bars)
    pos = [0] * N
    if N < 12:
        return pos
    arm = str(arm).lower()
    if arm not in ("zone", "raw", "anti"):
        raise ValueError("arm must be zone/raw/anti, got %r" % (arm,))
    raw_arm = arm == "raw"
    anti = arm == "anti"
    cap = max(0, int(max_bars))

    # The zone book is computed BEFORE the position walk and never consulted by
    # it. That is structural, not stylistic: learning zones inside the trading
    # loop made the book a function of the trades already taken, so a
    # confirmation that arrived while a position was open was silently dropped
    # and the same tape offered different levels depending on the previous entry.
    # A separate pass cannot have that defect.
    book = _displacement_zones(bars, need_disp=0.0 if raw_arm else disp_atr,
                               body=0.0 if raw_arm else body, look=look, fvg=fvg,
                               age_cap=max(0, int(zone_age)))

    side, held, z_top, z_bot = 0, 0, 0.0, 0.0
    k = 0
    _lo = 0                 # oldest zone that could still be live (see the scan below)
    # a zone cannot outlive its age cap; one bar of slack for the confirmation offset
    age_window = max(1, int(zone_age)) + 1 if int(zone_age or 0) > 0 else N
    spent: set = set()
    for i in range(N):
        b = bars[i]
        c = b["c"]
        # Zones confirmed strictly BEFORE this bar are knowable as levels to trade
        # against. A zone confirmed at this bar's own close is not: the entry
        # decision is taken on the same close, so trading it would let a bar return
        # to a level its own close had just created. The book is ordered, so one
        # advancing cursor is enough.
        while k < len(book) and book[k]["at"] < i:
            k += 1

        # --- 1. the decision on this bar ------------------------------------
        if side != 0:
            held += 1
            failed = (c < z_bot) if side > 0 else (c > z_top)
            if failed or (cap and held >= cap):
                side, held = 0, 0
            pos[i] = side
            continue
        best = None
        # SCAN ONLY THE ZONES THAT CAN STILL BE ALIVE. This loop used to walk
        # `range(k)` - every zone ever created - which on a 5-minute chart is 78,550
        # zones x 576,217 bars = 45 billion iterations, measured at **646 seconds for
        # one cell**. That single family is what pushed ticks past the wrapper's 275s
        # kill (fires at 242s, -45s left, then a hard timeout).
        #
        # The book is sorted by `at` and every zone's lifetime is bounded by
        # `zone_age` (measured: max lifetime 241 bars with age_cap=240, p99 241). So at
        # bar i a zone older than `i - age_cap - 1` cannot be live, and the scan is
        # `lo..k` where lo is found by a cursor. Live window measured at 29-35 zones
        # instead of 78,550 - and the picks are IDENTICAL, because every zone the loop
        # skips would have been rejected by the `z["dead"] <= i` test anyway.
        while _lo < k and book[_lo]["at"] < i - age_window:
            _lo += 1
        for zi in range(_lo, k):
            if zi in spent:
                continue
            z = book[zi]
            if z["dead"] <= i:
                continue                        # closed through or aged out
            top, bot, d = z["top"], z["bot"], z["dir"]
            if not (b["l"] <= top and b["h"] >= bot):
                continue                        # price did not return into it
            ok = (c >= top) if d > 0 else (c <= bot)
            if anti:
                ok = (c < bot) if d > 0 else (c > top)
            if not ok:
                continue
            dist = abs(c - ((top + bot) / 2.0))
            if best is None or dist < best[0]:
                best = (dist, zi)
        if best is not None:
            z = book[best[1]]
            spent.add(best[1])                  # a zone is one trade
            side, held = (z["dir"] if not anti else -z["dir"]), 0
            z_top, z_bot = z["top"], z["bot"]
        pos[i] = side
    return pos


def _displacement_zones(bars, need_disp=0.5, body=0.5, look=10, fvg=False,
                        age_cap=0):
    """Every zone a displacement run confirms, in the order it becomes knowable.

    Returns ``[{"at": bar_index, "top", "bot", "dir", "dead"}, ...]`` where ``at``
    is the bar at whose CLOSE the zone was confirmed and ``dead`` is the first bar
    at which it may no longer be traded (its far edge was closed through, or its
    ``age_cap`` ran out; ``N`` when neither ever happens). Kept apart from
    `fam_displacement_zone` on purpose: the zone book is a property of the tape,
    and computing it in its own pass is what makes it impossible for the levels on
    offer to depend on which trades the rule took.

    A zone is confirmed by a run of same-direction candles ending on bar ``i``,
    whose origin is the last OPPOSITE candle before the run. ``need_disp`` at 0 and
    ``body`` at 0 reproduce the control: the run must still happen and the origin
    must still be opposite to it, but nothing is required of the move's size.
    """
    N = len(bars)
    out: list[dict] = []
    if N < 4:
        return out
    atr = alpha._atr(bars, 14)
    need_disp = max(0.0, float(need_disp or 0.0))
    need_body = max(0.0, float(body or 0.0))
    back = max(1, int(look or 1))
    cap = max(0, int(age_cap or 0))
    # One zone per ORIGIN CANDLE. The script states this as a rule -- "the same
    # origin candle never makes a second zone" -- and without it a single six-bar
    # run emits six zones at six successive closes, all of them the same band, which
    # inflates the zone count and lets a bar be "returning" to a level its own close
    # had just invented.
    seen_origin: set = set()
    for i in range(N):
        a = atr[i]
        if a <= 0:
            continue
        c = bars[i]["c"]
        n_up = n_dn = 0
        for kk in range(i, max(-1, i - back - 1), -1):
            x = bars[kk]
            rng = x["h"] - x["l"]
            strong = (rng > 0 and (x["c"] - x["o"]) / rng >= need_body) \
                if need_body else True
            if x["c"] > x["o"] and strong:
                n_up += 1
            else:
                break
        for kk in range(i, max(-1, i - back - 1), -1):
            x = bars[kk]
            rng = x["h"] - x["l"]
            strong = (rng > 0 and (x["o"] - x["c"]) / rng >= need_body) \
                if need_body else True
            if x["c"] < x["o"] and strong:
                n_dn += 1
            else:
                break
        d, run_start = 0, i + 1
        if n_up and n_up >= n_dn:
            d, run_start = 1, i - n_up + 1
        elif n_dn:
            d, run_start = -1, i - n_dn + 1
        if not d:
            continue
        blk = None
        for kk in range(run_start - 1, max(-1, run_start - 1 - back), -1):
            x = bars[kk]
            if (d > 0 and x["c"] < x["o"]) or (d < 0 and x["c"] > x["o"]):
                blk = kk
                break
        if blk is None or blk in seen_origin:
            continue
        x = bars[blk]
        top, bot = x["h"], x["l"]
        if top <= bot:
            continue
        if need_disp:
            disp = (c - top) if d > 0 else (bot - c)
            if disp < need_disp * a:
                continue
        if fvg:
            gap = False
            for m in range(max(blk + 1, 1), i):
                if (bars[m + 1]["l"] > bars[m - 1]["h"]) if d > 0 \
                        else (bars[m + 1]["h"] < bars[m - 1]["l"]):
                    gap = True
                    break
            if not gap:
                continue
        seen_origin.add(blk)
        out.append({"at": i, "top": top, "bot": bot, "dir": d, "dead": N})
    if not out:
        return out
    # The death of each zone, read forward. A zone dies from the bar AFTER the first
    # close beyond its far edge against the direction that created it, or when its
    # age runs out. Computed here rather than in the trading loop for the same reason
    # the book is: a zone's lifetime is a fact about the tape, not about the
    # positions taken.
    #
    # `dead` is an EXCLUSIVE bound and the "+1" is not cosmetic. That closing bar is
    # precisely the mirror arm's entry — the script's other ending, where the zone
    # gives way — so marking the zone dead *on* it silently deleted the whole mirror
    # (measured: 0 trades at 4 hours). The hold arm cannot be helped by the extra bar
    # either: a close below a long zone's bottom can never satisfy "closed back above
    # the zone's top", so the only arm the extra bar admits is the one it was for.
    for z in out:
        top, bot, d = z["top"], z["bot"], z["dir"]
        limit = (z["at"] + cap + 1) if cap else N
        hit = None
        for j in range(z["at"] + 1, min(limit, N)):
            cj = bars[j]["c"]
            if (cj < bot) if d > 0 else (cj > top):
                hit = j
                break
        z["dead"] = min(hit + 1, limit) if hit is not None else limit
    return out


def fam_swing_zone(bars, pivot=10, confirm="both", wick=2.0, tol=0.5,
                   arm="zone", max_bars=0, **_):
    """Wait for price to revisit a *confirmed swing* and then confirm with a candle.

    Lead (ReubenMiles, "Reversal Zone Intelligence", TradingView YBHL8iKQ, found by
    the discovery sweep on 2026-12-06 and left queued since). The script draws a
    zone around every confirmed swing high and swing low, watches price come back
    to it, and then labels the setup only when a *candle pattern* forms inside the
    zone: a bullish engulfing or a lower-wick rejection for demand, the mirror for
    supply. Three states are tracked per zone (untested, tested, invalidated) and
    the invalidated ones are dropped.

    What is new here, and what is not. The zone is the same confirmed-pivot object
    `structure_levels` already produces and `trend_zones` already trades — a swing
    at bar j is knowable only once `pivot` bars have closed to its right — so the
    zone geometry is not the claim. Neither is "come back to the level": `sr_break`,
    `order_block` and `trend_zones` all measure a return to a level. The claim that
    nothing in this file has measured is the *candle confirmation*: that the shape
    of the bar which arrives at the level says something about whether the level
    holds, over and above merely arriving at it.

    So the candle test is the arm, and its control is a complete rule on the same
    zones, the same swings and the same exits with the candle test deleted:

      * ``arm="zone"``   - the lead: trade on the bar that revisits the zone AND
        prints the confirming candle;
      * ``arm="touch"``  - the identical zones and exits, entered on the first bar
        that revisits the zone with no regard for its shape. This is the control
        the claim cannot answer without: if the candle test adds nothing, this arm
        earns the same money with more trades, and the difference is the test's
        whole contribution.
      * ``arm="anti"``   - entered only when the revisiting bar prints the candle
        the lead would *refuse*. The mirror. A positive reading on the lead's arm
        that is matched or beaten by this one is measuring "a bar arrived", not
        "this bar's shape mattered".

    ``confirm`` selects which patterns count, because the lead ships two and they
    are different objects:

      * ``"engulf"`` - bullish/bearish engulfing: the bar's body fully covers the
        previous bar's body and closes the right way for the zone it is in;
      * ``"wick"``   - rejection: the wick against the zone is at least ``wick``
        times the body, and it closes back on the zone's side;
      * ``"both"`` (default) - either pattern is enough, which is how the script's
        two checkboxes read when both are enabled.

    Causality: a swing at bar j enters the table at bar j + ``pivot`` (see
    `structure_levels`) and a zone is tradable only from there; the pattern reads
    bar i's own open/close and bar i-1's, both closed; the pivot bar's own price is
    the zone's edge. `run` fills at bar i+1's open. A zone is a level and not a
    doorway: each confirmed swing may supply one entry, the same convention
    `trend_zones` uses, so this cannot re-enter the same level every bar.

    Exits are the price trading back through the zone edge by ``tol`` x ATR (the
    level failed), a ``max_bars`` time stop, or the opposite zone firing. Nothing
    here reads a later bar.
    """
    N = len(bars)
    pos = [0] * N
    pv = max(1, int(pivot))
    if N < 2 * pv + 3:
        return pos
    hi, lo, _phi, _plo = structure_levels(bars, pv, N)

    # The swing's own bar index, the identity of a zone. `structure_levels` returns
    # prices only, and two swings at exactly the same price are two different zones
    # — recovering the index from a price CHANGE (the first version of this function)
    # silently merged them, so once price had set a low at some level every later
    # low at that same price was the same used-up zone and the rule stopped opening
    # trades entirely after March 2023 on BTC 1h. Walked here from the same pivot
    # test, so the identity and the level cannot disagree about which swing they are.
    lo_id, hi_id = [-1] * N, [-1] * N
    _lk = _hk = -1
    for i in range(N):
        j = i - pv
        if j >= pv:
            left, right = bars[j - pv:j], bars[j + 1:j + pv + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    _hk = j
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    _lk = j
        lo_id[i], hi_id[i] = _lk, _hk

    atr = alpha._atr(bars, 14)
    mode = str(arm).lower()
    wants = str(confirm).lower()
    tol_f = max(0.0, float(tol))
    wick_f = max(0.0, float(wick))
    cap = max(0, int(max_bars))

    def body(b):
        return abs(b["c"] - b["o"])

    def rng(b):
        return max(b["h"] - b["l"], 1e-12)

    def bull_engulf(i):
        if i < 1:
            return False
        a, b = bars[i - 1], bars[i]
        return (b["c"] > b["o"] and a["c"] < a["o"]
                and b["c"] >= a["o"] and b["o"] <= a["c"])

    def bear_engulf(i):
        if i < 1:
            return False
        a, b = bars[i - 1], bars[i]
        return (b["c"] < b["o"] and a["c"] > a["o"]
                and b["c"] <= a["o"] and b["o"] >= a["c"])

    def bull_wick(i):
        b = bars[i]
        low_wick = min(b["o"], b["c"]) - b["l"]
        return (low_wick >= wick_f * body(b) and b["c"] >= b["o"]
                and low_wick / rng(b) > 0.5)

    def bear_wick(i):
        b = bars[i]
        up_wick = b["h"] - max(b["o"], b["c"])
        return (up_wick >= wick_f * body(b) and b["c"] <= b["o"]
                and up_wick / rng(b) > 0.5)

    def bull_ok(i):
        if wants == "engulf":
            return bull_engulf(i)
        if wants == "wick":
            return bull_wick(i)
        return bull_engulf(i) or bull_wick(i)

    def bear_ok(i):
        if wants == "engulf":
            return bear_engulf(i)
        if wants == "wick":
            return bear_wick(i)
        return bear_engulf(i) or bear_wick(i)

    side, held = 0, 0
    entry_lvl = 0.0
    used_lo = used_hi = -1        # one entry per swing, tracked by its bar index
    lo_key = hi_key = -1
    last_lo = last_hi = None
    for i in range(1, N):
        # The identity of the swing each level came from, so a zone is spent once.
        lo_key, hi_key = lo_id[i], hi_id[i]
        last_lo, last_hi = lo[i], hi[i]
        b = bars[i]
        a = atr[i]
        if a <= 0:
            pos[i] = side
            continue
        if side != 0:
            held += 1
            # The level failed: price closed back through the edge it was bought at.
            # The exit. The lead is an *indicator*: it draws zones and labels a
            # confirming candle, and says nothing about when to leave. An exit is
            # therefore supplied here and stated, because "hold until the level
            # fails" was measured and is not a rule: a long opened in mid-2021 that
            # never closed held the single position for three years, and every fold
            # after early 2023 was empty. Three ways out, all on closed bars:
            #   * the next confirmed level the other way, the natural target the
            #     lead's own drawing implies;
            #   * the level failed, i.e. a close back through the edge it was
            #     bought at, by `tol` x ATR;
            #   * the time stop (`max_bars`, default 48 bars), which is not optional
            #     here: a zone rule with no clock is a buy-and-hold in disguise.
            target = last_hi if side > 0 else last_lo
            reached = ((side > 0 and target is not None and b["h"] >= target)
                       or (side < 0 and target is not None and b["l"] <= target))
            failed = (side > 0 and b["c"] < entry_lvl - tol_f * a) or \
                     (side < 0 and b["c"] > entry_lvl + tol_f * a)
            if reached or failed or (cap and held >= cap):
                side, held = 0, 0
        if side == 0:
            if last_lo is not None and lo_key != used_lo:
                at_zone = b["l"] <= last_lo + tol_f * a
                if at_zone:
                    take = False
                    if mode == "touch":
                        take = True
                    elif mode == "anti":
                        take = bear_ok(i)
                    else:
                        take = bull_ok(i)
                    if take:
                        side, held, entry_lvl, used_lo = 1, 0, last_lo, lo_key
            if side == 0 and last_hi is not None and hi_key != used_hi:
                at_zone = b["h"] >= last_hi - tol_f * a
                if at_zone:
                    take = False
                    if mode == "touch":
                        take = True
                    elif mode == "anti":
                        take = bull_ok(i)
                    else:
                        take = bear_ok(i)
                    if take:
                        side, held, entry_lvl, used_hi = -1, 0, last_hi, hi_key
        pos[i] = side
    return pos


def fam_squeezebox(bars, fast=21, slow=34, k=2.0, min_squeeze=2, confirm="full",
                   mom_len=3, mom_smooth=3, max_bars=0, box_life=96, **_):
    """Trade the break of a *box drawn around a contraction*, not a band touch.

    Lead (KingDonut, "SqueezeBox", TradingView EjCYxGPB, queued 2026-12-06 from the
    script library). Its claim has three parts and each is a different object from
    anything already in this file:

      1. **A box, not a level.** Price is wrapped by two Bollinger bands built on an
         *ALMA* basis — a fast 21-bar band and a slow 34-bar band. A "squeeze
         candle" is one where **both** bands are closing in at once. After
         `min_squeeze` such candles in a row the script freezes a box at the *fast*
         band's edges. While the box is forming the edges may tighten but may
         never widen: the box is a memory of the tightest width seen, which is what
         makes it a level rather than a moving band.
      2. **A confirmed break needs all of it.** A close outside the box is only a
         candidate ("yellow" in the script). It becomes a trade when *both* bands
         are **expanding** on that bar (volatility opening up) **and** the script's
         "noise reduction" reading agrees: bar-to-bar log returns, z-scored against
         their own recent history and smoothed with three stacked EMAs, must be
         above zero for a long and below zero for a short.
      3. **A stale box dies.** A box that sits past `box_life` bars without being
         broken is dropped, and one whose edges have crossed is dead.

    Why this is a family and not a parameter on `vol_squeeze`: that rule asks "was
    ATR in the bottom slice of its own recent range before this channel break" — a
    *percentile of one volatility measure*, evaluated on the breakout bar. This one
    asks "are two independently-averaged bands simultaneously narrowing", which is
    a statement about the *slope of the band width*, and then freezes the answer as
    a two-sided price level. A band can sit in the bottom quartile of ATR ranks
    while widening, and a box can exist while ATR ranks mid-range, so the two rules
    genuinely disagree on the same bar.

    The controls, because a filter that is never asked to justify itself is
    decoration (doctrine: reject-by-default):

      * ``confirm="close"`` — the identical box, entered on the very same close
        outside it, with the band-expansion and momentum requirements **deleted**.
        Whatever `full` earns above this is what the confirmation is worth.
      * ``min_squeeze=0`` — the identical entry logic with the contraction
        requirement deleted, so a box is frozen on every bar. This is the ungated
        control: it says whether trading boxes at all beats the same break logic on
        an uncontracted tape.
      * ``confirm="expand"`` and ``confirm="momentum"`` — each half of part 2 on its
        own, so a positive reading cannot be credited to "confirmation" when only
        one of its two halves is doing the work.

    Measured 2026-12-06 (BTC 1-hour bars, 2,000 days, maker entry / taker exit):
    **the momentum half never rejects anything.** On all 923 bars where both bands
    expand and price closes outside the box, the smoothed z-score already agreed
    with the break's direction — 0 disagreements — so ``full`` and ``expand``
    produce byte-identical decisions on three symbols. The two-part confirmation
    the script advertises is, in practice, one gate: the band expansion. The
    momentum reading is kept as its own arm because that is a fact about this tape
    rather than about the rule, and an arm that can never fire is worth measuring
    once so nobody credits it twice.

    Causality: the ALMA bases, the band widths, the squeeze run length, the frozen
    box edges and the momentum reading for bar i all use bars <= i, and the decision
    is that bar's close. `run` fills at the next open. A box's edges never widen
    once frozen, so a break cannot be judged against a level that only became
    knowable later.

    Exits: a close back through the edge that was broken (the break failed), the
    catastrophe stop owned by `run`, or `max_bars` after entry when it is non-zero.
    There is no target: the lead has none, and inventing one here would make this
    family's number incomparable with the rest of the file.
    """
    N = len(bars)
    pos = [0] * N
    if N < max(int(fast), int(slow)) + 4:
        return pos
    closes = [b["c"] for b in bars]
    bf = alma(closes, int(fast))
    sdf = rolling_sd(closes, int(fast))
    sds = rolling_sd(closes, int(slow))
    kf = float(k)
    # A band's WIDTH is exactly 2k standard deviations of the closes — the basis
    # cancels out of it — so the squeeze test and the expansion test read the
    # widths, while the box's own edges need the ALMA basis as well.
    wf = [2.0 * kf * sdf[i] for i in range(N)]
    ws = [2.0 * kf * sds[i] for i in range(N)]
    fast_lo = [bf[i] - kf * sdf[i] for i in range(N)]
    fast_hi = [bf[i] + kf * sdf[i] for i in range(N)]

    # --- the noise-reduction reading: z of the log return, smoothed 3x ---------
    # Three stacked EMAs is the lead's own pipeline. `mom_smooth=0` is its "switch
    # it off" setting, which the queue measures as its own cell so the smoothing's
    # lag can be judged rather than assumed.
    mom = [0.0] * N
    if int(mom_len) > 0:
        ret = [0.0] * N
        for i in range(1, N):
            prev = closes[i - 1]
            ret[i] = math.log(closes[i] / prev) if prev > 0 and closes[i] > 0 else 0.0
        look = max(64, int(mom_len) * 32)
        s, s2 = 0.0, 0.0
        z = [0.0] * N
        for i in range(N):
            v = ret[i]
            s += v
            s2 += v * v
            if i >= look:
                old = ret[i - look]
                s -= old
                s2 -= old * old
            kk = min(i + 1, look)
            mean = s / kk
            var = s2 / kk - mean * mean
            sd = math.sqrt(var) if var > 0 else 0.0
            z[i] = (v - mean) / sd if sd > 1e-12 else 0.0
        for _ in range(max(0, int(mom_smooth))):
            z = ema(z, max(1, int(mom_len)))
        mom = z

    mode = str(confirm).lower()
    want_sq = max(0, int(min_squeeze))
    life = max(1, int(box_life))
    cap = max(0, int(max_bars))

    side, held, exit_px = 0, 0, 0.0
    # The live box. It is frozen when a squeeze run completes and never widens
    # afterwards; it dies when price closes back through the edge it broke, when
    # it has sat unbroken for `box_life` bars, or when a new squeeze replaces it.
    box_lo = box_hi = 0.0
    box_left = 0
    # The squeeze run in progress: how many consecutive narrowing bars, and the
    # tightest fast-band edges seen since the run began ("drawn back to where the
    # squeeze began", as the script puts it).
    run = 0
    run_lo = run_hi = 0.0

    for i in range(1, N):
        # --- the squeeze run: both bands narrowing against the previous bar ----
        narrow = wf[i] < wf[i - 1] and ws[i] < ws[i - 1]
        if narrow:
            if run == 0:
                run_lo, run_hi = fast_lo[i], fast_hi[i]
            else:
                run_lo = max(run_lo, fast_lo[i])
                run_hi = min(run_hi, fast_hi[i])
            run += 1
        else:
            run = 0

        if side != 0:
            held += 1
            failed = (closes[i] < exit_px) if side > 0 else (closes[i] > exit_px)
            box_left = max(0, box_left - 1)
            if failed or (cap and held >= cap) or box_left == 0:
                side = 0
            pos[i] = side
            continue

        # --- arm a box once a run is long enough -------------------------------
        # `min_squeeze=0` is the ungated control: there is no run to wait for, so
        # the "box" is simply this bar's fast band and the rule degenerates to a
        # band breakout on an uncontracted tape — which is exactly the comparison
        # the control exists to make.
        if want_sq == 0:
            box_lo, box_hi, box_left = fast_lo[i], fast_hi[i], life
        elif run >= want_sq and box_left == 0:
            box_lo, box_hi, box_left = run_lo, run_hi, life
        if box_lo >= box_hi:
            box_lo, box_hi = 0.0, 0.0
            pos[i] = 0
            continue
        if not box_left:
            pos[i] = 0
            continue
        box_left -= 1

        # --- a candidate break ------------------------------------------------
        # A close outside an unbroken box is the script's "yellow" state: the
        # level stays on watch, so an unconfirmed break does not delete it and a
        # confirmation on a later bar can still take the trade.
        d = 1 if closes[i] > box_hi else (-1 if closes[i] < box_lo else 0)
        if not d:
            pos[i] = 0
            continue
        expanding = wf[i] > wf[i - 1] and ws[i] > ws[i - 1]
        agreeing = (mom[i] > 0) if d > 0 else (mom[i] < 0)
        if mode == "full" and not (expanding and agreeing):
            pos[i] = 0
            continue
        if mode == "expand" and not expanding:
            pos[i] = 0
            continue
        if mode == "momentum" and not agreeing:
            pos[i] = 0
            continue
        # `close` mode deliberately requires neither: it is the control.

        side, held = d, 0
        # Invalidation is a close back through the edge the trade broke out of:
        # the box contained price after all.
        exit_px = box_hi if d > 0 else box_lo
        pos[i] = side
    return pos


# A family whose knobs are not (yet) in the validation area's declared surface
# grid. The stability surface can only probe the stop axis for these, so a
# parameter spike would not be caught — that is a real gap, and this table is the
# honest place to say so rather than let `surface` silently return a half-probe.
# Every entry must name a reason; `tests_regress` also requires registry evidence
# that the family was measured, so "exempt" can never mean "never looked at".
#
# swing_structure's row was deleted on 2026-12-02: the validation area declared its
# n/max_bars/structure axes and the surface now walks 7 neighbours, so the text
# was false. A table that describes a gap that no longer exists is worse than an
# empty one — it hides the next one.
NO_PARAM_AXES = {
    "psar": "its only knobs are the fixed Wilder constants, not searched here",
    "rsi_confirm": "high/max_bars axes are owed to the validation area (surface grid)",
    "trail_ride": ("on the frames it wins on (4h) it needs a 2-knob grid in the validation "
                   "area before a spike can be refused; on the scalp frames it wins on "
                   "nothing, so a surface probe there would grade a rule already refused"),
    # Declared here because the axes belong in the validation area's `wf.PARAM_AXES`
    # and this area cannot edit that file. The gap is real and named rather than
    # implied: `pivot`, `vol_mult` and `max_bars` are the three knobs the family
    # turns on, and until validation declares them the surface can only walk the
    # stop. Queued as `surface_axes_liquidity_sweep`; delete this row when it lands.
    "liquidity_sweep": ("pivot/vol_mult/max_bars axes are owed to the validation area; "
                        "until then the surface walks the stop axis alone"),
    # grid_fade arrived 2026-12-03 with its grid in `loop.PARAM_GRID` but no entry
    # in the validation area's `wf.PARAM_AXES`, so the stability surface can walk
    # nothing but the stop. The two knobs that matter are `step_atr` (how far from
    # the anchor the grid buys) and `target_atr` (what it takes off the table) —
    # and `target_atr=0` is the control arm the whole family exists to be measured
    # against. Owning area for the axes is validation; this row goes when they land.
    "grid_fade": ("step_atr/target_atr/anchor axes are owed to the validation area; "
                  "until then the surface walks the stop axis alone"),
    # fib_retrace arrived 2026-12-03 with `depth`/`swing`/`max_bars` in the queue
    # grid but no entry in the validation area's `wf.PARAM_AXES`, so the surface can
    # walk nothing but the stop. `depth` is the knob the whole lead is about — and
    # `random_depth` is the control that says whether any depth is special — so a
    # stop-only probe here would grade the one axis that carries no idea. Owning
    # area for the axes is validation; this row goes when they land.
    "fib_retrace": ("depth/swing/max_bars axes are owed to the validation area; "
                    "until then the surface walks the stop axis alone"),
    # order_block arrived 2026-12-03 with `pivot`/`block`/`retest_bars` in the
    # queue grid but no entry in the validation area's `wf.PARAM_AXES`. `retest`
    # is the knob the lead is entirely about (on = wait for the origin candle,
    # off = take the break), so a stop-only probe would grade the rule with its
    # only idea withheld. Owning area for the axes is validation.
    "order_block": ("pivot/block/retest_bars axes are owed to the validation area; "
                    "until then the surface walks the stop axis alone"),
    # choch_sweep arrived 2026-12-03 with `n`/`arm`/`max_bars` in the queue grid but
    # no entry in the validation area's `wf.PARAM_AXES`. `arm` is the knob the lead
    # is entirely about — the same break, the same sweep, with only the composition
    # changing — so a stop-only probe would grade the rule with its one idea
    # withheld. Owning area for the axes is validation.
    "choch_sweep": ("n/arm/max_bars axes are owed to the validation area; "
                    "until then the surface walks the stop axis alone"),
    # gmma arrived 2026-12-03 with `arm`/`max_bars` in the queue grid but no entry
    # in the validation area's `wf.PARAM_AXES`. `arm` is the knob the entire lead
    # is about — `pair` is the one-line-per-cluster control, `avg` and `full` the
    # two readings of cluster breadth — so a stop-only probe would grade the rule
    # with its one idea withheld. Owning area for the axes is validation.
    "gmma": ("arm/max_bars axes are owed to the validation area; "
             "until then the surface walks the stop axis alone"),
    # drift_trend arrived 2026-12-04 with `arm`/`qr`/`horizon`/`thresh` in the
    # queue grid but no entry in the validation area's `wf.PARAM_AXES`, so the
    # surface can walk nothing but the stop. `arm` is the knob the lead is
    # entirely about (filter vs a plain average of the same memory) and `horizon`
    # is the one the author says carries the read, so a stop-only probe would
    # grade the rule with both of its ideas withheld. Owning area for the axes is
    # validation; this row goes when they land.
    "drift_trend": ("arm/qr/horizon/thresh axes are owed to the validation area; "
                    "until then the surface walks the stop axis alone"),
    # sweep_grade arrived 2026-12-03 with `arm`/`look`/`max_bars` in the queue grid
    # but no entry in the validation area's `wf.PARAM_AXES`. `arm` IS the lead —
    # `off` is the ungraded control, `top` and `bottom` the two graded readings —
    # so a stop-only probe would grade the family with its whole question withheld.
    # Owning area for the axes is validation.
    "sweep_grade": ("arm/look/max_bars axes are owed to the validation area; "
                    "until then the surface walks the stop axis alone"),
    # session_map arrived 2026-12-03 with `arm`/`barrier`/`epoch` in the queue grid
    # but no entry in the validation area's `wf.PARAM_AXES`. `arm` and `barrier`
    # are the entire lead (the setup's payoff is asymmetric, so the seeded null and
    # the mirror direction are what decide it), so a stop-only probe would grade
    # the family with every control withheld. Owning area for the axes is
    # validation, and the cross-area coupling (surface_grid_cross_area_coupling)
    # means this row goes in a families-area edit once those axes land.
    "session_map": ("arm/barrier/epoch axes are owed to the validation area; "
                    "until then the surface walks the stop axis alone"),
    # supertrend arrived 2026-12-04 with `arm`/`mult`/`n` in the queue grid but no
    # entry in the validation area's `wf.PARAM_AXES`. `arm` IS the lead — `band`
    # is the identical ATR channel with the ratchet removed — so a stop-only probe
    # would grade the family with its one idea withheld. Owning area for the axes
    # is validation; this row goes when they land.
    "supertrend": ("arm/mult/n axes are owed to the validation area; "
                   "until then the surface walks the stop axis alone"),
    # wyckoff_break arrived 2026-12-04 with `arm`/`look`/`ar_atr`/`range_life` in
    # the queue grid but no entry in the validation area's `wf.PARAM_AXES`. `arm`
    # is the whole lead (the same range and the same breakdown with the upthrust
    # requirement removed), and `look`/`ar_atr` are what decide whether a range
    # exists at all — a stop-only probe would grade the family with both of its
    # ideas withheld. Owning area for the axes is validation.
    "wyckoff_break": ("arm/look/ar_atr/range_life axes are owed to the validation area; "
                      "until then the surface walks the stop axis alone"),
    # holdout_channel arrived 2026-12-04 with `arm`/`slope`/`width`/`fit`/`test`/`r2`
    # in the queue grid but no entry in the validation area's `wf.PARAM_AXES`.
    # `slope` and `arm` ARE the lead — the flat-band control and the two ways to
    # read an edge — so a stop-only probe would grade the family with both of its
    # ideas withheld. Owning area for the axes is validation.
    # vwap_range arrived 2026-12-04 with `arm`/`gate`/`width`/`wait`/`target_r` in
    # the queue grid but no entry in the validation area's `wf.PARAM_AXES`. `arm`
    # and `gate` ARE the lead — the break-only arm and the anchored-VWAP filter are
    # what the family exists to separate from the retest — so a stop-only probe
    # would grade it with both of its comparisons withheld. Owning area for the
    # axes is validation; this row goes when they land.
    "vwap_range": ("arm/gate/width/wait/target_r axes are owed to the validation area; "
                   "until then the surface walks the stop axis alone"),
    # pivot_break arrived 2026-12-04 with fast/slow/r1/arm/max_bars in the queue
    # grid but no entry in the validation area's `wf.PARAM_AXES`. `arm` IS the
    # lead — the pivot-only and crossover-only halves are what decide whether the
    # pair the author claims is worth anything — and `r1` is the level width that
    # decides whether a day can clear its range at all, so a stop-only probe would
    # grade the rule with its whole comparison withheld. Owning area for the axes
    # is validation; this row goes when they land.
    "pivot_break": ("fast/slow/r1/arm/max_bars axes are owed to the validation area; "
                    "until then the surface walks the stop axis alone"),
    "holdout_channel": ("arm/slope/width/fit/test/r2 axes are owed to the validation area; "
                        "until then the surface walks the stop axis alone"),
    # sr_break arrives 2026-12-05 with `body`/`arm`/`max_bars` in the queue grid but
    # no entry in the validation area's `wf.PARAM_AXES`. `body` IS the lead — 0 is
    # the identical break with the anti-wick gate deleted — so a stop-only probe
    # would grade the family with its whole question withheld. Owning area for the
    # axes is validation; this row goes when they land.
    "sr_break": ("body/arm/pivot/max_bars axes are owed to the validation area; "
                 "until then the surface walks the stop axis alone"),
    # ribbon_retest arrived 2026-12-07 with `look`/`arm`/`tide`/`wait`/`slope`/
    # `exit_mode` in the queue grid but no entry in the validation area's
    # `wf.PARAM_AXES`. `arm` and `tide` ARE the leads — the breakout arm and the
    # ribbon-deleted arm are the two controls the whole family exists to be
    # measured against — so a stop-only probe would grade it with both comparisons
    # withheld. Owning area for the axes is validation; this row goes when they land.
    "ribbon_retest": ("look/arm/tide/wait/slope/exit_mode axes are owed to the "
                      "validation area; until then the surface walks the stop axis alone"),
    # trend_zones arrives 2026-12-05 with `arm`/`mult`/`pivot`/`tol` in the queue
    # grid but no entry in the validation area's `wf.PARAM_AXES`. `arm` IS the
    # lead — the flip control is the supertrend rule itself — and `mult`/`pivot`
    # are the two knobs that decide whether a zone ever gets reached, so a
    # stop-only probe would grade the family with every one of its ideas withheld.
    # Owning area for the axes is validation; this row goes when they land.
    "trend_zones": ("arm/mult/pivot/tol axes are owed to the validation area; "
                    "until then the surface walks the stop axis alone"),
    # dealing_range arrives 2026-12-05 with `src`/`arm`/`lo`/`hi`/`exit_at` in the
    # queue grid but no entry in the validation area's `wf.PARAM_AXES`. `src` and
    # `arm` ARE the lead — the swing range against the rolling one, and the
    # published discount-buy against its mirror — and `lo`/`hi` are the slice
    # width that decides whether a zone is ever reached, so a stop-only probe
    # would grade the family with every one of its ideas withheld. Owning area
    # for the axes is validation; this row goes when they land.
    "dealing_range": ("src/arm/lo/hi/exit_at/swing/look axes are owed to the validation "
                      "area; until then the surface walks the stop axis alone"),
}


def fam_london_breakout(bars, arm="break", session_h=7, range_h=1, flatten_h=21,
                        clock="on", max_bars=0, **_):
    """Break — or fade — the range the first hour of London leaves behind.

    Lead (queued 2026-12-08 as `london_breakout`, the one idea this file had not
    built): 07:00-08:00 UTC is the hour the European session opens. Overnight
    orders are already on the book, the Asian range has been built, and the first
    hour of real flow draws a high and a low that the rest of the day is then
    judged against. The published rule is the close through that hour's high or
    low, with the other side of the hour as the stop.

    **Why this is a new object here.** `session_sweep` also reads a clock-formed
    range (the Asian one), but it fades a *wick* poking back through the edge —
    it bets the level holds. This family asks the opposite question about the same
    kind of object: does the edge *give way*. `arm="break"` is the lead and
    `arm="fade"` is the mirror on the identical range, bars and exits, so "the
    London hour's edge is a level" and "the London hour's edge is a trigger" are
    two readings of one measurement instead of two rules whose differences could
    be exits. Everything else here that breaks a level — `keltner_break`,
    `donchian_trail`, `range_fade`, `prior_extreme` — draws that level from price
    structure or from the previous period's extremes; none of them can say whether
    the *first hour of a named session* is what makes the level. `hour_drift`
    reads the clock but never a level.

    ``clock="off"`` is the control and deletes exactly one thing: the fixed hour.
    The range becomes the same number of preceding bars, recomputed every bar, and
    everything else — which side armed the break, how a position is scratched,
    when the day flattens — is identical. If the fixed London window earns what
    the rolling window earns, "London's first hour" is a rolling channel in a
    clock costume, and every channel family above already measures that object.

    Exits and causality. The range is built only from bars that OVERLAP the
    window — on hourly and finer charts those are the bars whose open falls
    inside it, which is the convention every session rule here already uses; on a
    4-hour chart no bar opens inside a one-hour window, so the single 04:00 bar
    that contains the London open is the range. It is only read after those bars
    have closed, so no bar sees a high that had not printed yet. A close back
    beyond the far edge is the
    structural invalidation, which is what "stop at the opposite side" means once
    it is expressed as a target position: a family returns one position per bar
    and cannot book a fill the engine never priced, so this is a CLOSE through
    the edge, and the ATR catastrophe stop in `run` is the intrabar guard. The
    fade arm's invalidation is the mirror image — a second close beyond the edge
    it faded — because its bet is that the break fails, not that the far side
    holds. One break per side per day (a broken edge has been spent), positions
    flatten at `flatten_h` UTC, and `max_bars` is an optional time stop. On daily
    and slower charts no bar ever sits inside the window, so the family stands
    down and the cell records "no trades" rather than a fabricated reading.
    """
    N = len(bars)
    pos = [0] * N
    if N < 8:
        return pos
    step_h = (bars[1]["t"] - bars[0]["t"]) / 3_600_000.0
    if step_h <= 0:
        return pos
    hours = _hour_of_day(bars)
    span = max(1, int(round(float(range_h) / step_h)))
    use_clock = str(clock).lower() != "off"
    day = [int(b["t"]) // 86_400_000 for b in bars]
    cur_day = None
    hi = lo = None
    fired_long = fired_short = False
    held, trig, age = 0, 0, 0
    for i in range(N):
        if day[i] != cur_day:
            cur_day = day[i]
            hi = lo = None
            fired_long = fired_short = False
        bar_open = hours[i] * 60.0
        bar_close = bar_open + step_h * 60.0
        if use_clock and bar_open < (session_h + range_h) * 60.0 and bar_close > session_h * 60.0:
            hi = bars[i]["h"] if hi is None else max(hi, bars[i]["h"])
            lo = bars[i]["l"] if lo is None else min(lo, bars[i]["l"])
            pos[i] = 0
            held, trig, age = 0, 0, 0
            continue
        if not use_clock:
            j = max(0, i - span)
            if i > j:
                hi = max(b["h"] for b in bars[j:i])
                lo = min(b["l"] for b in bars[j:i])
        if hi is None or lo is None or hi <= lo:
            pos[i] = 0
            held, trig, age = 0, 0, 0
            continue
        if flatten_h and hours[i] >= float(flatten_h):
            pos[i] = 0
            held, trig, age = 0, 0, 0
            continue
        c = bars[i]["c"]
        want = held
        if held:
            if str(arm).lower() == "fade":
                if (trig > 0 and c > hi) or (trig < 0 and c < lo):
                    want = 0
            else:
                if (held > 0 and c <= lo) or (held < 0 and c >= hi):
                    want = 0
            if max_bars and age >= int(max_bars):
                want = 0
        if want == 0:
            d = 0
            if c > hi and not fired_long:
                fired_long, d = True, 1
            elif c < lo and not fired_short:
                fired_short, d = True, -1
            if d:
                want = -d if str(arm).lower() == "fade" else d
                trig = d
        if want != held:
            held, age = want, 0
        else:
            age += 1
        pos[i] = held
    return pos


_FUNDING_SIGNAL_CACHE: dict[tuple, tuple] = {}


def _takes(fn, name: str) -> bool:
    """Does this family declare `name` as a named parameter?

    Used by `run` to hand a rule a fact about the run (the symbol) only when the
    rule asked for it, so the 56 price-only families keep the exact call they had.
    """
    code = getattr(fn, "__code__", None)
    if code is None:
        return False
    return name in code.co_varnames[:code.co_argcount + code.co_kwonlyargcount]


def _funding_signal(symbol: str, t0: int, t1: int):
    """The venue's own 8-hour settlement series covering the bars — cache only.

    Read from the same file the cost model charges from, and deliberately with
    ``allow_fetch=False``: a rule must not go to the network in the middle of a
    measurement, and the series the lab prices every trade against is exactly the
    series a rule should be allowed to read. A symbol whose cache is missing gets
    an empty series, which stands the rule down instead of guessing a rate.
    """
    key = (str(symbol), int(t0), int(t1))
    if key in _FUNDING_SIGNAL_CACHE:
        return _FUNDING_SIGNAL_CACHE[key]
    try:
        book = costmodel.book(symbol, t0, t1, allow_fetch=False)
        out = ([int(t) for t in book.ts], [float(r) for r in book.rate])
    except Exception:
        out = ([], [])
    _FUNDING_SIGNAL_CACHE[key] = out
    return out


def _rolling_z(vals, look):
    """Z-score of each value against the trailing `look` values, ending at it."""
    out = [None] * len(vals)
    s = s2 = 0.0
    for i, v in enumerate(vals):
        s += v
        s2 += v * v
        if i >= look:
            s -= vals[i - look]
            s2 -= vals[i - look] ** 2
        if i + 1 >= look and look > 1:
            n = float(look)
            m = s / n
            sd = math.sqrt(max(s2 / n - m * m, 0.0))
            out[i] = (v - m) / sd if sd > 0 else 0.0
    return out


def fam_funding_fade(bars, look=90, z=2.0, exit_z=0.5, max_bars=0,
                     arm="fade", symbol="BTCUSDT", **_):
    """Trade against the crowd when the perp's own funding says it is crowded.

    Lead (in-house, queued 2026-12-09 as `funding_fade`): on a perpetual, funding
    is the price of leverage and it is paid by whoever is crowded. Nothing else in
    this file reads it as a signal — every other family reads price, and the lab
    only ever used funding as a cost. A settlement in the top tail of its own
    trailing month means longs are paying to stay long, i.e. the book is loaded on
    one side; the claim is that the crowded side then underperforms, so the trade
    is against it. On the bottom tail, the mirror.

    **Why the standardization is the rule and not a knob.** Funding has a level
    that moves with the regime — a bull market pays positive funding for months —
    so a fixed cut-off would be a bet on the regime, not on crowding. The z-score
    against a trailing window (`look` settlements, 90 = one month at 8h) asks
    whether *this* settlement is unusual for *this* tape.

    Three arms, each a complete rule on the same series:

      * ``arm="fade"`` — the lead: short a top-tail settlement, long a bottom-tail
        one, out when funding returns inside ``exit_z`` or after ``max_bars``.
      * ``arm="crowd"`` — the exact mirror (trade WITH the extreme). If the two
        arms earn the same money, "the crowd is wrong" is a story about a coin
        flip and the honest answer is that funding marks nothing.
      * ``arm="carry"`` — the control: hold against the *sign* of funding with no
        threshold at all. This is the carry trade every perp desk runs, and it
        separates "extremes mean-revert" from "funding is positive most of the
        time and being short pays". Without it a positive fade reading could be
        pure carry.

    Causality. A bar only reads settlements stamped at or before its own OPEN
    (bisect on the bar's timestamp), so the position set on a bar's close cannot
    have seen a settlement that printed during it. The series is the same one the
    cost model charges, so the rule pays the funding it is reading about.

    Known limits, stated rather than hidden: settlements are 8-hourly, so on a
    5-minute chart the rule can only change its mind three times a day and most
    bars inherit the same state; on monthly bars a single bar spans a whole
    month of settlements and the cell will record few or no trades. `symbol`
    exists so the same rule can be measured on the alternate symbols with their
    own funding series; it is carried in the signature rather than the defaults
    dict so every stored row keeps the meaning it was measured with.
    """
    N = len(bars)
    pos = [0] * N
    if N < 3:
        return pos
    ts, rate = _funding_signal(symbol, bars[0]["t"], bars[-1]["t"])
    look = max(2, int(look))
    if len(rate) < look + 1:
        return pos
    zs = _rolling_z(rate, look)
    idx = [bisect_right(ts, int(b["t"])) - 1 for b in bars]
    mode = str(arm).lower()
    held, age, armed = 0, 0, True
    for i in range(N):
        k = idx[i]
        if k < look or zs[k] is None:
            pos[i] = 0
            held, age = 0, 0
            continue
        zk, rk = zs[k], rate[k]
        if mode == "carry":
            want = -1 if rk > 0 else 1
        else:
            want = held
            if abs(zk) <= float(exit_z):
                armed = True
                if held:
                    want = 0
            elif armed and abs(zk) >= float(z):
                want = 1 if zk < 0 else -1
                if mode == "crowd":
                    want = -want
                armed = False
            if held and max_bars and age >= int(max_bars):
                want = 0
        if want != held:
            held, age = want, 0
        else:
            age += 1
        pos[i] = held
    return pos


# ------------------------------------------------------- cross-asset lead/lag
# Every other rule in this file reads the traded instrument's own tape. This one
# reads a *different* symbol's tape as the trigger — the one structural input the
# lab had never measured (queued 2026-12-10 as `eth_lead_btc`).
_ALT_BARS: dict[tuple[str, str], list[dict]] = {}

# Minutes in the bar -> the interval token the cache is named with.
_FRAME_MINUTES = ((5, "5m"), (15, "15m"), (30, "30m"), (60, "1h"), (120, "2h"),
                  (240, "4h"), (1440, "1d"), (10080, "1w"), (43200, "1Mo"))


def _frame_token(bars: list[dict]) -> str | None:
    """The cache token for the interval these bars are on, from their own spacing.

    The family is handed bars, never a timeframe name, so the interval is read off
    the series (median spacing) rather than assumed. A monthly series has irregular
    spacing by construction; the nearest token on a log scale handles that.
    """
    if len(bars) < 3:
        return None
    steps = sorted(bars[i]["t"] - bars[i - 1]["t"] for i in range(1, len(bars)))
    minutes = max(steps[len(steps) // 2] / 60_000.0, 1e-6)
    return min(_FRAME_MINUTES, key=lambda e: abs(math.log(minutes / e[0])))[1]


def _alt_bars(symbol: str, token: str) -> list[dict]:
    """Another symbol's bars, from the cache and never from the network.

    Same rule as `_funding_signal`: a measurement must not fetch. A symbol whose
    cache is missing or too short stands the rule down instead of guessing.
    """
    key = (str(symbol).upper(), token)
    if key in _ALT_BARS:
        return _ALT_BARS[key]
    try:
        from . import data as _data
        from . import venue as _venue
        path = _venue.cache_path(_data.perp_symbol(key[0]), token)
        bars = _data.load_csv(path) if path.exists() else []
    except Exception:                     # unreadable cache: stand down, never guess
        bars = []
    _ALT_BARS[key] = bars
    return bars


def _impulse(s: list[dict], look: int, thresh: float) -> list[int]:
    """+1 while a close clears the prior `look` highs by `thresh` ATR, -1 below.

    A state, not an event: it stays on while price keeps closing beyond its own
    channel, so the entry below can be taken on the transition only.
    """
    n = len(s)
    sig = [0] * n
    look = max(2, int(look))
    if n < look + 2:
        return sig
    atr = alpha._atr(s, 14)
    for i in range(look, n):
        hi = max(b["h"] for b in s[i - look:i])
        lo = min(b["l"] for b in s[i - look:i])
        t = float(thresh) * atr[i]
        if s[i]["c"] > hi + t:
            sig[i] = 1
        elif s[i]["c"] < lo - t:
            sig[i] = -1
    return sig


def fam_eth_lead(bars, look=20, thresh=0.0, max_bars=3, arm="lead",
                 lead_symbol="", symbol="BTCUSDT", **_):
    """Trade BTC on **another symbol's** breakout, not on BTC's own.

    Lead (in-house, queued 2026-12-10 as `eth_lead_btc`): every family in this file
    reads the instrument's own tape, and the lab only ever loaded ETHUSDT and
    SOLUSDT to grade a BTC rule *afterwards*. The untested mechanism is lead-lag:
    on perpetuals the thinner alt book moves first and the deeper one follows, so
    an ETH impulse should be a usable trigger for a BTC trade over the next few
    bars. If it is, the entry is BTC while the evidence is ETH's.

    **The control is built in.** Three arms on the identical code:

      * ``arm="lead"`` — the claim: BTC trades the ETH impulse.
      * ``arm="self"`` — the same impulse computed on BTC's own tape. This is the
        momentum rule the lab already measures; if the two arms earn the same
        money, the "cross-asset" part of the claim is empty.
      * ``arm="lag"`` — the ETH impulse held back one bar. A lead-lag edge is
        perishable by definition; if delaying it changes nothing, what was
        measured is a persistent regime, not a lead.

    **Causality.** A BTC bar's decision uses only the ETH bar that closed at the
    same instant (bisect on the ETH timestamps, strict ``<=``; the ``lag`` arm
    steps one ETH bar further back). ETH is read from the same cached series the
    lab already uses to grade BTC rules, with the network refused mid-run, and a
    feed that stops more than two bars before the BTC bar stands the rule flat
    rather than trading a stale signal.

    **Known limits.** The grid can only see closes, so this measures "ETH closed
    through its channel, BTC's next bars pay" — not intrabar lead-lag, which the
    5-minute tape sees only at 5-minute resolution. Frames whose ETH cache is
    missing produce no trades at all (a stand-down, recorded as such) rather than
    a guessed series.
    """
    n = len(bars)
    pos = [0] * n
    look = max(2, int(look))
    if n < look + 4:
        return pos
    mode = str(arm).lower()
    delay = 1 if mode in ("lag", "delayed") else 0
    if mode in ("self", "own"):
        src, ts = bars, [b["t"] for b in bars]
        ms = bars[1]["t"] - bars[0]["t"]
    else:
        token = _frame_token(bars)
        if token is None:
            return pos
        sym = str(lead_symbol or "").strip().upper()
        if not sym:
            # Graded on another symbol by `crossval`, the "other" book is BTC, so
            # the lead arm never compares a series with itself.
            sym = "BTCUSDT" if str(symbol).upper().startswith("ETH") else "ETHUSDT"
        src = _alt_bars(sym, token)
        if len(src) < look + 4:
            return pos
        ts = [b["t"] for b in src]
        ms = bars[1]["t"] - bars[0]["t"]
    sig = _impulse(src, look, float(thresh))
    held = age = 0
    prev = 0
    started = False
    for i in range(n):
        j = bisect_right(ts, bars[i]["t"]) - 1 - delay
        s = 0
        if j >= 0 and ts[j] >= bars[i]["t"] - 2 * ms:
            s = sig[j]
        if not started:
            # The first bar has no "before": a channel state that is already on
            # there is a boundary artefact, not an impulse, so it is not entered.
            prev, started = s, True
            continue
        fresh = s != 0 and s != prev
        prev = s
        if held:
            if max_bars and age >= int(max_bars):
                held, age = 0, 0
            elif fresh and s != held:
                held, age = s, 0
        elif fresh:
            held, age = s, 0
        pos[i] = held
        age += 1
    return pos


# Where each rule's idea came from, declared by the area that owns the rules.
#
# `sources_report.ORIGINS` is the table the provenance board reads, and it lives in
# the reporting area's file — so a family created here could not be tagged there
# without an edit outside this area, and the suite's "every rule is tagged" check
# refused the family outright (measured 2026-12-04 on the first family added after
# that table existed: `src:every-rule-tagged` failed with only `vwap_range`
# untagged). A new rule's provenance belongs with the rule, so it is declared here
# and the check accepts either table. Filed for reporting to have `origin_of` read
# this one as a fallback, so the board shows a source for every rule and not just
# the ones that predate the table.
ORIGINS: dict[str, tuple[str, str]] = {
    # Added 2026-12-09 with the four families from that day's discovery sweep. The
    # provenance store carries the URL and kind (recorded by provenance.record at
    # creation); this table is what the sources test reads for every rule defined in
    # this module.
    "macd_divergence": ("github",
                        "MACD divergence: an oscillator pivot that no longer agrees "
                        "with price, gated by a 150/600 EMA trend read and the "
                        "oscillator's own zero line (Alorse MTF+MACD)"),
    "flipflop_level": ("github",
                       "candle-polarity level: support is the low of the highest up "
                       "bar in the window, resistance the high of the lowest down "
                       "bar, and a close through it flips the trade (FlipFlop Ichimoku)"),
    "trail_pilot": ("tradingview",
                    "ATR trailing line that ratchets with the close and flips on a "
                    "close through it, traded only when realised volatility is calm "
                    "and price is on the right side of the 200 EMA (AlgoNexta)"),
    "corridor_rebound": ("tradingview",
                         "adaptive regression corridor: the best-fitting of 50/100/200 "
                         "bars sets the trend, a dip to one residual sigma arms the "
                         "setup and a close back through half a sigma enters "
                         "(blitz_algo Corridor Rebound)"),
    "funding_fade": ("in-house",
                     "perp funding as the signal: fade a settlement in the tail of "
                     "its own trailing month, with a crowd-following mirror and a "
                     "sign-of-funding carry control (proposed as `funding_fade`)"),
    "trap_share": ("tradingview",
                   "sweep quality by geometry: the share of the sweep bar's range "
                   "that traded beyond the level decides whether the pierce was a "
                   "thin poke or a trap with real participation behind it, faded "
                   "or taken (Liquidity Trap Profiler [AxeAlgo], Sweep Lab)"),
    "three_ma_fractal": ("github",
                         "a pullback into a stacked 20/50/100 EMA fan, entered "
                         "only when a Williams fractal low confirms the dip found "
                         "buyers and exited on a close through the middle average "
                         "(geraked/tradingview, strategies/3MAF.pine)"),
    "london_breakout": ("in-house",
                        "London opening-range breakout: the 07:00-08:00 UTC range, "
                        "traded on the first close beyond either edge, with the far "
                        "edge as the invalidation (queued as `london_breakout`)"),
    "hour_drift": ("in-house",
                   "calendar seasonality: hold only the hours of the UTC day that "
                   "paid best over the trailing three weeks, re-ranked daily"),
    "eth_lead": ("in-house",
                 "cross-asset lead-lag: an ETH close through its own 20-bar channel "
                 "is the trigger for a BTC trade over the next few bars, measured "
                 "against the same impulse on BTC's own tape and against the same "
                 "ETH signal held one bar back (proposed as `eth_lead_btc`)"),
    "dual_thrust": ("github",
                    "Dual Thrust: the session's own open, fixed for the whole day, "
                    "broken by half of a MIXED-extreme range - max(high)-min(close) "
                    "or max(close)-min(low), whichever is wider - with the opposite "
                    "line as the exit and the mirror entry (je-suis-tm/quant-trading, "
                    "Dual Thrust backtest.py)"),
    "undercut_reclaim": ("github",
                         "two-bar undercut and reclaim: the bar closes higher but "
                         "trades under the previous bar's low and open, faded with "
                         "the signal bar's low as the stop and one risk as the target "
                         "(geraked/tradingview, strategies/CP1.pine)"),
    "undercut_hold": ("github",
                      "the same two-bar undercut-and-reclaim trigger taken WITH the "
                      "reclaim instead of against it: not a second family but "
                      "`reverse=False` in the grid, so the direction is measured "
                      "without giving the same rule a second name "
                      "(geraked/tradingview, strategies/CP1.pine)"),
    "toll_gate": ("in-house",
                  "cost-aware entry gate: a breakout is taken only when the move it "
                  "aims at (target_atr x ATR, as a share of price) is at least k times "
                  "the taker round trip, and the exit is a multi-ATR target or a "
                  "ratchet so one toll buys one large move instead of several small "
                  "ones (queued as `volatility_toll_gate`)"),
    "body_mass": ("TradingView script",
                  "a bar whose own BODY is the largest of the last N, read as an entry "
                  "in the direction it closed: a bar that kept most of its travel says "
                  "the move had participation, so the trade is continuation until the "
                  "opposite engine bar prints. The second arm requires the body to clear "
                  "a multiple of ATR instead of being the local maximum, which separates "
                  "'the biggest bar here' from 'a big bar' (harryguiacorn, Body Mass "
                  "Indicator, queued 2026-12-10)"),
    "accel_bands": ("TradingView script",
                    "Price Headley's Acceleration Bands: the high/low envelope widened "
                    "in proportion to the bar's OWN relative range, "
                    "scale x factor x (high-low)/(high+low), applied to the high and the "
                    "low before the average - not an ATR and not a standard deviation. "
                    "factor=0 collapses it to the plain average high/low channel with "
                    "everything else identical, which is the control the acceleration "
                    "term has to beat (everget, Acceleration Bands, queued 2026-12-10)"),
    "streak_fade": ("in-house",
                    "exhaustion of a run: N consecutive same-direction closes are the "
                    "crowd's last orders, so the bar that completes the run is faded "
                    "with the run's own midpoint as the exit, and the same trigger "
                    "traded the other way as the control (proposed as `streak_fade`)"),
    "ibs_reversion": ("in-house",
                      "internal bar strength: where a bar closed inside its own "
                      "high-low range is the entry reading - a weak close bought "
                      "only while price is above its long mean, exited on a strong "
                      "close or a fixed hold (queued as `ibs_reversion`)"),
    "keltner_break": ("in-house",
                      "volatility-scaled channel breakout: EMA(20) basis with an "
                      "ATR(20) envelope, enter on a close outside it, exit at the "
                      "basis (queued as `keltner_breakout`)"),
    "macd_hist": ("in-house",
                  "MACD histogram sign instead of the line cross, so the entry waits "
                  "for the gap between MACD and its signal line to widen (queued as "
                  "`macd_hist`)"),
    "donchian_trail": ("in-house",
                       "N-bar Donchian break with a Chandelier ATR ratchet as the only "
                       "exit - the alpha.py breakout rule ported into the family "
                       "harness (queued as `donchian_trail`)"),
    "zscore_reversion": ("in-house",
                         "fade a close that is 2 sigma from its own 48-bar mean, exit "
                         "at the mean - the mean-reversion mirror of the trend "
                         "families (queued as `zscore_reversion`)"),
    "shooting_star": ("in-house",
                      "single-bar rejection: upper wick at least twice the body, body "
                      "at most half the range, short the next bar for a fixed hold "
                      "(queued as `shooting_star`)"),
    "vwap_dev": ("in-house",
                 "fade a close 2 sigma from the session VWAP with no reclaim "
                 "confirmation - the unconfirmed twin of vwap_reclaim (queued as "
                 "`vwap_deviation`)"),
    "rel_volume": ("TradingView script",
                   "relative volume anomalies: volume normalised against its own "
                   "time-of-day average before being called unusual (QuantNomad, "
                   "UtVWRMwd)"),
    "volume_flow": ("TradingView script",
                    "signed volume pressure: wick-aware close-location polarity "
                    "weighted by median-relative volume and scaled by its own RMS "
                    "(PrismAlgoDev, Adaptive Volume Flow & Regime Matrix, lWltSlJS)"),
    "vwap_range": ("PineTrades video",
                   "VWAP range breakout + retest (Zyroman indicator, video 4k8u3Nldl24)"),
    "pivot_break": ("TradingView script",
                    "EMA crossover + daily Fibonacci pivot breakout "
                    "(jayneshkasliwal1, bssdHj7j)"),
    "sr_break": ("TradingView script",
                 "SR breakout with a body-ratio anti-wick gate and one-shot level flip "
                 "(win1081402, HKV2Go6X)"),
    "ribbon_retest": ("TradingView script",
                      "a 20-bar breakout arms a price, the trade is the retest of it "
                      "with a reclaim candle, and only while a two-group Guppy ribbon "
                      "reads a running tide (blitz_algo, sxiVz08F)"),
    "trend_zones": ("TradingView script",
                    "ATR trailing trend band + pullback into the last confirmed swing "
                    "zone (getphantomflow, yu2vNtdA)"),
    "confluence_break": ("TradingView script",
                         "break a confirmed swing level only where a slower frame's "
                         "swing sits on the same price - the Adaptive Market Structure "
                         "Pro confluence zone, with the unwitnessed arm as its mirror "
                         "(jacobegolding, EPLJ6OlF)"),
    "dealing_range": ("TradingView script",
                      "Premium/discount dealing range: buy the bottom slice, sell the "
                      "top slice, close at the middle (VaultX_Trader, gYmRTLvu)"),
    "fvg": ("TradingView script",
            "Fair value gap / imbalance: a fast move leaves an empty price range, "
            "price returns to it and it holds as support or resistance "
            "(Order Block Intelligence egFOVCVL; SMC Flow Ultimate BORSA 321 8WUfQ1Ch; "
            "and the 50% consequent-encroachment entry line plus its EMA20/50 filter, "
            "Fair Value Gap Filtered & Clean kCslacLV)"),
    "session_sweep": ("GitHub repo",
                      "ICT Power of Three: a fixed UTC session range is swept, and "
                      "the sweep is only faded when its own candle closes back inside "
                      "the range (huypq6/gtic-bot, app/strategy/strategies/ict_po3.py "
                      "v3->v4 rejection-sweep fix)"),
    "crt": ("TradingView script",
            "Candle Range Theory: candle 1 sets a one-candle range, candle 2 sweeps "
            "one side and closes back inside, candle 3 travels to the far side - with "
            "a void at the sweep extreme and a one-candle settlement window "
            "(LunqFX, CRT Candle Range Theory Screener Sweep & Targets, 4KmeCfV4)"),
    "harmonic": ("TradingView script",
                 "five-point harmonic reversal: four alternating confirmed pivots "
                 "agree on B = AB/XA and C = BC/AB, which locates a potential "
                 "reversal zone for D on the X-A line, and the trade is the turn out "
                 "of that zone toward A (WillyAlgoTrader, Harmonic Gartley Engine, "
                 "pEpn66Lv)"),
    "pool_sweep": ("TradingView script",
                   "a sweep of an EQUAL-HIGHS / EQUAL-LOWS pool rather than one "
                   "swing: confirmed swings within 0.15 x ATR merge into a single "
                   "level, and a wick through the pool's outer price that closes "
                   "back inside it is the fade (Viprasol, Liquidity & Zone Master, "
                   "Vf8kwQz5)"),
    "prior_poc": ("TradingView script",
                  "the previous UTC day's high, middle and low volume point of "
                  "control, held fixed for the whole following day: premium above "
                  "the high node, discount below the low node, equilibrium at the "
                  "middle (Niko-picasso369, enigma unlocked price action, "
                  "DqhjMBk9)"),
    "prior_extreme": ("TradingView script",
                      "the previous day's and previous week's high and low, held "
                      "fixed for the whole following period and tagged Swept or "
                      "Broke at each close — the sweep read as a level that held, "
                      "the break as one that gave way (FibAlgo, Previous Day and "
                      "Week High-Low Outcome Record, FYIHt6Ta)"),
    "displacement_zone": ("TradingView script",
                          "an order block defined by the SIZE of the move that "
                          "left it — the last opposite candle before a run of "
                          "strong-bodied candles that cleared a multiple of ATR, "
                          "with no structure break required, and a fair value gap "
                          "as a tag on the zone rather than its definition "
                          "(Viprasol, Viprasol Institutional Order Blocks Levels, "
                          "bCWKppa2)"),
    "squeezebox": ("TradingView script",
                   "compression box on dual ALMA Bollinger bands, broken only when "
                   "both bands expand on the break bar and a smoothed momentum "
                   "z-score agrees (KingDonut, EjCYxGPB)"),
    "poly_trend": ("TradingView script",
                   "adaptive polynomial trend: the best-fitting window among a short "
                   "and a long set, read from the curvature of the winning fit "
                   "(Julien_Exe, K7vqwfrh)"),
    "swing_zone": ("TradingView script",
                   "confirmed swing zones, entered only when a confirming candle "
                   "(engulfing or wick rejection) prints inside the zone "
                   "(ReubenMiles, Reversal Zone Intelligence, YBHL8iKQ)"),
    "abc_psar": ("GitHub repo",
                 "an ABC pullback inside a full six-average cloud, triggered by a "
                 "Parabolic SAR flip: the trend is all of SMA 50/100/150/200 and "
                 "EMA 20/40 on one side of the bar for two consecutive closes, the "
                 "setup is a 38-62% retrace of the last swing leg, and the entry "
                 "waits for the SAR to turn (geraked/tradingview, "
                 "strategies/ABSAR.pine)"),
    "bb_reclaim": ("GitHub repo",
                   "a Bollinger breach that closes back inside the band on the next "
                   "bar with a 3-period RSI crossing back out of its extreme and the "
                   "close still under the basis: an inside-bar reversal AT the band "
                   "rather than a band breakout, exited on the close crossing the "
                   "basis (geraked/tradingview, strategies/BBRSI.pine)"),
    "ema_channel": ("Secret Mindset video",
                    "a corridor of EMA(200) of the highs and of the lows: trade the "
                    "first pullback back into it after a close escapes it "
                    "(wqfur7J3Pt8)"),
    "regime_break": ("GitHub repo",
                     "a Keltner channel breakout permitted only while the daily "
                     "frame reads CALM, not trending: daily ADX(14) below 20 "
                     "(byttrade/free-crypto-trading-bot, trend4h/specs/kc2_4h_adx1d)"),
    "cloud_break": ("GitHub repo",
                    "an Ichimoku cloud whose spans were drawn 26 bars earlier, broken "
                    "only while the daily close sits within one standard deviation of "
                    "its own 75-bar mean — byttrade/free-crypto-trading-bot "
                    "`trend4h/specs/zmid1d_cloud4h.json`"),
}

# The owner's standing margin ceiling on Pionex. It binds sizing, not just the
# report: risk-based sizing on a quiet 5-minute bar implies 40x+ notional, which
# the venue will not fill. See `run`.
MAX_LEVERAGE = 10.0
# The owner's floor (2026-12-08): "always use at least 5x leverage but not over 10x".
# Without it an unstated run silently measured a 1x account, which is not the question.
MIN_LEVERAGE = 5.0


def _pivot_flags(vals, left, right, kind):
    """True at the bar where a pivot LOW/HIGH is *confirmed* (right bars later).

    The pivot sits at `j = i - right`; confirmation is only possible at `i`, so a
    signal read here can be acted on at the next open with no lookahead. Ties are
    not pivots: a plateau has no single turning bar and the lead's own
    `pivotlow()/pivothigh()` requires strict extremes on both sides.
    """
    N = len(vals)
    flags = [False] * N
    for i in range(left + right, N):
        j = i - right
        v = vals[j]
        if kind == "low":
            if all(vals[k] > v for k in range(j - left, j)) and \
               all(vals[k] > v for k in range(j + 1, i + 1)):
                flags[i] = True
        else:
            if all(vals[k] < v for k in range(j - left, j)) and \
               all(vals[k] < v for k in range(j + 1, i + 1)):
                flags[i] = True
    return flags


def fam_macd_divergence(bars, fast=12, slow=26, signal=9, lbL=7, lbR=2,
                        range_lower=10, range_upper=200, ma_fast=150, ma_slow=600,
                        zero_gate=True, max_bars=24, arm="both", **_):
    """Regular MACD divergence with the lead's own trend and zero-line gates.

    Lead: Alorse/pinescript-strategies, `MTF+MACD.pine` (TradingView library, found
    2026-12-09). The event is a pivot in the MACD line that no longer agrees with
    price: price makes a lower low while the oscillator makes a higher low (bullish),
    or price a higher high while the oscillator a lower high (bearish). The lead
    adds two gates that are part of the mechanism, not decoration:

      * the pivot must be in the oscillator's own extreme zone — every bar of the
        last `lbL+lbR+5` must be below zero for a bullish setup (above zero for a
        bearish one), so a divergence at the zero line does not count;
      * the 150/600 EMA pair must already agree with the direction.

    Entry is at the pivot's confirmation bar (the lead's `offset=-lbR` plot), exit
    on the MACD crossing zero against the trade or a fixed hold. Every other family
    in this file reads a level, a band, a run of bars or a single candle; this is
    the only one whose event is a *disagreement* between price and an oscillator.
    """
    N = len(bars)
    c = [b["c"] for b in bars]
    lo = [b["l"] for b in bars]
    hi = [b["h"] for b in bars]
    macd = [a - b for a, b in zip(alpha._ema(c, int(fast)), alpha._ema(c, int(slow)))]
    osc = macd
    ema_f = alpha._ema(c, int(ma_fast)) if ma_fast else [0.0] * N
    ema_s = alpha._ema(c, int(ma_slow)) if ma_slow else [0.0] * N
    zero_n = int(lbL) + int(lbR) + 5
    piv_low = _pivot_flags(osc, int(lbL), int(lbR), "low")
    piv_high = _pivot_flags(osc, int(lbL), int(lbR), "high")

    pos = [0] * N
    side, held = 0, 0
    last_low = None      # (index, osc at pivot, price low at pivot)
    last_high = None
    for i in range(N):
        # record confirmed pivots as they confirm; the pivot bar is i - lbR
        j = i - int(lbR)
        prev_low, prev_high = last_low, last_high
        if piv_low[i]:
            last_low = (j, osc[j], lo[j])
        if piv_high[i]:
            last_high = (j, osc[j], hi[j])

        if side:
            held += 1
            done = (bool(max_bars) and held >= max_bars) or \
                   (side > 0 and osc[i] <= 0.0) or (side < 0 and osc[i] >= 0.0)
            if done:
                side = 0
            pos[i] = side
            continue

        bull = bear = False
        if piv_low[i] and prev_low is not None:
            prev = prev_low
            gap = j - prev[0]
            if range_lower <= gap <= range_upper:
                osc_hl = osc[j] > prev[1]
                price_ll = lo[j] < prev[2]
                zone = (not zero_gate) or max(osc[max(0, i - zero_n + 1):i + 1]) < 0.0
                trend = (not ma_fast) or ema_f[i] > ema_s[i]
                bull = osc_hl and price_ll and zone and trend
        if piv_high[i] and prev_high is not None:
            prev = prev_high
            gap = j - prev[0]
            if range_lower <= gap <= range_upper:
                osc_lh = osc[j] < prev[1]
                price_hh = hi[j] > prev[2]
                zone = (not zero_gate) or min(osc[max(0, i - zero_n + 1):i + 1]) > 0.0
                trend = (not ma_fast) or ema_f[i] < ema_s[i]
                bear = osc_lh and price_hh and zone and trend
        if bull and arm in ("both", "long"):
            side, held = 1, 0
        elif bear and arm in ("both", "short"):
            side, held = -1, 0
        pos[i] = side
    return pos


def fam_flipflop_level(bars, look=20, arm="both", max_bars=0, **_):
    """A support/resistance level chosen by candle polarity, flipped on a close through it.

    Lead: harryguiacorn/TradingView-Proprietary-Indicators, `FlipFlop_IchimokuCloud.pine`
    (found 2026-12-09). A plain Donchian level is the window's own extreme; this lead's
    level is the *low of the highest up bar* in the window (support) and the *high of
    the lowest down bar* (resistance) — a level the tape already reacted at, not one
    price merely visited. The level flips side when a close crosses it, which is what
    makes it a trailing stop rather than a channel.

    The claim worth measuring is whether that polarity choice is information: the same
    code with the extremes swapped back in is `donchian_trail`, already on file. This
    family is the level alone — the ATR ratchet stays out of it so the level's own
    contribution is not credited to an exit.
    """
    N = len(bars)
    pos = [0] * N
    side, held = 0, 0
    for i in range(1, N):
        b = bars[i]
        c = b["c"]
        start = i - int(look)
        if start < 0:
            continue
        win = bars[start:i]
        up_best = dn_best = None
        for x in win:
            if x["c"] > x["o"]:
                if up_best is None or x["h"] > up_best["h"]:
                    up_best = x
            elif x["c"] < x["o"]:
                if dn_best is None or x["l"] < dn_best["l"]:
                    dn_best = x
        sup = up_best["l"] if up_best else None
        res = dn_best["h"] if dn_best else None

        if side == 0:
            if sup is not None and c > sup:
                side, held = 1, 0
            elif res is not None and c < res and arm in ("both", "short"):
                side, held = -1, 0
        else:
            held += 1
            if side > 0 and sup is not None and c < sup:
                side = -1 if arm in ("both", "short") else 0
                held = 0
            elif side < 0 and res is not None and c > res:
                side = 1 if arm in ("both", "long") else 0
                held = 0
            elif max_bars and held >= max_bars:
                side, held = 0, 0
        pos[i] = side
    return pos


def fam_trail_pilot(bars, trail_atr=2.0, atr_n=10, vol_look=21, vol_q=0.75,
                    norm_look=1000, trend_len=200, extreme_n=20, max_bars=0,
                    arm="long", **_):
    """A ratcheting ATR trail with a calm-volatility and trend gate.

    Lead: AlgoNexta, "Trail Pilot: ATR Trailing Stop Strategy" (TradingView Xn5doEWx,
    found 2026-12-09). The mechanism is one line at 2.0 x ATR(10) from the close that
    ratchets with the close and flips side on a close through it. Two gates decide
    whether a flip may be traded at all: the 21-bar realised volatility must sit below
    its own 75th percentile of the last 1,000 bars (calm), and a long must be above
    the 200 EMA (a short below it). While flat, a new 20-bar closing extreme on the
    line's side is also an entry.

    The author's own report is honest about the size of this: profit factor 0.91 for
    the ungated flip on gold 1h, 1.05-1.37 with the gates, and 1.91 on BTC 4h. So the
    question this cell answers is whether the calm gate carries information on BTC at
    the frames this lab trades, with the trail's own flip as the only exit. The
    short side is off by default because the lead's own test found it cost money;
    `arm="both"` is queued as its own cell so that claim is measured here too.
    """
    N = len(bars)
    c = [b["c"] for b in bars]
    atr = alpha._atr(bars, int(atr_n))
    ema_t = alpha._ema(c, int(trend_len)) if trend_len else [0.0] * N

    # Realised volatility of the last `vol_look` closes, ranked inside the trailing
    # `norm_look` window. A sorted sliding window keeps this O(N log W) rather than
    # re-sorting 1,000 numbers on every bar.
    import bisect
    rv = [0.0] * N
    rets = [0.0] + [abs(c[i] / c[i - 1] - 1.0) if c[i - 1] else 0.0 for i in range(1, N)]
    run = 0.0
    for i in range(N):
        run += rets[i]
        if i >= vol_look:
            run -= rets[i - vol_look]
        rv[i] = run / vol_look if i >= vol_look else 0.0
    window = []
    calm = [False] * N
    for i in range(N):
        bisect.insort(window, rv[i])
        if len(window) > norm_look:
            window.pop(bisect.bisect_left(window, rv[max(0, i - norm_look)]))
        if len(window) >= 200 and rv[i] > 0:
            rank = bisect.bisect_right(window, rv[i]) / float(len(window))
            calm[i] = rank <= vol_q

    pos = [0] * N
    side, line = 0, 0.0
    trade, held = 0, 0
    for i in range(1, N):
        if side == 0:
            side = 1 if (not trend_len or c[i] > ema_t[i]) else -1
            line = c[i] - side * trail_atr * atr[i]
        flipped = False
        if side > 0:
            line = max(line, c[i] - trail_atr * atr[i])
            if c[i] < line:
                side, line, flipped = -1, c[i] + trail_atr * atr[i], True
        else:
            line = min(line, c[i] + trail_atr * atr[i])
            if c[i] > line:
                side, line, flipped = 1, c[i] - trail_atr * atr[i], True

        if trade:
            held += 1
            if side != trade or (max_bars and held >= max_bars):
                trade, held = 0, 0
        if trade == 0 and calm[i]:
            trend_ok = (not trend_len) or (side > 0 and c[i] > ema_t[i]) or \
                       (side < 0 and c[i] < ema_t[i])
            allow = (side > 0) or (side < 0 and arm in ("both", "short"))
            fresh = False
            if not flipped and extreme_n and i > extreme_n:
                if side > 0:
                    fresh = c[i] >= max(c[i - extreme_n:i])
                else:
                    fresh = c[i] <= min(c[i - extreme_n:i])
            if trend_ok and allow and (flipped or fresh):
                trade, held = side, 0
        pos[i] = trade
    return pos


def fam_corridor_rebound(bars, windows=(50, 100, 200), r2_min=0.35, band=1.5,
                         dip=1.0, reclaim=0.5, setup_memory=5, max_bars=30,
                         arm="both", **_):
    """Buy a dip toward the edge of a clean regression corridor, sell the far band.

    Lead: blitz_algo, "Corridor Rebound | Adaptive Regression Pullback Strategy"
    (TradingView htPOH0p1, found 2026-12-09). Three regression windows (50/100/200)
    are fitted on every bar and the cleanest fit — highest R² — becomes the active
    corridor; a trend is only tradable above `r2_min` (0.35). The slope sets the
    direction, the setup arms when any of the last `setup_memory` bars dipped to
    `dip` residual sigmas against the trend, and the entry is a close back through
    the `reclaim` level (0.5 sigma). The exit is the far band (`band` sigmas) or a
    time stop.

    This is the only family here that measures *trend quality* before taking a
    pullback: `ema_channel` and `ribbon_retest` take every pullback in a trend, and
    `poly_trend` trades the fit's direction but not its quality. The regression and
    its own residual sigma are computed from bars <= i only, so nothing here reads
    the future.
    """
    N = len(bars)
    c = [float(b["c"]) for b in bars]
    lo = [b["l"] for b in bars]
    hi = [b["h"] for b in bars]
    lens = [int(x) for x in windows if int(x) >= 20]

    # Per-bar reading for every window: (predicted price at i, residual sigma, r2, slope)
    reads = {}
    for L in lens:
        h = (L - 1) / 2.0
        bed = sum(((k - h) ** 2 for k in range(L)))
        out = [(0.0, 0.0, 0.0, 0.0)] * N
        s0 = s1 = s2 = 0.0          # sum y, sum k*y, sum y*y
        anchor = -1
        for i in range(N):
            if i >= L - 1 and i - anchor > 256:
                lo_i = i - L + 1
                s0 = s1 = s2 = 0.0
                for k in range(lo_i, i + 1):
                    y = c[k]
                    s0 += y
                    s1 += k * y
                    s2 += y * y
                anchor = i
            else:
                y = c[i]
                s0 += y
                s1 += i * y
                s2 += y * y
                j = i - L
                if j >= 0:
                    z = c[j]
                    s0 -= z
                    s1 -= j * z
                    s2 -= z * z
            if i < L - 1:
                continue
            centre = (i - L + 1) + h
            mean = s0 / L
            s_ty = s1 - centre * s0
            s_tot = s2 - s0 * s0 / L
            slope = s_ty / bed
            ssreg = slope * s_ty
            r2 = min(1.0, max(0.0, ssreg / s_tot)) if s_tot > 1e-9 else 0.0
            resid = max(0.0, (s_tot - ssreg) / L)
            out[i] = (mean + slope * h, resid ** 0.5, r2, slope)
        reads[L] = out

    pos = [0] * N
    trade, held = 0, 0
    arm_bar, arm_side, arm_low, arm_high = -10 ** 9, 0, 0.0, 0.0
    for i in range(N):
        best_L, best_r2 = None, r2_min
        for L in lens:
            r2 = reads[L][i][2]
            if r2 >= best_r2:
                best_L, best_r2 = L, r2
        mid = sigma = slope = None
        if best_L is not None:
            mid, sigma, _r2, slope = reads[best_L][i]
        if mid is None or sigma <= 0:
            if trade:
                held += 1
                if max_bars and held >= max_bars:
                    trade, held = 0, 0
                pos[i] = trade
            continue

        direction = 1 if slope > 0 else -1
        far = mid + direction * band * sigma
        near = mid - direction * dip * sigma
        back = mid - direction * reclaim * sigma
        # arm: a dip to the near edge within the setup memory
        if direction > 0 and lo[i] <= near:
            arm_bar, arm_side, arm_low = i, 1, min(lo[i], lo[i - 1] if i else lo[i])
        elif direction < 0 and hi[i] >= near:
            arm_bar, arm_side, arm_high = i, -1, max(hi[i], hi[i - 1] if i else hi[i])

        if trade:
            held += 1
            target = (direction > 0 and c[i] >= far) or (direction < 0 and c[i] <= far)
            if target or (max_bars and held >= max_bars) or direction != trade:
                trade, held = 0, 0
        if trade == 0 and i - arm_bar <= setup_memory and arm_side == direction:
            if arm_side not in (1, -1):
                pass
            elif arm_side == 1 and c[i] > back and arm not in ("short",):
                trade, held, arm_bar = 1, 0, -10 ** 9
            elif arm_side == -1 and c[i] < back and arm in ("both", "short"):
                trade, held, arm_bar = -1, 0, -10 ** 9
        pos[i] = trade
    return pos


def fam_three_ma_fractal(bars, fast=20, mid=50, slow=100, frac=2, arm="fractal",
                         max_bars=0, **_):
    """Trade a pullback into a stacked three-average fan, confirmed by a fractal.

    Lead (geraked/tradingview, ``strategies/3MAF.pine``, queued 2026-12-09 by the
    discovery sweep): three EMAs of the close stacked in order (the author's
    20/50/100) say the trend is intact; the entry is the bar where price dips back
    *between* the fast line and the slow line — a pullback, not a breakout — and the
    script waits for a Williams fractal low (``frac`` bars either side, 2 in the
    original) to prove the dip found buyers. The short side is the mirror. The
    script's stop is the middle line and its target is one risk.

    The fractal confirmation is the one part no rule in this file had, so it gets a
    control: ``arm="plain"`` waits for the identical stack and the identical pullback
    window and takes it on the first bar the low crosses the fast line, with the
    fractal deleted. Whatever the fractal adds is the difference between the two
    arms on the same tape; without that arm a positive reading could be credited to
    "three averages", which several channel rules here already are.

    The script's bracket (intrabar stop at the middle line, 1R limit target) is
    deliberately not reproduced. A position series cannot express a fill at the stop
    price intrabar, and ``families.run`` books fills at the next open, so a
    hand-built bracket here would print exits the simulator never made; the family
    closes on a close through the middle line or a lost fan, and ``run`` owns the
    catastrophe stop exactly as it does for every other rule. That makes the reading
    comparable with the rest of the registry, and it is not the author's exit — said
    here rather than implied.

    Causality: every average on bar i uses closes <= i; the candidate fractal bar
    ``i-frac`` is confirmed by bars ``i-2*frac .. i``, all printed by bar i's close;
    the decision is taken on that close and ``run`` fills it at the next open.
    """
    N = len(bars)
    pos = [0] * N
    fast = max(2, int(fast))
    mid = max(fast + 1, int(mid))
    slow = max(mid + 1, int(slow))
    frac = max(1, int(frac))
    cap = int(max_bars or 0)
    warm = slow + 2 * frac + 1
    if N <= warm:
        return pos
    c = [b["c"] for b in bars]
    hi = [b["h"] for b in bars]
    lo = [b["l"] for b in bars]
    m1, m2, m3 = ema(c, fast), ema(c, mid), ema(c, slow)
    use_fractal = str(arm).lower() != "plain"

    def fractal_low(j: int) -> bool:
        base = lo[j]
        return all(lo[j - k] > base and lo[j + k] > base for k in range(1, frac + 1))

    def fractal_high(j: int) -> bool:
        base = hi[j]
        return all(hi[j - k] < base and hi[j + k] < base for k in range(1, frac + 1))

    side, held = 0, 0
    for i in range(1, N):
        stacked_up = m1[i] > m2[i] > m3[i]
        stacked_dn = m1[i] < m2[i] < m3[i]
        if side:
            held += 1
            # the lead's invalidation is the middle line; a fan that stopped being
            # stacked is no longer the trend the trade was taken in
            if (side > 0 and (c[i] < m2[i] or not stacked_up)) or \
               (side < 0 and (c[i] > m2[i] or not stacked_dn)) or \
               (cap and held >= cap):
                side, held = 0, 0
        if side == 0 and i >= warm:
            if stacked_up and lo[i] < m1[i] and lo[i] > m3[i]:
                trig = fractal_low(i - frac) if use_fractal else lo[i - 1] >= m1[i - 1]
                if trig:
                    side, held = 1, 0
            elif stacked_dn and hi[i] > m1[i] and hi[i] < m3[i]:
                trig = fractal_high(i - frac) if use_fractal else hi[i - 1] <= m1[i - 1]
                if trig:
                    side, held = -1, 0
        pos[i] = side
    return pos


def fam_abc_psar(bars, prd=8, fib_min=0.382, fib_max=0.618, err=0.05,
                 setup_window=6, arm="lead", max_bars=0, **_):
    """Trade the 38-62% pullback of a completed ABC leg inside a full MA cloud.

    Lead (geraked/tradingview ``strategies/ABSAR.pine``, a published YouTube
    strategy, queued 2026-12-09 by the discovery sweep): six averages of the
    close (SMA 50/100/150/200 and EMA 20/40) are ALL on one side of the bar's
    body for two consecutive closes - the script's "trend cloud". The setup is a
    confirmed swing low that retraced 38-62% of the preceding up leg (the ABC),
    the entry waits for Parabolic SAR to flip with the trend while price still
    holds above that low, and the script's bracket is a five-bar stop with a 2R
    target.

    Nothing in this file reads a patterned retrace, a six-average consensus and
    a SAR flip together. The closest rules are `three_ma_fractal` (three
    averages stacked in order, a Williams fractal as the trigger) and `psar`
    (the flip alone), so the combination is the claim being measured rather than
    one more setting of an old rule.

    Two choices are this file's, not the script's, and are stated rather than
    implied:

    * the zigzag is the script's own: the current bar is a leg extreme when it
      tops the last ``prd`` highs (or bottoms the last ``prd`` lows), which is
      causal because it reads only bars up to the current one. The lagged
      confirmation swing used elsewhere in this file is NOT used here — it cut
      the setup count from the author's cadence to about one a year, which is a
      different rule with the same name.
    * the bracket is not reproduced. A position series cannot fill intrabar at a
      stop price and `run` books fills at the next open, so a hand-built
      bracket would print exits the simulator never made. The trade leaves on
      the cloud being lost, the SAR turning against it (a five-bar stop and a 2R
      target in the script are both fast, so a fast signal exit is the closest
      honest analogue), the ``max_bars`` clock, or `run`'s catastrophe stop.

    ``arm="no_abc"`` is the control that turns the pattern into a measurement:
    identical cloud, identical bounce, identical SAR trigger, with the ABC
    retrace gate deleted. Whatever the lead earns above that arm is what the
    pattern itself contributes.

    Causality: every average and the cloud state use closes <= i; the zigzag
    reads only the current and past bars; the SAR direction change is read off
    bar i's own high/low; the decision is taken on that close and `run` fills it
    at the next open.

    **Measured 2026-12-09** on BTC at Pionex costs, 2,000 days, 80% of equity as
    margin at 10x, at the owner's four-axes arm, dollars a typical trade net of
    fees, funding and spread:

    * **The pattern filter is the whole rule, and it is real: deleting it turns a
      losing system into a small winner.** On 2-hour bars the lead makes
      **+0.322R a trade over 12 trades, +80.7% in total, 2 of 6 stretches
      positive, 35.6% peak-to-trough**; the identical cloud and SAR flip with the
      retrace gate deleted trades 136 times for **-0.049R** and -100% of the
      account. So the ABC is not decoration — it removes 90% of the signals and
      the ones it keeps are the ones that paid.
    * **What it cannot do is trade often enough to be graded.** 12 trades in five
      and a half years is one every six months, which is fewer than the sample
      floor, and the per-trade edge is fitted by chance at that size (the
      best-of-8,801 deflated Sharpe clears with probability 0.0004). 4-hour bars
      give 3 trades and daily 1.
    * **The fast frames trade enough but the fee eats the edge.** 15 minutes: 86
      trades, +0.158 R a trade before the bill, -$0.14 a trade after it and -1.2%
      in total, 3 of 6 stretches. The lab's random-entry control on the same bars
      puts the entry edge at +0.18R against a toll of +0.156R — net +0.001R, i.e.
      indistinguishable from a coin flip once the venue is paid. 30 minutes: 30
      trades, +4.6% in total, 1 of 6. 1 hour is negative (-66.4%).
    * Conclusion recorded as a rejection: this is the clearest "the filter works"
      result in the registry in months (a 10x trade-count reduction that flips
      the sign), and it lands on a rule that fires too rarely to compound and
      too expensively when it fires fast.
    """
    N = len(bars)
    pos = [0] * N
    prd = max(2, int(prd))
    win = max(1, int(setup_window))
    lo_band = min(max(float(fib_min), 0.0), 1.0)
    hi_band = max(min(float(fib_max), 1.0), lo_band)
    tol = max(0.0, float(err))
    lo_goal = max(0.0, lo_band - lo_band * tol)
    hi_goal = min(1.0, hi_band + hi_band * tol)
    cap = int(max_bars or 0)
    use_abc = str(arm).lower() != "no_abc"
    warm = 200 + 2 * prd + 2
    if N <= warm:
        return pos

    op = [b["o"] for b in bars]
    hi = [b["h"] for b in bars]
    lo = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    mas = [sma(c, n) for n in (50, 100, 150, 200)] + \
          [ema(c, n) for n in (20, 40)]

    # the script's `trend`: all six averages on one side of the body, twice running
    aligned = [0] * N                 # +1 all below the body, -1 all above, 0 mixed
    for i in range(N):
        body_hi = max(op[i], c[i])
        body_lo = min(op[i], c[i])
        above = below = 0
        for m in mas:
            if m[i] >= body_hi:
                above += 1
            elif m[i] <= body_lo:
                below += 1
        aligned[i] = 1 if (below > 0 and above == 0) else \
                     (-1 if (above > 0 and below == 0) else 0)
    trend = [0] * N
    for i in range(1, N):
        if aligned[i] == 1 and aligned[i - 1] == 1:
            trend[i] = 1
        elif aligned[i] == -1 and aligned[i - 1] == -1:
            trend[i] = -1
        else:
            trend[i] = trend[i - 1]

    pd = psar(bars)
    flip_up = [False] * N
    flip_dn = [False] * N
    for i in range(1, N):
        flip_up[i] = pd[i - 1] < 0 and pd[i] > 0
        flip_dn[i] = pd[i - 1] > 0 and pd[i] < 0

    # the script's own zigzag: a new window extreme on one side extends the
    # current leg, and the leg's last price moves with every new extreme
    n_win = max(2, int(prd))
    zz: list[float] = []            # alternating leg extremes, newest last
    zdir = 0
    abc_at = None                   # bar the newest ABC was confirmed on
    abc_px = 0.0                    # the extreme it retraced to
    abc_lo = abc_hi = 0.0           # running range since that bar
    ab_long = [False] * N
    ab_short = [False] * N
    side, held = 0, 0

    for i in range(1, N):
        # --- the script's real-time zigzag (highestbars/lowestbars of n_win bars)
        zchanged = False
        if i + 1 >= n_win:
            win_hi = max(hi[i - n_win + 1:i + 1])
            win_lo = min(lo[i - n_win + 1:i + 1])
            ph = hi[i] >= win_hi
            pl = lo[i] <= win_lo
            ndir = zdir
            if ph and not pl:
                ndir = 1
            elif pl and not ph:
                ndir = -1
            if ph or pl:
                val = hi[i] if ndir > 0 else lo[i]
                if ndir != zdir or not zz:
                    zz.append(val)
                    zchanged = True
                elif (ndir > 0 and val > zz[-1]) or (ndir < 0 and val < zz[-1]):
                    zz[-1] = val
                    zchanged = True
                zdir = ndir

        # --- ABC: the newest extreme retraced 38-62% of the previous leg, in a
        #     full cloud, with the current bar's wick outside the whole cloud
        if use_abc and zchanged and len(zz) >= 3 and zdir != 0:
            a_px = zz[-1]
            b_px = zz[-2]
            c_px = zz[-3]
            if b_px != c_px:
                rate = (a_px - b_px) / (c_px - b_px)
                if lo_goal <= rate <= hi_goal:
                    if zdir < 0 and trend[i] == 1 and lo[i] < min(m[i] for m in mas):
                        abc_at, abc_px = i, a_px
                        abc_lo, abc_hi = lo[i], hi[i]
                    elif zdir > 0 and trend[i] == -1 and hi[i] > max(m[i] for m in mas):
                        abc_at, abc_px = i, a_px
                        abc_lo, abc_hi = lo[i], hi[i]
        if abc_at is not None and abc_at != i:
            abc_lo = min(abc_lo, lo[i])
            abc_hi = max(abc_hi, hi[i])

        # --- the script's bounce: this bar dipped under an average and closed back
        #     above it with a body in the trend's direction
        touch_lo = min(lo[i], lo[i - 1])
        touch_hi = max(hi[i], hi[i - 1])
        bounced_up = c[i] > op[i] and any(touch_lo <= m[i] and c[i] > m[i] for m in mas)
        bounced_dn = c[i] < op[i] and any(touch_hi >= m[i] and c[i] < m[i] for m in mas)
        abc_recent = abc_at is not None and (i - abc_at) <= win
        # the script keeps `last_zz_point` moving with the newest leg extreme once
        # an ABC exists, so the invalidation is the live swing, not a frozen low
        last_zz = zz[-1] if (abc_at is not None and zz) else 0.0
        pattern_ok_l = (abc_recent and abc_lo >= last_zz) if use_abc else True
        pattern_ok_s = (abc_recent and abc_hi <= last_zz) if use_abc else True
        ab_long[i] = trend[i] == 1 and bounced_up and pattern_ok_l
        ab_short[i] = trend[i] == -1 and bounced_dn and pattern_ok_s

        # --- position: leave on a lost cloud or the SAR turning against the trade
        #     (the script's bracket, in the only form a position series can hold),
        #     enter on the SAR flip that follows an armed setup
        if side:
            held += 1
            if (side > 0 and (trend[i] != 1 or flip_dn[i])) or \
                    (side < 0 and (trend[i] != -1 or flip_up[i])) or \
                    (cap and held >= cap):
                side, held = 0, 0
        if side == 0 and i >= warm:
            if flip_up[i] and any(ab_long[max(0, i - k)] for k in range(win)):
                side, held = 1, 0
            elif flip_dn[i] and any(ab_short[max(0, i - k)] for k in range(win)):
                side, held = -1, 0
        pos[i] = side
    return pos


def fam_bb_reclaim(bars, n=20, k=2.0, rsi_n=3, low=30, high=70,
                   arm="lead", max_bars=0, **_):
    """A band breach that closes back inside it, with the oscillator leaving its extreme.

    Lead: geraked/tradingview ``strategies/BBRSI.pine`` (GitHub, queued 2026-12-09 by
    the discovery sweep; the author's own note cites the video it was written from).
    The script's long signal is four readings on two consecutive bars:

    * the previous close was **outside** the lower Bollinger band,
    * the previous RSI was **below 30**,
    * this close is back **inside** the band and this RSI is back above 30,
    * and this close is still **below the basis** (the bounce has not yet retraced the
      move it is reversing).

    That is not the band families already here. ``bb_walk`` is the opposite event — a
    run of closes *outside* the band, held as a trend until the basis. ``rsi_reversion``
    never looks at the band at all. ``session_sweep`` and ``crt`` ask for the same
    "breach then close back inside" shape, but on a *fixed session range* or a
    *three-candle range*, not on a moving volatility band, and with no oscillator.
    Here the band is the level and the oscillator is the second opinion, so the entry
    needs exhaustion and a reclaim on the same pair of bars.

    The exit is the script's own: a close crossing the basis closes the trade. The
    author's bracket (a 1.5x band-width stop and an equal-value target) is not
    reproduced — the lab charges one standard catastrophe stop against every family
    so the readings are comparable — and ``max_bars=0`` is "no clock", the convention
    used across this file.

    Two controls, each a complete rule with the same exit and the same bar pair, so
    the shape cannot borrow the name of one of its halves:

    * ``arm="no_rsi"`` — deletes the oscillator and keeps the band breach + reclaim.
      If the RSI gate is worth anything this arm must be worse.
    * ``arm="rsi_only"`` — deletes the band and keeps the oscillator recovery. This is
      the reading that says whether the *band* is doing the work rather than "buy a
      bounce after a red bar".

    ``rsi_n=3`` is the lead's own RSI length, not the lab's usual 14; it is left as
    the author had it because a 3-period RSI is what makes the exhaustion reading as
    short-lived as the script treats it, and it is stated here rather than tuned.
    """
    c = [b["c"] for b in bars]
    mid, up, lo = stdev_bands(c, n, k)
    r = rsi(c, rsi_n)
    N = len(bars)
    pos = [0] * N
    warm = max(n, rsi_n) + 1
    use_band = arm in ("lead", "no_rsi")
    use_rsi = arm in ("lead", "rsi_only")
    side, held = 0, 0
    cap = int(max_bars or 0)
    for i in range(1, N):
        if side:
            held += 1
            crossed = (side > 0 and c[i] >= mid[i]) or (side < 0 and c[i] <= mid[i])
            if crossed or (cap and held >= cap):
                side, held = 0, 0
        if side == 0 and i >= warm:
            long_ok = c[i] < mid[i]
            short_ok = c[i] > mid[i]
            if use_band:
                long_ok = long_ok and c[i - 1] < lo[i - 1] and c[i] > lo[i]
                short_ok = short_ok and c[i - 1] > up[i - 1] and c[i] < up[i]
            if use_rsi:
                long_ok = long_ok and r[i - 1] < low and r[i] > low
                short_ok = short_ok and r[i - 1] > high and r[i] < high
            if long_ok:
                side, held = 1, 0
            elif short_ok:
                side, held = -1, 0
        pos[i] = side
    return pos


def fam_toll_gate(bars, n=20, atr_n=14, target_atr=3.0, trail_atr=2.5,
                  toll_bps=10.0, k=3.0, arm="both", max_bars=0, **_):
    """Refuse a breakout unless the move it aims at pays the round trip three times.

    Lead (queued 2026-12-10 as `volatility_toll_gate`): every rule that traded often
    this period lost for one arithmetic reason, not for a lack of direction — it
    captured fewer basis points per trade than the 10-bps taker round trip costs
    (prior_extreme 1h earned $7.67 a trade and paid $8.42). The capture available on
    a breakout scales with volatility; the toll does not. So the entry is gated on
    exactly that comparison: the target this trade aims at, in price terms, must be
    at least ``k`` times the round-trip toll, or no position is taken. The exit is a
    multi-ATR target or a ratcheting trail, so one toll buys one large move instead
    of several small ones — there is no time exit by default.

    ``toll_bps`` stays a parameter rather than a cost-model lookup because a family
    cannot see fees: the number is the venue's taker/taker round trip, stated in the
    rule so the gate means the same thing when the cost model is versioned. ``k=3``
    is the lead's claim (three times the toll), not a tuned setting.
    """
    N = len(bars)
    c = [b["c"] for b in bars]
    hi = [b["h"] for b in bars]
    lo_ = [b["l"] for b in bars]
    at = alpha._atr(bars, int(atr_n))
    need = float(k) * float(toll_bps) / 10000.0     # expected capture, as a fraction
    pos = [0] * N
    side = 0
    stop = target = peak = 0.0
    age = 0
    cap = int(max_bars or 0)
    for i in range(N):
        prev = pos[i - 1] if i else 0
        if not prev:
            side = 0
            if i >= n and at[i] and at[i] > 0:
                # What this trade is aiming at, as a share of price, versus the toll.
                expected = float(target_atr) * at[i] / c[i]
                if expected >= need:
                    if c[i] > max(hi[i - n:i]) and arm in ("both", "long"):
                        side, peak, age = 1, c[i], 0
                        stop = c[i] - trail_atr * at[i]
                        target = c[i] + target_atr * at[i]
                    elif c[i] < min(lo_[i - n:i]) and arm in ("both", "short"):
                        side, peak, age = -1, c[i], 0
                        stop = c[i] + trail_atr * at[i]
                        target = c[i] - target_atr * at[i]
            pos[i] = side
            continue
        age += 1
        a = at[i] if at[i] and at[i] > 0 else 0.0
        if prev > 0:
            peak = max(peak, c[i])
            if a:
                stop = max(stop, peak - trail_atr * a)
            done = c[i] <= stop or c[i] >= target
        else:
            peak = min(peak, c[i])
            if a:
                stop = min(stop, peak + trail_atr * a)
            done = c[i] >= stop or c[i] <= target
        if done or (cap and age >= cap):
            side, stop, target, peak = 0, 0.0, 0.0, 0.0
            pos[i] = 0
        else:
            pos[i] = side
    return pos


def _thrust_side(held: int, close: float, up: float, dn: float, arm: str) -> int:
    """One bar of the Dual Thrust state machine: enter on a line, flip on the other.

    Kept as its own function because the session rule and the gap rule below share
    the transitions and differ only in where the lines come from. A close through
    the opposite line closes a long; with `arm="both"` it is also the mirror entry,
    which is how the lead trades, so the flip is the rule rather than an afterthought.
    """
    if held == 0:
        if close > up and arm in ("both", "long"):
            return 1
        if close < dn and arm in ("both", "short"):
            return -1
        return 0
    if held > 0:
        if close < dn:
            return -1 if arm in ("both", "short") else 0
        return 1
    if close > up:
        return 1 if arm in ("both", "long") else 0
    return -1


def fam_dual_thrust(bars, look_days=4, k=0.5, carry=False, arm="both", **_):
    """Break the session's own open by a multiple of a MIXED-extreme range.

    Lead: `je-suis-tm/quant-trading` `Dual Thrust backtest.py` (queued 2026-12-09 by
    the discovery sweep). Dual Thrust is the one published intraday rule this file
    has never asked, and its reference price is unlike anything else here: not a
    channel, a band, a swing or a VWAP, but *the session's own open*, fixed for the
    whole session. The distance traded away from it is a range built from two
    different pairs of extremes — `max(high) - min(close)` and
    `max(close) - min(low)`, taking whichever is wider. That mixture is the part no
    family does: every other breakout here measures one pair (high-to-high, or
    close-to-close) and so registers either spikes or bodies, never the larger of
    the two. It exists because a bar that closed near its high carries the move that
    a wick-only measure throws away.

    A session is a UTC day. The previous `look_days` complete days price the range
    and the day's own open sets the two lines at `up = open + k * range` and
    `dn = open - k * range`. A close through `up` is a long, a close through `dn`
    is a short, and a close through the opposite line is the exit — and, with
    `arm="both"` (the default), the mirror entry, which is how the lead trades.
    `carry=False` closes at the first bar of the next day so nothing is held through
    the level reset; `carry=True` holds the position and re-anchors on the new open,
    the control that separates "the session open is a good reference" from "the
    day-end exit is the good part".

    On a frame a day or slower a session has no inside to trade, so the anchor is
    the *previous bar's close* — the gap reference — with the same mixed range over
    the previous `look_days` bars. Same claim, measurable on every frame, instead of
    three frames reporting "no trades" by construction.

    Prices come from days that have already closed and from the current day's first
    bar, so no bar can know its own session's range.
    """
    N = len(bars)
    pos = [0] * N
    look = max(1, int(look_days))
    if N < look + 2:
        return pos
    t = [b["t"] for b in bars]
    c = [b["c"] for b in bars]
    # Bar length from the opening bars only, the same rule hour_drift uses: a much
    # later gap must not decide every earlier bar's session.
    steps = {}
    for i in range(1, min(N, 49)):
        d = t[i] - t[i - 1]
        if d > 0:
            steps[d] = steps.get(d, 0) + 1
    step = max(steps.items(), key=lambda kv: (kv[1], -kv[0]))[0] if steps else 0
    k = float(k)

    # A frame of 20 hours or slower has no within-session bars to trade: anchor on
    # the previous close (the gap) and measure the same mixed range over bars.
    if step >= 20 * 3600 * 1000:
        rng = [0.0] * N
        for i in range(look, N):
            hh = max(b["h"] for b in bars[i - look:i])
            ll = min(b["l"] for b in bars[i - look:i])
            hc = max(b["c"] for b in bars[i - look:i])
            lc = min(b["c"] for b in bars[i - look:i])
            rng[i] = max(hh - lc, hc - ll)
        held = 0
        for i in range(N):
            if i and rng[i] > 0:
                up, dn = c[i - 1] + k * rng[i], c[i - 1] - k * rng[i]
                held = _thrust_side(held, c[i], up, dn, arm)
            pos[i] = held
        return pos

    day = [x // 86_400_000 for x in t]
    agg: dict[int, dict] = {}
    order: list[int] = []
    for i, b in enumerate(bars):
        d = day[i]
        a = agg.get(d)
        if a is None:
            agg[d] = {"o": b["o"], "h": b["h"], "l": b["l"], "hc": b["c"],
                      "lc": b["c"], "i": i}
            order.append(d)
            continue
        if b["h"] > a["h"]:
            a["h"] = b["h"]
        if b["l"] < a["l"]:
            a["l"] = b["l"]
        if b["c"] > a["hc"]:
            a["hc"] = b["c"]
        if b["c"] < a["lc"]:
            a["lc"] = b["c"]
    lines: dict[int, tuple[float, float]] = {}
    for j, d in enumerate(order):
        if j < look:
            continue
        past = [agg[order[x]] for x in range(j - look, j)]
        hh = max(a["h"] for a in past)
        ll = min(a["l"] for a in past)
        hc = max(a["hc"] for a in past)
        lc = min(a["lc"] for a in past)
        rng = max(hh - lc, hc - ll)
        if rng <= 0:
            continue
        o = agg[d]["o"]
        lines[d] = (o + k * rng, o - k * rng)
    held = 0
    for i in range(N):
        d = day[i]
        lv = lines.get(d)
        if agg[d]["i"] == i:
            # First bar of the session: the open is fixed here, nothing to trade it
            # against yet, and a position carried in from yesterday ends here.
            if not carry:
                held = 0
            pos[i] = held
            continue
        if lv is None:
            if not carry:
                held = 0
            pos[i] = held
            continue
        held = _thrust_side(held, c[i], lv[0], lv[1], arm)
        pos[i] = held
    return pos


def fam_undercut_reclaim(bars, max_bars=0, reverse=True, **_):
    """Two closes in a row, the second undercutting the first bar's low and reclaiming.

    Lead (geraked/tradingview, ``strategies/CP1.pine``, queued by the discovery
    sweep on 2026-12-09): a two-bar shape, not a level - the previous bar closed
    up, the current bar closed up even higher, yet its low traded UNDER the
    previous bar's low and its open. The stop run took the weak hands out and the
    close put the price back on top; the script's own default is to trade AGAINST
    that show of strength (``Reverse Signal`` is on by default), with the signal
    bar's low as the stop and the same distance as the target.

    Every other family here reads a level, a band, an indicator, a run of bars or
    the clock. This is the only one whose trigger is an intraday violation of the
    previous bar that the close erases - an undercut-and-reclaim, which is how a
    stop sweep actually prints.

    ``reverse=True`` is the script's shipped setting (fade the reclaim);
    ``undercut_hold`` is the same trigger traded with the reclaim, declared as its
    own family so direction is measured rather than assumed. The bracket is the
    lead's: stop at the signal bar's extreme, target one risk away.
    """
    N = len(bars)
    if N < 3:
        return [0] * N
    cap = int(max_bars or 0)
    pos = [0] * N
    side, stop, target, age = 0, 0.0, 0.0, 0
    for i in range(1, N):
        b = bars[i]
        prev = pos[i - 1]
        if prev:
            age += 1
            if side > 0:
                done = b["l"] <= stop or b["h"] >= target
            else:
                done = b["h"] >= stop or b["l"] <= target
            if cap and age >= cap:
                done = True
            pos[i] = 0 if done else side
            if done:
                side = 0
            continue
        p = bars[i - 1]
        long_sig = (p["c"] > p["o"] and b["c"] > b["o"] and p["o"] < b["o"]
                    and b["c"] > p["c"] and b["l"] < p["l"] and b["l"] < p["o"])
        short_sig = (p["c"] < p["o"] and b["c"] < b["o"] and p["o"] > b["o"]
                     and b["c"] < p["c"] and b["h"] > p["h"] and b["h"] > p["o"])
        if long_sig:
            entry = b["c"]
            risk = entry - p["l"]
            if risk <= 0:
                continue
            if reverse:
                side, stop, target = -1, entry + risk, entry - risk
            else:
                side, stop, target = 1, p["l"], entry + risk
        elif short_sig:
            entry = b["c"]
            risk = p["h"] - entry
            if risk <= 0:
                continue
            if reverse:
                side, stop, target = 1, entry - risk, entry + risk
            else:
                side, stop, target = -1, p["h"], entry - risk
        else:
            continue
        pos[i], age = side, 0
    return pos


def fam_body_mass(bars, look=26, require="max", atr_mult=1.0, atr_n=26,
                  arm="follow", max_bars=0, **_):
    """Body-mass trigger: the bar whose own body is the biggest in ``look`` bars.

    Lead: harryguiacorn's Body Mass Indicator (queued 2026-12-10 by the discovery
    sweep). The script marks a bar whose body — ``abs(close - open)`` — is the
    largest of the last 26, and optionally any bar whose body exceeds ``atr_mult``
    ATRs. Read as a rule, the marker is an entry in the direction the body closed:
    a bar that kept most of its travel says the move had participation, and the
    trade is continuation of it until the opposite engine bar prints.

    Nothing else in this file keys off body size. ``streak_fade`` reads a run of
    closes, ``range_fade``/``shooting_star`` read a wick or a close position inside
    one bar, and the volume families read volume; this is the only trigger built on
    how much distance the bar covered *and kept*.

    ``require="max"`` is the script's shipped marker, ``"atr"`` is its optional
    second one and ``"both"`` demands both. ``arm="fade"`` trades the same event
    against the body, so continuation cannot be credited without being measured.
    ``max_bars=0`` holds until the opposite engine bar, the script's own reading.
    """
    N = len(bars)
    if N < 3:
        return [0] * N
    look = max(int(look), 1)
    body = [abs(b["c"] - b["o"]) for b in bars]
    at = alpha._atr(bars, int(atr_n))
    pos = [0] * N
    age = 0
    for i in range(N):
        prev = pos[i - 1] if i else 0
        j0 = max(0, i - look + 1)
        biggest = body[i] >= max(body[j0:i + 1])
        big = at[i] > 0 and body[i] > float(atr_mult) * at[i]
        if require == "atr":
            q = big
        elif require == "both":
            q = biggest and big
        else:
            q = biggest
        sig = 0
        if q and i > 0 and bars[i]["c"] != bars[i]["o"]:
            sig = 1 if bars[i]["c"] > bars[i]["o"] else -1
            if arm == "fade":
                sig = -sig
        if sig:
            pos[i], age = sig, 0
        elif prev:
            age += 1
            if max_bars and age >= int(max_bars):
                pos[i], age = 0, 0
            else:
                pos[i] = prev
    return pos


def fam_accel_bands(bars, length=20, factor=0.001, scale=4000.0, arm="both",
                    exit="basis", max_bars=0, **_):
    """Acceleration Bands: a high/low envelope widened by the bar's own range.

    Lead: everget's Acceleration Bands (queued 2026-12-10), Price Headley's
    indicator. The multiplier is ``scale x factor x (high - low) / (high + low)``
    and it is applied to the HIGH and the LOW *before* the average, so the band is
    the average high/low widened in proportion to how wide the tape's own bars are
    — not an ATR (``keltner_break``) and not a standard deviation (``bb_walk``).
    A close above the upper band is the entry; the exit is the first close back at
    the channel's basis, the same reading as a moving-average channel.

    ``factor=0`` collapses the envelope to the plain average high/low channel with
    everything else identical: that is the control the acceleration term has to
    beat, and it is a knob rather than a second family so the two readings cannot
    drift apart.
    """
    N = len(bars)
    if N < 2:
        return [0] * N
    c = [b["c"] for b in bars]
    up_src, lo_src = [], []
    for b in bars:
        rel = (b["h"] - b["l"]) / max(b["h"] + b["l"], 1e-12)
        m = float(scale) * float(factor) * rel
        up_src.append(b["h"] * (1.0 + m))
        lo_src.append(b["l"] * (1.0 - m))
    n = max(int(length), 1)
    up = sma(up_src, n)
    lo = sma(lo_src, n)
    basis = sma(c, n)
    pos = [0] * N
    age = 0
    for i in range(N):
        prev = pos[i - 1] if i else 0
        if prev == 1:
            age += 1
            out = c[i] < (basis[i] if exit == "basis" else lo[i])
            if max_bars and age >= int(max_bars):
                out = True
            pos[i] = 0 if out else 1
        elif prev == -1:
            age += 1
            out = c[i] > (basis[i] if exit == "basis" else up[i])
            if max_bars and age >= int(max_bars):
                out = True
            pos[i] = 0 if out else -1
        elif c[i] > up[i]:
            pos[i], age = 1, 0
        elif c[i] < lo[i] and arm != "long":
            pos[i], age = -1, 0
    return pos


FAMILIES = {
    # Queued 2026-12-10 by the discovery sweep, both implemented the same day so the
    # numbers are re-runnable instead of living in a preview. `body_mass` is the only
    # trigger here built on how much distance a bar covered and kept; `accel_bands`
    # is the only envelope whose width is the bar's own relative range rather than a
    # volatility statistic, with `factor=0` as the plain channel it must beat.
    "body_mass": (fam_body_mass,
                  {"look": 26, "require": "max", "atr_mult": 1.0, "atr_n": 26,
                   "arm": "follow", "max_bars": 0}),
    "accel_bands": (fam_accel_bands,
                    {"length": 20, "factor": 0.001, "scale": 4000.0,
                     "arm": "both", "exit": "basis", "max_bars": 0}),
    # Queued 2026-12-10 as `streak_fade`: the first family here that reads a RUN of
    # bars rather than a level, a band or one candle's shape. Defaults are the lead's
    # claim - a four-close run, faded, exited at the run's own midpoint or after eight
    # bars. `arm="follow"` is the same trigger traded with the run, queued as its own
    # cell, so exhaustion and momentum are separated by measurement.
    "streak_fade": (fam_streak_fade, {"n": 4, "max_bars": 8, "arm": "fade"}),
    # Queued 2026-12-10 as `volatility_toll_gate`, implemented the same day because
    # it is the one rule the period's losses point at directly: the frequent rules
    # do have a gross edge (prior_extreme 1h earns $7.67 a trade) and lose only
    # because the toll is $8.42. Defaults are the work order's own claim — a 20-bar
    # breakout, entry refused unless a 3-ATR target is at least three times the
    # 10-bps round trip, exit at that target or a 2.5-ATR trail, no time exit.
    "toll_gate": (fam_toll_gate,
                  {"n": 20, "atr_n": 14, "target_atr": 3.0, "trail_atr": 2.5,
                   "toll_bps": 10.0, "k": 3.0, "arm": "both", "max_bars": 0}),
    "sma_cross": (fam_sma_cross, {"fast": 9, "slow": 21}),
    # Queued leads found 2026-12-09 (Alorse MTF+MACD and the FlipFlop Ichimoku repo),
    # implemented the same day so the numbers can be re-run instead of living in a
    # preview harness. `macd_divergence` is the only oscillator-agreement rule here;
    # `flipflop_level` is the polarity-level twin of `donchian_trail`.
    "macd_divergence": (fam_macd_divergence,
                        {"fast": 12, "slow": 26, "signal": 9, "lbL": 7, "lbR": 2,
                         "range_lower": 10, "range_upper": 200, "ma_fast": 150,
                         "ma_slow": 600, "zero_gate": True, "max_bars": 24,
                         "arm": "both"}),
    "flipflop_level": (fam_flipflop_level,
                       {"look": 20, "arm": "both", "max_bars": 0}),
    # Library leads found 2026-12-09: an ATR trail with a calm-volatility gate
    # (AlgoNexta Trail Pilot) and a regression-corridor pullback with a trend-quality
    # gate (blitz_algo Corridor Rebound). The gates default ON because they are the
    # leads' claims; the grid queues the ungated/one-sided arms as their own cells.
    "trail_pilot": (fam_trail_pilot,
                    {"trail_atr": 2.0, "atr_n": 10, "vol_look": 21, "vol_q": 0.75,
                     "norm_look": 1000, "trend_len": 200, "extreme_n": 20,
                     "max_bars": 0, "arm": "long"}),
    "corridor_rebound": (fam_corridor_rebound,
                         {"windows": (50, 100, 200), "r2_min": 0.35, "band": 1.5,
                          "dip": 1.0, "reclaim": 0.5, "setup_memory": 5,
                          "max_bars": 30, "arm": "both"}),
    "ao_cross": (fam_ao_cross, {"fast": 5, "slow": 34}),
    "bb_walk": (fam_bb_walk, {"n": 20, "k": 2.0, "confirm": 3}),
    "rsi_reversion": (fam_rsi_reversion, {"n": 14, "low": 30, "high": 70}),
    "ha_trend": (fam_ha_trend, {"n": 3}),
    # Six leads queued 2026-12-08 and left unimplemented until now: a
    # volatility-scaled channel break, a histogram trigger, a Donchian break with a
    # Chandelier exit, a price z-score fade, a single-candle rejection and a
    # session-VWAP stretch fade. Each is its own mechanism, and each has a sibling
    # already measured here (bb_walk, sma_cross, trail_ride, rsi_reversion, nothing
    # for a single bar, vwap_reclaim) so the reading is a comparison and not a
    # number in isolation.
    "keltner_break": (fam_keltner_break, {"n": 20, "mult": 2.0, "atr_n": 20, "arm": "both"}),
    "macd_hist": (fam_macd_hist, {"fast": 12, "slow": 26, "signal": 9, "arm": "long"}),
    "donchian_trail": (fam_donchian_trail,
                       {"n": 20, "trail_atr": 3.0, "atr_n": 14, "max_bars": 0}),
    "zscore_reversion": (fam_zscore_reversion,
                         {"n": 48, "z": 2.0, "exit_z": 0.0, "max_bars": 0}),
    "shooting_star": (fam_shooting_star,
                      {"wick": 2.0, "body": 0.5, "max_bars": 4, "arm": "short"}),
    # Queued as `ibs_reversion` (the last structural idea the backlog held): the entry
    # reading is where a bar CLOSED inside its own high-low range, normalised by that
    # range, so the same threshold means the same thing on a quiet day and a crash.
    # The trend filter is the mirror of the entry: a weak close is only a pullback
    # while price is above its mean. Defaults are the canonical cell (mean 200 bars,
    # 20%/80% of the range, 12-bar hold, both directions); `trend="off"` and the two
    # one-sided arms are queued as their own cells so neither the filter nor the short
    # side can be credited without being measured.
    "ibs_reversion": (fam_ibs_reversion,
                      {"n": 200, "low": 0.2, "high": 0.8, "max_bars": 12,
                       "arm": "both", "trend": "mean"}),
    "vwap_dev": (fam_vwap_dev, {"dev": 2.0, "session_hours": 24, "max_bars": 48}),
    # Proposed in-house 2026-12-09: the only family here that reads the clock
    # rather than a price shape. `look` is the trailing window the hours are
    # ranked on, `share` the fraction of the day held (0.125 = 3 hours), and
    # `arm="short"` holds the worst hours instead, so the direction is measured
    # rather than assumed.
    "hour_drift": (fam_hour_drift,
                   {"look": 21, "share": 0.125, "arm": "long"}),
    "psar": (fam_psar, {}),
    "vwap_reclaim": (fam_vwap_reclaim,
                     {"dev": 1.5, "max_bars": 24, "exit_dev": 0.0, "session_hours": 24}),
    "range_fade": (fam_range_fade,
                   {"n": 20, "retest_bars": 3, "max_bars": 32, "confirm": False}),
    "rsi_confirm": (fam_rsi_confirm,
                    {"n": 14, "high": 70, "low": 30, "exit_rsi": 50, "max_bars": 24}),
    # The lead worth keeping from the byttrade repo: a ratchet is the only exit.
    # The trend gate is on by default because that is the piece that measured.
    # `vol_gate`/`vol_look` default to 0 (off) so every earlier measurement of
    # this family resolves to the same configuration it was recorded under.
    "trail_ride": (fam_trail_ride,
                   {"n": 20, "trail_atr": 3.0, "regime_len": 200, "max_bars": 0,
                    "vol_gate": 0.0, "vol_look": 576}),
    # Lead: AlgoAlpha's market-structure profiles. Entry is a close through the
    # last *confirmed* swing point (a level price already failed at, not the
    # highest high of a rolling window); exit is a close through the opposite
    # swing, or a time stop. Deliberately separate from `range_fade`, which fades
    # the same poke: this one takes it.
    #
    # `structure` stays OFF in the defaults for the same reason trail_ride's
    # volatility gate does: every cell already in the registry was measured with
    # the plain break, and a default flip would silently re-label those rows under
    # a rule they never ran. The filtered arm is measured as its own cells in
    # `loop.PARAM_GRID` — and it is the arm that measured (BTC 4h: 160 trades,
    # +0.203R, 6/6 stretches, against 499 / +0.061R / 3-of-6 unfiltered).
    # `exit_n=0` keeps that rule exactly: one pivot width for the entry level and
    # for the exit level, which is what every stored row carries. A non-zero
    # `exit_n` is the two-scale rule from the "Mechanical Swing Structure" lead
    # (entry on the small structure, exit on the big one) and is queued as its own
    # cells so no measured row is silently re-labelled. Measured 2026-12-06 on BTC
    # 120m at a 2xATR stop: single lens $0.67 a trade, 4 of 6 stretches; exit read
    # on a 20-bar structure $6.93, 6 of 6, 24.6% a year — and a spike, since 10
    # bars makes $2.43 and 30 makes $5.95, both on 4 of 6.
    "swing_structure": (fam_swing_structure,
                        {"n": 5, "max_bars": 24, "structure": False, "exit_n": 0}),
    # Lead: jacobegolding's "Adaptive Market Structure Pro V3.8" (TradingView
    # EPLJ6OlF, queued 2026-12-07). The level is the same confirmed swing
    # `swing_structure` already trades; the claim worth measuring is that a level
    # WITNESSED by a slower frame's swing is a different event, which no family in
    # this file has ever asked. `arm="solo"` is the identical break with the
    # witness deleted (re-derived from the same `structure_levels` code, pinned
    # against `swing_structure` by a test) and `arm="apart"` is the mirror, so
    # neither the level nor "traded less often" can take credit for the witness.
    "confluence_break": (fam_confluence_break,
                         {"n": 5, "arm": "confluence", "htf_tf": "D", "htf_pivot": 5,
                          "tol": 0.5, "exit_n": 0, "max_bars": 0}),
    # Lead: Zeiierman's "Volume Reclaim Nodes" (TradingView). The level that
    # matters is one price repeatedly arrived at and was *turned away from*, not
    # one where volume merely accumulated; the entry is a close through that
    # shelf. Every other family here breaks a rolling extreme or an average — none
    # of them breaks a level whose own rejection history made it a wall.
    "vol_shelves": (fam_vol_shelves,
                    {"look": 576, "bins": 30, "refresh": 12, "min_touches": 8,
                     "max_bars": 12, "dev_atr": 0.25, "target_atr": 0.0}),
    # Own proposal (2026-12-02): every family here breaks a level, and none of
    # them asks what the tape looked like *before* the break. This one only takes
    # the break while the previous bar's volatility was in the bottom slice of its
    # own recent history. `q=0` is the identical breakout with the gate off and is
    # measured as its own cell: without that control the family would be a
    # breakout with an unmeasured filter bolted on, which is the thing
    # "reject-by-default" exists to prevent.
    "vol_squeeze": (fam_vol_squeeze,
                    {"n": 20, "look": 96, "q": 0.25, "max_bars": 24, "min_hold": 1}),
    # Lead: Jos-ProTrader's "Volume Map + Liquidity Taken" (TradingView). The
    # event is a sweep — price takes the stops beyond a confirmed swing and closes
    # back inside — and the lead's own claim is that the signal only counts on
    # above-average volume. `vol_mult=0` is the gate OFF and is measured as its own
    # cell: without that control the family would be a sweep fade with an
    # unmeasured volume filter bolted on, which is exactly what
    # "reject-by-default" exists to prevent. This family is the *fade* of the same
    # poke `swing_structure` takes, so the two are a matched pair on one event.
    "liquidity_sweep": (fam_liquidity_sweep,
                        {"pivot": 5, "vol_mult": 0.0, "vlook": 20, "max_bars": 12}),
    # Lead: QuantNomad's "Relative Volume & Anomalies" (TradingView UtVWRMwd).
    # Volume normalised against its own history before it is called unusual —
    # the only lead in this file whose entire content is a normalisation, so the
    # baseline is what gets measured: `tod` (same UTC hour, the lead) against
    # `flat` (plain trailing mean, the control). `mult=0` removes the gate
    # entirely, and both directions are run because a volume anomaly does not say
    # which way price goes.
    "rel_volume": (fam_rel_volume,
                   {"mult": 2.0, "arm": "follow", "norm": "tod", "look": 96,
                    "days_look": 20, "max_bars": 12}),
    # Lead: PrismAlgoDev, "Adaptive Volume Flow & Regime Matrix" (TradingView
    # lWltSlJS), queued 2026-12-07. A *signed* volume reading — close-location and
    # body-to-range polarity, weighted by volume relative to a rolling median and
    # then divided by its own RMS — which is a different object from `rel_volume`'s
    # "was volume unusual" gate. Defaults are the cells that were measured; `fade`
    # and `price` exist so neither the transform nor the trend can be credited to
    # the volume.
    "volume_flow": (fam_volume_flow,
                    {"arm": "flow", "smooth": 9, "look": 480, "cap": 4.0,
                     "thresh": 2.0, "rms_win": 240, "max_bars": 0}),
    # Lead: sanmaxdev/twingrid-binance (discovery queue, 2026-12-03). A *step
    # grid*: buy a fixed multiple of ATR below a slow mean, sell a fixed ATR
    # target above the fill (mirrored above the mean). `target_atr=0` is the
    # control arm — same entries, exit back at the anchor — so the grid's own
    # exit is measured against the same trades without it. `anchor` is in bars:
    # 240 on 5m is 20 hours, a reference price that does not chase the scalp.
    "grid_fade": (fam_grid_fade,
                  {"anchor": 240, "step_atr": 2.0, "target_atr": 0.0, "max_bars": 48}),
    # Lead: MAlphaCore's "M-Alpha-Fibonacci Check" (TradingView bsyWy3RX). A
    # pullback to a Fibonacci level of the last confirmed swing is an entry in
    # the swing's direction. `random_depth` is the control arm the lead's own
    # author used: the same swing and the same touch rule, with the line drawn
    # from a seeded value between 10% and 90% instead of a ratio. `depth` holds
    # at 61.8 because that is the level the lead is actually about; the queue
    # sweeps the other named ratios as their own cells.
    "fib_retrace": (fam_fib_retrace,
                    {"swing": 5, "depth": 61.8, "random_depth": False, "tol": 0.25,
                     "max_bars": 24}),
    # Lead: Kelly Carter's "Demand Supply & Order Block Pro" (TradingView lXOmwB9g).
    # A structure break arms a trade, but the entry waits for price to come back
    # into the origin candle (the last opposite candle before the break) and close
    # back out of it. `retest=False` is the control arm — the identical break
    # entered on its own close — so the lead's own claim is measured against the
    # break it is bolted onto rather than assumed.
    "order_block": (fam_order_block,
                    {"pivot": 5, "block": 20, "retest": True, "retest_bars": 6,
                     "max_bars": 24, "origin": "both", "gate": "off",
                     "gate_tf": "240", "gate_pivot": 5}),
    # Lead: LuxAlgo, "Not every liquidity sweep is..." (video aPsGPQfOclo, queued
    # 2026-12-03 from its subtitles). A change of character, THEN a wick sweep in
    # the same direction, THEN the break beyond the sweep candle — continuation
    # rather than the fade `liquidity_sweep` takes of the same event. `arm` is the
    # one knob that carries the claim and every setting is a complete rule, so the
    # sweep and the trend flip are each measured on their own as well as together:
    # `break` is the bare confirmed-swing break, `choch` the flip alone, `sweep`
    # the sweep-continuation alone, `both` the lead. Without those arms a positive
    # reading could not be attributed to the part that produced it.
    "choch_sweep": (fam_choch_sweep,
                    {"n": 5, "window": 12, "arm": "both", "max_bars": 12}),
    # Lead: MarkitTick's "Guppy Multiple Moving Average" (TradingView xqoCO5vx).
    # Two clusters of six exponential averages; the claim is that the *breadth*
    # of the agreement between them carries information that one line crossing
    # another does not. `arm="pair"` is the control and the reason the family is
    # worth queuing at all: the same twelve averages and the same exits, with the
    # state decided by one line from each cluster — the exact reduction the lead
    # says its indicator avoids. `full` is the author's stricter reading, where
    # the clusters must clear each other completely.
    "gmma": (fam_gmma, {"arm": "avg", "max_bars": 24}),
    # Lead: tradewsamet's "Liquidity Sweep Grade Map" (TradingView 4I5opuyE). The
    # sweep's own print (depth, close-back-inside, volume) is ranked against the
    # chart's trailing sweeps and graded; the claim is that grade predicts the
    # outcome. `arm` is the whole test: `off` is the same geometry with no
    # grading, so the two graded arms are judged against a rule that differs in
    # one thing. Default `off` on purpose — every earlier liquidity_sweep row was
    # measured ungraded, and defaulting to `top` would silently re-label them
    # under a filter they never ran.
    "sweep_grade": (fam_sweep_grade,
                    {"pivot": 5, "look": 200, "arm": "off", "max_bars": 12,
                     "min_hist": 20}),
    # Lead: lucymatos' "OHLC StatMap - Volatility Regime (Multi-Timeframe)"
    # (TradingView tkgnkk3Q). Each candle is described by two distances from its
    # own open: the shake-out against its eventual direction and the run with it;
    # the author's routine is to treat the first as noise and target the second.
    # Expressed as the only rule a position series can carry (stop at the median
    # shake-out, target at the median run, entered at the session open), the
    # payoff is ~3.5:1, so a *coin flip* earns gross — which is why `arm` and
    # `barrier` are both measured on the same tape. `random` (seeded entry bar and
    # direction, same barriers) is the null the open has to beat, `short` is the
    # mirror that shows whether the map carries direction at all, and
    # `barrier="atr"` is the identical shape with none of the statistics.
    "session_map": (fam_session_map,
                    {"arm": "long", "barrier": "map", "epoch": 16, "look": 200,
                     "max_bars": 0}),
    # Lead: RafaelZioni's "Quant Drift Kelly Options" (TradingView QlRvZ1gJ,
    # queued 2026-12-04 from the script library). The claim is that a Kalman
    # filter on the return tracks the underlying drift better than a moving
    # average because it shrinks its gain when returns are noisy; the trade is
    # taken when that drift implies conviction above a threshold. `arm="mean"` is
    # the control the whole family exists to have: a plain average over the
    # filter's own steady-state memory, so the filter's *weighting* is the one
    # thing that differs. The author's own note that the read is "stronger over
    # longer horizons" is why `horizon` is a swept knob and the 15-minute cell is
    # not assumed to be the one it works on.
    "drift_trend": (fam_drift_trend,
                    {"arm": "kalman", "qr": 0.05, "horizon": 8, "thresh": 0.58,
                     "exit_thresh": 0.50, "vol_look": 96, "max_bars": 48}),
    # Lead: KingDonut's "SqueezeBox" (TradingView EjCYxGPB, queued 2026-12-06 from
    # the script library). The mechanism is two ALMA-based bands and a *box* that
    # freezes at the fast band's edges once both bands have been narrowing for a
    # run of candles, then a break only counts when the bands expand on the break
    # bar and a smoothed momentum z-score agrees with the direction. `confirm`
    # carries the controls: `close` deletes both confirmation halves, `expand` and
    # `momentum` keep one each, so a positive reading cannot be credited to
    # "confirmation" when only one of its halves did the work. The knobs here are
    # deliberately only those the queue can step — `alma`'s own offset/sigma are
    # fixed at the values the script ships, because sweeping a weighting curve
    # nobody published would be fitting this lab's own invention.
    "swing_zone": (fam_swing_zone,
                   {"pivot": 10, "confirm": "both", "wick": 2.0, "tol": 0.5,
                    "arm": "zone", "max_bars": 48}),
    "squeezebox": (fam_squeezebox,
                   {"fast": 21, "slow": 34, "k": 2.0, "min_squeeze": 2,
                    "confirm": "full", "mom_len": 3, "mom_smooth": 3,
                    "max_bars": 0, "box_life": 96}),
    # Lead: Julien_Exe's "Adaptive Polynomial Trend Finder" (TradingView K7vqwfrh,
    # queued 2026-12-06 from the script library). Two claims, each with its own
    # control queued beside it: `deg=2` (the quadratic read) against `deg=1` (the
    # identical windows and selection, a straight line), and `pick=True` (the
    # best-fitting window wins) against `pick=False` (the shortest window, held).
    # `counter` is the mirror, so a positive reading cannot be credited to price
    # reverting. Measured 2026-12-06: the curve pays 10 cents a trade where the
    # straight line pays 72, so the line is what this family is worth.
    "poly_trend": (fam_poly_trend,
                   {"arm": "both", "short": 20, "long": 80, "pick": True, "deg": 2,
                    "r2_min": 0.0, "max_bars": 0}),
    # Lead: GOLD_HUNTER_SIGNALS' "SuperTrend Pro | Buy & Sell Signals"
    # (TradingView FY7bncWH, queued 2026-12-04 from the script library). The
    # band-and-flip description is a channel rule already measured here; what the
    # script adds is the one-sided ratchet on the band. `arm="band"` is the
    # control — the identical bands with no ratchet — so the ratchet's own
    # contribution is measured instead of credited. `max_bars=0` reproduces the
    # published rule (the state is the only exit); the queue's non-zero cells add
    # the time stop the scalp objective imposes.
    #
    # `gate` is a second, independent lead (Multi Timeframe Structure PerpWick,
    # queued 2026-12-04): a three-state read of the higher frame's swing structure,
    # where a break against the trend is *neutral* rather than a reversal. It is
    # deliberately NOT in this defaults dict: `loop.resolved` merges these defaults
    # into every run's recorded config, so a new key here would make all 60 stored
    # supertrend rows resolve to a config that was never measured and re-run the
    # whole family. The family's own signature carries the default ("off"), which
    # is what `run` uses, so stored rows keep their meaning and a gate cell is new
    # only when the queue explicitly asks for one.
    "supertrend": (fam_supertrend,
                   {"mult": 3.0, "n": 10, "arm": "supertrend", "max_bars": 0}),
    # Lead: getphantomflow's "Clean Trend & Key Areas [Lite]" (TradingView
    # yu2vNtdA, queued 2026-12-04 from the script library). Same band as
    # `supertrend` above (literally the same function), and the question is
    # whether waiting for the pullback into the last confirmed swing pays better
    # than taking the flip. `arm="flip"` is the control and reproduces the
    # supertrend rule bar for bar; `arm="zone"` is the lead.
    "trend_zones": (fam_trend_zones,
                    {"mult": 3.0, "n": 10, "pivot": 10, "tol": 0.5,
                     "arm": "zone", "max_bars": 48}),
    # Lead: blitz_algo's "Tidemark | Guppy Ribbon Breakout Retest Strategy"
    # (TradingView sxiVz08F, queued 2026-12-07 from the script library). A 20-bar
    # breakout arms a *price*, and the trade is the retest of that price with a
    # reclaim candle -- but only while a Guppy ribbon says the tide is running.
    # `arm="break"` takes the breakout itself (what every channel rule here
    # already does), so the value of waiting for the level to be tested is a
    # measured difference. `tide="off"` is the identical geometry without the
    # ribbon, so the ribbon cannot take credit for the entry. `exit_mode` is the
    # lead's own exit, queued as its own cell because it is an exit change.
    # MEASURED AND REJECTED 2026-12-07: the retest loses to the break by $3.12 a
    # trade on 4h (-$0.43 vs +$2.69) and to it again on 1h; the ribbon is real but
    # small; the 40-bar level is a spike, not a region. Kept registered so the
    # numbers stay re-runnable and the next discovery sweep does not re-queue it.
    "ribbon_retest": (fam_ribbon_retest,
                      {"look": 20, "arm": "retest", "tide": "on", "wait": 15,
                       "slope": 5, "exit_mode": "state", "max_bars": 0}),
    # Lead: The Secret Mindset's "Copy This 2-EMA Scalping Strategy" (YouTube
    # wqfur7J3Pt8, queued 2026-12-05 from its subtitles). Two EMA(200) lines, one
    # of the highs and one of the lows, form a *corridor* rather than a crossover;
    # the trade is the first pullback back into it after a close escapes it.
    # `arm="escape"` is the control every channel rule here already is — enter on
    # the escape itself — so waiting for the pullback is measured, not credited.
    # `touch` is the video's own "first touch is the setup, second is a coin flip"
    # read as a knob, and `topq`/`flips` are its close-position and chop filters.
    "ema_channel": (fam_ema_channel,
                    {"length": 200, "arm": "pullback", "touch": 1, "topq": 0.0,
                     "flips": 0, "flip_look": 20, "max_bars": 0}),
    # Lead: byttrade/free-crypto-trading-bot `trend4h/` (queued 2026-12-07 by the
    # discovery sweep, from `trend4h/specs/`). Its four specs share one structure
    # nothing else here has: the entry is on the trading frame and the permission
    # to trade comes from a slower one. `gate` is the whole claim — `off` is the
    # identical channel with no permission, `calm` is the repo's own "daily ADX
    # below 20" and `trend` is its mirror, without which "calm" could not be told
    # apart from "traded less often". `measure="bbw"` is the repo's OTHER gate,
    # kept in the family because the two are not equivalent: measured on BTC 1h
    # the ADX gate makes $12.82 a trade and the bandwidth gate $0.95.
    # `thresh=0` means "the repo's own published line for the chosen measure".
    # Defaults are the control arm (`off`) and the repo's channel constants, so
    # the family's unconfigured reading is the unfiltered baseline; the passing
    # cell is queued explicitly in `loop.PARAM_GRID`.
    "regime_break": (fam_regime_break,
                     {"gate": "off", "measure": "adx", "thresh": 20.0,
                      "regime_tf": "D", "ema_n": 20, "atr_n": 20, "mult": 2.0,
                      "trail_atr": 5.0, "max_bars": 0}),
    # Lead: the SAME repo's second unbuilt spec — byttrade/free-crypto-trading-bot
    # `trend4h/specs/zmid1d_cloud4h.json` ("Ichimoku cloud breakout on 4h while the
    # daily close is within 1 sigma of SMA(75)"). Built as its own family because
    # two of its three parts are mechanisms no other rule here has: the object is a
    # cloud whose two spans were drawn `shift` bars ago (every band family here
    # re-fits on the bar it acts on), and the permission is *distance from the
    # slower mean* rather than trend direction or trend strength. `arm="flat"` is
    # the identical spans with the displacement deleted and `gate="far"` is the
    # mirror of the permission, so neither the projection nor the permission can
    # take credit for what an undelayed band or trading less often would have earned.
    "cloud_break": (fam_cloud_break,
                    {"arm": "cloud", "conv": 9, "base": 26, "span_b": 52,
                     "shift": 26, "gate": "off", "gate_tf": "D", "gate_len": 75,
                     "gate_sigma": 1.0, "trail_atr": 5.0, "max_bars": 0}),
    # Lead: kingshukghosh71's "Wyckoff Distribution Schematic" (TradingView
    # OTLOriik, queued 2026-12-04 from the script library). Its mechanism is a
    # *range* — a climax high and the automatic reaction low under it — plus a
    # failed upthrust above that range, then the breakdown below it. Every other
    # family here trades one level; this one cannot fire without both boundaries
    # and the upthrust, and `arm="breakdown"` is the identical range and
    # breakdown with the upthrust requirement deleted, so the difference is
    # attributable to the part the lead is actually about.
    "wyckoff_break": (fam_wyckoff_break,
                      {"pivot": 5, "look": 30, "ar_atr": 2.0, "arm": "wyckoff",
                       "max_bars": 12, "range_life": 120}),
    # Lead: Zyroman's "VWAP Range Breakout", demonstrated by PineTrades (video
    # 4k8u3Nldl24, queued 2026-12-04 from its subtitles). A volume-weighted centre
    # with a width taken from how far price strays from a rolling VWAP, held still
    # until a whole candle clears an edge; the trade is the *retest* of the broken
    # edge with a close back on the breakout side. `arm="break"` is the control —
    # the identical band and clearance entered on the break itself, so the
    # question "does waiting for the retest pay" is measured rather than assumed —
    # and `gate` is the lead's second filter (the retest must close beyond the
    # range's anchored VWAP) measured on and off. Both arms carry the same
    # structural exit (a close back through the broken edge), so the entry is the
    # only difference between them.
    "vwap_range": (fam_vwap_range,
                   {"arm": "retest", "gate": True, "eq": 20, "mem": 100, "width": 4.0,
                    "wait": 12, "tol": 0.25, "target_r": 1.5, "max_bars": 48,
                    "life": 480}),
    # Lead: itamardrori_'s "Tested Regression Channel [ITA]" (TradingView
    # PCaVNM6q, queued 2026-12-04 from the script library). Every other band
    # family here re-fits on the bar it acts on; this one freezes a least-squares
    # line on the last `fit` bars and projects it through `test` bars left out of
    # the fit, so the band is measured against price it never saw. `slope=False`
    # is the control (the same band held flat at the fit mean) and `arm` states
    # which way the edge is read — break through it, or fade a rejection of it.
    # `r2_min`/`r2_max` carry the lead's own published finding, that cleaner fits
    # held price the least; the default lets every fit through so the pair of
    # arms is judged before that filter is.
    "holdout_channel": (fam_holdout_channel,
                        {"fit": 100, "test": 30, "width": 2.0, "arm": "break",
                         "slope": True, "r2_min": 0.0, "r2_max": 1.0,
                         "max_bars": 24}),
    # Lead: jayneshkasliwal1's "EMA Crossover + Fibonacci Pivot Breakout
    # [Intraday]" (TradingView bssdHj7j, queued 2026-12-04 from the script
    # library). The author's claim is specifically about the *pair* of
    # conditions — a crossover alone fires in chop, so it only becomes a trade
    # once price closes through the day's Fibonacci R1/S1. Both halves are
    # therefore queued as complete rules (`arm`), because the claim is
    # unmeasurable without them. Held as a day trade: flat at each UTC-day
    # boundary, exits otherwise only by the catastrophe stop.
    "pivot_break": (fam_pivot_break,
                    {"fast": 21, "slow": 50, "r1": 0.382, "arm": "both",
                     "max_bars": 0}),
    # Lead: win1081402's "SR Breakout & Imbalance Pro [W.AIgo]" (TradingView
    # HKV2Go6X, queued 2026-12-04 from the script library). Two gates the lab has
    # never measured on a level: the *body break ratio* (a wick that closes back
    # inside is not a break) and the *one-shot flip* (the broken level becomes the
    # invalidation). `body=0` is the control — the identical levels and exits with
    # the anti-wick gate deleted — and `arm="retest"` is the pullback reading of
    # the same flip. `atr_mult`/`vol_mult` are the script's other two gates, off
    # by default so each is measured on its own rather than bundled.
    "sr_break": (fam_sr_break,
                 {"pivot": 5, "body": 0.42, "atr_mult": 0.0, "vol_mult": 0.0,
                  "arm": "break", "max_bars": 48, "retest_bars": 6}),
    # Lead: VaultX_Trader's "Premium & Discount Zones Ultimate" (TradingView
    # gYmRTLvu, queued 2026-12-05 from the script library). A *dealing range* —
    # the last confirmed swing high and low — is sliced into premium (top 30%),
    # equilibrium (50%) and discount (bottom 30%); the rule buys discount and
    # sells premium, and `arm="trend"` is the mirror (buy premium) so a positive
    # reading cannot be credited to "buying dips pays". `src="look"` is the
    # script's other range definition (a rolling window rather than swings), and
    # `exit_at` is the level the trade is closed at — 50 is the lead's own
    # equilibrium, 100 or 0 hold to the far side of the range instead.
    "dealing_range": (fam_dealing_range,
                      {"src": "swing", "lo": 30.0, "hi": 70.0, "swing": 10,
                       "look": 100, "exit_at": 50.0, "arm": "fade",
                       "max_bars": 24, "range_life": 200}),
    # Lead: two queued TradingView scripts land on the same object from opposite
    # descriptions — "Order Block Intelligence" (egFOVCVL) and "Price Action SMC
    # Flow Ultimate BORSA 321" (8WUfQ1Ch), both catalogued 2026-12-05. Their
    # shared claim is not a level: a fast move leaves a *hole* that no trade
    # occurred in, price returns to it, and the hole then holds as support or
    # resistance. No other family here can express that, because every one of them
    # trades a price somebody transacted at. `arm="displacement"` is the control
    # (take the impulse instead of waiting for the retrace), and `min_atr=0` is
    # the ungated control, so neither the retrace nor the size floor can be
    # credited with a reading the bare gap would have made.
    "fvg": (fam_fvg,
            {"arm": "fill", "min_atr": 0.5, "wait": 24, "max_bars": 48,
             "entry": "edge", "align": "off", "ema_n": 20, "slow_n": 50}),
    # Lead: huypq6/gtic-bot's ICT Power of Three (ict_po3 v3 -> v4). A fixed UTC
    # session range is swept, and the sweep is faded only when its own candle
    # closes back inside the range. The queue's `strategy/base.py` row had no rule
    # in it, but the repo's real strategies did: this is the one whose mechanism
    # this lab did not already have — a level drawn by a *clock* rather than by
    # price structure, plus the author's own admission that 54% of his sweeps were
    # genuine breakouts until he required a rejection close. `reject=False` is his
    # v3, `arm="break"` is the mirror he never runs.
    "session_sweep": (fam_session_sweep,
                      {"arm": "fade", "reject": True, "start_h": 0, "asia_end_h": 8,
                       "flatten_h": 21, "sl_buf_atr": 0.1, "tp_r": 2.0,
                       "min_range_atr": 0.0, "max_bars": 0}),
    # Lead: LunqFX, "CRT Candle Range Theory Screener, Sweep & Targets"
    # (TradingView 4KmeCfV4), queued 2026-12-07 from the script library. A
    # three-candle model whose level is the candle immediately before the sweep -
    # the tightest causal level in this file, with no pivot confirmation lag. The
    # arm is the whole question: `break` trades the same pokes that closed OUTSIDE
    # the range, which is the set the model throws away.
    "crt": (fam_crt,
            {"arm": "crt", "target": "far", "outside": False, "window": 1,
             "max_bars": 0, "candles_tf": "D"}),
    # Lead: WillyAlgoTrader's "Harmonic Gartley Engine" (TradingView pEpn66Lv,
    # queued 2026-12-08 by the discovery sweep). Four alternating confirmed pivots
    # and two ratio windows before a zone exists at all, so the entries are a
    # different object from `fib_retrace`'s single-swing depth even where the two
    # ask for the same D line. `ratios="off"` is the control (same D retracement,
    # no B/C windows), `arm="confirm"` is the lead's own reaction test against the
    # zone entry, and `family` picks which published ratio set is being measured —
    # a pattern's definition, not a tuning knob. `target` is the script's own
    # ladder. Every knob the queue proposes must be on `wf.PARAM_AXES`, or the
    # stability probe would certify a rule it never stepped.
    "harmonic": (fam_harmonic,
                 {"pivot": 5, "family": "gartley", "arm": "zone", "ratios": "on",
                  "random_d": None, "target": "near", "stop_buf": 0.25,
                  "wait": 5, "max_bars": 0}),
    # Lead: Viprasol, "Viprasol Liquidity & Zone Master" (TradingView Vf8kwQz5,
    # queued 2026-12-08). The object it adds to this file is the POOL: several
    # confirmed swings inside 0.15 x ATR merge into one level labelled EQH/EQL,
    # and a sweep of that pool is its own event. Every other sweep rule here reads
    # one swing, which is exactly the case a pool is not. `arm="single"` is the
    # identical rule with the merge deleted and is the control it must beat;
    # `arm="take"` is the mirror (enter on a close through the level rather than a
    # wick through and close back). Defaults are the lead's own constants.
    "pool_sweep": (fam_pool_sweep,
                   {"pivot": 5, "min_pool": 2, "tol_atr": 0.15, "levels": 5,
                    "arm": "pool", "max_bars": 12}),
    # Lead: Niko-picasso369, "enigma unlocked price action" (TradingView DqhjMBk9,
    # queued 2026-12-08). Previous UTC day's high/mid/low volume point of control,
    # fixed for the whole following day. `poc="third"` is the control: the same
    # three-level geometry from the centres of the day's thirds, with the volume
    # weighting deleted. `arm="break"` is the mirror (follow the level instead of
    # fading the fail).
    "prior_poc": (fam_prior_poc,
                  {"arm": "bounce", "poc": "volume", "bins": 24, "max_bars": 12}),
    # Lead: FibAlgo, "Previous Day and Week High-Low Outcome Record" (TradingView
    # FYIHt6Ta, queued 2026-12-08). The object it adds is a level fixed for a whole
    # clock period rather than one that slides: yesterday's (or last week's) high
    # and low, held unchanged until the next boundary. Every channel rule here
    # recomputes its level every bar, so the fixity is the claim. `arm` is the
    # script's own two labels — `sweep` (went beyond and closed back inside) and
    # `break` (closed beyond) — and `break` is the mirror. `align="off"` is the
    # control: the same arms and exits on a rolling `span`-bar extreme, with the
    # clock deleted.
    "prior_extreme": (fam_prior_extreme,
                      {"period": "D", "arm": "sweep", "align": "on",
                       "max_bars": 24}),
    # Lead: Viprasol, "Viprasol Institutional Order Blocks Levels" (TradingView
    # bCWKppa2, queued 2026-12-08). The object it adds is a zone validated by the
    # SIZE of the move that left it rather than by a structure break: `order_block`
    # needs a confirmed swing to break, this needs only a run of strong-bodied
    # candles that cleared `disp_atr` x ATR. `arm="raw"` is the control (same run,
    # same origin search, no size floor) and `arm="anti"` the mirror (trade the
    # close that fails the zone instead of holding it). `fvg` is the script's own
    # optional narrowing.
    "displacement_zone": (fam_displacement_zone,
                          {"arm": "zone", "disp_atr": 0.5, "body": 0.5, "look": 10,
                           "zone_age": 240, "max_bars": 24, "fvg": False}),
    # Lead: queued in-house 2026-12-08 as `london_breakout` — the last idea the
    # queue held and the only one here whose level is drawn by a CLOCK and traded
    # as a trigger. `session_sweep` fades a wick back through the Asian range, so
    # it bets a session edge holds; `arm="break"` here bets the London hour's edge
    # gives way, and `arm="fade"` is the mirror on the identical range so the two
    # hypotheses share one measurement. `clock="off"` is the control: the same
    # rule on a rolling window of the same number of bars, which is what a
    # detection of "London" has to beat before the hour itself explains anything.
    # Defaults are the published constants (07:00-08:00 UTC range, flat by 21:00).
    "london_breakout": (fam_london_breakout,
                        {"arm": "break", "session_h": 7, "range_h": 1,
                         "flatten_h": 21, "clock": "on", "max_bars": 0}),
    # Lead: proposed in-house 2026-12-09 (`funding_fade`). The only family here
    # whose input is the venue's own pricing of leverage rather than price: it
    # reads the 8-hour settlement series the cost model already charges and asks
    # whether a settlement in its own trailing month's tail marks a crowded book.
    # `arm="crowd"` is the mirror and `arm="carry"` the control (hold against the
    # sign, no threshold), so a positive reading has to survive both. `symbol` is
    # deliberately NOT a default: it is a positional fact of the run, and putting
    # it in this dict would change the resolved config of every stored row.
    "funding_fade": (fam_funding_fade,
                     {"look": 90, "z": 2.0, "exit_z": 0.5, "arm": "fade",
                      "max_bars": 0}),
    # Leads found 2026-12-09 (Liquidity Trap Profiler [AxeAlgo] and Sweep Lab),
    # implemented the same day so the claim can be measured instead of described.
    # The one thing this rule adds to the sweep families already here is WHERE in
    # the candle the move traded: the share of the bar's range beyond the level,
    # not the bar's total volume. `share_min=0` is the control (the plain fade or
    # take), and `arm` switches between the two endings of the same event.
    "trap_share": (fam_trap_share,
                   {"pivot": 5, "arm": "fade", "share_min": 0.5,
                    "tol_atr": 0.15, "levels": 5, "max_bars": 12}),
    # Lead: geraked/tradingview `strategies/3MAF.pine` (GitHub, queued 2026-12-09
    # by the discovery sweep). Three EMAs stacked in order, a pullback between the
    # fast and the slow line, and a Williams fractal low as the trigger. The
    # fractal is the only part no rule here had, so it is measured against its own
    # deletion: `arm="plain"` is the same fan and the same pullback window entered
    # on the low crossing the fast line. The author's bracket (middle-line stop,
    # 1R target) is not reproduced — see the docstring — so the reading is the
    # entry's edge under the lab's standard 3xATR catastrophe stop, comparable
    # with every other rule in the registry.
    "three_ma_fractal": (fam_three_ma_fractal,
                         {"fast": 20, "mid": 50, "slow": 100, "frac": 2,
                          "arm": "fractal", "max_bars": 0}),
    # Lead: geraked/tradingview `strategies/ABSAR.pine` (a published YouTube
    # strategy, queued 2026-12-09 by the discovery sweep). A six-average cloud
    # consensus, a 38-62% retrace of the last swing leg, and a Parabolic SAR
    # flip - three readings no existing family asks for together. `arm="no_abc"`
    # deletes only the retrace gate, so the pattern is measured against its own
    # removal rather than credited with "averages plus a SAR".
    "abc_psar": (fam_abc_psar,
                 {"prd": 8, "fib_min": 0.382, "fib_max": 0.618, "err": 0.05,
                  "setup_window": 6, "arm": "lead", "max_bars": 0}),
    # Lead: geraked/tradingview `strategies/BBRSI.pine` (GitHub, queued 2026-12-09 by
    # the discovery sweep). A band breach that closes back inside the band on the
    # very next bar, with a 3-period RSI crossing back out of its extreme and the
    # close still under the basis. The two halves are measured against their own
    # deletion (`no_rsi`, `rsi_only`) because "buy the band bounce" and "buy the
    # oscillator reset" both already exist here and neither is this rule.
    "bb_reclaim": (fam_bb_reclaim,
                   {"n": 20, "k": 2.0, "rsi_n": 3, "low": 30, "high": 70,
                    "arm": "lead", "max_bars": 0}),
    # Lead: proposed in-house 2026-12-10 (`eth_lead_btc`). The only rule in this
    # file whose trigger is another instrument's tape: an ETH close through its own
    # 20-bar channel trades BTC for the next few bars. `arm="self"` is the same
    # impulse on BTC's own tape (the momentum rule this must beat) and `arm="lag"`
    # is the ETH signal one bar late (the falsification: a lead is perishable, so
    # delaying it must cost most of the money). `max_bars=3` is the claim's own
    # horizon — the expectation is that BTC follows within a few bars, not that the
    # channel state keeps paying. `lead_symbol` is not in the defaults on purpose:
    # it is a fact about the run, and defaulting it would change nothing today but
    # would freeze the choice into every stored row's config.
    "eth_lead": (fam_eth_lead,
                 {"look": 20, "thresh": 0.0, "max_bars": 3, "arm": "lead"}),
    # Lead: `je-suis-tm/quant-trading` `Dual Thrust backtest.py` (GitHub, queued
    # 2026-12-09 by the discovery sweep, implemented 2026-12-10). The reference price
    # is the session's own open — fixed for the whole day — and the distance is a
    # range built from two mixed pairs of extremes, whichever is wider. No family here
    # anchors on a session open or mixes the extremes, so the reading is a new
    # mechanism rather than a neighbour of `london_breakout` (a fixed hour's range) or
    # `prior_extreme` (yesterday's line). Defaults are the lead's own claim: a 4-day
    # range, half of it either side of the open, flat at the day boundary.
    "dual_thrust": (fam_dual_thrust,
                    {"look_days": 4, "k": 0.5, "carry": False, "arm": "both"}),
    # Leads queued 2026-12-09 by the discovery sweep, implemented 2026-12-10 so the
    # Pine library's own strategies get measured instead of sitting in the queue.
    # `undercut_reclaim` is CP1's two-bar undercut-and-reclaim. The fade is CP1's
    # shipped default; `undercut_hold` is the same trigger taken with the reclaim,
    # declared separately so the direction is measured rather than assumed.
    #
    # The BBRSI `band_reclaim` this run also wrote is NOT registered: it carried the
    # same defaults as `bb_reclaim` (n 20, k 2.0, rsi_n 3, 30/70) from the same
    # source file, which was measured and rejected on 15m, 1h, 2h and 4h along with
    # its `no_rsi` and `rsi_only` arms. Re-canning the same trigger under a second
    # name is how a dead lead buys a second set of cells; it was deleted rather than
    # queued. What it would have added - a direction arm instead of a half-deletion
    # arm - is a param of an already-measured rule, not a new mechanism.
    "undercut_reclaim": (fam_undercut_reclaim,
                         {"max_bars": 0, "reverse": True}),
}



# ------------------------------------------------------------------ executor
def _mark_basis(marked: int, foreign: int, markless: int) -> str:
    """How the funding notional was priced, in one honest word.

    `book-mark` is reserved for a run where every settlement was priced from the
    venue's own published mark. Anything else is a mixture and says so: a series
    with no marks at all is priced from the position's own bar, and a series
    carrying some marks and some blanks is `mixed`. The old stamp said
    `book-mark` whenever no mark was *rejected*, which described a series that
    was 52% blank (BTC/ETH/SOL funding caches, 2026-12-02) as fully marked.
    """
    if not (marked or foreign or markless):
        return "own-price"
    if marked and not (foreign or markless):
        return "book-mark"
    if not marked:
        return "own-price"
    return "mixed"


def run(bars, name, params=None, stop_atr=3.0, start_equity=1000.0, risk_pct=1.0,
        fee_pct=0.05, atr_len=14, funding="auto", symbol="BTCUSDT",
        entry_fill="taker", maker_fee_pct=0.02, stop_fill="stop", stop_index=None,
        exit_fill="taker", exit_limit_bars=3, maker_fill="touch", max_leverage=None,
        spread="auto", size_mode="risk", margin_pct=50.0, take_profit=None,
        tp_atr=2.0, tp_mode="close"):
    """Trade a family's target-position series with next-open fills and real costs.

    Costs are the full cost of holding: taker fees on both legs *and* perp funding
    charged over the exact window each position was open (`costmodel`), plus the
    bid-ask a taker crosses (see `spread` below).
    ``funding="off"`` reproduces the old fee-only number, ``spread="off"`` the
    old fee+funding number, which is what makes each omission measurable rather
    than asserted.

    ``spread`` prices the book a taker crosses, and it is a real cost the lab
    did not charge until 2026-12-02. A taker buys the ask and sells the bid, so
    one crossing pays half the quoted spread; two taker legs pay all of it, and
    a resting limit pays none. The venue quotes a fixed *number of ticks*
    (measured on Pionex's own book: BTC 1, ETH 1, SOL 10), and a tick is a
    contract constant, so the cost in percent is derived per trade from the price
    that trade happened at. That matters because it is not uniform: the same
    one-tick book is 0.00017% on BTC and 0.014% on SOL, and on a $10,000 position
    that is 2 cents versus $1.38 a round trip — the SOL figure is 14% of its
    commission bill and 0.03R of a 5-minute trade. `spread="off"` reproduces the
    old number, and `stats["venue"]["spread"]` states what was charged either way.

    ``entry_fill`` decides how the entry is paid for, and it is the single biggest
    lever on a 5-minute scalp:

    * ``"taker"`` (default) — the entry pays the taker fee at the next open,
      which is what the lab has always assumed;
    * ``"maker"`` — a limit rests at the decision bar's close and fills at that
      price for the maker fee when the bar reaches it. A bar that never reaches
      it does not fill and the signal is dropped (`entries_unfilled`), never
      chased on a later bar.

    Measured on BTC 5m/15m/60m the decision close is reached on 96.5-99.8% of the
    following bars (worst case PSAR, which signals at the extreme of a move), so
    the restriction removes few trades while cutting the entry fee by 60%.
    Exits stay taker: a stop has to be able to leave.

    A resting limit is only worth what the queue let it have. ``maker_fill``
    decides how a rest is credited:

    * ``"touch"`` (default, the historical assumption) — a bar whose low (long)
      equals the limit is enough: the price was there, so the order filled.
    * ``"through"`` — the bar has to trade *strictly beyond* the limit, i.e. the
      liquidity resting at that price had to be consumed (and ours with it). A
      bar that merely grazes the level does not fill; the signal is dropped and
      counted in ``venue["touches_rejected"]``.

    The distinction is not pedantic: on BTC the touch-only fills are the bars
    that reversed off the level, and they are the most profitable subset of the
    maker arm. Crediting them without a queue argument is exactly the kind of
    optimistic fill this lab exists to refuse.

    ``exit_fill`` prices the *signal* exit leg, and it is the other half of the
    same question. ``"taker"`` (default) crosses at the next open for 0.05%.
    ``"maker"`` rests a limit at the decision bar's close for a move to flat and
    charges 0.02% when a bar reaches it; the position is held until the rest
    fills or ``exit_limit_bars`` bars pass, at which point the remainder is
    cancelled and crossed at that bar's close for the taker fee. A reversal is
    never rested — a flip cannot wait for its own price — and a stop is never
    rested either; both cross and are counted in ``venue["exits_crossed"]``.
    A longer hold is the honest cost of a passive exit and shows up in the scalp
    block, not in an assumption.
    ``max_leverage`` is the venue's margin ceiling, and it is not decoration.
    Sizing is risk-based (``risk_pct`` of equity over the stop distance), so on a
    quiet 5-minute bar — ATR of $5 on a $63,000 price, a stop $15 away — a 1% risk
    buys a $8,000 notional on a $188 account, i.e. **43x equity**. Pionex will not
    fill that order, so the number was not a measurement of anything tradeable:
    every 5m cell carried a handful of positions 20-48x the account and their
    profits and losses were booked as if the venue had allowed them. Two venue
    facts now bind the size:

    * notional is capped at ``max_leverage x equity`` (default 10x, the owner's
      standing cap), and a position scaled down by the cap is counted;
    * a stop further away than ``price / max_leverage`` can never be reached —
      the position liquidates first — so that signal is refused outright rather
      than booked as a -1R stop that the account would not have survived to see.

    ``size_mode`` is the second sizing rule, and it exists because risk-based
    sizing and the owner's question are not the same question. ``size_mode="risk"``
    (the default, and every stored row) risks ``risk_pct`` of equity over the stop
    distance, which makes the *notional* a consequence of how wide the stop is
    instead of a decision. ``size_mode="margin"`` spends ``margin_pct`` of equity
    as margin at ``max_leverage``, so notional is ``margin_pct% x max_leverage x
    equity`` — the owner's "50% of equity at 10x", i.e. 5x the account, on every
    trade regardless of the stop. That is a materially different experiment and it
    is stamped in ``venue["size_mode"]`` beside ``margin_pct`` and the realized
    ``leverage_at_entry``, so a margin-sized row can never be mistaken for a
    risk-sized one. On a margin-sized run the loss on a single stop is no longer
    one unit: a 10x-wide stop at 5x notional takes 50% of the account, so the
    drawdown is the measurement, not a footnote.

    ``take_profit`` adds an exit computed in strategy code rather than a resting
    order: when it is not ``None``, a position closes once price has travelled
    ``take_profit`` x ATR from entry, and — with ``tp_mode="close"`` — that test is
    evaluated on the same bars the rest of the rule reads. No limit is rested, so
    the exit pays the taker fee and the half-spread it crosses, but it does not pay
    the cost of waiting for a fill that may never come. Crucially the target is
    checked *after* the stop on the same bar (the pessimistic ordering, matching
    ``trailer.simulate``), so a bar that traded through both is booked as a stop.
    ``take_profit=None`` reproduces every stored run exactly.
    """
    fn, defaults = FAMILIES[name]
    params = {**defaults, **(params or {})}
    # A rule whose input is not price — the venue's funding series, say — declares
    # `symbol` in its own signature and is handed it here. Every other family
    # accepts **_ and is passed nothing extra, so no stored run changes meaning.
    target = fn(bars, symbol=symbol, **params) if _takes(fn, "symbol") else fn(bars, **params)
    atr = alpha._atr(bars, atr_len)
    fbook = costmodel.resolve(symbol, bars[0]["t"], bars[-1]["t"], funding)
    entry_fill = "maker" if str(entry_fill).lower().startswith("maker") else "taker"
    # The owner's ceiling is a HARD cap, not a default. Until 2026-12-07 this line only
    # supplied a value when the caller passed none, so `max_leverage=25` was honoured and
    # `max_leverage=100` produced a 100x account: measured, not theorised. The loop's own
    # grid happens to top out at 10, which is why nothing had ever exceeded it, but a cap
    # that only binds when nobody asks for more is not a cap.
    #
    # 2026-12-08: the owner also set a FLOOR - "always use at least 5x leverage but not
    # over 10x". There was none, so an unstated run silently answered a 1x question. The
    # lever is now clamped to [MIN_LEVERAGE, MAX_LEVERAGE] whatever is asked for.
    lev_cap = MAX_LEVERAGE if max_leverage is None else min(float(max_leverage),
                                                           MAX_LEVERAGE)
    lev_cap = max(lev_cap, MIN_LEVERAGE) if lev_cap > 0 else lev_cap

    # Venue constraints: the orders land on Pionex futures, so size to its lot
    # step and refuse a position the venue would reject as dust.
    try:
        from . import venue as venue_mod
        spec = venue_mod.specs(symbol)
    except Exception:
        venue_mod, spec = None, {"base_step": 0.0, "min_notional": 0.0}
    step = float(spec.get("base_step") or 0.0)
    min_notional = float(spec.get("min_notional") or 0.0)
    # The spread a taker crosses. Fees and funding were priced; the bid-ask was
    # not, so a taker arm was measured as if it could buy at the mid. It cannot:
    # it buys the ask and sells the bid. The venue quotes a fixed number of ticks
    # (BTC 1, ETH 1, SOL 10 on Pionex's own book, 2026-12-02), and a tick is a
    # contract constant, so the percentage is derived per trade from the price it
    # happened at — the same 1-tick book costs four times more in percent at
    # $20,000 than at $80,000 while costing the same in ticks. A resting limit
    # pays none: it is the side being crossed.
    # A taker crosses the bid-ask; a rest does not. `spread="off"` reproduces the
    # old fee-only-and-funding number so the omission can be measured rather than
    # argued about, exactly like `funding="off"` does for funding.
    spread_off = str(spread).lower() in ("off", "false", "none", 0, False)
    def _spread_usd(px, q):
        if not venue_mod or spread_off:
            return 0.0, {}
        try:
            return venue_mod.spread_charge(symbol, px, q)
        except Exception:
            return 0.0, {}
    spread_paid = 0.0
    spread_legs = 0
    spread_info = {}         # the last priced book, for the stamp
    spread_unpriced = 0      # taker legs that could not be priced at all

    equity = start_equity
    pos = None
    trades, curve = [], []
    # The take-profit distance, in price units, fixed at entry from that bar's own
    # ATR (`take_profit` x ATR). Zero means "no target", which is every stored run.
    # `tp_mode` is stamped rather than honoured differently today: "close" is the
    # only mode implemented, and naming it keeps a future "rested limit" arm from
    # silently reusing this row's identity.
    tp_mult = 0.0 if take_profit is None else float(take_profit)
    if str(tp_mode).lower() != "close":
        raise ValueError("tp_mode must be 'close' (a script-computed exit); "
                         "a rested-limit target is a different experiment, not a mode")
    size_mode = str(size_mode).lower()
    if size_mode not in ("risk", "margin"):
        raise ValueError("size_mode must be 'risk' or 'margin', got %r" % (size_mode,))
    wanted = 0
    funding_paid = 0.0
    funding_foreign = 0     # settlements whose mark was another asset's tape
    funding_markless = 0    # settlements carrying no venue mark at all
    funding_marked = 0      # settlements priced from the venue's own mark
    funding_charged = 0     # settlements actually charged to an open position
    funding_venue = 0       # of those, the ones charged at the venue's own rate
    skipped_small = 0
    unfilled = 0
    capped = 0           # positions scaled down by the venue's notional ceiling
    too_wide = 0         # signals whose stop sat beyond the liquidation distance
    no_retry_dir = 0     # target we already failed to fill; retried only on a new signal
    touches_rejected = 0  # maker rests a bar grazed but did not trade through
    bar_step = (bars[1]["t"] - bars[0]["t"]) if len(bars) > 1 else 0
    # Stop fills: "stop" is the level itself (the old assumption, kept for
    # reproducibility); "subbar" reads the 1-minute tape inside the exit bar.
    # The *request* is kept separate from the *effective* mode, because a
    # subbar arm handed no tape degrades to level fills and used to do so
    # silently: the venue block then read `stops_sampled=0, stops_unsampled=0`
    # against a non-zero `stops_exited` — books that do not balance — and
    # `stop_slip_r=0.0` beside them, which reads as "stops fill at their level,
    # no slippage" when it means "no stop in this run was ever priced from the
    # tape". On eight 5m families that was 2446 stops recorded as measured and
    # 0 flagged, hiding -243R of real slippage.
    stop_req = ("subbar" if str(stop_fill).lower().startswith("sub") else
                "gap" if str(stop_fill).lower().startswith("gap") else "stop")
    # Which reading of the tape a stop is booked at. `bound` is the historical
    # worse-of(open, close) arm; `gap` books the level unless the trigger minute
    # *opened* through it. The two differ by an order of magnitude on BTC (mean
    # 11.3% vs median 1.1% of the stop distance), so the arm is named on the run
    # rather than left to a default nobody can see.
    stop_mode = "gap" if stop_req == "gap" else "bound"
    trap = stop_index if stop_req != "stop" else None
    stops_exited = stops_sampled = stops_unsampled = 0
    stops_gapped = 0          # sampled stops whose trigger minute opened through
    stop_slip_r = 0.0         # R given up at the booked fill
    stop_bound_r = 0.0        # R the pessimistic bound would have charged
    # Exit fills: "taker" crosses at the open (the assumption every earlier
    # measurement carries). "maker" rests a limit at the decision bar's close and
    # pays the maker fee only when a bar reaches it; a rest that has not filled
    # within `exit_limit_bars` is cancelled and the remainder crossed, so a
    # missed limit costs the exit fee — never the position.
    exit_maker = str(exit_fill).lower().startswith("maker")
    strict_fill = str(maker_fill).lower().startswith("through")
    exit_limit_bars = max(1, int(exit_limit_bars))
    rest = None          # {"limit": px, "left": n}: an exit order resting on the book
    exits_maker = exits_crossed = exits_expired = exits_cancelled = 0
    exits_take_profit = 0

    def close_pos(i, px, leg_fee, kind, extra=None, crossed=None):
        """Book the open position out at `px` for `leg_fee` per cent.

        `crossed` says whether the exit took liquidity. A taker exit pays the
        half-spread on top of the commission; a resting limit does not, because
        it *is* the side being crossed. `fee` on the row stays the total crossing
        cost (commission + spread) so the equity curve is still explained by the
        trade list to the cent, and `commission` / `spread` say how it split.
        """
        nonlocal equity, pos, rest, spread_paid, spread_legs, spread_info, spread_unpriced
        pnl = (px - pos["entry"]) * pos["dir"] * pos["qty"]
        exit_fee = pos["qty"] * px * leg_fee / 100
        take = (kind != "signal_maker") if crossed is None else bool(crossed)
        exit_spread = 0.0
        if take and not spread_off:
            exit_spread, info = _spread_usd(px, pos["qty"])
            spread_legs += 1
            if info.get("pct"):
                spread_info = info
            else:
                spread_unpriced += 1
            spread_paid += exit_spread
        equity -= exit_fee + exit_spread
        equity += pnl
        row = {"entry_i": pos["i"], "entry_t": bars[pos["i"]]["t"],
               "exit_i": i, "exit_t": bars[i]["t"], "entry_px": pos["entry"],
               "exit_px": px, "dir": pos["dir"],
               "r": pnl / pos["risk_usd"] if pos["risk_usd"] else 0.0,
               "pnl": pnl,
               # Total crossing cost, commission + spread, so `pnl - fee - funding`
               # still explains the curve exactly.
               "fee": pos.get("fee", 0.0) + exit_fee + exit_spread,
               "commission": pos.get("commission", 0.0) + exit_fee,
               "spread": pos.get("spread_usd", 0.0) + exit_spread,
               "funding": pos.get("funding", 0.0), "bars": i - pos["i"],
               # The risk this trade put up, so a cost can be stated in the same
               # unit as `r`. A fee in USD is unreadable next to an R: the same
               # 1.10 USD is 0.28R of a 5m trade and 0.04R of a 2h one.
               "risk_usd": pos["risk_usd"], "qty": pos["qty"],
               # The account the size was lent from, and the notional multiple of
               # it. A venue caps the second, so it travels with the trade rather
               # than being inferred from `risk_usd / risk_pct`.
               "equity_at_entry": pos.get("equity_at_entry"),
               "notional": pos["qty"] * pos["entry"],
               "leverage_at_entry": ((pos["qty"] * pos["entry"] / pos["equity_at_entry"])
                                     if pos.get("equity_at_entry") else None),
               # notional / risk: how many R of price move one notional-turn is,
               # i.e. the round-trip fee expressed in R before any slippage.
               "notional_per_risk": (pos["qty"] * pos["entry"] / pos["risk_usd"]
                                     if pos["risk_usd"] else 0.0),
               "exit_kind": kind, "exit_fee_pct": leg_fee,
               "entry_fee_pct": pos.get("entry_fee_pct")}
        if extra:
            row.update(extra)
        trades.append(row)
        pos = None
        rest = None
        return row

    def _entry_fill(i, direction):
        """(price, fee_pct) for an entry decided on bar i-1's close, or (None, None).

        The limit rests at the decision bar's close. A bar that reaches it fills
        at the limit for the maker fee — including when the bar opens through it,
        which is the *conservative* choice (a resting order is worth its own
        price, not the better one the gap offered). A bar that never reaches it
        does not fill at all; the signal is dropped, never chased.

        Under ``maker_fill="through"`` a touch is not a fill: the bar must trade
        strictly beyond the limit, so the book at that price had to be taken out
        before our order could be reached. A graze is counted as a rejected touch.
        """
        nonlocal touches_rejected
        bar = bars[i]
        if entry_fill == "taker":
            return bar["o"], fee_pct
        limit = bars[i - 1]["c"]
        strict = str(maker_fill).lower().startswith("through")
        if strict:
            reached = (bar["l"] < limit) if direction > 0 else (bar["h"] > limit)
            grazed = (not reached) and ((bar["l"] <= limit) if direction > 0
                                        else (bar["h"] >= limit))
            if grazed:
                touches_rejected += 1
            return (limit, maker_fee_pct) if reached else (None, None)
        if direction > 0 and bar["l"] <= limit:
            return limit, maker_fee_pct
        if direction < 0 and bar["h"] >= limit:
            return limit, maker_fee_pct
        return None, None

    def stop_px(i, position):
        """(fill price, sampled) for a stop hit on bar i.

        ``stop_fill="stop"`` keeps the historical assumption — the level itself —
        so every earlier measurement stays reproducible. ``"subbar"`` reads the
        1-minute tape inside the bar (``sim_stops``) and charges what a
        stop-market order would actually have paid; a bar the tape does not cover
        falls back to the level and is counted as unsampled.
        """
        nonlocal stops_exited, stops_sampled, stops_unsampled, stop_slip_r
        nonlocal stops_gapped, stop_bound_r
        stops_exited += 1
        if not trap:
            # No usable tape (either not requested, or requested with no index):
            # the stop is priced at its level and *declared* unpriced, so
            # sampled+unsampled == stops_exited on every run. Previously a
            # subbar request with no tape counted neither, and `stop_slip_r`
            # stayed 0.0 — an unmeasured cell wearing the same face as a
            # measured "no slippage" result.
            stops_unsampled += 1
            return position["stop"], False
        trace = trap.stop_trace(position["stop"], position["dir"], bars[i]["t"], bar_step)
        if trace["sampled"]:
            stops_sampled += 1
            if trace["gapped"]:
                stops_gapped += 1
            fill = trace["bound"] if stop_mode == "bound" else trace["fill"]
            bound = trace["bound"]
            risk = abs(position["entry"] - position["stop"])
            if risk > 0:
                stop_slip_r += ((fill - position["stop"]) * position["dir"]) / risk
                stop_bound_r += ((bound - position["stop"]) * position["dir"]) / risk
        else:
            stops_unsampled += 1
            return position["stop"], False
        return fill, True

    def accrue(i):
        """Charge the funding that settled since the position's last checkpoint."""
        nonlocal equity, funding_paid, funding_foreign, funding_markless, funding_marked
        nonlocal funding_charged, funding_venue
        if pos is None or not fbook:
            return
        detail = {}
        cost, _rate, hits = costmodel.charge(fbook, pos["accrue_t"], bars[i]["t"],
                                             direction=pos["dir"], qty=pos["qty"],
                                             fallback_price=bars[i]["o"],
                                             asset=symbol, detail=detail)
        pos["accrue_t"] = bars[i]["t"]
        foreign = int(detail.get("foreign_marks") or 0)
        markless = int(detail.get("markless") or 0)
        funding_foreign += foreign
        funding_markless += markless
        funding_marked += max(0, hits - foreign - markless)
        funding_charged += hits
        funding_venue += int(detail.get("venue_settlements") or 0)
        if hits:
            equity -= cost
            pos["funding"] += cost
            funding_paid += cost

    def open_pos(i, direction):
        """Open at bar i. Returns "ok", "unfilled", "dust" or "norisk"."""
        nonlocal equity, pos, skipped_small, unfilled, capped, too_wide
        nonlocal spread_legs, spread_info, spread_unpriced, spread_paid
        px, leg_fee = _entry_fill(i, direction)
        if px is None:
            unfilled += 1
            return "unfilled"
        stop = px - direction * stop_atr * atr[i - 1]
        risk_unit = abs(px - stop)
        if risk_unit <= 0:
            return "norisk"
        # A stop the venue can never reach is not a trade: at `lev_cap` the
        # account is liquidated at `px/lev_cap` of adverse move, so a stop further
        # than that would be filled by a liquidation first, at a loss the -1R
        # booking does not describe. Refuse it and count it as "too wide".
        # `lev_cap <= 0` disables both venue checks, which is the old behaviour
        # and is kept only so a previous number can be reproduced.
        if lev_cap > 0 and risk_unit / px >= 1.0 / lev_cap:
            too_wide += 1
            return "too_wide"
        qty = equity * risk_pct / 100 / risk_unit
        equity_at_entry = equity
        # The second sizing rule: margin, not risk. `margin_pct` of equity posted
        # as margin at `lev_cap` means notional = margin_pct% x lev_cap x equity,
        # so the position is the same multiple of the account on every trade
        # regardless of how wide the stop is. Risk-based sizing makes the notional
        # a consequence of the stop; this makes it the decision, which is what the
        # owner asked to test. The cap below still binds (and counts) if the venue
        # ceiling is ever exceeded, so this cannot silently request more margin
        # than Pionex allows.
        if size_mode == "margin":
            notional_wanted = equity * (margin_pct / 100.0) * lev_cap
            qty = notional_wanted / px if px else 0.0
        # Notional ceiling: the venue's margin limit, not a preference. A position
        # scaled down here risks less than `risk_pct` — recorded as such in R — and
        # is counted, so a cell that only worked at 40x says so.
        if lev_cap > 0 and qty * px > equity * lev_cap:
            qty = equity * lev_cap / px
            capped += 1
        if step > 0:
            qty = (qty // step) * step
        if qty <= 0 or qty * px < min_notional:
            skipped_small += 1
            return "dust"
        entry_fee = qty * px * leg_fee / 100
        # A taker entry crosses the book and pays the half-spread; a resting limit
        # is the side being crossed and pays nothing. The spread is charged in the
        # same currency as the commission and booked on the row separately, so
        # `pnl - fee - funding` still explains the curve exactly.
        entry_spread = 0.0
        if entry_fill == "taker" and not spread_off:
            entry_spread, info = _spread_usd(px, qty)
            spread_legs += 1
            if info.get("pct"):
                spread_info = info
            else:
                spread_unpriced += 1
            spread_paid += entry_spread
        equity -= entry_fee + entry_spread
        pos = {"dir": direction, "entry": px, "stop": stop, "qty": qty,
               "risk_usd": risk_unit * qty, "i": i, "fee": entry_fee + entry_spread,
               "commission": entry_fee, "spread_usd": entry_spread,
               "accrue_t": bars[i]["t"], "funding": 0.0, "entry_fee_pct": leg_fee,
               # The script-computed take-profit distance, fixed from THIS bar's
               # ATR so a target cannot move with later bars. None = no target.
               "tp_r": (tp_mult * atr[i - 1]) if tp_mult > 0 < atr[i - 1] else 0.0,
               "equity_at_entry": equity_at_entry}
        return "ok"

    for i in range(1, len(bars)):
        bar = bars[i]
        accrue(i)

        # execute the change decided on the previous close
        if pos is None and wanted != 0 and wanted != no_retry_dir:
            if open_pos(i, wanted) in ("unfilled", "too_wide"):
                no_retry_dir = wanted          # a refused signal is a missed trade
        elif pos is not None and wanted != pos["dir"]:
            if exit_maker and wanted == 0:
                # A move to flat needs no market order: rest the exit at the
                # decision bar's close and let the next bar reach it. The
                # reversal case below is excluded because a flip cannot wait.
                if rest is None:
                    rest = {"limit": bars[i - 1]["c"], "left": exit_limit_bars}
                limit = rest["limit"]
                # A bar that opens beyond the stop never gave the rest a chance:
                # the stop triggers at that gap and the exit is a stop, not a
                # passive fill. Same when the bar reaches the limit *and* trades
                # through the stop: the bar does not say which came first, so the
                # rest cannot claim its price (reject-by-default).
                gapped = (bar["o"] <= pos["stop"]) if pos["dir"] > 0 else (bar["o"] >= pos["stop"])
                contested = (bar["l"] <= pos["stop"]) if pos["dir"] > 0 else (bar["h"] >= pos["stop"])
                reached = (not gapped and not contested) and (
                    ((bar["h"] > limit) if strict_fill else (bar["h"] >= limit))
                    if pos["dir"] > 0 else
                    ((bar["l"] < limit) if strict_fill else (bar["l"] <= limit)))
                if reached:
                    exits_maker += 1
                    close_pos(i, limit, maker_fee_pct, "signal_maker",
                              {"rest_bars": exit_limit_bars - rest["left"]})
                else:
                    rest["left"] -= 1
                    if rest["left"] <= 0:
                        # The limit never filled: cancel and cross at the bar's
                        # close. Slippage is whatever the close costs, and the
                        # exit is booked as a crossed one so the arm is auditable.
                        exits_expired += 1
                        exits_crossed += 1
                        close_pos(i, bar["c"], fee_pct, "signal_expired",
                                  {"rest_bars": exit_limit_bars})
            else:
                if rest is not None:          # a flip: abandon the resting exit
                    exits_expired += 1
                    rest = None
                exits_crossed += 1
                close_pos(i, bar["o"], fee_pct, "signal")
                if wanted != 0:            # flip: open the new side at the same open
                    if open_pos(i, wanted) in ("unfilled", "too_wide"):
                        no_retry_dir = wanted

        # intrabar catastrophe stop
        if pos is not None:
            hit = bar["l"] <= pos["stop"] if pos["dir"] > 0 else bar["h"] >= pos["stop"]
            if hit:
                accrue(i)
                exit_px, piped = stop_px(i, pos)
                close_pos(i, exit_px, fee_pct, "stop",
                          {"stop_px": pos["stop"], "stop_sampled": bool(piped)})
                exits_crossed += 1

        # Take-profit computed in strategy code. Checked AFTER the stop so a bar
        # that traded through both is booked as a stop — the pessimistic ordering
        # `trailer.simulate` uses, and the only one that cannot flatter the result.
        # No order is rested: the exit is decided by the script and crossed at the
        # target, which is why it pays the taker fee and the half-spread. After a
        # target the rule stands down in that direction until the signal changes,
        # otherwise the very next bar would re-open the trade it just closed and
        # the target would only be adding commissions.
        if pos is not None and pos.get("tp_r"):
            tp_r = pos["tp_r"]
            side = pos["dir"]
            reached = ((bar["h"] >= pos["entry"] + side * tp_r) if side > 0
                       else (bar["l"] <= pos["entry"] + side * tp_r))
            if reached:
                accrue(i)
                close_pos(i, pos["entry"] + side * tp_r, fee_pct, "take_profit")
                exits_crossed += 1
                exits_take_profit += 1
                no_retry_dir = side

        wanted = target[i]
        if wanted == 0:
            no_retry_dir = 0      # flat resets the missed-entry latch
        elif pos is not None and wanted == pos["dir"] and rest is not None:
            # The signal flipped back to the side already held: cancel the rest
            # rather than leave an exit order working against a live position.
            rest = None
            exits_cancelled += 1
        curve.append(equity)

    # close anything still open at the last bar so the equity curve is fully
    # explained by the trade list (an open position would otherwise deduct an
    # entry fee that no trade row accounts for)
    if pos is not None:
        accrue(len(bars) - 1)
        close_pos(len(bars) - 1, bars[-1]["c"], fee_pct, "end_of_data",
                  {"open_at_end": True})
        if curve:
            curve[-1] = equity

    stats = alpha._stats(trades, curve, start_equity)
    stats["family"] = name
    stats["params"] = params
    stats["funding_paid"] = funding_paid
    stats["costs"] = "fees+funding" if funding != "off" else "fees"
    # WHICH series charged the funding, and whether any settlement's notional had
    # to be taken from the position's own price because the book's mark belonged
    # to another instrument. Without this a run charged a proxy never says so: the
    # costmodel docstring promised `stats["funding"]["symbol"]` and nothing wrote
    # it, so a cross-asset cell could be charged BTC's mark on SOL bars and read
    # as a measured number. On the 2026-12-02 registry that mispriced SOL by
    # $6.40 a trade. `charged` is the honest word for it: empty means no
    # settlement was ever applied, which is not the same as "funding was free".
    stats["funding"] = {
        "basis": ("fees-only" if funding == "off"
                  else ("none" if not fbook
                        else ("injected" if isinstance(funding, (costmodel.Book, list, tuple))
                              else ("venue" if funding_charged and funding_venue == funding_charged
                                    else ("venue+cache" if funding_venue
                                          else "proxy-only"))))),
        "symbol": (getattr(fbook, "symbol", None) or None) if fbook else None,
        "source": (getattr(fbook, "source", None) or None) if fbook else None,
        "traded_symbol": symbol,
        # Was this bill measured at the venue, or assumed from a proxy series?
        # `source` cannot answer it: the venue merge is attempted on every call, so
        # it reads `binance+pionex` for a 2020 window where no venue settlement can
        # exist and for every run made while the venue request was failing. Both
        # said `venue+cache`, spending a proxy cost as if it were measured. The two
        # counts below say how the charged settlements actually split, and `basis`
        # names it (`proxy-only` means not one settlement came from the venue).
        "venue_settlements": funding_venue,
        "proxy_settlements": max(0, funding_charged - funding_venue),
        # `settlements` is what was CHARGED to an open position, not the size of
        # the funding book. It used to report `len(fbook)` — the whole 904-row
        # series — beside `markless_settlements`, which counts only charged
        # settlements. The two were in different units, so any reader taking
        # markless/settlements got a fabricated share: BTC 5m ha_trend printed
        # 184/904 = 20% blank when 184 of the 304 settlements it actually paid
        # carried no venue mark, i.e. 60%. That understated the unmarked share by
        # 23 points on the median cell and 69 at worst (psar 15m: 31% printed,
        # 100% true), which is the opposite of the honesty `mark_basis` exists
        # to enforce. `book_settlements` keeps the series size, named for what it
        # is, so the two figures cannot be confused again.
        "settlements": funding_charged,
        "book_settlements": (len(fbook) if fbook else 0),
        "charged_usd": round(funding_paid, 4),
        # True when the rates came from a different asset than the one traded:
        # a declared proxy, not a measured venue cost.
        "proxy_rates": bool(fbook) and str(getattr(fbook, "symbol", "") or "").upper()
                        != str(symbol).upper(),
        # A settlement with no venue mark is priced from the position's own entry
        # bar, so it is a mixture, not a book-marked cost. Saying "book-mark" while
        # half the series is markless is the same defect as calling an own-asset
        # series a proxy: the stamp must name what actually happened.
        # The three parts, all in the same unit as `settlements`, so the block
        # adds up on its face: marked + markless + foreign == settlements. Only
        # the first two were emitted before, which is how a reader had to infer
        # the marked count by subtraction from a number in another unit.
        "marked_settlements": funding_marked,
        "markless_settlements": funding_markless,
        "foreign_marks": funding_foreign,
        "mark_basis": _mark_basis(funding_marked, funding_foreign, funding_markless),
    }
    # How wrong the stand-in series is, on this run's own bill. The split above
    # says WHICH share of the funding was billed at a proxy rate; it does not say
    # what that proxy costs in accuracy, so a bill 93% proxy and a bill 93% venue
    # carried the same words. The error is measurable where both venues publish a
    # settlement for the same 8 hours, and it is priced here on this run's own
    # notional and settlement count — a number in dollars, not a caveat.
    proxy_share = stats["funding"].get("proxy_settlements") or 0
    proxy_error = {"ok": False, "why": "no funding was billed at a proxy rate"}
    mean_notional = 0.0
    if proxy_share and trades and not isinstance(funding, (costmodel.Book, list, tuple)):
        notional = [t.get("notional") for t in trades if t.get("notional")]
        mean_notional = (sum(notional) / len(notional)) if notional else 0.0
        proxy_error = costmodel.proxy_error_usd(
            proxy_share, len(trades), mean_notional, symbol=symbol,
            allow_fetch=funding in ("auto", None, True))
    # The bid-ask a taker crosses, which the fill model charged nothing for before
    # 2026-12-02. `ticks` is the measured quantity (Pionex quotes a fixed width in
    # ticks), `charged_usd` is what it cost on this run's own trades, and
    # `share_of_commission` is how much of the commission bill it adds on top. None
    # rather than 0.0 when no taker leg was ever priced: a real zero means "the
    # book is free to cross", which is not a reading any venue gave us.
    _sp_pct = (spread_info or {}).get("pct")
    _spread_block = None
    if spread_legs:
        _comm = sum(t.get("commission") or 0.0 for t in trades)
        _spread_block = {
            "charged_usd": round(spread_paid, 4),
            "per_trade_usd": round(spread_paid / len(trades), 4) if trades else None,
            "legs": spread_legs,
            "unpriced_legs": spread_unpriced,
            "ticks": (spread_info or {}).get("ticks"),
            "quote_step": (spread_info or {}).get("tick"),
            "pct_typical": round(float(_sp_pct), 6) if _sp_pct else None,
            "basis": (spread_info or {}).get("basis"),
            "measured": (spread_info or {}).get("measured"),
            "share_of_commission": (round(sum(t.get("spread") or 0.0 for t in trades) / _comm, 4)
                                    if _comm else None),
        }
    stats["venue"] = {"name": "PIONEX futures", "symbol": symbol,
                      # Which definition of "cost" produced this row. A comparison
                      # across two versions is not a comparison, so the stamp travels
                      # with every measurement that `venue` reaches.
                      "cost_model": costmodel.version(),
                      "fee_pct_per_leg": fee_pct, "maker_fee_pct": maker_fee_pct,
                      "entry_fill": entry_fill, "base_step": step,
                      "quote_step": float(spec.get("quote_step") or 0.0) or None,
                      "min_notional": min_notional, "skipped_dust": skipped_small,
                      "entries_unfilled": unfilled,
                      "spread": _spread_block,
                      # The margin ceiling, and how often it bound. A cell whose
                      # size was cut by the venue is not a measurement of the
                      # risk it asked for, so the count travels with the result.
                      "max_leverage": lev_cap,
                      # Which sizing rule produced this row, and the margin it
                      # spent when that is what it did. A margin-sized run is 5x
                      # the account on every trade at the owner's 50%/10x setting,
                      # while a risk-sized run is a fraction of that; the two are
                      # not comparable and must not share an identity.
                      "size_mode": size_mode,
                      "margin_pct": (float(margin_pct) if size_mode == "margin" else None),
                      "risk_pct": (float(risk_pct) if size_mode == "risk" else None),
                      # The exit computed in strategy code, in ATR from entry.
                      # None means the rule's own exit was the only one, which is
                      # every row measured before this stamp existed.
                      "take_profit_atr": (tp_mult if tp_mult > 0 else None),
                      "tp_mode": ("close" if tp_mult > 0 else None),
                      "exits_take_profit": exits_take_profit,
                      "size_capped": capped,
                      "size_capped_share": (round(capped / len(trades), 4)
                                            if trades else None),
                      "signals_too_wide": too_wide,
                      # How a resting limit was credited: a touch of its price, or
                      # only a trade strictly through it (queue must be consumed).
                      "maker_fill": "through" if strict_fill else "touch",
                      "touches_rejected": touches_rejected,
                      # How the exit was priced: a crossed exit at the next open,
                      # or a limit resting at the decision close and charged the
                      # maker fee only when a bar reached it.
                      "exit_fill": "maker" if exit_maker else "taker",
                      "exit_limit_bars": exit_limit_bars if exit_maker else None,
                      "exits_maker": exits_maker,
                      "exits_crossed": exits_crossed,
                      "exits_expired": exits_expired,
                      "exits_cancelled": exits_cancelled,
                      # How the stop exit was priced, and how much of the record
                      # could be priced from the 1-minute tape. `stop_fill` is
                      # `stop_fill` is the *effective* mode: asking for a taped arm
                      # without a tape fills at the level, so the stamp must not
                      # claim one. `stops_unsampled` then equals `stops_exited` and
                      # the block says plainly that no stop was priced from tape.
                      "stop_fill": ({"bound": "subbar", "gap": "gap"}.get(stop_mode)
                                    if trap else ("stop" if stop_req == "stop"
                                                  else "stop(no-tape)")),
                      "stop_fill_requested": stop_req,
                      "stops_exited": stops_exited,
                      "stops_sampled": stops_sampled,
                      "stops_unsampled": stops_unsampled,
                      # Of the sampled stops, how many were *gapped* — the trigger
                      # minute opened already through the level, so the fill is
                      # above the level for a reason the tape shows. The rest met
                      # the book at their level. This is the number that lets a
                      # reader separate measured gap from modelled continuation.
                      "stops_gapped": stops_gapped,
                      # None, never 0.0, when nothing was sampled: a real zero
                      # means "stops filled exactly at their level on every
                      # sampled stop", an unmeasured cell has no such reading.
                      "stop_slip_r": round(stop_slip_r, 4) if stops_sampled else None,
                      # The pessimistic arm on the SAME stops, so the arm that
                      # was booked and the arm that would have been booked can be
                      # compared on one population instead of across runs. None
                      # when nothing was sampled, for the same reason.
                      "stop_slip_bound_r": round(stop_bound_r, 4) if stops_sampled else None,
                      # How wrong the stand-in funding series is, priced on THIS
                      # run's notional. It rides in the venue block rather than the
                      # funding block because the registry persists `venue` and
                      # drops `funding`: a cost caveat that vanishes when the run is
                      # written down is the same defect as one that was never
                      # measured. None means the bill was not proxy-billed at all.
                      "funding_proxy": ({
                          "usd_per_trade": proxy_error.get("error_usd_per_trade"),
                          "rate_error_pct_per_settlement": proxy_error.get(
                              "rate_error_pct_per_settlement"),
                          "overlap_settlements": proxy_error.get("overlap"),
                          "basis": proxy_error.get("basis"),
                      } if proxy_error.get("ok") else None),
                      "funding_proxy_unmeasured": (None if proxy_error.get("ok")
                                                   else proxy_error.get("why"))}
    # The objective is intraday frequency, not a decade of net: every run carries
    # per-day rate, hold time and cost drag so the gate never has to guess.
    if len(bars) > 1:
        stats["scalp"] = scalp.assess(stats, bars[1]["t"] - bars[0]["t"], start_equity)
    # And the cost stated in the *same unit* the rule is graded in. A fee bill in
    # USD next to an expectancy in R is the comparison that let a 5m cell read
    # "gross +0.06R" while paying 0.39R a trade to get it. The hurdle uses the two
    # legs this arm actually pays, so a passive arm's floor is lower by what it
    # saved — not by an assumption the simulation never made.
    #
    # A taker leg also crosses half the quoted spread, so the floor has to carry
    # it: a hurdle that priced commission alone would let a frame clear the bar
    # and still pay the book. It is expressed at the run's own median price,
    # because the spread is a tick count and its percentage moves with price.
    round_trip = (maker_fee_pct if entry_fill == "maker" else fee_pct) + \
                 (maker_fee_pct if exit_maker else fee_pct)
    if venue_mod and not spread_off:
        # Lift the floor by the share the book actually added to the commission on
        # THIS run, rather than by a percentage of price assumed in advance. The
        # spread is a tick count, so its weight depends on the price each trade
        # happened at — a constant would be wrong for the fast, high-price bars as
        # well as the slow ones, and wronger still across symbols (SOL's book is
        # twelve percent of its commission bill, BTC's is a tenth of one percent).
        _comm = sum(t.get("commission") or 0.0 for t in trades)
        _book = sum(t.get("spread") or 0.0 for t in trades)
        if _comm > 0 and _book > 0:
            round_trip *= (1.0 + _book / _comm)
    stats["cost_r"] = costmodel.r_units(trades, round_trip_pct=round_trip,
                                        maker_fee_pct=maker_fee_pct)
    return stats
