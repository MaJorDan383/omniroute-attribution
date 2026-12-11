import statistics, json
from vision_lab import venue, data as dm

for sym in ("BTCUSDT","ETHUSDT","SOLUSDT"):
    for iv in ("5m","15m","30m","1h","4h","1d"):
        path = venue.cache_path(sym, iv)
        if not path.exists(): continue
        base = dm.load_csv(path)
        tail = venue.pionex_tail(sym, iv)
        if not tail: 
            print(sym,iv,"no tail"); continue
        step = venue.step_ms(iv)
        ven = [{"t":int(r[0]),"c":float(r[4])} for r in tail]
        by = {b["t"]: b["c"] for b in base}
        common = [(v["c"], by[v["t"]]) for v in ven if v["t"] in by]
        diffs = sorted(abs(a-b)/b*100 for a,b in common if b)
        # timestamps in venue window missing from base
        missing = [v["t"] for v in ven if v["t"] not in by]
        # base bars inside venue window but at timestamps venue doesn't have
        lo, hi = ven[0]["t"], ven[-1]["t"]
        extra = [t for t in by if lo <= t <= hi and t not in {v["t"] for v in ven}]
        med = statistics.median(diffs) if diffs else None
        p95 = diffs[int(.95*(len(diffs)-1))] if diffs else None
        mx = diffs[-1] if diffs else None
        print(f"{sym:8s} {iv:3s} bars={len(base):5d} overlap={len(common):4d} missing={len(missing):3d} extra={len(extra):3d} med={med} p95={p95} max={mx}")
