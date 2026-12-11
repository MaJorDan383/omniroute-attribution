"""How much of an experiment is spent fetching funding, and what a failed fetch costs."""
import sys, time, json
sys.path.insert(0, '.')
from vision_lab import costmodel, venue, families, data

calls = {'n': 0, 't': 0.0, 'fail': 0}
orig = venue.funding_rate_history
def spy(symbol="BTCUSDT", limit=500):
    t0 = time.time()
    try:
        r = orig(symbol, limit)
        if not r:
            calls['fail'] += 1
        return r
    finally:
        calls['n'] += 1
        calls['t'] += time.time() - t0
venue.funding_rate_history = spy

out = {}
for sym in ('BTCUSDT', 'ETHUSDT', 'SOLUSDT'):
    calls.update(n=0, t=0.0)
    bars = data.load_csv(data.fetch(sym, '5m'))
    t = time.time()
    merged = families.run(bars, 'ha_trend', params={'n': 3}, stop_atr=2.0, symbol=sym)
    wall = time.time() - t
    # what the same run costs when the venue series is unreachable (silent fallback)
    venue.funding_rate_history = lambda *a, **k: []
    fallback = families.run(bars, 'ha_trend', params={'n': 3}, stop_atr=2.0, symbol=sym)
    venue.funding_rate_history = spy
    n = merged['trades'] or 1
    out[sym] = {
        "trades": merged['trades'],
        "fetch_calls": calls['n'],
        "fetch_s": round(calls['t'], 2),
        "wall_s": round(wall, 2),
        "share_of_wall_pct": round(100 * calls['t'] / max(wall, 1e-9), 1),
        "funding_merged_usd": round(merged['funding']['charged_usd'], 3),
        "funding_no_venue_usd": round(fallback['funding']['charged_usd'], 3),
        "delta_per_trade_usd": round((fallback['funding']['charged_usd']
                                      - merged['funding']['charged_usd']) / n, 6),
        "stamp_when_unavailable": fallback['funding']['source'],
        "basis_when_unavailable": fallback['funding']['basis'],
    }
print(json.dumps(out, indent=1))
