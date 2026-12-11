"""How many rows claim a clean fold sweep on a count that was never checked
against costs, and where do they sit in the shortlist the owner reads?
"""
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402

rows = research.load()
graded_net = [r for r in rows if (r.get("folds") or [])
              and any(f.get("sum_r_net") is not None for f in r["folds"])]
gross_only = [r for r in rows if (r.get("folds") or [])
              and not any(f.get("sum_r_net") is not None for f in r["folds"])
              and r.get("trades")]

print("rows with fold detail: %d" % (len(graded_net) + len(gross_only)))
print("  fold count graded NET (post-costs):  %d" % len(graded_net))
print("  fold count graded GROSS (pre-costs): %d" % len(gross_only))

clean_net = [r for r in graded_net if (r.get("folds_positive") or 0) == (r.get("folds_total") or 0)]
clean_gross = [r for r in gross_only if (r.get("folds_positive") or 0) == (r.get("folds_total") or 0)]
print("\nrows claiming ALL folds positive:")
print("  on a post-cost count: %d" % len(clean_net))
print("  on a pre-cost count:  %d   <- these were never asked whether fees ate the edge" % len(clean_gross))

lb = research.leaderboard(rows)
top = lb[:8]
print("\nthe 8 rows the owner's brief prints, in order:")
for i, r in enumerate(top):
    net = any(f.get("sum_r_net") is not None for f in (r.get("folds") or []))
    m = ((r.get("scalp") or {}).get("metrics")) or {}
    print("  %d. %-15s %-4s stop %-4s %d/%d  folds graded %-5s  %s"
          % (i + 1, r["family"], str(r["timeframe"]), r.get("stop_atr"),
             r.get("folds_positive") or 0, r.get("folds_total") or 0,
             "net" if net else "GROSS",
             ("%+.3f USD/trade, %.2f/day, %s hold"
              % (m["net_per_trade_usd"], m.get("trades_per_day") or 0,
                 "%.0fmin" % m["median_hold_minutes"]))
             if m.get("net_per_trade_usd") is not None else "no scalp block"))

print("\nposition of the first PRE-COST-graded row in the shortlist: %d"
      % (next((i + 1 for i, r in enumerate(lb)
               if (r.get("folds") or [])
               and not any(f.get("sum_r_net") is not None for f in r["folds"])), 0)))

# the live rule, for reference
live = [r for r in rows if r.get("family") == "ha_trend" and str(r.get("timeframe")) == "120"
        and float(r.get("stop_atr") or 0) == 2.0]
print("\nrows matching the live rule (ha_trend 2h stop 2):")
for r in live:
    net = any(f.get("sum_r_net") is not None for f in (r.get("folds") or []))
    print("   ts %s  %d/%d  folds graded %s  avg_r %+.3f"
          % (r.get("ts"), r.get("folds_positive") or 0, r.get("folds_total") or 0,
             "net" if net else "GROSS", r.get("avg_r") or 0))
