from vision_lab import venue, data as dm
for iv in ("1m","1h"):
    p = venue.cache_path("BTCUSDT", iv)
    bars = dm.load_csv(p)
    merged, info = venue._splice(bars, "BTCUSDT", iv)
    print(iv, len(bars), "->", len(merged), info)
