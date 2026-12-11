"""Probe 2: the same question in the unit the lab grades in (R), plus cost share."""
import sys
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")

from vision_lab import families, research, sim_stops

idx = sim_stops.index_for("BTCUSDT", allow_fetch=False)

rows = []
for fam, tf, days in (("ha_trend", "5", 300), ("psar", "5", 300),
                      ("vwap_reclaim", "5", 300), ("rsi_reversion", "5", 300),
                      ("bb_walk", "5", 300), ("range_fade", "5", 300),
                      ("rsi_confirm", "5", 300), ("trail_ride", "5", 300),
                      ("ha_trend", "15", 400), ("psar", "15", 400),
                      ("vwap_reclaim", "15", 400), ("rsi_reversion", "15", 400)):
    bars, _ = research._bars(tf, days)
    lvl = families.run(bars, fam, stop_atr=2.0, symbol="BTCUSDT",
                       funding="auto", stop_fill="stop")
    sub = families.run(bars, fam, stop_atr=2.0, symbol="BTCUSDT",
                       funding="auto", stop_fill="subbar", stop_index=idx)
    sv = sub.get("venue") or {}
    strokes = sv.get("stops_exited") or 0
    samp = sv.get("stops_sampled") or 0
    slip = sv.get("stop_slip_r")
    per_stop = (slip / samp) if (slip is not None and samp) else None
    print("%-13s %3sm  avg_r %+7.4f -> %+7.4f (%+.4f)  trades %4d->%-4d  "
          "stops %3d/%-3d  slip/stop %s  cost_r %.3f"
          % (fam, tf, lvl.get("avg_r") or 0, sub.get("avg_r") or 0,
             (sub.get("avg_r") or 0) - (lvl.get("avg_r") or 0),
             lvl.get("trades") or 0, sub.get("trades") or 0,
             samp, strokes,
             ("%+.4f" % per_stop) if per_stop is not None else "n/a",
             ((sub.get("cost_r") or {}).get("r") if isinstance(sub.get("cost_r"), dict)
              else (sub.get("cost_r") or 0)) or 0.0))
    rows.append((fam, tf, per_stop))
