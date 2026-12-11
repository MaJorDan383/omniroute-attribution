"""Cheap probe: how far does price travel from a bar's open against/with it?

The StatMap lead draws two distances per candle: 'manipulation' (the excursion
against the candle's final direction, measured from its open) and 'distribution'
(the excursion with it). Before building a family around them, measure their size
in percent of price on BTC 5m/15m against the 0.10% round-trip toll.
"""
import statistics as st
import sys

sys.path.insert(0, r"C:/Users/MaJor/AppData/Local/hermes/plugins/btc-research-lab")
from vision_lab import alpha, data, research


def run(tf, days=2000):
    bars, _ = research._bars(str(tf), days)
    atr = alpha._atr(bars, 14)
    manip, dist, manip_pct, dist_pct = [], [], [], []
    for i, b in enumerate(bars):
        a = atr[i]
        if a <= 0:
            continue
        up = b["c"] >= b["o"]
        m = (b["o"] - b["l"]) if up else (b["h"] - b["o"])
        d = (b["h"] - b["o"]) if up else (b["o"] - b["l"])
        manip.append(m / a)
        dist.append(d / a)
        mid = (b["h"] + b["l"]) / 2 or b["c"]
        manip_pct.append(100.0 * m / mid)
        dist_pct.append(100.0 * d / mid)

    def q(xs, p):
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(p * len(xs)))]

    print(f"--- BTC {tf}  n={len(manip)}  6y-only bars={len(bars)}")
    for name, xs in (("manip", manip), ("dist", dist)):
        print("  %-6s median %.2f ATR   75th %.2f   90th %.2f   p99 %.2f"
              % (name, q(xs, .5), q(xs, .75), q(xs, .90), q(xs, .99)))
    for name, xs in (("manip", manip_pct), ("dist", dist_pct)):
        print("  %-6s median %.4f%% of price  75th %.4f%%  90th %.4f%%"
              % (name, q(xs, .5), q(xs, .75), q(xs, .90)))
    print("  round trip toll = 0.1000%% of price")
    # How far must price move for a median shake-out to be worth its toll?
    med = q(manip_pct, .5)
    print("  median shake-out / toll = %.2fx" % (med / 0.10))


if __name__ == "__main__":
    for tf in ("15", "30", "60"):
        run(tf)
