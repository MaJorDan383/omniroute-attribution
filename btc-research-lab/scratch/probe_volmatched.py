"""Does the random-timing control survive being matched on volatility regime?

The control draws every replacement entry uniformly over the tape. But a rule
may enter almost only in quiet bars; then 'beats random' is a statement about
which volatility it traded, not about timing inside that volatility.
"""
import sys, random, statistics
sys.path.insert(0, ".")
from vision_lab import research, families, alpha, wf

BUCKETS = 10


def bucketizer(bars, atr):
    v = [atr[i] / bars[i]["c"] for i in range(len(bars)) if atr[i] and bars[i]["c"]]
    v.sort()
    cuts = [v[int(len(v) * k / BUCKETS)] for k in range(1, BUCKETS)]

    def b(i):
        x = atr[i] / bars[i]["c"]
        for k, c in enumerate(cuts):
            if x <= c:
                return k
        return BUCKETS - 1
    return b


def r_of(bars, atr, j, hold, d, stop_atr):
    entry = bars[j + 1]["o"]
    risk = stop_atr * atr[j + 1]
    if risk <= 0 or entry <= 0:
        return None
    stop = entry - d * risk
    for k in range(j + 1, min(j + 1 + hold, len(bars))):
        bb = bars[k]
        if (d > 0 and bb["l"] <= stop) or (d < 0 and bb["h"] >= stop):
            return d * (stop - entry) / risk
    return d * (bars[min(j + hold, len(bars) - 1)]["c"] - entry) / risk


def control(bars, tl, atr, stop_atr, matched, reps=8, seed=1729):
    bkt = bucketizer(bars, atr)
    if matched:
        pool = {}
        for i in range(len(bars) - 2):
            if atr[i]:
                pool.setdefault(bkt(i), []).append(i)
    rnd = random.Random(seed)
    per_rep, draws = [], []
    for _ in range(reps):
        rs = []
        for t in tl:
            hold = max(1, int(t["bars"])); d = 1 if t["dir"] > 0 else -1
            if matched:
                cand = pool.get(bkt(t["entry_i"])) or list(range(len(bars) - hold - 2))
                j = rnd.choice(cand)
                j = min(j, len(bars) - hold - 3)
            else:
                j = rnd.randrange(0, max(1, len(bars) - hold - 2))
            r = r_of(bars, atr, j, hold, d, stop_atr)
            if r is not None:
                rs.append(r)
        if rs:
            per_rep.append(sum(rs) / len(rs)); draws.extend(rs)
    mean = sum(draws) / len(draws)
    sd = statistics.stdev(per_rep) if len(per_rep) > 1 else 0.0
    se = sd / len(per_rep) ** 0.5
    return mean, se


CELLS = [("ha_trend", {"n": 3}, 8.0), ("psar", {}, 8.0), ("liquidity_sweep", {}, 8.0),
         ("vwap_reclaim", {}, 8.0), ("fib_retrace", {}, 8.0), ("rsi_confirm", {}, 8.0),
         ("grid_fade", {}, 8.0)]
bars, _ = research._bars("15", 400)
atr = alpha._atr(bars, 14)
print("%-16s %7s %9s %9s %9s %9s" % ("rule", "trades", "rule_gross", "rand_unif", "rand_vol", "diff"))
for fam, params, stop in CELLS:
    try:
        sim = families.run(bars, fam, params=params, stop_atr=stop)
    except Exception as e:
        print(fam, "ERR", e); continue
    tl = sim["trade_list"]
    if len(tl) < 40:
        print(fam, "thin", len(tl)); continue
    real = statistics.mean(t["r"] for t in tl)
    u_m, u_se = control(bars, tl, atr, stop, False)
    m_m, m_se = control(bars, tl, atr, stop, True)
    print("%-16s %7d %+9.4f %+9.4f %+9.4f %+9.4f  (unif t=%5.2f vol t=%5.2f)"
          % (fam, len(tl), real, u_m, m_m, u_m - m_m,
             (real - u_m) / u_se if u_se else 0, (real - m_m) / m_se if m_se else 0))
