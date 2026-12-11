"""How big a seam does it take before the numbers change?

A splice accepted with no overlap left a 40-bar-range step at the seam. Scale the
venue-side bars as a synthetic outage step, keep everything else identical, and
measure the live 5m/15m rules on the result.
"""
import statistics
from vision_lab import data as dm, families, venue

def inject(series, cut_i, pct):
    out = [dict(b) for b in series]
    k = 1 + pct / 100
    for b in out[cut_i:]:
        for f in "ohlc":
            b[f] *= k
    return out

for iv, cut_bars_ago in (("5m", 2000), ("15m", 700)):
    bars = dm.load_csv(venue.cache_path("BTCUSDT", iv))
    cut = len(bars) - cut_bars_ago
    rng = statistics.median((b["h"] - b["l"]) / b["c"] * 100 for b in bars[-5000:])
    base = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=2.0)
    bm = base["scalp"]["metrics"]
    print(f"\n{iv}: intact trades {base['trades']} net {bm['net_usd']:.2f} per trade {bm['net_per_trade_usd']:+.4f}")
    for pct in (0.5, 2.0, 5.0, 20.0):
        s = families.run(inject(bars, cut, pct), "ha_trend", params={"n": 3}, stop_atr=2.0)
        m = s["scalp"]["metrics"]
        print(f"  +{pct:5.1f}% seam ({pct/rng:5.1f} bar ranges): trades {s['trades']:4d} "
              f"net {m['net_usd']:9.2f} per trade {m['net_per_trade_usd']:+.4f} "
              f"({m['net_per_trade_usd'] - bm['net_per_trade_usd']:+.4f})")
