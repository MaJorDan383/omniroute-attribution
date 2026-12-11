import statistics, urllib.parse, urllib.request, json
from vision_lab import venue

def binance_tail(sym, iv, limit=500):
    ivb = {"5m":"5m","15m":"15m","30m":"30m","1h":"1h","4h":"4h","1d":"1d"}[iv]
    url = "https://fapi.binance.com/fapi/v1/klines?" + urllib.parse.urlencode(
        {"symbol": sym, "interval": ivb, "limit": limit})
    req = urllib.request.Request(url, headers={"User-Agent":"probe/1.0"})
    rows = json.load(urllib.request.urlopen(req, timeout=30))
    step = venue.step_ms(iv)
    now = 1796251000000
    out = {}
    for r in rows:
        t = int(r[0])
        out[t] = float(r[4])
    return out

for sym in ("BTCUSDT","ETHUSDT","SOLUSDT"):
    for iv in ("5m","15m","1h","4h","1d"):
        tail = venue.pionex_tail(sym, iv)
        if not tail: continue
        bin_ = binance_tail(sym, iv, len(tail))
        common = [(float(r[4]), bin_[int(r[0])]) for r in tail if int(r[0]) in bin_]
        diffs = sorted(abs(a-b)/b*100 for a,b in common if b)
        if not diffs: print(sym,iv,"no overlap"); continue
        med = statistics.median(diffs)
        nz = sum(1 for d in diffs if d > 0)
        print(f"{sym:8s} {iv:3s} n={len(diffs):4d} med={med:.5f}% p95={diffs[int(.95*(len(diffs)-1))]:.5f}% max={diffs[-1]:.5f}% nonzero={nz}")
