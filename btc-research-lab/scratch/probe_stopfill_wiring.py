"""Probe: what does a stop really cost when the recorder prices it from tape?

Question the queued order asks: `research.run_one` prices every stop at its level,
because it calls `families.run(stop_fill=...)` without ever loading the 1-minute
tape. A caller that asks for `subbar` therefore gets level fills. Measure the
difference the wiring would make, on the frames the lab actually scalps.
"""
import sys
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")

from vision_lab import families, research, sim_stops

idx = sim_stops.index_for("BTCUSDT", allow_fetch=False)
print("tape:", idx.doc())

for fam, tf, days in (("ha_trend", "5", 300), ("psar", "5", 300),
                      ("vwap_reclaim", "5", 300), ("rsi_reversion", "5", 300),
                      ("bb_walk", "5", 300), ("range_fade", "5", 300),
                      ("ha_trend", "15", 300), ("psar", "15", 300)):
    bars, _ = research._bars(tf, days)
    lvl = families.run(bars, fam, stop_atr=2.0, symbol="BTCUSDT",
                       funding="auto", stop_fill="stop")
    sub = families.run(bars, fam, stop_atr=2.0, symbol="BTCUSDT",
                       funding="auto", stop_fill="subbar", stop_index=idx)
    lv, sv = lvl.get("venue") or {}, sub.get("venue") or {}
    lm = (lvl.get("scalp") or {}).get("metrics") or {}
    sm = (sub.get("scalp") or {}).get("metrics") or {}
    print("%-13s %3sm  trades %4d/%-4d  stops %3d sampled %3d  "
          "level %+7.3f USD  subbar %+7.3f USD  delta %+7.3f  slip %s R/stop"
          % (fam, tf, lvl.get("trades") or 0, sub.get("trades") or 0,
             sv.get("stops_exited") or 0, sv.get("stops_sampled") or 0,
             lm.get("net_per_trade_usd") or 0.0, sm.get("net_per_trade_usd") or 0.0,
             (sm.get("net_per_trade_usd") or 0.0) - (lm.get("net_per_trade_usd") or 0.0),
             sv.get("stop_slip_r")))
