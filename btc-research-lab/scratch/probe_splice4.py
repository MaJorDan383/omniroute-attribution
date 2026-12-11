import urllib.parse, urllib.request, json
from vision_lab import venue

def bin_win(sym, iv, start, end, limit=1500):
    ivb = {"5m":"5m","15m":"15m","1h":"1h","4h":"4h","1d":"1d"}[iv]
    url = "https://fapi.binance.com/fapi/v1/klines?" + urllib.parse.urlencode(
        {"symbol": sym, "interval": ivb, "startTime": start, "endTime": end, "limit": limit})
    req = urllib.request.Request(url, headers={"User-Agent":"probe/1.0"})
    return {int(r[0]): (float(r[1]),float(r[2]),float(r[3]),float(r[4])) for r in json.load(urllib.request.urlopen(req, timeout=30))}

for sym, iv in (("BTCUSDT","1d"),("ETHUSDT","1d"),("SOLUSDT","4h"),("BTCUSDT","5m")):
    tail = venue.pionex_tail(sym, iv)
    if not tail: continue
    b = bin_win(sym, iv, int(tail[0][0]), int(tail[-1][0])+1)
    bad = []
    for r in tail:
        t = int(r[0])
        if t not in b: continue
        pc = float(r[4]); bc = b[t][3]
        d = abs(pc-bc)/bc*100
        if d > 0.05:
            bad.append((t, r, b[t], d))
    print(sym, iv, "bars over 0.05%:", len(bad))
    for t,r,bb,d in bad[:5]:
        print("  ts",t,"pionex o/h/l/c",r[1],r[2],r[3],r[4],"| binance",bb,"diff",round(d,4))
