"""Cost of the venue funding fetch across one realistic sweep (before/after the cache)."""
import sys, time, json
sys.path.insert(0, '.')
from vision_lab import costmodel, venue, families, data

calls = {'n': 0, 't': 0.0}
orig = venue.funding_rate_history
def spy(symbol="BTCUSDT", limit=500):
    t0 = time.time()
    try:
        return orig(symbol, limit)
    finally:
        calls['n'] += 1
        calls['t'] += time.time() - t0
venue.funding_rate_history = spy

bars = {iv: data.load_csv(data.fetch('BTCUSDT', iv)) for iv in ('5m', '15m', '1h')}
fams = ('ha_trend', 'psar', 'sma_cross')
t0 = time.time()
runs = 0
for iv, b in bars.items():
    for f in fams:
        families.run(b, f, params={'n': 3} if f == 'ha_trend' else None, stop_atr=2.0)
        runs += 1
wall = time.time() - t0
print(json.dumps({"runs": runs, "wall_s": round(wall, 2), "fetch_calls": calls['n'],
                  "fetch_s": round(calls['t'], 2),
                  "share_pct": round(100 * calls['t'] / wall, 1),
                  "ms_per_call": round(1000 * calls['t'] / max(calls['n'], 1), 0)}, indent=1))
