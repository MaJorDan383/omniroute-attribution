import urllib.parse, urllib.request, json
from vision_lab import venue

def tail(sym, iv, lim=500):
    url='https://api.pionex.com/api/v1/market/klines?'+urllib.parse.urlencode({'symbol':sym,'interval':iv,'limit':lim})
    p=json.load(urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'x'}),timeout=25))
    return ((p.get('data') or {}).get('klines') or [])

for sym in ('BTC_USDT_PERP','ETH_USDT_PERP','SOL_USDT_PERP'):
    ks = tail(sym,'60M',500)
    ks.sort(key=lambda k:int(k['time']))
    ts=[int(k['time']) for k in ks]
    mod = set(t % 7200000 for t in ts)
    print(sym,'n=',len(ks),'first',ts[0],'mod2h',mod, 'aligned first:', ts[0] % 7200000 == 0)
    # aggregate
    agg={}
    for k in ks:
        t=int(k['time']); slot = t - (t % 7200000)
        a = agg.setdefault(slot, {'o':float(k['open']),'h':float(k['high']),'l':float(k['low']),'c':float(k['close']),'v':0.0,'n':0})
        a['h']=max(a['h'],float(k['high'])); a['l']=min(a['l'],float(k['low'])); a['c']=float(k['close'])
        a['v']+=float(k['volume']); a['n']+=1
    counts = {}
    for s,a in agg.items(): counts[a['n']]=counts.get(a['n'],0)+1
    print('   aggregated slots', len(agg), 'bars-per-slot', counts)
    spot = ts[-1] - ts[-1]%7200000
    print('   newest slot', spot, agg[spot])
