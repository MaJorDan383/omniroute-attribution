"""Is the sidecar's 'no pionex series' a true statement? Ask the same call again."""
import json
import sys

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import venue

for sym, iv in (("BTCUSDT", "1h"), ("BTCUSDT", "1m"), ("BTCUSDT", "2h"), ("BTCUSDT", "1w")):
    tail = venue.pionex_tail(sym, iv, limit=venue.PIONEX_LIMIT)
    meta = venue.read_meta(venue.cache_path(sym, iv))
    print(f"{sym} {iv:3s}: venue now -> "
          f"{'REQUEST FAILED (None)' if tail is None else str(len(tail)) + ' bars'}   "
          f"| sidecar says: {(meta.get('pionex') or {}).get('reason') or 'spliced'}")
