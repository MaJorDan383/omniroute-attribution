"""Is the funding stamp's 'venue+cache' true? Two ways it can lie."""
import sys, json
sys.path.insert(0, '.')
from vision_lab import costmodel, venue, families, data

real = venue.funding_rate_history
bars = data.load_csv(data.fetch('BTCUSDT', '5m'))

# (a) a window that predates the venue series entirely: no Pionex settlement can
#     possibly be charged, yet the stamp can only say the merge happened.
old = costmodel.resolve('BTCUSDT', t0=1590000000000, t1=1600000000000, allow_fetch=True)
print("(a) 2020 window:", json.dumps({"source": old.source, "rows": len(old),
      "first": old.doc()["first"], "last": old.doc()["last"]}))

# (b) venue unreachable -> silent fallback to the proxy series, same stamp shape
venue.funding_rate_history = lambda *a, **k: []
down = families.run(bars, 'ha_trend', params={'n': 3}, stop_atr=2.0, symbol='BTCUSDT')
venue.funding_rate_history = real
up = families.run(bars, 'ha_trend', params={'n': 3}, stop_atr=2.0, symbol='BTCUSDT')
print("(b) stamp when venue is down:", json.dumps({k: down['funding'][k] for k in
      ('basis', 'source', 'proxy_rates', 'charged_usd', 'settlements')}))
print("    stamp when venue is up:  ", json.dumps({k: up['funding'][k] for k in
      ('basis', 'source', 'proxy_rates', 'charged_usd', 'settlements')}))
print("    funding delta per trade: $%.6f over %d trades" %
      ((down['funding']['charged_usd'] - up['funding']['charged_usd']) / max(up['trades'], 1),
       up['trades']))
