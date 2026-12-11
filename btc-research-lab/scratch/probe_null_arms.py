"""Probe: is the dart control fair? Hold the bar population fixed, not just the shape.

`wf.random_timing` draws the entry bar uniformly from the whole tape while holding
the side, the hold in bars and the stop distance. That is a fair test of "was there
anything in the entry moment" ONLY if the rule's own entries are spread over the
tape the same way. A rule that fires when the market is moving gets a book drawn
from moving periods; the dart gets a book drawn from the average period. The
difference is then partly regime selection, not timing skill.

Three arms on the same rule book, same sides, same holds, same stops:
  uniform  - what the lab ships today (uniform bar draw, fixed seed)
  volmatch - draw the bar from the same ATR percentile bucket as the trade's own
             entry bar, so the regime is held fixed and only the moment changes
  mirror   - the same entry bar, the opposite side: isolates direction
"""
from __future__ import annotations

import random
import statistics as st
import sys

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")

from vision_lab import data, families, wf, alpha  # noqa: E402

REPS = int(sys.argv[1]) if len(sys.argv) > 1 else 8
SEED = 1729


def book(bars, fam, params, stop_atr):
    sim = families.run(bars, fam, params=params, stop_atr=stop_atr)
    tl = [t for t in (sim.get("trade_list") or []) if t.get("bars") and t.get("dir")]
    return sim, tl


def atr_ranks(bars, atr_len=14):
    atr = alpha._atr(bars, atr_len)
    vals = sorted(a for a in atr if a and a > 0)
    # decile cut points
    cuts = [vals[min(len(vals) - 1, int(len(vals) * q))] for q in [i / 10 for i in range(11)]] if vals else []
    return atr, cuts


def bucket(a, cuts):
    if not cuts or not a:
        return -1
    for i in range(10):
        if a <= cuts[i + 1]:
            return i
    return 9


def sim_from(bars, atr, entry_j, d, hold, risk_u):
    """One trade's gross R from an entry index, direction, hold and risk."""
    n = len(bars)
    entry = bars[entry_j]["o"]
    if entry <= 0 or risk_u <= 0:
        return None
    stop = entry - d * risk_u
    for k in range(entry_j, min(entry_j + hold, n)):
        b = bars[k]
        if (d > 0 and b["l"] <= stop) or (d < 0 and b["h"] >= stop):
            return d * (stop - entry) / risk_u
    return d * (bars[min(entry_j + hold - 1, n - 1)]["c"] - entry) / risk_u


def main():
    bars = data.load_csv(data.config.DATA / "BINANCE_USDM_BTCUSDT_15m.csv")
    atr, cuts = atr_ranks(bars)
    # index bars by vol bucket so a matched draw is O(1)
    by_bucket: dict[int, list[int]] = {}
    for i, a in enumerate(atr):
        by_bucket.setdefault(bucket(a, cuts), []).append(i)

    cases = [
        ("psar", {}, 8.0),
        ("bb_walk", {"n": 20, "k": 2.5, "confirm": 1}, 8.0),
        ("fib_retrace", {"depth": 0.618}, 8.0),
        ("liquidity_sweep", {}, 8.0),
        ("ha_trend", {"n": 3}, 8.0),
        ("rsi_confirm", {}, 8.0),
        ("grid_fade", {}, 8.0),
        ("vwap_reclaim", {}, 8.0),
    ]

    print("%-15s %7s %9s %9s %9s %9s %9s" % (
        "rule", "trades", "rule", "uniform", "volmatch", "mirror", "volm-match-t"))
    for fam, params, s in cases:
        try:
            sim, tl = book(bars, fam, params, s)
        except Exception as exc:
            print(fam, "ERR", exc)
            continue
        if len(tl) < 200:
            print(fam, "too few", len(tl))
            continue
        rule = sum(float(t.get("r") or 0) for t in tl) / len(tl)

        uni, vm, mir = [], [], []
        for t in tl:
            hold = max(1, int(t["bars"]))
            d = 1 if t["dir"] > 0 else -1
            j0 = int(t.get("entry_i") or 0)
            risk = float(s) * (atr[j0] or 0)
            r = sim_from(bars, atr, j0, -d, hold, risk)
            if r is not None:
                mir.append(r)
        mir_m = sum(mir) / len(mir) if mir else None

        rnd = random.Random(SEED)
        per_uni, per_vm = [], []
        for _ in range(REPS):
            u, v = [], []
            for t in tl:
                hold = max(1, int(t["bars"]))
                d = 1 if t["dir"] > 0 else -1
                j0 = int(t.get("entry_i") or 0)
                risk = float(s) * (atr[j0] or 0)
                a = atr[j0]
                if not risk or risk <= 0:
                    continue
                jj = rnd.randrange(1, max(2, len(bars) - hold - 2))
                x = sim_from(bars, atr, jj, d, hold, risk)
                if x is not None:
                    u.append(x)
                pool = by_bucket.get(bucket(a, cuts)) or []
                if pool:
                    jj2 = pool[rnd.randrange(len(pool))]
                    if jj2 + hold + 1 >= len(bars):
                        continue
                    y = sim_from(bars, atr, jj2 + 1, d, hold, risk)
                    if y is not None:
                        v.append(y)
            if u:
                per_uni.append(sum(u) / len(u))
            if v:
                per_vm.append(sum(v) / len(v))
        uni_m = sum(per_uni) / len(per_uni) if per_uni else None
        vm_m = sum(per_vm) / len(per_vm) if per_vm else None
        diffs = [a - b for a, b in zip(per_uni, per_vm)]
        tstat = (st.mean(diffs) / (st.stdev(diffs) / len(diffs) ** 0.5)
                 if len(diffs) > 1 and st.stdev(diffs) > 0 else 0.0)
        print("%-15s %7d %9.4f %9.4f %9.4f %9.4f %9.2f" % (
            fam, len(tl), rule, uni_m or 0, vm_m or 0, mir_m or 0, tstat))


if __name__ == "__main__":
    main()
