"""What does a hole at the venue seam do to a measured result?

The splice replaces the newest 499 bars with Pionex data and keeps Binance
history before it. If the history stops short of the venue window, the merged
series has a hole and a price step across it -- and today that splice is stamped
`spliced=True` with `overlap_bars=0`, i.e. accepted with no verification at all.
"""
from vision_lab import data as dm, families, venue

bars = dm.load_csv(venue.cache_path("BTCUSDT", "5m"))
tail = venue.pionex_tail("BTCUSDT", "5m")
cut = int(tail[0][0])
idx = next(i for i, b in enumerate(bars) if b["t"] >= cut)
print("5m cache rows", len(bars), "venue window starts at bar", idx)

def with_hole(k):
    """Drop the k bars immediately before the venue window."""
    return bars[:idx - k] + bars[idx:]

# typical bar range as the yardstick
import statistics
rng = statistics.median((b["h"] - b["l"]) / b["c"] * 100 for b in bars[-2000:])
print("median 5m bar range %.4f%%" % rng)

base = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=2.0)
def kpi(s):
    m = s["scalp"]["metrics"]
    return s["trades"], m["net_usd"], m["net_per_trade_usd"]
print("intact      trades %4d net %9.2f  per trade %+.4f" % kpi(base))

for k in (1, 3, 12, 48, 288):
    holed = with_hole(k)
    seam = None
    for i in range(1, len(holed)):
        if holed[i]["t"] - holed[i-1]["t"] > 300_000:
            seam = i
            gap_bars = holed[i]["t"] - holed[i-1]["t"]
            break
    step_pct = (holed[seam]["o"] - holed[seam-1]["c"]) / holed[seam-1]["c"] * 100
    s = families.run(holed, "ha_trend", params={"n": 3}, stop_atr=2.0)
    t, net, pt = kpi(s)
    print(f"hole {k:3d} bars ({gap_bars//60000:4d} min) step {step_pct:+7.3f}% = {abs(step_pct)/rng:6.1f} bar-ranges "
          f"| trades {t:4d} net {net:9.2f} per trade {pt:+.4f} (delta {pt-kpi(base)[2]:+.4f})")
