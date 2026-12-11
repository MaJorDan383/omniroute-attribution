"""Is z=(rule - mean_random)/sd(random book) calibrated, and does more reps fix it?

Also: does it stay calibrated for a THIN book (120 trades), where the old bar was
catastrophically wrong because the MC error shrinks with reps while the book's own
spread does not.
"""
import sys, random, statistics, math
sys.path.insert(0, ".")
from vision_lab import research, alpha, wf

bars, _ = research._bars("15", 400)
atr = alpha._atr(bars, 14)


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


for n_trades in (120, 654, 3000):
    for reps in (8, 32):
        hits_now = hits_z = trials = 0
        for s in range(60):
            book = build(7000 + s, n_trades)
            nl = wf.random_timing(bars, book, 8.0, reps=reps)
            if not nl or not nl.get("entry_gross_sd"):
                continue
            trials += 1
            if abs(nl["edge_t"] or 0) >= 2:
                hits_now += 1
            if abs(nl["edge_r"] / nl["entry_gross_sd"]) >= 2:
                hits_z += 1
        print("n=%4d reps=%2d  old bar fires %4.1f%%   book-z fires %4.1f%%  (true 5%%)"
              % (n_trades, reps, 100.0*hits_now/trials, 100.0*hits_z/trials))
