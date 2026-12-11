"""What changes if the shortlist is ranked in ONE unit?

Today research.leaderboard sorts by (folds_positive, avg_r). Measured on the live
registry:
  * avg_r is always the GROSS price-move multiple;
  * folds_positive is net on rows whose folds carry sum_r_net, and gross on the
    176 legacy rows where they do not.
So both sort keys mix units, and the row the search anchors on (ha_trend 120
stop 3, 6/6) is one whose 6/6 was counted before costs.

This prints the ordering under a single consistent unit: net R per trade derived
from the row's own folds, with gross-only rows demoted and flagged.
"""
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402


def net_stats(r):
    folds = [f for f in (r.get("folds") or []) if (f.get("trades") or 0)]
    if not folds or not any(f.get("sum_r_net") is not None for f in folds):
        return None
    tot = sum(f["trades"] for f in folds)
    s = sum(f["sum_r_net"] if f.get("sum_r_net") is not None
            else (f.get("mean_r") or 0.0) * f["trades"] for f in folds)
    pos = sum(1 for f in folds
              if (f["sum_r_net"] / f["trades"] if f.get("sum_r_net") is not None
                  else (f.get("mean_r") or 0.0)) > 0)
    return {"net_r": s / tot, "positive": pos, "total": len(folds)}


rows = research.load()
for r in rows:
    r["_n"] = net_stats(r)

today = research.leaderboard(rows)
net = sorted(rows, key=lambda r: (1 if r["_n"] else 0,
                                  (r["_n"]["positive"] if r["_n"] else -1),
                                  (r["_n"]["net_r"] if r["_n"] else -9e9)),
             reverse=True)

print("registry rows: %d | graded on net folds: %d | gross-only: %d"
      % (len(rows), sum(1 for r in rows if r["_n"]), sum(1 for r in rows if not r["_n"])))

print("\nTOP 6 today (mixed units)                     TOP 6 in one unit (net R/trade)")
for i in range(6):
    a, b = today[i], net[i]
    an = a["_n"]
    bn = b["_n"]
    af = "%+.3f net" % an["net_r"] if an else "GROSS-only"
    bf = "%+.3f net" % bn["net_r"] if bn else "GROSS-only"
    print(" %d %-15s %-4s %d/%d %-14s | %-15s %-4s %d/%d %-14s"
          % (i + 1, a["family"], str(a["timeframe"]), a.get("folds_positive") or 0,
             a.get("folds_total") or 0, af,
             b["family"], str(b["timeframe"]),
             bn["positive"] if bn else 0, bn["total"] if bn else 0, bf))

# the specific row the queue anchors on
anchor = today[0]
print("\nrow today's shortlist puts first: %s %s stop %s" %
      (anchor["family"], anchor["timeframe"], anchor.get("stop_atr")))
print("   stored 6/6 was counted on: %s"
      % ("NET folds" if anchor["_n"] else "GROSS folds (no net data on the row)"))
if anchor["_n"]:
    print("   its net per-trade R: %+.4f over %d folds, %d/%d positive"
          % (anchor["_n"]["net_r"], anchor["_n"]["total"],
             anchor["_n"]["positive"], anchor["_n"]["total"]))
print("   under a single-unit ranking it would sit at position: %d"
      % (net.index(anchor) + 1))

# how many rows change fold count when recounted on net
changed = [r for r in rows if r["_n"] and
           (r.get("folds_positive") or 0) != r["_n"]["positive"]]
print("\nrows whose fold count changes when recounted on NET rather than GROSS: %d"
      % len(changed))
for r in changed[:6]:
    print("   %-15s %-4s stored %d/%d -> net %d/%d"
          % (r["family"], str(r["timeframe"]), r.get("folds_positive") or 0,
             r.get("folds_total") or 0, r["_n"]["positive"], r["_n"]["total"]))

# what the top row's own trades made, in dollars, from its scalp block
m = ((anchor.get("scalp") or {}).get("metrics")) or {}
if m.get("net_per_trade_usd") is not None:
    print("\nthat top row's own recorded money: %+.3f USD per trade over %d trades"
          % (m["net_per_trade_usd"], m.get("trades") or 0))
