import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vision_lab import research

rows = research.load()


def mm(r):
    return ((r.get("scalp") or {}).get("metrics") or {})


def scalp_ok(r):
    return bool(((r.get("scalp") or {}).get("verdict") or {}).get("scalp"))


def mo(r):
    d = r.get("days") or 0
    n = r.get("net_pct")
    if not d or n is None:
        return None
    g = 1 + n / 100.0
    return -100.0 if g <= 0 else (g ** (30.44 / d) - 1) * 100


print("scalp-graded rows:", sum(1 for r in rows if scalp_ok(r)))
print("scalp rows with positive net per trade:",
      sum(1 for r in rows if scalp_ok(r) and (mm(r).get("net_per_trade_usd") or 0) > 0))
print()
for r in rows:
    if scalp_ok(r) and (mm(r).get("net_per_trade_usd") or -1) > 0:
        m = mm(r)
        print("  %-16s %-3s tr %5d $/trade %+.3f $/day %+.2f net %+.1f%% dd %.0f%% mo %+.1f%% days %d" % (
            r["family"], r["timeframe"], r["trades"], m["net_per_trade_usd"],
            m["net_per_day_usd"], r["net_pct"], r["max_dd_pct"], mo(r) or 0, r["days"]))

print()
print("full-tape (days>=1500) leaders by net, dd<=30:")
sel = [r for r in rows if (r.get("days") or 0) >= 1500 and (r.get("net_pct") or -1) > 0
       and (r.get("max_dd_pct") or 999) <= 30]
sel.sort(key=lambda r: -(r.get("net_pct") or 0))
for r in sel[:6]:
    m = mm(r)
    print("  %-16s %-3s tr %4d tpd %.2f $/trade %+.2f $/day %+.2f net %+.0f%% dd %.1f%% mo %+.2f%% folds %d/%d lev %s margin %s" % (
        r["family"], r["timeframe"], r["trades"], m.get("trades_per_day") or 0,
        m.get("net_per_trade_usd") or 0, m.get("net_per_day_usd") or 0, r["net_pct"],
        r["max_dd_pct"], mo(r) or 0, r["folds_positive"], r["folds_total"],
        (r.get("venue") or {}).get("max_leverage"), (r.get("venue") or {}).get("margin_pct")))
print()
print("newest row ts:", max(r["ts"] for r in rows), "rows:", len(rows))
