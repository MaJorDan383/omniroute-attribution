"""Can a splice be accepted with no verification at all?

`_splice` promises to refuse a disagreement, but only when >= 5 overlapping bars
exist. When the cached history stops short of the venue window (a failed Binance
tail fetch, an outage), there is nothing to compare -- and the merge is accepted.
"""
from vision_lab import venue

base = [{"t": i * 300_000, "o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0, "v": 1.0}
        for i in range(100)]
# venue window starts 60 bars after the cached history ends: nothing overlaps
tail = [[(100 + 60 + i) * 300_000, "120", "120.4", "119.6", "120", "1"] for i in range(20)]
orig = venue.pionex_tail
venue.pionex_tail = lambda *a, **k: tail
try:
    merged, info = venue._splice(base, "BTCUSDT", "5m")
finally:
    venue.pionex_tail = orig
print("accepted:", info["spliced"], "| overlap_bars:", info["overlap_bars"],
      "| overlap_diff_pct:", info["overlap_diff_pct"])
print("info:", info)
# what the merge actually does at the seam
seam = next(i for i in range(1, len(merged)) if merged[i]["t"] - merged[i-1]["t"] > 300_000)
print("seam jump: %.2f%% over %d missing bars = %.1f median bar ranges"
      % ((merged[seam]["o"] - merged[seam-1]["c"]) / merged[seam-1]["c"] * 100,
         (merged[seam]["t"] - merged[seam-1]["t"]) // 300_000 - 1,
         (merged[seam]["o"] - merged[seam-1]["c"]) / merged[seam-1]["c"] * 100 / 0.5))
