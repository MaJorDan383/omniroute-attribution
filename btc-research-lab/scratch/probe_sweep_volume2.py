"""Does high volume at a liquidity sweep say anything about the bounce that follows?

One-variable probe, no simulator. A sweep is: bar pokes a *confirmed* swing level
and closes back inside it (Jos-ProTrader / JPT "Volume Map + Liquidity Taken").
The question the volume gate asks is whether the bounce is bigger when that
poke came on above-average volume than when it did not.

Run: python scratch/probe_sweep_volume2.py [tf] [days] [pivot] [hold] [vlook]
"""
import sys
sys.path.insert(0, '.')
from vision_lab import data

TF = sys.argv[1] if len(sys.argv) > 1 else "5"
DAYS = int(sys.argv[2]) if len(sys.argv) > 2 else 300
PIV = int(sys.argv[3]) if len(sys.argv) > 3 else 5
HOLD = int(sys.argv[4]) if len(sys.argv) > 4 else 12
VLOOK = int(sys.argv[5]) if len(sys.argv) > 5 else 20

bars = data.load_csv(data.fetch("PIONEX:BTCUSDT.P", TF, DAYS))
n = len(bars)
span_days = (bars[-1]["t"] - bars[0]["t"]) / 86_400_000
print(f"{TF}m {n} bars {span_days:.0f}d pivot={PIV} hold={HOLD} vlook={VLOOK}")

c = [b["c"] for b in bars]
h = [b["h"] for b in bars]
l = [b["l"] for b in bars]
v = [b["v"] for b in bars]

# trailing volume mean, window ends on bar i-1: causal
vavg = [0.0] * n
run = 0.0
for i in range(n):
    vavg[i] = (run / min(i, VLOOK)) if min(i, VLOOK) else 0.0
    run += v[i]
    if i >= VLOOK:
        run -= v[i - VLOOK]

buckets = {"hi": [], "lo": []}
sweeps = 0
last_hi = last_lo = None
armed_s, armed_l = 0, 0   # sweep bar index still inside its confirmation window

for i in range(PIV * 2 + VLOOK, n - HOLD):
    j = i - PIV
    left, right = range(j - PIV, j), range(j + 1, j + PIV + 1)
    if h[j] > max(h[k] for k in left) and h[j] >= max(h[k] for k in right):
        last_hi = h[j]
    if l[j] < min(l[k] for k in left) and l[j] <= min(l[k] for k in right):
        last_lo = l[j]
    if last_hi is not None and h[i] > last_hi and c[i] < last_hi:
        armed_s = i
    if last_lo is not None and l[i] < last_lo and c[i] > last_lo:
        armed_l = i
    side = 0
    src = None
    if armed_s and i - armed_s <= 3:
        side, src = -1, armed_s
    elif armed_l and i - armed_l <= 3:
        side, src = 1, armed_l
    if not side:
        continue
    # the bounce measured from THIS bar's close, held HOLD bars
    r = (c[i + HOLD] - c[i]) * side / c[i] * 100
    sweeps += 1
    volx = (v[src] / vavg[src]) if vavg[src] else 0.0
    buckets["hi" if volx >= 1.0 else "lo"].append(r)

for k in ("hi", "lo"):
    arr = buckets[k]
    if not arr:
        continue
    arr.sort()
    mean = sum(arr) / len(arr)
    hit = sum(1 for x in arr if x > 0) / len(arr)
    print(f"vol {k:3s} n={len(arr):5d} mean={mean:+.4f}% median={arr[len(arr)//2]:+.4f}% "
          f"hit={hit*100:.1f}%")
print(f"sweeps={sweeps}  per_day={sweeps / span_days:.2f}  "
      f"round_trip_cost=0.100% (0.05% x2)")
