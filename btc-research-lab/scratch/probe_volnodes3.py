"""Third look: volume shelves with own-bin touch counts and an optional target.

Two changes from the first prototype, both measured rather than assumed:
  * touches are counted per bin (a bar is compared only with the shelf its own
    typical price sits in), which is both cheaper and free of cross-bin
    double-counting;
  * a profit target is optional, because the exit is the whole question on a
    frame where the fee bill is 0.29R a trade.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision_lab import alpha, families, research


def node_map(bars, i, look, bins, dev, min_touches):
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
    kk = []
    prev = -1
    for b in win:
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        k = min(bins - 1, max(0, int((tp - lo) / width)))
        v = b.get("v") or 0.0
        vol[k] += v
        pv[k] += tp * v
        kk.append(k)
        if k != prev:
            visits[k] += 1
        prev = k
    tot = sum(vol) or 1.0
    level = [pv[k] / vol[k] if vol[k] > 0 else None for k in range(bins)]
    res = [0] * bins
    sup = [0] * bins
    for k, b in zip(kk, win):
        lv = level[k]
        if lv is None:
            continue
        if b["h"] >= lv - dev and b["c"] < lv:
            res[k] += 1
        if b["l"] <= lv + dev and b["c"] > lv:
            sup[k] += 1
    levels, kinds = [], []
    for k in range(bins):
        if level[k] is None or vol[k] / tot < 1.2 / bins or visits[k] < 3:
            continue
        if res[k] >= min_touches:
            levels.append(level[k])
            kinds.append(1)
        if sup[k] >= min_touches:
            levels.append(level[k])
            kinds.append(-1)
    return levels, kinds


def fam_vol_nodes(bars, look=576, bins=30, refresh=12, min_touches=8, max_bars=12,
                  dev_atr=0.25, target_atr=0.0, **_):
    N = len(bars)
    atr = alpha._atr(bars, 14)
    pos = [0] * N
    slot_map = {}
    side, held, level, entry = 0, 0, 0.0, 0.0
    for i in range(look + 1, N):
        slot = i // refresh
        if slot not in slot_map:
            slot_map[slot] = node_map(bars, i, look, bins, dev_atr * atr[i], min_touches)
            if slot - 2 in slot_map:
                slot_map.pop(slot - 2)
        levels, kinds = slot_map[slot]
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
                side, held, level, entry = best[1], 0, best[0], 0.0
            pos[i] = side
            if side:
                entry = c
            continue
        held += 1
        move = (c - entry) * side
        failed = (c < level) if side > 0 else (c > level)
        hit = bool(target_atr) and move >= target_atr * atr[i]
        if failed or hit or held >= max_bars:
            side = 0
        pos[i] = side
    return pos


def main():
    families.FAMILIES["_vn"] = (fam_vol_nodes, {"look": 576, "bins": 30, "refresh": 12,
                                                 "min_touches": 8, "max_bars": 12})
    try:
        for tf, days in (("5", 300), ("15", 400)):
            bars, _ = research._bars(tf, days)
            span = (bars[-1]["t"] - bars[0]["t"]) / 86_400_000
            print(f"\n=== {tf}m {span:.0f}d ===")
            for mt in (8, 12, 20):
                for tgt in (0.0, 1.0, 2.0):
                    for mb in (6, 12, 24):
                        s = families.run(bars, "_vn",
                                         params={"look": 576, "bins": 30, "refresh": 12,
                                                 "min_touches": mt, "max_bars": mb,
                                                 "target_atr": tgt},
                                         stop_atr=3.0, funding="off")
                        tr = s["trade_list"]
                        if not tr:
                            continue
                        gross = sum(t["r"] for t in tr) / len(tr)
                        feeR = sum(t["fee"] / t["risk_usd"] for t in tr
                                   if t.get("risk_usd")) / len(tr)
                        hold = sorted(t["bars"] for t in tr)[len(tr) // 2]
                        print(f"  mt={mt:<3} tgt={tgt:<4} mb={mb:<3} n={len(tr):>5} "
                              f"tpd={len(tr)/span:5.2f} gross={gross:+.4f} "
                              f"win={round(s.get('win_rate') or 0,1):>5} hold={hold:>3}b")
    finally:
        families.FAMILIES.pop("_vn", None)


if __name__ == "__main__":
    main()
