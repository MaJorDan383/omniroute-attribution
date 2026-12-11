"""Does volume at a liquidity sweep say anything about the reversion that follows?

One-variable probe, no simulator: for every sweep of a confirmed swing level that
closes back inside, measure the next H-bar return in the direction of the sweep
fade, split by whether the sweep bar's volume was above or below its own trailing
average. If the two buckets look the same, a volume-confirmation family is a
rejected lead and must not be written.

Run: python scratch/probe_sweep_volume.py
"""
import sys
sys.path.insert(0, '.')
from vision_lab import data, venue

TF = sys.argv[1] if len(sys.argv) > 1 else "5"
DAYS = int(sys.argv[2]) if len(sys.argv) > 2 else 300
piv = int(sys.argv[3]) if len(sys.argv) > 3 else 5
HOLD = int(sys.argv[4]) if len(sys.argv) > 4 else 12
VLOOK = int(sys.argv[5]) if len(sys.argv) > 5 else 20

bars = data.load_csv(data.fetch("PIONEX:BTCUSDT.P", TF, DAYS))
n = len(bars)
print(f"{TF}m  {n} bars  {DAYS}d  pivot={piv} hold={HOLD} vol_look={VLOOK}")

# trailing volume average, causal (window ends on the bar before the sweep)
vavg = [0.0] * n
for i in range(n):
    lo = max(0, i - VLOOK)
    w = bars[lo:i]
    vavg[i] = (sum(b["v"] for b in w) / len(w)) if w else 0.0

# confirmed swing levels: a pivot high at j is known from j+piv
last_hi = last_lo = None
levels = []   # (bar_known, kind, price)
for i in range(n):
    j = i - piv
    if j >= piv:
        left, right = bars[j - piv:j], bars[j + 1:j + piv + 1]
        if right:
            if bars[j]["h"] > max(b["h"] for b in left) and bars[j]["h"] >= max(b["h"] for b in right):
                levels.append((i, 1, bars[j]["h"]))
            if bars[j]["l"] < min(b["l"] for b in left) and bars[j]["l"] <= min(b["l"] for b in right):
                levels.append((i, -1, bars[j]["l"]))

print(f"confirmed swings: {len(levels)}")

buckets = {"hi_vol": [], "lo_vol": []}
ev = 0
for i in range(piv * 2 + VLOOK, n - HOLD):
    b = bars[i]
    # nearest active level of each kind known by bar i
    ups = [p for (k, kind, p) in levels if k <= i and kind == 1]
    dns = [p for (k, kind, p) in levels if k <= i and kind == -1]
    if not ups or not dns:
        continue
    uh, dl = max(ups), min(dns)
    fade = 0
    if b["h"] > uh and b["c"] < uh:
        fade = -1          # swept the highs, closed back under -> short
    elif b["l"] < dl and b["c"] > dl:
        fade = 1           # swept the lows, closed back over -> long
    if not fade:
        continue
    r = (bars[i + HOLD]["c"] - b["c"]) * fade / b["c"] * 100
    va = vavg[i]
    volx = (b["v"] / va) if va else 0.0
    ev += 1
    buckets["hi_vol" if volx >= 1.0 else "lo_vol"].append(r)

for k, v in buckets.items():
    if not v:
        continue
    v2 = sorted(v)
    mean = sum(v) / len(v)
    hit = sum(1 for x in v2 if x > 0) / len(v2)
    print(f"{k:8s} n={len(v2):5d}  mean={mean:+.4f}%  median={v2[len(v2)//2]:+.4f}%  "
          f"hit={hit*100:.1f}%  best={v2[-1]:+.2f} worst={v2[0]:+.2f}")
print(f"events: {ev}")
