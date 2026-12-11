import json
from vision_lab import data as dm, families, sim_stops, wf

idx = sim_stops.index_for("BTCUSDT")
print("tape:", idx.doc())

def run(tf, days, params, fam="ha_trend", stop=2.0):
    p = dm.fetch("PIONEX:BTCUSDT.P", tf, days)
    bars = dm.load_csv(p)
    a = families.run(bars, fam, params=params, stop_atr=stop, stop_fill="stop")
    b = families.run(bars, fam, params=params, stop_atr=stop, stop_fill="subbar", stop_index=idx)
    def k(s):
        m = (s.get("scalp") or {}).get("metrics") or {}
        v = s.get("venue") or {}
        return dict(trades=s["trades"], net_usd=round(m.get("net_usd") or 0,2),
                    net_per_trade=round(m.get("net_per_trade_usd") or 0,4),
                    stop_slip=(v.get("stop_slip_r"), v.get("stops_sampled"), v.get("stops_unsampled")))
    print(f"{fam} {tf} s{stop}", "level:", k(a))
    print(f"{fam} {tf} s{stop}", "subbar:", k(b))
    return bars, a, b

run("120", 2000, {"n":3})
run("240", 2000, {"n":3})
run("5m", 300, {"n":3})
run("15m", 300, {"n":3})
