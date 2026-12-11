"""What changes for the LIVE 2h rule if the venue window actually covered 2h?"""
from vision_lab import data as dm, families, venue

bars = dm.load_csv(venue.cache_path("BTCUSDT", "2h"))
tail = venue.pionex_tail("BTCUSDT", "1h")
step = 7_200_000
slots = {}
for r in tail:
    t = int(r[0]); slot = t - (t % step)
    s = slots.setdefault(slot, {"t": slot, "o": float(r[1]), "h": float(r[2]),
                                "l": float(r[3]), "c": float(r[4]), "v": 0.0, "n": 0})
    s["h"] = max(s["h"], float(r[2])); s["l"] = min(s["l"], float(r[3]))
    s["c"] = float(r[4]); s["v"] += float(r[5]); s["n"] += 1
agg = [s for s in sorted(slots.values(), key=lambda x: x["t"]) if s["n"] == 2]
print("2h slots from venue 1h:", len(slots), "complete:", len(agg),
      "window:", len(agg) * 2, "hours")

by = {b["t"]: b for b in bars}
pairs = [(a, by[a["t"]]) for a in agg if a["t"] in by]
import statistics
cd = sorted(abs(a["c"] - b["c"]) / b["c"] * 100 for a, b in pairs)
print("overlap with cached 2h: %d bars, close median %.5f%%, max %.5f%%"
      % (len(pairs), statistics.median(cd), cd[-1]))

cut = agg[0]["t"]
merged = [b for b in bars if b["t"] < cut] + [
    {"t": a["t"], "o": a["o"], "h": a["h"], "l": a["l"], "c": a["c"], "v": a["v"]} for a in agg]
print("merged bars:", len(merged), "replaced:", len(bars) - len(merged))

def kpi(series):
    s = families.run(series, "ha_trend", params={"n": 3}, stop_atr=2.0)
    m = s["scalp"]["metrics"]
    return s["trades"], m["net_usd"], m["net_per_trade_usd"], s["avg_r"]

for label, series in (("binance-only", bars), ("with venue 2h", merged)):
    t, net, pt, ar = kpi(series)
    print(f"{label:15s} trades {t:4d} net {net:9.2f} per trade {pt:+.4f} avg_r {ar:+.4f}")
