"""Prototype: a random-timing null for a family's own trades (same stop, same hold)."""
import random
import sys

sys.path.insert(0, ".")
from vision_lab import alpha, families, research  # noqa: E402


def null_timing(bars, trades, stop_atr, atr_len=14, reps=5, seed=17):
    atr = alpha._atr(bars, atr_len)
    N = len(bars)
    rnd = random.Random(seed)
    holds = [max(1, int(t["bars"])) for t in trades]
    dirs = [int(t["dir"]) for t in trades]
    out = []
    for _rep in range(reps):
        rs = []
        for h, d in zip(holds, dirs):
            j = rnd.randrange(0, N - h - 2)
            e = bars[j + 1]["o"]
            risk = stop_atr * atr[j + 1]
            if risk <= 0:
                continue
            stop = e - d * risk
            r = None
            for k in range(j + 1, min(j + 1 + h, N)):
                b = bars[k]
                if (d > 0 and b["l"] <= stop) or (d < 0 and b["h"] >= stop):
                    r = d * (stop - e) / risk
                    break
            if r is None:
                r = d * (bars[min(j + h, N - 1)]["c"] - e) / risk
            rs.append(r)
        out.append(rs)
    flat = [x for rep in out for x in rep]
    return {"n": len(flat), "mean_gross_r": sum(flat) / len(flat),
            "win": 100.0 * sum(1 for x in flat if x > 0) / len(flat)}


for fam, tf, days, params, stop in (
        ("psar", "15", 300, None, 8.0),
        ("ha_trend", "15", 300, {"n": 3}, 2.0),
        ("liquidity_sweep", "15", 300, None, 2.0),
):
    bars, _ = research._bars(tf, days)
    st = families.run(bars, fam, params=params, stop_atr=stop)
    trades = st["trade_list"]
    from vision_lab import wf
    real_gross = sum(t["r"] for t in trades) / len(trades)
    real_net = sum(wf.net_r(t) for t in trades) / len(trades)
    cost_r = sum(wf.trade_cost_r(t) or 0 for t in trades) / len(trades)
    nl = null_timing(bars, trades, stop)
    print("%s %s trades=%d  real gross %.4fR  net %.4fR  toll %.4fR | "
          "random gross %.4fR (win %.1f%%)  net %.4fR"
          % (fam, tf, len(trades), real_gross, real_net, cost_r,
             nl["mean_gross_r"], nl["win"], nl["mean_gross_r"] - cost_r))
