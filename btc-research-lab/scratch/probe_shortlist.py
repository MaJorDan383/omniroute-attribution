"""What the owner's shortlist actually shows today.

btc_research_brief prints research.leaderboard()[:8] as 'leaderboard ranked by
fold consistency'. Two questions:
  1. how many of those 8 are the SAME rule/timeframe cell repeated?
  2. how many are ranked on a fold column counted before costs?
"""
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402

rows = [r for r in research.load() if r.get("trades") and r.get("folds_total")]
lb = research.leaderboard(rows)
print("total rows on registry with folds:", len(rows))
print("\ntop 8 as the brief prints them:")
seen = {}
for i, r in enumerate(lb[:8]):
    cell = (r["family"], str(r["timeframe"]))
    seen[cell] = seen.get(cell, 0) + 1
    folds = r.get("folds") or []
    unit = "net" if any(f.get("sum_r_net") is not None for f in folds) else "GROSS-only"
    print("  %d. %-15s %-4s stop %-4s trades %5d folds %d/%d avg_r %+0.3f  folds counted on %s"
          % (i + 1, r["family"], str(r["timeframe"]), r.get("stop_atr"),
             r.get("trades") or 0, r.get("folds_positive") or 0, r.get("folds_total") or 0,
             r.get("avg_r") or 0, unit))
print("\ndistinct rule/timeframe cells in the top 8: %d" % len(seen))
for c, n in sorted(seen.items(), key=lambda kv: -kv[1]):
    print("   %-15s %-4s appears %d times" % (c[0], c[1], n))

# the whole top 40
print("\ntop 40: distinct cells %d, rows repeated %d"
      % (len({(r["family"], str(r["timeframe"])) for r in lb[:40]}), 40 -
         len({(r["family"], str(r["timeframe"])) for r in lb[:40]})))

# how many top-40 rows are the live rule's own cell
live = ("ha_trend", "120")
print("rows in top 40 belonging to the live rule's cell (ha_trend 2h): %d"
      % sum(1 for r in lb[:40] if (r["family"], str(r["timeframe"])) == live))
