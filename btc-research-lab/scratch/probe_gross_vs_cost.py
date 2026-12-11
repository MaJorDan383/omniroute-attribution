import sys, json
sys.path.insert(0, '.')
from vision_lab import research, families, data, alpha, venue

# What does a 15m / 5m trade earn before costs, and what does it pay?
rows = research.load()
seen = {}
for r in rows:
    s = r.get('scalp') or {}
    m = s.get('metrics') or {}
    if not m or r['timeframe'] not in ('5', '15'):
        continue
    key = (r['family'], r['timeframe'], r['stop_atr'], json.dumps(r['params'], sort_keys=True))
    if key in seen:
        continue
    trades = r['trades']
    if trades < 100:
        continue
    gross = m.get('gross_usd') or 0.0
    costs = m.get('costs_usd') or 0.0
    seen[key] = (gross / trades, costs / trades, trades, m.get('trades_per_day'),
                 m.get('median_hold_minutes'))
print(f"{'family':16s}{'tf':4s}{'stop':5s}{'gross$':>8s}{'cost$':>8s}{'net$':>8s}{'need_x':>7s}{'tpd':>6s}{'hold':>6s}")
out = []
for (fam, tf, st, prm), (g, c, n, tpd, hold) in seen.items():
    out.append((g, c, fam, tf, st, prm, n, tpd, hold))
out.sort(reverse=True)
for g, c, fam, tf, st, prm, n, tpd, hold in out[:24]:
    need = c / g if g > 0 else float('inf')
    print(f"{fam:16s}{tf:4s}{st:<5.0f}{g:8.3f}{c:8.3f}{g-c:8.3f}{need:7.2f}{tpd:6.2f}{hold:6.0f}")
