"""Does Pionex publish a book we could price the spread from? Read-only."""
import json
import urllib.parse
import urllib.request

CANDIDATES = [
    ("https://api.pionex.com/api/v1/market/depth", {"symbol": "BTC_USDT_PERP", "limit": 5}),
    ("https://api.pionex.com/api/v1/market/depth", {"symbol": "BTC_USDT_PERP", "size": 5}),
    ("https://api.pionex.com/api/v1/market/book", {"symbol": "BTC_USDT_PERP", "limit": 5}),
    ("https://api.pionex.com/api/v1/market/ticker", {"symbol": "BTC_USDT_PERP"}),
    ("https://api.pionex.com/api/v1/market/bookTicker", {"symbol": "BTC_USDT_PERP"}),
    ("https://api.pionex.com/api/v1/market/tickers", {"symbol": "BTC_USDT_PERP"}),
]

for url, params in CANDIDATES:
    full = url + "?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(full, headers={"User-Agent": "probe/1.0"})
        with urllib.request.urlopen(req, timeout=20) as fh:
            p = json.load(fh)
        body = json.dumps(p)[:260]
        print(f"{url.split('/')[-1]:12s} {params} -> result={p.get('result')} {body}")
    except Exception as exc:
        print(f"{url.split('/')[-1]:12s} {params} -> ERROR {type(exc).__name__} {exc}")
