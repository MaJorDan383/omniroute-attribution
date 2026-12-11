import sys, time, json
sys.path.insert(0, r"C:/Users/MaJor/AppData/Local/hermes/plugins/btc-research-lab")
from vision_lab import families, research, alpha, wf

src = open(r"C:/Users/MaJor/AppData/Local/hermes/plugins/btc-research-lab/scratch/proto_st.py").read()
src = src.split("for tf, days in")[0]
ns = {}
exec(src, ns)
families = ns["families"]

bars, folds = research._bars("15", 400)
print("15m bars", len(bars))
rows = []
for arm in ("supertrend", "band"):
    for mult in (2.0, 3.0, 4.0, 6.0):
        for n in (10, 14):
            for mb in (0, 16, 8):
                for stop in (3.0, 8.0):
                    t = time.time()
                    sim = families.run(bars, "_st", {"mult": mult, "n": n, "arm": arm,
                                                     "max_bars": mb}, stop_atr=stop)
                    m = sim["scalp"]["metrics"]
                    g = wf.grade(bars, sim["trade_list"])
                    rows.append((arm, mult, n, mb, stop, sim["trades"], m["gross_per_trade_usd"],
                                 m["net_per_trade_usd"], m["trades_per_day"],
                                 m["median_hold_minutes"], m["cost_ratio"],
                                 g["folds_positive"], g["folds_total"], sim["avg_r"]))
rows.sort(key=lambda r: -r[7])
print("%-10s %4s %3s %3s %4s %6s %8s %8s %6s %7s %6s %5s" %
      ("arm", "mult", "n", "mb", "stop", "n", "gross$", "net$", "t/day", "hold", "cost", "folds"))
for r in rows[:24]:
    print("%-10s %4.1f %3d %3d %4.1f %6d %8.3f %8.3f %6.2f %7.0f %6.2f %s/%s" %
          (r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12]))
