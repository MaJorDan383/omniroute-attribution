"""Which error bar makes the random-timing control's 2-sigma bar calibrated?

Draw books whose entries are RANDOM BY CONSTRUCTION (true edge = 0) and count how
often each candidate bar declares "informative". A calibrated 2-sigma reading
should fire about 5% of the time (two-sided), not 12%.

Bars compared:
  now    edge / (sd of control book / sqrt(reps))     <- what ships today
  book   edge /  sd of the control book               <- benchmark is one book-sized draw
  both   edge / sqrt(sd_book^2 + se_rule^2)           <- rule's own noise added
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


hits = {"now": 0, "book": 0, "both": 0}
n_ok = 0
for s in range(120):
    book = build(5000 + s)
    nl = wf.random_timing(bars, book, 8.0)
    if not nl or not nl.get("entry_gross_sd"):
        continue
    n_ok += 1
    rs = [t["r"] for t in book]
    se_rule = statistics.stdev(rs) / math.sqrt(len(rs))
    sd_book = nl["entry_gross_sd"]
    if abs(nl["edge_t"] or 0) >= 2:
        hits["now"] += 1
    if abs(nl["edge_r"] / sd_book) >= 2:
        hits["book"] += 1
    if abs(nl["edge_r"] / math.hypot(sd_book, se_rule)) >= 2:
        hits["both"] += 1

print("genuinely random books: %d (true edge = 0; 5%% is correct)" % n_ok)
for k, v in hits.items():
    print("  %-5s fires on %3d/%d = %4.1f%%" % (k, v, n_ok, 100.0 * v / n_ok))
