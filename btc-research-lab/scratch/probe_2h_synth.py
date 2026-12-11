import statistics, time
from vision_lab import venue, data as dm

def synth(sym, base_iv, mult):
    tail = venue.pionex_tail(sym, base_iv)
    if not tail: return None, {}
    step = venue.step_ms(base_iv) * mult
    slots = {}
    for r in tail:
        t = int(r[0]); slot = t - (t % step)
        s = slots.setdefault(slot, {"t": slot, "o": float(r[1]), "h": float(r[2]),
                                    "l": float(r[3]), "c": float(r[4]), "v": 0.0, "n": 0})
        s["h"] = max(s["h"], float(r[2])); s["l"] = min(s["l"], float(r[3]))
        s["c"] = float(r[4]); s["v"] += float(r[5]); s["n"] += 1
    full = [s for s in sorted(slots.values(), key=lambda x: x["t"]) if s["n"] == mult]
    dropped = len(slots) - len(full)
    return full, {"slots": len(slots), "complete": len(full), "dropped_partial": dropped}

for iv, mult, base in (("2h", 2, "1h"), ("1w", 7, "1d")):
    for sym in ("BTCUSDT","ETHUSDT","SOLUSDT"):
        rows, info = synth(sym, base, mult)
        if not rows: print(sym, iv, "no base series"); continue
        cached = dm.load_csv(venue.cache_path(sym, iv)) if venue.cache_path(sym, iv).exists() else []
        by = {b["t"]: b for b in cached}
        pairs = [(r, by[r["t"]]) for r in rows if r["t"] in by]
        if pairs:
            cd = sorted(abs(r["c"]-b["c"])/b["c"]*100 for r,b in pairs)
            od = sorted(abs(r["o"]-b["o"])/b["o"]*100 for r,b in pairs)
            hd = sorted(abs(r["h"]-b["h"])/b["h"]*100 for r,b in pairs)
            ld = sorted(abs(r["l"]-b["l"])/b["l"]*100 for r,b in pairs)
            print(f"{sym} {iv} {info} overlap={len(pairs)} close med={statistics.median(cd):.5f}% max={cd[-1]:.5f}% "
                  f"open med={statistics.median(od):.5f} high med={statistics.median(hd):.5f} low med={statistics.median(ld):.5f}")
        else:
            print(f"{sym} {iv} {info} no cached overlap")
