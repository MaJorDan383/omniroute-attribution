"""Prototype: volume-node shelves (Zeiierman 'Volume Reclaim Nodes', TradingView).

The claim in that script: the useful level is not where volume simply piled up,
but where the market repeatedly *left and came back* — and the tradeable event is
price reclaiming such a level after it had been rejecting price.

Prototyped here to find out two things before it goes anywhere near families.py:
  1. does it fire often enough to be a scalp (>= 2 trades/day)?
  2. does a break through a shelf that has repeatedly rejected price pay?
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision_lab import alpha, families, research


def node_map(bars, i, look, bins, dev, min_touches):
    """(levels, kinds) built only from bars[i-look:i] — every bar closed."""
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
    prev = -1
    for b in win:
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        k = min(bins - 1, max(0, int((tp - lo) / width)))
        v = b.get("v") or 0.0
        vol[k] += v
        pv[k] += tp * v
        if k != prev:
            visits[k] += 1
        prev = k
    tot = sum(vol) or 1.0
    levels, kinds = [], []
    for k in range(bins):
        if vol[k] <= 0 or visits[k] < 3:
            continue
        share = vol[k] / tot
        if share < 1.2 / bins:
            continue
        level = pv[k] / vol[k]
        res = sup = 0
        for b in win:
            if b["h"] >= level - dev and b["c"] < level:
                res += 1
            if b["l"] <= level + dev and b["c"] > level:
                sup += 1
        if res >= min_touches:
            levels.append(level)
            kinds.append(1)          # a shelf that rejects from above -> break up
        if sup >= min_touches:
            levels.append(level)
            kinds.append(-1)
    return levels, kinds


def fam_vol_nodes(bars, look=288, bins=30, refresh=12, min_touches=6, max_bars=24,
                  dev_atr=0.25, **_):
    N = len(bars)
    atr = alpha._atr(bars, 14)
    pos = [0] * N
    maps = {}              # refresh index -> (levels, kinds)
    side, held, level = 0, 0, 0.0
    for i in range(look + 1, N):
        slot = i // refresh
        if slot not in maps:
            maps = {slot: node_map(bars, i, look, bins, dev_atr * atr[i], min_touches)}
            maps = {k: v for k, v in maps.items() if k >= slot - 1}
        levels, kinds = maps[slot]
        c, pc = bars[i]["c"], bars[i - 1]["c"]
        if side == 0:
            best = None
            for lv, kd in zip(levels, kinds):
                if kd > 0 and pc <= lv < c:
                    if best is None or abs(lv - c) < abs(best[0] - c):
                        best = (lv, 1)
                elif kd < 0 and pc >= lv > c:
                    if best is None or abs(lv - c) < abs(best[0] - c):
                        best = (lv, -1)
            if best:
                side, held, level = best[1], 0, best[0]
            pos[i] = side
            continue
        held += 1
        failed = (c < level) if side > 0 else (c > level)
        if failed or held >= max_bars:
            side = 0
        pos[i] = side
    return pos


def main():
    families.FAMILIES["_volnodes"] = (fam_vol_nodes, {"look": 288, "bins": 30,
                                                      "refresh": 12, "min_touches": 6,
                                                      "max_bars": 24})
    try:
        for tf, days in (("5", 300), ("15", 400)):
            bars, _ = research._bars(tf, days)
            span = (bars[-1]["t"] - bars[0]["t"]) / 86_400_000
            print(f"\n=== {tf}m {len(bars)} bars {span:.0f}d ===")
            for look in (288, 576):
                for mt in (4, 8, 12):
                    for mb in (12, 24):
                        s = families.run(bars, "_volnodes",
                                         params={"look": look, "bins": 30, "refresh": 12,
                                                 "min_touches": mt, "max_bars": mb},
                                         stop_atr=3.0, funding="off")
                        print(f"  look={look:<4} mt={mt:<3} mb={mb:<3} "
                              f"trades={s['trades']:>5} tpd={s['trades']/span:5.2f} "
                              f"avgR={s['avg_r']:+.4f} win={round(s.get('win_rate') or 0,1)}")
    finally:
        families.FAMILIES.pop("_volnodes", None)


if __name__ == "__main__":
    main()
