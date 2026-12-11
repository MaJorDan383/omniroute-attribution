import json, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vision_lab import research

rows = research.load()
print("rows", len(rows))


def monthly(row):
    d = row.get("days") or 0
    npct = row.get("net_pct")
    if not d or npct is None:
        return None
    growth = 1.0 + npct / 100.0
    if growth <= 0:
        return -100.0
    return (growth ** (30.44 / d) - 1.0) * 100.0


def m(row):
    return ((row.get("scalp") or {}).get("metrics") or {})


def scalp_ok(row):
    return bool(((row.get("scalp") or {}).get("verdict") or {}).get("scalp"))


good = [r for r in rows if (r.get("net_pct") or -1) > 0 and (r.get("max_dd_pct") or 999) <= 30]
print("positive+dd<=30:", len(good))
pos_scalp = [r for r in good if scalp_ok(r)]
print("...of which scalp-graded:", len(pos_scalp))
for r in sorted(pos_scalp, key=lambda x: m(x).get("net_per_trade_usd") or -9e9, reverse=True)[:8]:
    mm = m(r)
    print("  %-16s %-4s tpd %.2f tr %d net$%.2f/trade $%.1f/day net %.1f%% dd %.1f%% mo %.1f%% folds %d/%d" % (
        r["family"], r["timeframe"], mm.get("trades_per_day") or 0, r.get("trades"),
        mm.get("net_per_trade_usd") or 0, mm.get("net_per_day_usd") or 0,
        r.get("net_pct") or 0, r.get("max_dd_pct") or 0, monthly(r) or 0,
        r.get("folds_positive") or 0, r.get("folds_total") or 0))

print()
best = sorted(good, key=lambda x: monthly(x) or -999, reverse=True)[:10]
for r in best:
    mm = m(r)
    print("  BEST %-16s %-4s mo %6.1f%% net %7.1f%% dd %5.1f%% tr %4d tpd %.2f $/trade %.2f folds %d/%d scalp %s" % (
        r["family"], r["timeframe"], monthly(r) or 0, r.get("net_pct") or 0,
        r.get("max_dd_pct") or 0, r.get("trades") or 0, mm.get("trades_per_day") or 0,
        mm.get("net_per_trade_usd") or 0, r.get("folds_positive") or 0,
        r.get("folds_total") or 0, scalp_ok(r)))

bar = [r for r in rows if (monthly(r) or -999) >= 50 and (r.get("max_dd_pct") or 999) <= 30]
print()
print("rows at >=50%/month and DD<=30:", len(bar))
for r in bar[:6]:
    print("  %-16s %-4s mo %.0f%% dd %.1f%% scalp %s" % (r["family"], r["timeframe"],
                                                          monthly(r), r["max_dd_pct"], scalp_ok(r)))

last = [r for r in rows if "2026-12" in str(r.get("ts"))]
print("rows recorded this month:", len(last), "families:", len({r["family"] for r in last}))
