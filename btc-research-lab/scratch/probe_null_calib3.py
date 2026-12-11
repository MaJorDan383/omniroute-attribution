"""Cost of calibration: which (reps, threshold) gives a 5% false-positive rate
on genuinely random books without paying for 32 draws on every cell?"""
import sys, random, statistics, math, time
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


books = {n: [build(9000 + s, n) for s in range(80)] for n in (120, 654, 3000)}
for reps, thr in ((8, 2.37), (8, 2.0), (16, 2.13), (24, 2.07), (32, 2.04)):
    row = []
    for n, bs in books.items():
        hit = tot = 0
        for b in bs:
            nl = wf.random_timing(bars, b, 8.0, reps=reps)
            if not nl or not nl.get("entry_gross_sd"):
                continue
            tot += 1
            hit += abs(nl["edge_r"] / nl["entry_gross_sd"]) >= thr
        row.append(100.0 * hit / tot)
    print("reps=%2d thr=%.2f  false-positive %% by book size: %s"
          % (reps, thr, "  ".join("%4d: %4.1f%%" % (n, v) for n, v in zip(books, row))))

big = books[3000][0]
for reps in (8, 16, 32):
    t0 = time.perf_counter(); wf.random_timing(bars, big, 8.0, reps=reps)
    print("  3000-trade book, reps=%2d: %.2fs" % (reps, time.perf_counter() - t0))
