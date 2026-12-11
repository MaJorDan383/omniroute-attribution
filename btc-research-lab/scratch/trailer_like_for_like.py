"""Like-for-like: the trailer at tp_mode='off' vs families.run, same rule and bars.

Earlier comparisons were invalid: the trailer defaulted to a take-profit the harness does
not use, so 490 trades were being compared against 185 and the difference was the exit
policy, not the trailing.
"""
import statistics
import sys

sys.path.insert(0, ".")

from vision_lab import families, research, trailer

bars, _ = research._bars("120", 1500)
target = families.FAMILIES["ha_trend"][0](bars, n=3)

ref = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=3.0)
ref_m = ref["scalp"]["metrics"]
print("families.run (fixed ATR stop, no target): %d trades  win %.1f%%  %+.3f/trade  %s"
      % (ref_m["trades"], ref["win_rate"], ref_m["net_per_trade_usd"],
         "%.0fm" % (ref_m["median_hold_minutes"] or 0)))
kinds = {}
for t in ref["trade_list"]:
    kinds[t.get("exit_kind")] = kinds.get(t.get("exit_kind"), 0) + 1
print("  exits:", kinds)

print()
print("%-34s %6s %6s %11s %8s" % ("trailer config", "trades", "win%", "$/trade", "hold"))
for label, cfg in (
    ("off / no trailing", {"tp_mode": "off", "trail_atr": 0.0, "be_trigger": 0.0}),
    ("off / trail 3.5", {"tp_mode": "off", "trail_atr": 3.5, "be_trigger": 0.0}),
    ("off / trail 5.0", {"tp_mode": "off", "trail_atr": 5.0, "be_trigger": 0.0}),
    ("off / trail 5.0 + breakeven", {"tp_mode": "off", "trail_atr": 5.0, "be_trigger": 1.0}),
    ("trail-target 5.0/1R", {"tp_mode": "trail", "trail_atr": 5.0, "be_trigger": 0.0,
                             "tp_r": 1.0, "tp_trail_r": 1.0}),
):
    r = trailer.simulate(bars, target, stop_atr=3.0, cfg=cfg)
    holds = [t["bars"] for t in r["trades"]] or [0]
    per = r["net_usd"] / max(r["n"], 1)
    print("%-34s %6d %6.1f %+11.3f %8.0f" % (label, r["n"], r["win_rate"], per,
                                             statistics.median(holds)))
