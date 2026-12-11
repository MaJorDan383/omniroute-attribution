"""The sidecar says 'no pionex series' for BTC 1h/1m. The venue serves both.
Test whether the request SIZE is what refused it. Read-only."""
import json
import urllib.parse
import urllib.request

BASE = "https://api.pionex.com/api/v1/market/klines"


def ask(pair, iv, limit):
    url = BASE + "?" + urllib.parse.urlencode({"symbol": pair, "interval": iv, "limit": limit})
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "probe/1.0"})
        with urllib.request.urlopen(req, timeout=25) as fh:
            p = json.load(fh)
        kl = ((p.get("data") or {}).get("klines") or [])
        return {"result": p.get("result"), "n": len(kl), "msg": p.get("message") or ""}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


for iv in ("1M", "5M", "15M", "60M", "4H", "1D"):
    for limit in (3, 100, 499, 500, 501, 1000):
        r = ask("BTC_USDT_PERP", iv, limit)
        print(f"{iv:4s} limit={limit:5d} -> {r}")
    print()
