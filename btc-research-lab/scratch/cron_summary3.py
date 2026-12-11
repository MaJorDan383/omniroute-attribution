import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vision_lab import research

rows = research.load()


def mm(r):
    return ((r.get("scalp") or {}).get("metrics") or {})


def mo(r):
    d = r.get("days") or 0
    n = r.get("net_pct")
    if not d or n is None:
        return None
    g = 1 + n / 100.0
    return -100.0 if g <= 0 else (g ** (30.44 / d) - 1) * 100


pos = [r for r in rows if (r.get("net_pct") or -1) > 0 and (r.get("max_dd_pct") or 999) <= 30
       and (mm(r).get("trades_per_day") or 0) > 0]
print("profitable rows with dd<=30:", len(pos))
pos.sort(key=lambda r: -(mm(r)["trades_per_day"]))
print("highest trade frequency among profitable rows:")
for r in pos[:8]:
    m = mm(r)
    print("  %-16s %-3s tpd %.2f hold %4.0fmin $/trade %+.3f net %+.0f%% dd %.1f%% mo %+.2f%%" % (
        r["family"], r["timeframe"], m["trades_per_day"], m.get("median_hold_minutes") or 0,
        m["net_per_trade_usd"], r["net_pct"], r["max_dd_pct"], mo(r) or 0))

fast = [r for r in rows if (mm(r).get("trades_per_day") or 0) >= 2.0]
print("\nrows trading >=2/day:", len(fast),
      "| profitable:", sum(1 for r in fast if (r.get("net_pct") or -1) > 0),
      "| positive $/trade:", sum(1 for r in fast if (mm(r).get("net_per_trade_usd") or -1) > 0))
best_fast = sorted(fast, key=lambda r: -(mm(r).get("net_per_trade_usd") or -9e9))[:5]
for r in best_fast:
    m = mm(r)
    print("  %-16s %-3s tpd %.1f $/trade %+.3f costs %.2f net %+.0f%%" % (
        r["family"], r["timeframe"], m["trades_per_day"], m["net_per_trade_usd"],
        m.get("cost_ratio") or 0, r["net_pct"]))

# where monthly return peaks once hold/trade cost are respected
print("\nmonthly return of all profitable full-tape rows, by frequency bucket:")
for lo, hi in ((0, 0.3), (0.3, 0.7), (0.7, 1.5), (1.5, 2.0), (2.0, 99)):
    b = [r for r in pos if lo <= mm(r)["trades_per_day"] < hi and (r.get("days") or 0) >= 1500]
    if b:
        top = max(b, key=lambda r: mo(r) or -999)
        print("  %.1f-%.1f/day: n=%-4d best %-14s %-3s %+.2f%%/mo dd %.1f%% $/trade %+.2f" % (
            lo, hi, len(b), top["family"], top["timeframe"], mo(top),
            top["max_dd_pct"], mm(top)["net_per_trade_usd"]))
