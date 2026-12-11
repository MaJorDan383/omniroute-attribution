"""Probe 3: is the -0.11R-per-stop real, or the pessimistic bound in disguise?

The tape fill is documented as an upper bound: the worse of the trigger minute's
open/close. Print the actual distribution of what a stop gave up, in dollars,
in R, and as a share of the 5m bar range, plus how often the trigger minute
OPENED already through the level (the only case where level fill is plainly wrong).
"""
import sys, statistics as st
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")

from vision_lab import families, research, sim_stops, alpha

idx = sim_stops.index_for("BTCUSDT", allow_fetch=False)

bars, _ = research._bars("5", 300)
atr = alpha._atr(bars, 14)
step = bars[1]["t"] - bars[0]["t"]

def probe(fam, stop_atr=2.0):
    lvl = families.run(bars, fam, stop_atr=stop_atr, symbol="BTCUSDT",
                       funding="auto", stop_fill="stop")
    recs = []
    for t in lvl["trade_list"]:
        if t.get("exit_kind") != "stop":
            continue
        i = t["exit_i"]
        s = t["stop_px"]
        subs = idx.minutes(bars[i]["t"], step) if idx.covers(bars[i]["t"], step) else []
        if not subs:
            continue
        for m in subs:
            hit = m["l"] <= s if t["dir"] > 0 else m["h"] >= s
            if hit:
                fill = (min(m["o"], m["c"], s) if t["dir"] > 0
                        else max(m["o"], m["c"], s))
                slip_usd = (s - fill) * t["dir"]          # positive = worse for us
                recs.append((slip_usd, slip_usd / max(1e-9, abs(t["entry_px"] - s)),
                             abs(m["o"] - s), bars[i]["h"] - bars[i]["l"]))
                break
    if not recs:
        print(fam, "no sampled stops")
        return
    slips = [r[0] for r in recs]
    rs = [r[1] for r in recs]
    opens_thru = sum(1 for r in recs if r[2] > 0)
    print("%-13s n=%4d  median slip $%.2f  mean $%.2f  median R %.4f  mean R %.4f  "
          "opened-through %d (%.1f%%)  median bar range $%.1f  median ATR $%.1f"
          % (fam, len(recs), st.median(slips), sum(slips) / len(slips),
             st.median(rs), sum(rs) / len(rs),
             opens_thru, 100.0 * opens_thru / len(recs),
             st.median([r[3] for r in recs]),
             st.median([a for a in atr if a])))

for fam in ("ha_trend", "psar", "rsi_reversion", "range_fade"):
    probe(fam)
