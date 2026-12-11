import json
from vision_lab import research
rows = research.load()
print('rows', len(rows))
b = research.brief(limit=5)
print('untested_total', b['untested_total'])
tg = [r for r in rows if r.get('family') == 'toll_gate']
print('toll_gate rows', len(tg))
def size(r):
    v = r.get('venue') or {}
    return (r.get('size_mode') or v.get('size_mode'), r.get('margin_pct') or v.get('margin_pct'), v.get('max_leverage'))
for r in sorted(tg, key=lambda r: (str(r.get('timeframe')), str(size(r)))):
    sc = (r.get('scalp') or {}).get('metrics') or {}
    print(r.get('timeframe'), size(r), 'trades', r.get('trades'), 'net%', r.get('net_pct'),
          'dd', r.get('max_dd_pct'), 'folds', r.get('folds_positive'), '/', r.get('folds_total'),
          'gross/trade', round(sc.get('gross_per_trade_usd') or 0, 3),
          'fees/trade', round(((sc.get('fees_usd') or 0) / (sc.get('trades') or 1)), 3),
          'funding/trade', round(((sc.get('funding_usd') or 0) / (sc.get('trades') or 1)), 3),
          'net/trade', round(sc.get('net_per_trade_usd') or 0, 3),
          'verdict', r.get('verdict'))
