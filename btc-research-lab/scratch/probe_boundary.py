from vision_lab import venue, data as dm
for sym in ("BTCUSDT","ETHUSDT","SOLUSDT"):
    for iv in ("1m","5m","15m","30m","1h","4h","1d"):
        p = venue.cache_path(sym, iv)
        if not p.exists(): continue
        bars = dm.load_csv(p)
        tail = venue.pionex_tail(sym, iv)
        if not tail: continue
        v0 = int(tail[0][0])
        head = [b for b in bars if b["t"] < v0]
        if not head: 
            print(sym,iv,"no head"); continue
        last = head[-1]
        vopen = float(tail[0][1])
        step_pct = (vopen - last["c"]) / last["c"] * 100
        hole_min = (v0 - last["t"]) / 60000 - (venue.step_ms(iv)/60000)
        # typical ATR14 in pct of price
        trs=[]
        for i in range(1,len(bars)):
            h,l,pc = bars[i]["h"],bars[i]["l"],bars[i-1]["c"]
            trs.append(max(h-l,abs(h-pc),abs(l-pc))/pc*100)
        atr = sum(trs[-500:])/500
        print(f"{sym:8s} {iv:3s} hole={hole_min:8.1f}min step={step_pct:+9.5f}% atr%={atr:8.5f} step_in_R={step_pct/(2*atr):+7.4f}  (2xATR stop)")
