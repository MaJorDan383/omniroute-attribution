"""Reproduce the 'no pionex series for this interval' refusals. Read-only."""
import json
import sys

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import venue

for sym, iv in (("BTCUSDT", "1h"), ("BTCUSDT", "1m"), ("ETHUSDT", "1h"),
                ("BTCUSDT", "2h"), ("BTCUSDT", "1w")):
    mapped = venue.PIONEX_INTERVAL.get(iv)
    tail = venue.pionex_tail(sym, iv, limit=5)
    print(f"{sym:9s} {iv:3s} mapped={str(mapped):5s} "
          f"tail={'None(request failed)' if tail is None else len(tail)}")

# And a raw call with each supported Pionex code, to see what the venue really has.
print()
for code in ("1M", "5M", "15M", "30M", "60M", "4H", "1D", "2H", "1H", "120M"):
    rows = venue.pionex_tail("BTCUSDT", {v: k for k, v in venue.PIONEX_INTERVAL.items()}.get(code, "?"),
                             limit=3) if code in venue.PIONEX_INTERVAL.values() else "unmapped"
    print(f"code {code:5s} -> {rows if rows == 'unmapped' else ('None' if rows is None else len(rows))}")
