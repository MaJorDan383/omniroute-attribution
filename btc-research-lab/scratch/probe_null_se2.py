"""The correct error bar: the control's book-to-book spread, not its MC error.

per_rep[k] is the mean of the k-th random book. sd(per_rep) already carries the
population sd / sqrt(n_trades), i.e. how much one random book of this size
moves. The code divides that again by sqrt(reps) (the Monte Carlo error of the
CONTROL AVERAGE) and uses only that, so it measures how well 8 draws pin the
control mean -- and with 654-11,683 trades per book, that is tiny. The quantity
the reading needs is the spread of the DIFFERENCE: sd(per_rep) plus the rule
book's own sd/sqrt(n).
"""
import sys, statistics, math
sys.path.insert(0, ".")
from vision_lab import research, families, wf

CELLS = [("ha_trend", {"n": 3}, 8.0), ("psar", {}, 8.0), ("liquidity_sweep", {}, 8.0),
         ("vwap_reclaim", {}, 8.0), ("fib_retrace", {}, 8.0), ("rsi_confirm", {}, 8.0),
         ("grid_fade", {}, 8.0)]
bars, _ = research._bars("15", 400)
print("%-16s %6s %8s %9s %9s %9s %10s %8s" %
      ("rule", "n", "edge", "t_now", "se_ctrl", "se_ctrl*", "t_honest", "reading"))
for fam, params, stop in CELLS:
    sim = families.run(bars, fam, params=params, stop_atr=stop)
    tl = sim["trade_list"]
    nl = wf.random_timing(bars, tl, stop)
    if not nl:
        print(fam, "none"); continue
    rs = [t["r"] for t in tl]
    se_rule = statistics.stdev(rs) / math.sqrt(len(rs))
    sd_book = nl["entry_gross_sd"]            # spread of one random book's mean
    total = math.hypot(sd_book, se_rule)
    t_h = nl["edge_r"] / total
    reading = ("clears the toll" if abs(t_h) >= 2 and nl["edge_r"] > 0 and nl["net_r"] > 0
               else "informative but under the toll" if abs(t_h) >= 2 and nl["edge_r"] > 0
               else "worse than random" if t_h <= -2
               else "no timing information" if nl["edge_r"] <= 0
               else "indistinguishable from random")
    print("%-16s %6d %+8.4f %9.2f %9.4f %9.4f %10.2f  %s -> %s"
          % (fam, len(rs), nl["edge_r"], nl["edge_t"], nl["entry_gross_se"],
             sd_book, t_h, nl["reading"], reading))
