import math, time, json, sys
sys.path.insert(0, r"C:/Users/MaJor/AppData/Local/hermes/plugins/btc-research-lab")
from vision_lab import families, research, alpha, wf

def fam_st(bars, mult=3.0, n=10, arm="supertrend", max_bars=0, **_):
    N = len(bars)
    pos = [0] * N
    if N < 3:
        return pos
    atr = alpha._atr(bars, n)
    ratchet = str(arm).lower().startswith("super")
    up = [0.0] * N
    dn = [0.0] * N
    hl2_0 = 0.5 * (bars[0]["h"] + bars[0]["l"])
    up[0] = hl2_0 - mult * atr[0]
    dn[0] = hl2_0 + mult * atr[0]
    direction = [1] * N
    for i in range(1, N):
        b = bars[i]
        hl2 = 0.5 * (b["h"] + b["l"])
        raw_up = hl2 - mult * atr[i]
        raw_dn = hl2 + mult * atr[i]
        if ratchet:
            pu, pd = up[i - 1], dn[i - 1]
            u = max(raw_up, pu) if bars[i - 1]["c"] > pu else raw_up
            d = min(raw_dn, pd) if bars[i - 1]["c"] < pd else raw_dn
        else:
            u, d = raw_up, raw_dn
        up[i], dn[i] = u, d
        prev = direction[i - 1]
        if prev == 1 and b["c"] < up[i - 1]:
            direction[i] = -1
        elif prev == -1 and b["c"] > dn[i - 1]:
            direction[i] = 1
        else:
            direction[i] = prev
    side, held, wait_dir = 0, 0, None
    for i in range(1, N):
        dirn = direction[i]
        if wait_dir is not None:
            if dirn != wait_dir:
                wait_dir = None
            else:
                pos[i] = 0
                continue
        if side == 0:
            side, held = dirn, 0
        else:
            held += 1
            if dirn != side:
                side, held = dirn, 0
            elif max_bars and held >= int(max_bars):
                wait_dir, side = dirn, 0
                pos[i] = 0
                continue
        pos[i] = side
    return pos

families.FAMILIES["_st"] = (fam_st, {"mult": 3.0, "n": 10, "arm": "supertrend", "max_bars": 0})

for tf, days in (("15", 400), ("5", 300)):
    bars, folds = research._bars(tf, days)
    print(tf, len(bars), "bars")
    for arm in ("supertrend", "band"):
        for mb in (0, 16):
            t = time.time()
            sim = families.run(bars, "_st", {"mult": 3.0, "arm": arm, "max_bars": mb}, stop_atr=3.0)
            g = wf.grade(bars, sim["trade_list"])
            sc = sim["scalp"]
            print("  %-10s mb=%-2d trades=%-5d gross$%.3f net$%.3f hold=%.0fmin tpd=%.2f folds=%s/%s r=%.3f (%.1fs)" % (
                arm, mb, sim["trades"], sc["metrics"]["gross_per_trade_usd"],
                sc["metrics"]["net_per_trade_usd"], sc["metrics"]["median_hold_minutes"],
                sc["metrics"]["trades_per_day"], g["folds_positive"], g["folds_total"],
                sim["avg_r"], time.time() - t))
            print("     scalp:", sc["verdict"]["grade"], sc["verdict"]["reasons"])
