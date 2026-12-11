from vision_lab import data as dm, sim_stops, venue
idx = sim_stops.index_for("BTCUSDT")
print(idx.doc())
for tf, step in (("15m", 900_000), ("60", 3_600_000), ("5m", 300_000)):
    bars = dm.load_csv(dm.fetch("PIONEX:BTCUSDT.P", tf, 300))
    last = bars[-1]["t"]
    in_run = [b for b in bars if idx.first <= b["t"] <= idx.last]
    cov = sum(1 for b in in_run if idx.covers(b["t"], step))
    print(tf, "bars", len(bars), "span_days", (last-bars[0]["t"])/86400000, "in_run", len(in_run), "covered", cov)
    # inspect one bar's minutes
    b = in_run[len(in_run)//2]
    mins = idx.minutes(b["t"], step)
    print("   sample bar", b["t"], "minutes", len(mins), "expected", step//60000, "covers", idx.covers(b["t"], step))
    print("   first min", mins[0]["t"] if mins else None, "last", mins[-1]["t"] if mins else None)
