"""Why did Pionex refuse BTC 1h/1m while ETH 1h spliced? Ask the venue directly."""
import json
import sys
import urllib.parse
import urllib.request

BASE = "https://api.pionex.com/api/v1/market/klines"
PAIRS = ["BTC_USDT_PERP", "BTC_USDT", "BTCUSDT_PERP", "ETH_USDT_PERP"]
IVS = ["60M", "1M", "2H", "5M"]

for pair in PAIRS:
    for iv in IVS:
        url = BASE + "?" + urllib.parse.urlencode({"symbol": pair, "interval": iv, "limit": 3})
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "probe/1.0"})
            with urllib.request.urlopen(req, timeout=20) as fh:
                p = json.load(fh)
            kl = ((p.get("data") or {}).get("klines") or [])
            print(f"{pair:16s} {iv:4s} result={p.get('result')} n={len(kl)} "
                  f"msg={p.get('message') or ''}")
        except Exception as exc:
            print(f"{pair:16s} {iv:4s} ERROR {type(exc).__name__} {exc}")
