"""Measure the random-timing null across the scalp families on 15m and 5m."""
import sys

sys.path.insert(0, ".")
sys.path.insert(0, "scratch")

from vision_lab import families, research, wf  # noqa: E402
from null_proto import null_timing  # noqa: E402

CASES = [
    ("psar", {"stop_atr": 8.0}),
    ("ha_trend", {"params": {"n": 3}, "stop_atr": 2.0}),
    ("liquidity_sweep", {"stop_atr": 2.0}),
    ("fib_retrace", {"stop_atr": 2.0}),
    ("grid_fade", {"stop_atr": 2.0}),
    ("rsi_confirm", {"stop_atr": 2.0}),
    ("vwap_reclaim", {"stop_atr": 2.0}),
]

for tf, days in (("15", 300), ("5", 300)):
    bars, _ = research._bars(tf, days)
    print("== %sm, %d bars" % (tf, len(bars)))
    for fam, kw in CASES:
        try:
            st = families.run(bars, fam, **kw)
        except Exception as exc:
            print("  %-16s ERROR %s" % (fam, exc))
            continue
        trades = st.get("trade_list") or []
        if len(trades) < 40:
            print("  %-16s only %d trades" % (fam, len(trades)))
            continue
        real_gross = sum(t["r"] for t in trades) / len(trades)
        real_net = sum(wf.net_r(t) for t in trades) / len(trades)
        toll = sum(wf.trade_cost_r(t) or 0.0 for t in trades) / len(trades)
        nl = null_timing(bars, trades, kw["stop_atr"] if "stop_atr" in kw else 3.0, reps=4)
        print("  %-16s n=%-6d gross %+.4f  null %+.4f  edge %+.4f  toll %.4f  "
              "net %+.4f  %s" % (fam, len(trades), real_gross, nl["mean_gross_r"],
                                 real_gross - nl["mean_gross_r"], toll, real_net,
                                 "BEATS" if real_gross - nl["mean_gross_r"] > toll
                                 else "edge<toll"))
