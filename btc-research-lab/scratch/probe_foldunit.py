"""Do the rows with no net fold data carry a fold count graded on GROSS?

folds_positive is the leaderboard's PRIMARY sort key. wf.folds_positive_count
grades on mean_r_net. But 176 rows on the live registry have folds that carry no
sum_r_net at all, so their stored folds_positive was necessarily counted on the
gross mean_r. That means one ranked column holds two different units.

Test: for those rows, is folds_positive exactly the count of folds whose GROSS
mean_r > 0? And how many of them are graded positive on gross while their own
per-trade expectancy cannot be shown to survive costs?
"""
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402

rows = [r for r in research.load() if r.get("trades") and r.get("folds_total")]
nonet = [r for r in rows if r.get("folds") and
         not any(f.get("sum_r_net") is not None for f in r["folds"])]
print("rows with folds and no net fold data: %d of %d" % (len(nonet), len(rows)))

match_gross = match_net = neither = 0
for r in nonet:
    folds = [f for f in r["folds"] if (f.get("trades") or 0)]
    gross_pos = sum(1 for f in folds if (f.get("mean_r") or 0) > 0)
    net_pos = sum(1 for f in folds if (f.get("mean_r_net") or 0) > 0)
    fp = r.get("folds_positive") or 0
    if fp == gross_pos:
        match_gross += 1
    elif fp == net_pos:
        match_net += 1
    else:
        neither += 1
print("  stored folds_positive == count of GROSS-positive folds: %d" % match_gross)
print("  stored folds_positive == count of NET-positive folds:   %d" % match_net)
print("  matches neither:                                       %d" % neither)

print("\n  of these, still sitting in the leaderboard's TOP 40:")
lb = research.leaderboard(rows)
nonet_ids = {id(r) for r in nonet}
top40 = [(i, r) for i, r in enumerate(lb[:40]) if id(r) in nonet_ids]
for i, r in top40:
    print("    #%-3d %-16s %-4s folds %d/%d gross %+0.3f  (no net data)"
          % (i + 1, r["family"], str(r["timeframe"]), r.get("folds_positive") or 0,
             r.get("folds_total") or 0, r.get("avg_r") or 0))
print("  count in top 40: %d" % len(top40))

# how big is the gross->net cut on the rows that DO carry both, as a scale
have = [r for r in rows if r.get("folds") and any(f.get("sum_r_net") is not None for f in r["folds"])]
deltas = []
for r in have:
    folds = [f for f in r["folds"] if (f.get("trades") or 0)
             and f.get("sum_r_net") is not None]
    if not folds:
        continue
    tot = sum(f["trades"] for f in folds)
    g = sum((f.get("sum_r") or 0) for f in folds) / tot
    n = sum(f["sum_r_net"] for f in folds) / tot
    deltas.append(g - n)
deltas.sort()
print("\n  cost drag (gross R - net R per trade) where both exist: "
      "median %.4f  p90 %.4f  min %.4f" % (deltas[len(deltas) // 2], deltas[int(0.9 * len(deltas))], deltas[0]))
print("  rows where costs flip the sign of the fold total: %d"
      % sum(1 for r in have
            if (r.get("avg_r") or 0) > 0 and sum(
                f.get("sum_r_net") or 0 for f in r.get("folds") or []) < 0))
