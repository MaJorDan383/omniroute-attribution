"""Probe 4: reconcile the R-delta against real dollars for one cell."""
import sys
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import families, research, sim_stops

idx = sim_stops.index_for("BTCUSDT", allow_fetch=False)
bars, _ = research._bars("5", 300)
for fam in ("ha_trend", "rsi_reversion"):
    lvl = families.run(bars, fam, stop_atr=2.0, symbol="BTCUSDT", funding="auto", stop_fill="stop")
    sub = families.run(bars, fam, stop_atr=2.0, symbol="BTCUSDT", funding="auto",
                       stop_fill="subbar", stop_index=idx)
    for tag, s in (("level ", lvl), ("subbar", sub)):
        m = (s.get("scalp") or {}).get("metrics") or {}
        v = s.get("venue") or {}
        print("%-13s %s trades %4d  net_usd %9.2f  net%% %8.2f  avg_r %+.4f  "
              "fees %8.2f funding %7.2f  stops %d slip_r %s  win%% %.1f"
              % (fam, tag, s["trades"], m.get("net_usd") or 0, s.get("net_pct") or 0,
                 s.get("avg_r") or 0, m.get("fees_usd") or 0, m.get("funding_usd") or 0,
                 v.get("stops_exited") or 0, v.get("stop_slip_r"), s.get("win_rate") or 0))
    tl = sub["trade_list"]
    stops = [t for t in tl if t["exit_kind"] == "stop"]
    print("   mean risk_usd %.2f  mean notional %.0f  stop exits %d  "
          "mean stop-exit r %.4f  mean non-stop r %.4f"
          % (sum(t["risk_usd"] for t in tl) / len(tl),
             sum(t["notional"] for t in tl) / len(tl),
             len(stops),
             sum(t["r"] for t in stops) / max(1, len(stops)),
             sum(t["r"] for t in tl if t["exit_kind"] != "stop") / max(1, len(tl) - len(stops))))
