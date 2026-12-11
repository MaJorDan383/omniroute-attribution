"""Probe 2: reproduce the shipped control exactly, then price the vol-matched one.

Step 1 is a control on my own probe: my uniform arm must return the same number
`wf.random_timing` returns, or the comparison means nothing.
Step 2 measures, per rule, rule gross minus each control's gross, with the
spread across draws, so the question is whether holding the volatility regime
fixed moves the verdict or only the decimal.
"""
from __future__ import annotations

import random
import statistics as st
import sys

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")

from vision_lab import data, families, wf, alpha  # noqa: E402

REPS = int(sys.argv[1]) if len(sys.argv) > 1 else 16
SEED = 1729


def _atr_cuts(bars, atr_len=14):
    atr = alpha._atr(bars, atr_len)
    vals = sorted(a for a in atr if a and a > 0)
    cuts = [vals[min(len(vals) - 1, int(len(vals) * q))] for q in [i / 10 for i in range(11)]]
    return atr, cuts


def _bucket(a, cuts):
    if not cuts or not a:
        return -1
    for i in range(10):
        if a <= cuts[i + 1]:
            return i
    return 9


def _one(bars, j, d, hold, risk):
    n = len(bars)
    entry = bars[j]["o"]
    if entry <= 0 or risk <= 0:
        return None
    stop = entry - d * risk
    for k in range(j, min(j + hold, n)):
        b = bars[k]
        if (d > 0 and b["l"] <= stop) or (d < 0 and b["h"] >= stop):
            return d * (stop - entry) / risk
    return d * (bars[min(j + hold - 1, n - 1)]["c"] - entry) / risk


def main():
    bars = data.load_csv(data.config.DATA / "BINANCE_USDM_BTCUSDT_15m.csv")
    atr, cuts = _atr_cuts(bars)
    pools: dict[int, list[int]] = {}
    for i, a in enumerate(atr):
        if i + 40 < len(bars):
            pools.setdefault(_bucket(a, cuts), []).append(i)

    cases = [("ha_trend", {"n": 3}, 8.0), ("psar", {}, 8.0),
             ("bb_walk", {"n": 20, "k": 2.5, "confirm": 1}, 8.0),
             ("liquidity_sweep", {}, 8.0), ("fib_retrace", {"depth": 0.618}, 8.0),
             ("grid_fade", {}, 8.0), ("rsi_confirm", {}, 8.0),
             ("vwap_reclaim", {}, 8.0)]

    print("== step 1: does my uniform arm reproduce wf.random_timing?")
    for fam, params, s in cases[:3]:
        sim = families.run(bars, fam, params=params, stop_atr=s)
        tl = sim["trade_list"]
        ship = wf.random_timing(bars, tl, s, reps=REPS, seed=SEED,
                               trials=1)  # trials=1 so the bar is not the point here
        print("  %-15s shipped control gross %+.4f  (t=%s)" % (
            fam, ship["entry_gross_r"], ship["edge_t"]))

    print()
    print("== step 2: edge over each control (rule gross - control gross), R/trade")
    print("%-15s %6s %8s %20s %20s" % ("rule", "trades", "rule", "uniform arm", "vol-matched arm"))
    for fam, params, s in cases:
        sim = families.run(bars, fam, params=params, stop_atr=s)
        tl = [t for t in sim["trade_list"] if t.get("bars") and t.get("dir")]
        if len(tl) < 200:
            print("  %-15s too few (%d)" % (fam, len(tl)))
            continue
        rule = sum(float(t.get("r") or 0) for t in tl) / len(tl)
        uni, vol = [], []
        for rep in range(REPS):
            rnd = random.Random(SEED + rep)
            u, v = [], []
            for t in tl:
                hold = max(1, int(t["bars"]))
                d = 1 if t["dir"] > 0 else -1
                j0 = int(t.get("entry_i") or 0)
                a = atr[j0] if j0 < len(atr) else 0
                risk = s * (a or 0)
                if risk <= 0:
                    continue
                jj = rnd.randrange(0, max(1, len(bars) - hold - 2))
                x = _one(bars, jj + 1, d, hold, risk)
                if x is not None:
                    u.append(x)
                pool = pools.get(_bucket(a, cuts)) or []
                if pool:
                    jj2 = pool[rnd.randrange(len(pool))]
                    y = _one(bars, jj2 + 1, d, hold, risk)
                    if y is not None:
                        v.append(y)
            if u:
                uni.append(sum(u) / len(u))
            if v:
                vol.append(sum(v) / len(v))
        um, vm = st.mean(uni), st.mean(vol)
        use = st.stdev(uni) / len(uni) ** 0.5 if len(uni) > 1 else 0.0
        vse = st.stdev(vol) / len(vol) ** 0.5 if len(vol) > 1 else 0.0
        print("%-15s %6d %8.4f  %+.4f +/- %.4f  %+.4f +/- %.4f" % (
            fam, len(tl), rule, rule - um, use, rule - vm, vse))


if __name__ == "__main__":
    main()
