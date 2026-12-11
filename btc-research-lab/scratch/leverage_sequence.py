"""Where do the two trade SEQUENCES first differ, and what happened on that trade?

I previously said the runs were identical until bar 2518. That compared equity on SHARED
trades, which by construction skips the ones only one run has. The two missing entries at
bars 2159 and 2285 are BEFORE 2518, so the sequences first diverge far earlier and 2518
was never the origin.

This walks both trade lists in order and reports the first position where they differ, with
the full record on both sides plus the trade immediately before it - because the usual
cause is an exit that happened in one run and not the other, freeing the next entry.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

bars, _ = research._bars("120", 1500)


def run(lev):
    s = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=5.0,
                     size_mode="margin", margin_pct=100.0 / lev, max_leverage=lev)
    return s.get("trade_list") or []


a = run(1.0)
b = run(10.0)

print("trade counts: 1x %d   10x %d" % (len(a), len(b)))
print()

# first index where the sequences differ in entry_i
n = min(len(a), len(b))
first = next((i for i in range(n) if a[i]["entry_i"] != b[i]["entry_i"]), None)
print("first index where the SEQUENCES differ:", first)
if first is not None:
    lo = max(0, first - 1)
    for i in range(lo, min(first + 2, n)):
        ta, tb = a[i], b[i]
        print()
        print("index %d" % i)
        for name, t in (("1x ", ta), ("10x", tb)):
            print("  %s entry %6s dir %+d -> exit %6s %-12s r %+7.3f pnl %+9.2f"
                  % (name, t["entry_i"], t["dir"], t["exit_i"], t["exit_kind"],
                     t.get("r") or 0, t.get("pnl") or 0))
            print("      qty %.5f  notional %8.2f  leverage_at_entry %s  bars %s"
                  % (t["qty"], t.get("notional") or 0,
                     t.get("leverage_at_entry"), t.get("bars")))

# what does leverage_at_entry actually carry?
print()
print("leverage_at_entry across each run:",
      sorted({t.get("leverage_at_entry") for t in a}), "vs",
      sorted({t.get("leverage_at_entry") for t in b}))
