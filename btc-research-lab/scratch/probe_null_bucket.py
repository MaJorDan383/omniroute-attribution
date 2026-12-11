"""Is the random-timing control beaten simply by choosing volatile bars?"""
import sys, random, statistics
sys.path.insert(0, ".")
from vision_lab import research, families, alpha, wf

def run(tf, days, fam, params, stop):
    bars, _ = research._bars(tf, days)
    sim = families.run(bars, fam, params=params, stop_atr=stop)
    tl = sim["trade_list"]
    atr = alpha._atr(bars, 14)
    # ATR percentile of every bar, so a real trade can be assigned the same
    # volatility bucket as a random draw.
    vals = sorted(atr[i]/bars[i]["c"] for i in range(len(bars)) if atr[i] and bars[i]["c"])
    def pct(i):
        v = atr[i]/bars[i]["c"]
        # approximate percentile by rank on a coarse grid
        k = int(100 * (v - vals[0]) / (vals[-1]-vals[0]))
        return max(0, min(99, k//10))
    real_pcts = [pct(t["entry_i"]) for t in tl if t.get("entry_i") is not None]
    real_r = statistics.mean(t["r"] for t in tl)
    toll = statistics.mean(wf.trade_cost_r(t) or 0 for t in tl)
    print(f"{fam} {tf}m stop={stop}xATR: {len(tl)} trades, gross {real_r:+.4f}R, toll {toll:.4f}R")
    print("  vol bucket mix:", {b: real_pcts.count(b) for b in sorted(set(real_pcts))})
    return bars, tl, atr, pct, real_r, toll

bars, tl, atr, pct, real_r, toll = run("15", 400, "ha_trend", {"n": 3}, 8.0)
