"""Call the splice path the sidecar used, without writing any cache file.

`venue._splice` is what decides 'no pionex series'. Give it the same base the
run gives it and see what it says today, for intervals the sidecar refused.
"""
import json
import sys

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import venue

# A base of bars the splice can cut, so the only variable is the venue request.
step = 3_600_000
now = 1_800_000_000_000
base = [{"t": now - k * step, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0, "v": 1.0}
        for k in range(2000, 0, -1)]

print("sidecar verdict vs the function's own verdict, same call:")
for sym, iv in (("BTCUSDT", "1h"), ("BTCUSDT", "1m"), ("BTCUSDT", "2h")):
    meta = venue.read_meta(venue.cache_path(sym, iv))
    sidecar = (meta.get("pionex") or {}).get("reason") or "spliced"
    b2 = base if iv != "1m" else [dict(x, t=x["t"] + (x["t"] % 60000)) for x in base]
    body, info = venue._splice(
        [{"t": t["t"] + 275_000_000_000, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0, "v": 1.0}
         for t in b2], sym, iv)
    print(f"  {sym} {iv:3s}  sidecar: {sidecar[:46]:46s} | now: "
          f"rows={(info.get('rows'))} spliced={info.get('spliced')} "
          f"diff={info.get('overlap_diff_pct')} reason={info.get('reason')}")
