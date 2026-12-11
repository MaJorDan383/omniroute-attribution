"""Where do the two equity curves diverge? That is where the 7 entries went.

Both runs size the first trade identically (qty 0.02920) and neither is refused nor
dropped for dust, so the difference has to come from the state the simulator carries
between trades. `equity_at_entry` is recorded on every trade, so comparing it trade by
trade finds the exact bar where the two runs stop agreeing.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

bars, _ = research._bars("120", 1500)


def run(lev):
    s = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=5.0,
                     size_mode="margin", margin_pct=100.0 / lev, max_leverage=lev)
    out = {}
    for t in s.get("trade_list") or []:
        out[(t["entry_i"], t["dir"])] = t
    return out, s


a, sa = run(1.0)
b, sb = run(10.0)

shared = sorted(set(a) & set(b))
print("first 8 SHARED trades: does equity agree?")
print("%-16s %12s %12s %10s" % ("entry_i/dir", "1x equity", "10x equity", "diff"))
for k in shared[:8]:
    ea, eb = a[k]["equity_at_entry"], b[k]["equity_at_entry"]
    print("%-16s %12.4f %12.4f %+10.4f" % (str(k), ea, eb, eb - ea))

print()
print("first trade where the two runs disagree on equity, if any:")
found = False
for k in shared:
    ea, eb = a[k]["equity_at_entry"], b[k]["equity_at_entry"]
    if abs(ea - eb) > 1e-6:
        print("  %s  1x %.4f  10x %.4f  diff %+.4f" % (str(k), ea, eb, eb - ea))
        found = True
        break
if not found:
    print("  none - equity agrees on every shared trade")

print()
print("qty on the first few shared trades (step rounding is a candidate):")
for k in shared[:6]:
    print("  %-16s qty 1x %.5f  10x %.5f  %s"
          % (str(k), a[k]["qty"], b[k]["qty"],
             "SAME" if abs(a[k]["qty"] - b[k]["qty"]) < 1e-12 else "DIFFERENT"))
