from vision_lab import venue, data as dm
for sym in ("BTCUSDT","SOLUSDT"):
    for iv in ("5m","15m","1h"):
        p = venue.cache_path(sym, iv); base = dm.load_csv(p)
        step = venue.step_ms(iv)
        tail_n = 900
        recent = base[-tail_n:]
        gaps = []
        for i in range(1, len(recent)):
            d = recent[i]["t"] - recent[i-1]["t"]
            if d != step:
                gaps.append((recent[i-1]["t"], d // step - 1))
        print(f"{sym} {iv}: last {len(recent)} bars, gaps={len(gaps)} missing_bars={sum(g[1] for g in gaps)}")
        for g in gaps[:6]:
            print("   at", g[0], "missing", g[1])
