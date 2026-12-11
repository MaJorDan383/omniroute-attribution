"""What error bar does the null control actually report?

wf.random_timing computes `se` as the standard deviation of the per-rep MEANS
divided by sqrt(reps) -- that is the Monte Carlo error of the control's own
average, i.e. how precisely the control's mean is pinned down by 8 draws. It is
NOT the sampling error of the difference between the rule and the control, which
must also carry the rule book's own dispersion (sd/sqrt(n_trades)). With 654 or
11,683 trades the control average is pinned tight, so almost any difference in
the rule's favour can clear NULL_MIN_T.
"""
import sys, statistics, math
sys.path.insert(0, ".")
from vision_lab import research, families, wf

CELLS = [("ha_trend", {"n": 3}, 8.0), ("psar", {}, 8.0), ("liquidity_sweep", {}, 8.0),
         ("vwap_reclaim", {}, 8.0), ("fib_retrace", {}, 8.0), ("rsi_confirm", {}, 8.0),
         ("grid_fade", {}, 8.0)]
bars, _ = research._bars("15", 400)
print("%-16s %6s %9s %9s %8s %8s %8s" %
      ("rule", "n", "edge", "reported_t", "se_ctrl", "se_rule", "honest_t"))
for fam, params, stop in CELLS:
    sim = families.run(bars, fam, params=params, stop_atr=stop)
    tl = sim["trade_list"]
    nl = wf.random_timing(bars, tl, stop)
    if not nl:
        print(fam, "none"); continue
    rs = [t["r"] for t in tl]
    sd_rule = statistics.stdev(rs)
    se_rule = sd_rule / math.sqrt(len(rs))
    se_ctrl = nl["entry_gross_se"]
    honest = math.sqrt(se_rule ** 2 + se_ctrl ** 2)
    print("%-16s %6d %+9.4f %9.2f %8.4f %8.4f %8.2f" %
          (fam, len(rs), nl["edge_r"], nl["edge_t"], se_ctrl, se_rule,
           nl["edge_r"] / honest))
