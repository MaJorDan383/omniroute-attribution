"""Re-run the venue splice for the intervals the sidecar called 'no series'."""
import json
import sys

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import venue

before = {}
for iv in ("1h", "1m", "2h", "5m"):
    m = venue.read_meta(venue.cache_path("BTCUSDT", iv))
    before[iv] = m.get("pionex") or {}

print("BEFORE")
for iv, pi in before.items():
    print(f"  {iv:3s} {json.dumps(pi)[:120]}")

print("\nforcing a re-splice (full=False, bypassing the freshness gate)...")
for iv in ("1h", "1m"):
    p = venue.ensure("BTCUSDT", iv, days=200, max_age_h=0, splice=True)
    m = venue.read_meta(p)
    print(f"  {iv:3s} AFTER {json.dumps(m.get('pionex'))[:160]}")
