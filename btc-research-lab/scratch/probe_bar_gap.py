"""Probe 6: cross-check 'no stop gaps' at the BAR level too (not just the minute)."""
import sys
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import families, research, sim_stops

idx = sim_stops.index_for("BTCUSDT", allow_fetch=False)

for fam, tf, days in (("ha_trend", "5", 300), ("psar", "5", 300),
                      ("rsi_reversion", "5", 300), ("range_fade", "5", 300),
                      ("ha_trend", "15", 400)):
    bars, _ = research._bars(tf, days)
    step = bars[1]["t"] - bars[0]["t"]
    s = families.run(bars, fam, stop_atr=2.0, symbol="BTCUSDT", funding="auto",
                     stop_fill="gap", stop_index=idx)
    n = bar_gap = 0
    worst = 0.0
    for t in s["trade_list"]:
        if t.get("exit_kind") != "stop":
            continue
        i = t["exit_i"]
        b = bars[i]
        stop = t["stop_px"]
        beyond = (b["o"] <= stop) if t["dir"] > 0 else (b["o"] >= stop)
        n += 1
        if beyond:
            bar_gap += 1
            worst = max(worst, abs(b["o"] - stop))
    print("%-13s %3sm  stop exits %4d  bar opened through level %3d (%.1f%%)  worst $%.2f"
          % (fam, tf, n, bar_gap, 100.0 * bar_gap / max(1, n), worst))
