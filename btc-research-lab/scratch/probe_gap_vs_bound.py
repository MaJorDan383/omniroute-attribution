"""Probe 5: how much of the "-0.11R per stop" is unavoidable gap, and how much is
the model choosing the far end of the trigger minute?

Current rule (sim_stops.Index.stop_fill): fill = worse-of(minute open, minute close,
stop). That books the whole minute's continuation as fill slippage. A real
stop-market order triggers within milliseconds of the level trading, so the
defensible irreducible slippage is: the trigger minute OPENED already beyond the
level (you were gapped), in which case you fill at that open. Otherwise you fill
at the level.

Measure both on the same stop population, and count how often the gap case occurs.
"""
import sys, statistics as st
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import families, research, sim_stops

idx = sim_stops.index_for("BTCUSDT", allow_fetch=False)
step_of = {}

def probe(fam, tf, days, stop_atr):
    bars, _ = research._bars(tf, days)
    step = bars[1]["t"] - bars[0]["t"]
    lvl = families.run(bars, fam, stop_atr=stop_atr, symbol="BTCUSDT",
                       funding="auto", stop_fill="stop")
    bound_r = gap_r = 0.0
    n = gapped = 0
    for t in lvl["trade_list"]:
        if t.get("exit_kind") != "stop":
            continue
        i = t["exit_i"]
        if i >= len(bars) or not idx.covers(bars[i]["t"], step):
            continue
        s = t["stop_px"]
        d = t["dir"]
        risk = abs(t["entry_px"] - s)
        if risk <= 0:
            continue
        for m in idx.minutes(bars[i]["t"], step):
            hit = m["l"] <= s if d > 0 else m["h"] >= s
            if not hit:
                continue
            bound = min(m["o"], m["c"], s) if d > 0 else max(m["o"], m["c"], s)
            gap_only = min(m["o"], s) if d > 0 else max(m["o"], s)
            bound_r += (s - bound) * d / risk
            gap_r += (s - gap_only) * d / risk
            n += 1
            if (m["o"] < s) if d > 0 else (m["o"] > s):
                gapped += 1
            break
    if not n:
        print("%-13s %3sm  nothing sampled" % (fam, tf))
        return
    print("%-13s %3sm  n=%4d  bound %+.4f R/stop  gap-only %+.4f R/stop  "
          "gapped %3d (%.1f%%)  -> bound overstates by %.1fx"
          % (fam, tf, n, bound_r / n, gap_r / n, gapped, 100.0 * gapped / n,
             (bound_r / gap_r) if gap_r else float("inf")))

for fam, tf, days, s in (("ha_trend", "5", 300, 2.0), ("psar", "5", 300, 2.0),
                         ("rsi_reversion", "5", 300, 2.0), ("range_fade", "5", 300, 2.0),
                         ("bb_walk", "5", 300, 2.0), ("vwap_reclaim", "5", 300, 2.0),
                         ("ha_trend", "15", 400, 2.0), ("rsi_reversion", "15", 400, 2.0)):
    probe(fam, tf, days, s)
