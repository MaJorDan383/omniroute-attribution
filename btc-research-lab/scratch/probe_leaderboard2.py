"""Leaderboard ordering: gross tie-break vs net tie-break, measured properly.

research.leaderboard sorts by (folds_positive, avg_r). folds_positive is counted
on NET folds; avg_r is the GROSS price-move multiple, and on this registry gross
and net agree in sign for only some rows. Consequence: a shortlist ordered by a
number the venue already taxed, where a config that keeps money can sit under one
that does not.

Rows with no net data are excluded from the comparison, not treated as zero.
"""
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402


def net_mean_r(r):
    folds = [f for f in (r.get("folds") or []) if (f.get("trades") or 0)]
    tot = sum(f["trades"] for f in folds)
    if not tot or not any(f.get("sum_r_net") is not None for f in folds):
        return None
    s = 0.0
    for f in folds:
        s += f["sum_r_net"] if f.get("sum_r_net") is not None else \
            (f.get("mean_r") or 0.0) * f["trades"]
    return s / tot


rows = [r for r in research.load() if r.get("trades") and r.get("folds_total")]
for r in rows:
    r["_net"] = net_mean_r(r)
have = [r for r in rows if r["_net"] is not None]
print("rows: %d, with net fold data: %d" % (len(rows), len(have)))

cur = research.leaderboard(rows)
alt = sorted(rows, key=lambda r: (r.get("folds_positive", 0),
                                  r["_net"] if r["_net"] is not None else -9e9), reverse=True)

print("\nTOP 8 today (gross tie-break)                TOP 8 on net")
for i in range(8):
    a, b = cur[i], alt[i]
    f = lambda x: "%+6.3f" % x["_net"] if x["_net"] is not None else "   n/a"
    print(" %d %-15s %-4s %d/%d gross %+6.3f net %s | %-15s %-4s %d/%d net %s"
          % (i + 1, a["family"], str(a["timeframe"]), a.get("folds_positive") or 0,
             a.get("folds_total") or 0, a.get("avg_r") or 0, f(a),
             b["family"], str(b["timeframe"]), b.get("folds_positive") or 0,
             b.get("folds_total") or 0, f(b)))

# inversions at EQUAL fold count, among rows that have net data
by = {}
for r in have:
    by.setdefault(r.get("folds_positive") or 0, []).append(r)
inv = []
for k, g in by.items():
    for a in g:
        for b in g:
            if (a.get("avg_r") or 0) > (b.get("avg_r") or 0) and a["_net"] < b["_net"]:
                inv.append((a, b))
print("\nat equal fold count, pairs the gross tie-break orders backwards: %d" % len(inv))
# the damaging subset: a net-loser ranked above a net-winner
dmg = [(a, b) for a, b in inv if a["_net"] <= 0 < b["_net"]]
print("of those, a NET-LOSING config ranked above a NET-WINNING one: %d" % len(dmg))
seen = set()
for a, b in sorted(dmg, key=lambda x: -x[1]["_net"])[:6]:
    k = (a["family"], str(a["timeframe"]), b["family"], str(b["timeframe"]))
    if k in seen:
        continue
    seen.add(k)
    print("   %-14s %-4s gross %+0.3f net %+0.3f  ABOVE  %-14s %-4s gross %+0.3f net %+0.3f"
          % (a["family"], str(a["timeframe"]), a.get("avg_r") or 0, a["_net"],
             b["family"], str(b["timeframe"]), b.get("avg_r") or 0, b["_net"]))
