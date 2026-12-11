"""What does Pionex's '1M' actually mean? Print raw bar timestamps for each code."""
import json
import sys
import urllib.parse
import urllib.request

BASE = "https://api.pionex.com/api/v1/market/klines"
for code in ("1M", "5M", "60M", "4H", "1D"):
    url = BASE + "?" + urllib.parse.urlencode(
        {"symbol": "BTC_USDT_PERP", "interval": code, "limit": 5})
    req = urllib.request.Request(url, headers={"User-Agent": "probe/1.0"})
    with urllib.request.urlopen(req, timeout=20) as fh:
        p = json.load(fh)
    kl = ((p.get("data") or {}).get("klines") or [])
    ts = [int(k["time"]) for k in kl]
    steps = [b - a for a, b in zip(ts, ts[1:])]
    from datetime import datetime, timezone
    print(code, "n=", len(kl),
          "first=", datetime.fromtimestamp(ts[0] / 1000, timezone.utc).isoformat() if ts else None,
          "steps_ms=", steps[:3])
