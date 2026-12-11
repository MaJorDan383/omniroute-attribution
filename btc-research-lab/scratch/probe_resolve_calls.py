"""How many times one measurement re-downloads the venue funding series."""
import sys, time, json
sys.path.insert(0, '.')
from vision_lab import costmodel, venue, research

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

rows = []
for fam, tf, p in (('ha_trend', '120', {'n': 3}), ('psar', '60', None), ('sma_cross', '240', None)):
    calls.update(n=0, t=0.0)
    t = time.time()
    r = research.run_one(fam, tf, params=p, stop_atr=2.0)
    wall = time.time() - t
    rows.append({"cell": f"{fam} {tf}", "trades": r.get("trades"), "verdict": r.get("verdict"),
                 "wall_s": round(wall, 2), "fetch_calls": calls['n'],
                 "fetch_s": round(calls['t'], 2),
                 "share_pct": round(100 * calls['t'] / max(wall, 1e-9), 1)})
print(json.dumps(rows, indent=1))
