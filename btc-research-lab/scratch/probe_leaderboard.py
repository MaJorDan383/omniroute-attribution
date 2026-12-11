"""Does the leaderboard rank on the number the venue already took a cut of?

research.leaderboard sorts by (folds_positive, avg_r). folds_positive is net
(wf.folds_positive_count reads mean_r_net) but avg_r is the GROSS price-move
multiple. So ties on folds are broken by a gross number, and the tool's brief
prints that ordering as the shortlist.

Measure: how many order-inversions vs ranking on net R, and does the top 8 change.
Read-only.
"""
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402


def net_mean_r(r):
    folds = r.get("folds") or []
    tot = sum((f.get("trades") or 0) for f in folds)
    if not tot:
        return None
    s = 0.0
    for f in folds:
        s += f["sum_r_net"] if f.get("sum_r_net") is not None else \
            (f.get("mean_r") or 0.0) * (f.get("trades") or 0)
    return s / tot


rows = [r for r in research.load() if r.get("trades") and r.get("folds_total")]
for r in rows:
    r["_net"] = net_mean_r(r)

cur = research.leaderboard(rows)
alt = sorted(rows, key=lambda r: (r.get("folds_positive", 0),
                                  r.get("_net") if r["_net"] is not None else -1e9),
             reverse=True)

print("rows compared:", len(rows))
print("\nTOP 8 TODAY (gross avg_r tie-break)          TOP 8 ON NET R")
for i in range(8):
    a, b = cur[i], alt[i]
    print(" %d %-15s %-4s folds %d/%d gross %+6.3f net %+6.3f | %-15s %-4s folds %d/%d net %+6.3f"
          % (i + 1, a["family"], str(a["timeframe"]), a.get("folds_positive") or 0,
             a.get("folds_total") or 0, a.get("avg_r") or 0, a["_net"] or 0,
             b["family"], str(b["timeframe"]), b.get("folds_positive") or 0,
             b.get("folds_total") or 0, b["_net"] or 0))

# How often does the gross tie-break put a net-negative row above a net-positive one
# at the same fold count?
bad, checked = [], 0
by_folds = {}
for r in rows:
    if r["_net"] is None:
        continue
    by_folds.setdefault(r.get("folds_positive") or 0, []).append(r)
for k, group in by_folds.items():
    for a in group:
        for b in group:
            if (a.get("avg_r") or 0) > (b.get("avg_r") or 0) and a["_net"] < b["_net"]:
                checked += 1
                bad.append((a["family"], str(a["timeframe"]), a.get("avg_r"), a["_net"],
                            b["family"], str(b["timeframe"]), b.get("avg_r"), b["_net"]))
print("\nsame-fold pairs the gross tie-break orders backwards: %d" % len(bad))
for x in bad[:6]:
    print("   %-14s %-4s gross %+0.3f net %+0.3f  ranked above  %-14s %-4s gross %+0.3f net %+0.3f"
          % x)

# worst offender: a net-losing config sitting above a net-winning one at the top
first_neg = next((i for i, r in enumerate(cur) if (r["_net"] or 0) < 0), None)
print("\nfirst net-losing row in today's order: position %s" % (first_neg + 1 if first_neg is not None else "none"))
