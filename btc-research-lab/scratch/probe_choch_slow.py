import sys
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab\scratch")
from vision_lab import research, families
from probe_choch import choch_sweep

families.FAMILIES["_choch"] = (choch_sweep, {"n": 5, "window": 12, "gate": "both", "max_bars": 12})

for tf, days in (("30", 800), ("60", 1500)):
    bars, _ = research._bars(tf, days)
    print("== %sm, %d bars" % (tf, len(bars)))
    for gate in ("break", "choch", "sweep", "both"):
        for mb in (6, 12):
            for stop in (2.0, 3.0):
                r = families.run(bars, "_choch", {"n": 5, "window": 12, "gate": gate, "max_bars": mb}, stop_atr=stop)
                m = r["scalp"]["metrics"]
                print("  %-6s mb=%-3d s=%.0f t=%4d tpd=%5.2f hold=%4.0f gross=%7.3f net=%7.3f wr=%.1f" % (
                    gate, mb, stop, m["trades"], m["trades_per_day"], m["median_hold_minutes"],
                    m["gross_per_trade_usd"], m["net_per_trade_usd"], r["win_rate"]))
