"""Same config, two funding books: does the stamp say which one was charged?"""
import sys, json
sys.path.insert(0, '.')
from vision_lab import costmodel, venue, families, data

real = venue.funding_rate_history
out = []
for sym in ('BTCUSDT', 'ETHUSDT'):
    for iv in ('5m', '15m', '1h'):
        bars = data.load_csv(data.fetch(sym, iv))
        venue.funding_rate_history = real
        merged = families.run(bars, 'ha_trend', params={'n': 3}, stop_atr=2.0, symbol=sym)
        venue.funding_rate_history = lambda *a, **k: []      # venue flaky
        degraded = families.run(bars, 'ha_trend', params={'n': 3}, stop_atr=2.0, symbol=sym)
        venue.funding_rate_history = real
        n = merged['trades'] or 1
        out.append({
            "cell": f"{sym} {iv}", "trades": merged['trades'],
            "funding_usd": round(merged['funding']['charged_usd'], 3),
            "degraded_usd": round(degraded['funding']['charged_usd'], 3),
            "delta_per_trade_usd": round((degraded['funding']['charged_usd']
                                          - merged['funding']['charged_usd']) / n, 6),
            "net_pct": round(merged.get('net_pct') or 0, 1),
            "stamp": merged['funding'].get('source'), "basis": merged['funding'].get('basis'),
            "degraded_stamp": degraded['funding'].get('source'),
            "degraded_basis": degraded['funding'].get('basis'),
        })
print(json.dumps(out, indent=1))
