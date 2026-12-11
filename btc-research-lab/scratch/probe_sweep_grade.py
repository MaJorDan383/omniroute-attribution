"""Exploratory probe: does a sweep's own print quality predict the fade's outcome?

Lead (tradewsamet, "Liquidity Sweep Grade Map", TradingView 4I5opuyE):
  a sweep is measured three ways (depth, close-back-inside, volume) and each is
  ranked against this chart's own recent sweeps into terciles A/B/C. The claim:
  the top third of the ranking behaves differently from the bottom third.

This is EXPLORATORY and uses global terciles (a mild lookahead) only to decide
whether the family is worth implementing and measuring causally. No number here
goes into the registry.
"""
from __future__ import annotations

import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from vision_lab import alpha, data  # noqa: E402


def load(tf: str, days: int):
    path = data.fetch("BTCUSDT", tf, days=days)
    import csv
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            try:
                rows.append({"t": int(r["timestamp"]), "o": float(r["open"]), "h": float(r["high"]),
                             "l": float(r["low"]), "c": float(r["close"]), "v": float(r["volume"])})
            except (KeyError, TypeError, ValueError):
                continue
    return rows


def sweeps(bars, pivot=5, vlook=20):
    """Every sweep event: (i, dir, level, depth_atr, close_atr, vol_ratio)."""
    N = len(bars)
    atr = alpha._atr(bars, 14)
    vavg = [0.0] * N
    run_v = 0.0
    for i in range(N):
        w = min(i, vlook)
        vavg[i] = (run_v / w) if w else 0.0
        run_v += bars[i]["v"]
        if i >= vlook:
            run_v -= bars[i - vlook]["v"]
    last_hi = last_lo = None
    out = []
    for i in range(N):
        j = i - pivot
        if j >= pivot:
            left = bars[j - pivot:j]
            right = bars[j + 1:j + pivot + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) and \
                        bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi = bars[j]["h"]
                if bars[j]["l"] < min(x["l"] for x in left) and \
                        bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo = bars[j]["l"]
        if atr[i] <= 0:
            continue
        b = bars[i]
        if last_hi is not None and b["h"] > last_hi and b["c"] < last_hi:
            out.append({"i": i, "dir": -1, "level": last_hi,
                        "depth": (b["h"] - last_hi) / atr[i],
                        "close": (last_hi - b["c"]) / atr[i],
                        "vol": (b["v"] / vavg[i]) if vavg[i] > 0 else 1.0})
        elif last_lo is not None and b["l"] < last_lo and b["c"] > last_lo:
            out.append({"i": i, "dir": 1, "level": last_lo,
                        "depth": (last_lo - b["l"]) / atr[i],
                        "close": (b["c"] - last_lo) / atr[i],
                        "vol": (b["v"] / vavg[i]) if vavg[i] > 0 else 1.0})
    return out, atr


def outcome(bars, atr, ev, target_atr=1.0, max_bars=12):
    """Fade the sweep at next open; +1ATR target / -1ATR stop / time. Returns R."""
    i, d = ev["i"], ev["dir"]
    if i + 1 >= len(bars) or atr[i] <= 0:
        return None
    entry = bars[i + 1]["o"]
    a = atr[i]
    target = entry + d * target_atr * a
    stop = entry - d * 1.0 * a
    for k in range(i + 1, min(i + 1 + max_bars, len(bars))):
        b = bars[k]
        won = b["h"] >= target if d > 0 else b["l"] <= target
        lost = b["l"] <= stop if d > 0 else b["h"] >= stop
        if won and lost:
            return -1.0
        if won:
            return target_atr
        if lost:
            return -1.0
    k = min(i + max_bars, len(bars) - 1)
    return d * (bars[k]["c"] - entry) / a


def terciles(vals):
    s = sorted(vals)
    return s[len(s) // 3], s[2 * len(s) // 3]


def main():
    for tf, days in (("15", 400), ("5", 300)):
        bars = load(tf, days)
        ev, atr = sweeps(bars)
        rs = []
        for e in ev:
            r = outcome(bars, atr, e)
            if r is not None:
                e["r"] = r
                rs.append(e)
        print(f"\n=== {tf}m: {len(bars)} bars, {len(rs)} sweeps "
              f"({len(rs) / (days):.1f}/day) ===")
        print(f"all sweeps: mean {statistics.mean(x['r'] for x in rs):+.3f} R")
        for feat in ("depth", "close", "vol"):
            lo, hi = terciles([x[feat] for x in rs])
            low = [x["r"] for x in rs if x[feat] <= lo]
            mid = [x["r"] for x in rs if lo < x[feat] <= hi]
            high = [x["r"] for x in rs if x[feat] > hi]
            print(f"  {feat:6s} low  n={len(low):5d} {statistics.mean(low):+.3f}R  "
                  f"mid {statistics.mean(mid):+.3f}R  high n={len(high):5d} "
                  f"{statistics.mean(high):+.3f}R")
        # composite: count of features in their top tercile
        cuts = {f: terciles([x[f] for x in rs])[1] for f in ("depth", "close", "vol")}
        for x in rs:
            x["grade"] = sum(1 for f in cuts if x[f] > cuts[f])
        for g in (3, 2, 1, 0):
            grp = [x["r"] for x in rs if x["grade"] == g]
            if grp:
                print(f"  grade {g}: n={len(grp):5d} {statistics.mean(grp):+.3f}R")


if __name__ == "__main__":
    main()
