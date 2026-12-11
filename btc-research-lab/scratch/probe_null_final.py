"""Calibrate the EXACT fix: z = edge / sqrt(se_rule^2 + (sd(per_rep)/sqrt(reps))^2)

The shipped bar divides by sd(per_rep)/sqrt(reps) alone -- the Monte Carlo error
of the control's mean -- and never charges the rule book its own sampling error.
With 654-11,683 trades that denominator is ~3x too small, so z is ~3x too big.
"""
import sys, random, statistics, math
sys.path.insert(0, ".")
from vision_lab import research, alpha, wf

bars, _ = research._bars("15", 400)
atr = alpha._atr(bars, 14)
RNG = random.Random(0)


def honest_r(j, hold, d, stop_atr):
    entry = bars[j + 1]["o"]; risk = stop_atr * atr[j + 1]
    if risk <= 0 or entry <= 0:
        return None
    stop = entry - d * risk
    for k in range(j + 1, min(j + 1 + hold, len(bars))):
        b = bars[k]
        if (d > 0 and b["l"] <= stop) or (d < 0 and b["h"] >= stop):
            return d * (stop - entry) / risk
    return d * (bars[min(j + hold, len(bars) - 1)]["c"] - entry) / risk


def build(seed, n):
    rnd = random.Random(seed); out = []
    while len(out) < n:
        i = rnd.randrange(5, len(bars) - 40)
        hold, d = rnd.randrange(4, 20), (1 if rnd.random() > 0.5 else -1)
        r = honest_r(i, hold, d, 8.0)
        if r is None:
            continue
        out.append({"entry_i": i, "entry_t": bars[i]["t"], "bars": hold, "dir": d,
                    "entry_px": bars[i]["o"], "r": r, "fee": 3.0, "funding": 0.0,
                    "risk_usd": 100.0})
    return out


for n_trades in (120, 654):
    for reps in (8, 12):
        now_f = fix_f = tot = 0
        for s in range(40):
            book = build(4200 + s, n_trades)
            nl = wf.random_timing(bars, book, 8.0, reps=reps)
            if not nl or not nl.get("entry_gross_se"):
                continue
            tot += 1
            rs = [t["r"] for t in book]
            se_rule = statistics.stdev(rs) / math.sqrt(len(rs))
            now_f += abs(nl["edge_t"] or 0) >= 2
            fix_f += abs(nl["edge_r"] / math.hypot(se_rule, nl["entry_gross_se"])) >= 2
        print("n=%4d reps=%2d  shipped bar fires %5.1f%%   corrected bar fires %4.1f%%   (5%% is right)"
              % (n_trades, reps, 100.0*now_f/tot, 100.0*fix_f/tot))
