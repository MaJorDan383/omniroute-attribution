import statistics, urllib.parse, urllib.request, json, time
from vision_lab import venue

def binwin(sym, iv, start, end, limit=1500):
    ivb={"5m":"5m","15m":"15m","30m":"30m","1h":"1h","4h":"4h","1d":"1d"}[iv]
    url="https://fapi.binance.com/fapi/v1/klines?"+urllib.parse.urlencode(
        {"symbol":sym,"interval":ivb,"startTime":start,"endTime":end,"limit":limit})
    return {int(r[0]):(float(r[1]),float(r[2]),float(r[3]),float(r[4]))
            for r in json.load(urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"p/1"}),timeout=30))}

print(f"{'sym':8s} {'iv':3s} {'n':>4s} {'median':>9s} {'p95':>9s} {'max':>9s} {'over.05':>7s} {'over.5':>6s} last_close_diff")
for sym in ("BTCUSDT","ETHUSDT","SOLUSDT"):
    for iv in ("5m","15m","30m","1h","4h","1d"):
        tail = venue.pionex_tail(sym, iv)
        if not tail: continue
        b = binwin(sym, iv, int(tail[0][0]), int(tail[-1][0])+1)
        pairs=[(float(r[4]), b[int(r[0])][3]) for r in tail if int(r[0]) in b]
        if not pairs: continue
        d=sorted(abs(a-c)/c*100 for a,c in pairs)
        last=(float(tail[-1][4]), b[int(tail[-1][0])][3]) if int(tail[-1][0]) in b else None
        ld = (abs(last[0]-last[1])/last[1]*100) if last else float('nan')
        print(f"{sym:8s} {iv:3s} {len(d):4d} {statistics.median(d):9.5f} {d[int(.95*(len(d)-1))]:9.5f} {d[-1]:9.5f} "
              f"{sum(1 for x in d if x>0.05):7d} {sum(1 for x in d if x>0.5):6d} {ld:.5f}%")
