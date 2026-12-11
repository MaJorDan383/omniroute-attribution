"""A same-leverage control: does ha_trend on 120m give the same trades at 1x twice?

Everything in the previous comparison assumed the simulator is deterministic for a fixed
rule. If two runs at the SAME leverage produce different trades, then every cross-leverage
difference is contaminated and none of the leverage conclusions hold.

This is the control I should have run first.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

bars, _ = research._bars("120", 1500)


def trades(lev, stop=5.0, mode="margin"):
    s = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=stop,
                     size_mode=mode,
                     margin_pct=(100.0 / lev if mode == "margin" else None),
                     max_leverage=lev)
    t = s.get("trade_list") or []
    return {(x["entry_i"], x["dir"]) for x in t}, len(t)


print("DETERMINISM CONTROL - identical input, identical leverage")
a, na = trades(1.0)
b, nb = trades(1.0)
print("  1x run A: %d trades" % na)
print("  1x run B: %d trades" % nb)
print("  identical sets: %s   |A-B|=%d  |B-A|=%d"
      % (a == b, len(a - b), len(b - a)))
print()

c, nc = trades(10.0)
d, nd = trades(10.0)
print("  10x run A: %d trades" % nc)
print("  10x run B: %d trades" % nd)
print("  identical sets: %s   |A-B|=%d  |B-A|=%d"
      % (c == d, len(c - d), len(d - c)))
print()

if a != b:
    print("  -> NOT DETERMINISTIC at fixed leverage.")
    print("     Every 1x-vs-10x difference measured earlier is therefore unexplained by")
    print("     leverage, and the '10x skipped 7 losing trades' reading must be withdrawn")
    print("     until the nondeterminism is located.")
else:
    print("  -> deterministic at fixed leverage, so the cross-leverage difference is real")
    print("     and needs a mechanism.")
