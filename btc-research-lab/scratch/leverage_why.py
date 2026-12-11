"""What actually stopped the 7 trades from opening at 10x?

I claimed dust filtering and the counters say dust=0 in both runs, with average notional
around 3,000 USDT against a 1 USDT minimum. So that explanation was invented, not
measured. This finds the real reason.

Every refusal path in families.run increments a counter. Whatever counter differs between
the two cells is the answer; if none differs, the differing trades were never signalled at
all and the cause is upstream in the family, not the sizing.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

bars, _ = research._bars("120", 1500)

# every counter families.run can report about a position it did not take
COUNTERS = ("too_wide", "unfilled", "skipped_small", "skipped_dust", "size_capped",
            "no_retry", "refused", "norisk", "dust")


def cell(lev, stop=5.0):
    s = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=stop,
                     size_mode="margin", margin_pct=100.0 / lev, max_leverage=lev)
    m = ((s.get("scalp") or {}).get("metrics")) or {}
    return s, m, s.get("trade_list") or []


a_s, a_m, a_t = cell(1.0)
b_s, b_m, b_t = cell(10.0)

print("%-16s %10s %10s" % ("counter", "1x", "10x"))
for k in COUNTERS:
    av, bv = a_s.get(k), b_s.get(k)
    if av or bv:
        print("%-16s %10s %10s%s" % (k, av, bv, "   <- DIFFERS" if av != bv else ""))
print()
print("venue blocks:")
for k in ("max_leverage", "size_capped_share", "min_notional", "base_step"):
    print("  %-18s %12s %12s" % (k, (a_s.get("venue") or {}).get(k),
                                 (b_s.get("venue") or {}).get(k)))

# the 7 missing entries: what is at those bars in each run?
ka = {(t["entry_i"], t["dir"]) for t in a_t}
kb = {(t["entry_i"], t["dir"]) for t in b_t}
missing = sorted(ka - kb)
print()
print("the 7 entries only 1x holds:", missing)
by_a = {(t["entry_i"], t["dir"]): t for t in a_t}
for k in missing:
    t = by_a[k]
    print("  entry_i %6s dir %+d  qty %.5f notional %8.2f risk_usd %7.2f exit %s"
          % (k[0], k[1], t.get("qty") or 0, t.get("notional") or 0,
             t.get("risk_usd") or 0, t.get("exit_kind")))
# is a trade present in the 10x run anywhere near those bars?
bars_b = {t["entry_i"] for t in b_t}
print()
print("nearest 10x entry to each missing bar:",
      [(k[0], min(bars_b, key=lambda x: abs(x - k[0])) if bars_b else None)
       for k in missing][:8])
