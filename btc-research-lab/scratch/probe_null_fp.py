"""How often does the random-timing control call a RANDOM book informative?

The control compares the rule's mean R against a control mean averaged over
reps x n draws, then divides the difference by the Monte Carlo error of that
control mean alone. The rule book's own dispersion is left out of the
denominator, so with a few hundred trades almost any difference clears the
2-sigma bar. Test: build books whose entries are drawn at random (no
information at all, so the true edge is exactly zero) and count how often the
current code reports "informative".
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


def build(seed, n=654):
    rnd = random.Random(seed); out = []
    for _ in range(n):
        i = rnd.randrange(5, len(bars) - 40)
        hold, d = rnd.randrange(4, 20), (1 if rnd.random() > 0.5 else -1)
        r = honest_r(i, hold, d, 8.0)
        if r is None:
            continue
        out.append({"entry_i": i, "entry_t": bars[i]["t"], "bars": hold, "dir": d,
                    "entry_px": bars[i]["o"], "r": r, "fee": 3.0, "funding": 0.0,
                    "risk_usd": 100.0})
    return out


def honest_se(book, nl):
    rs = [t["r"] for t in book]
    se_r = statistics.stdev(rs) / math.sqrt(len(rs))
    return nl["edge_r"] / math.hypot(se_r, nl["entry_gross_se"])


fp_cur = fp_fix = 0
ts_cur, ts_fix = [], []
for s in range(40):
    book = build(1000 + s)
    nl = wf.random_timing(bars, book, 8.0)
    if not nl:
        continue
    if nl["reading"] in ("clears the toll", "informative but under the toll"):
        fp_cur += 1
    ht = honest_se(book, nl)
    if abs(ht) >= wf.NULL_MIN_T:
        fp_fix += 1
    ts_cur.append(nl["edge_t"]); ts_fix.append(ht)

n = len(ts_cur)
print("random books tested: %d (true edge = 0)" % n)
print("current code calls 'informative': %d/%d = %.0f%%" % (fp_cur, n, 100*fp_cur/n))
print("honest error bar crosses 2 sigma:   %d/%d = %.0f%%" % (fp_fix, n, 100*fp_fix/n))
print("reported |t| median %.2f max %.2f" % (statistics.median(map(abs,ts_cur)), max(map(abs,ts_cur))))
print("honest   |t| median %.2f max %.2f" % (statistics.median(map(abs,ts_fix)), max(map(abs,ts_fix))))
