"""Every cached series: what does its seam to the venue window actually look like?"""
import statistics
from vision_lab import venue, data as dm

print(f"{'sym':8s} {'iv':3s} {'rows':>7s} {'tail':>5s} {'overlap':>7s} {'seam_gap_bars':>13s} {'step%':>9s} {'atr%':>8s} {'step/stop':>9s}")
for sym in ("BTCUSDT","ETHUSDT","SOLUSDT"):
    for iv in ("1m","5m","15m","30m","1h","2h","4h","1d","1w"):
        p = venue.cache_path(sym, iv)
        if not p.exists(): continue
        bars = dm.load_csv(p)
        tail = venue.pionex_tail(sym, iv)
        if not tail: 
            print(f"{sym:8s} {iv:3s} {len(bars):7d} {0:5d}      -- no venue interval --")
            continue
        v0 = int(tail[0][0]); step = venue.step_ms(iv)
        head = [b for b in bars if b["t"] < v0]
        by = {b["t"]: b["c"] for b in bars}
        common = [r for r in tail if int(r[0]) in by]
        gap = ((v0 - head[-1]["t"]) / step - 1) if head else None
        step_pct = (float(tail[0][1]) - head[-1]["c"]) / head[-1]["c"] * 100 if head else 0.0
        trs = [max(b.get("h",0)-b.get("l",0), 0) for b in bars[-500:]]
        atr = statistics.mean([max(bars[i]["h"]-bars[i]["l"],abs(bars[i]["h"]-bars[i-1]["c"]),abs(bars[i]["l"]-bars[i-1]["c"]))/bars[i-1]["c"]*100 for i in range(len(bars)-500,len(bars))])
        print(f"{sym:8s} {iv:3s} {len(bars):7d} {len(tail):5d} {len(common):7d} {str(gap):>13s} "
              f"{step_pct:+9.4f} {atr:8.4f} {step_pct/(2*atr):+9.3f}")
