"""How many ticks is the Pionex spread, and is a tick a stable proxy?

If the quoted spread is a fixed number of ticks, then historical spread cost is
recoverable exactly: tick size is a contract constant, so the dollar spread moves
with price while the tick count stays put. Measure it on the live book.
"""
import json, statistics, time, urllib.parse, urllib.request

DEPTH = "https://api.pionex.com/api/v1/market/depth"
PAIRS = {"BTCUSDT": "BTC_USDT_PERP", "ETHUSDT": "ETH_USDT_PERP", "SOLUSDT": "SOL_USDT_PERP"}
SAMPLES = 8

def book(pair, size=20):
    url = DEPTH + "?" + urllib.parse.urlencode({"symbol": pair, "limit": size})
    req = urllib.request.Request(url, headers={"User-Agent": "vision-lab/1.0"})
    with urllib.request.urlopen(req, timeout=20) as fh:
        p = json.load(fh)
    d = p.get("data") or {}
    bids = sorted(((float(a), float(b)) for a, b in (d.get("bids") or [])), key=lambda r: -r[0])
    asks = sorted(((float(a), float(b)) for a, b in (d.get("asks") or [])), key=lambda r: r[0])
    return bids, asks

out = {}
for _ in range(SAMPLES):
    for sym, pair in PAIRS.items():
        try:
            bids, asks = book(pair)
        except Exception as e:
            print(sym, "ERR", e); continue
        if not bids or not asks: continue
        bid, ask = bids[0][0], asks[0][0]
        mid = (bid + ask) / 2
        # tick = smallest gap between neighbouring ask levels (the venue's own grid)
        gaps = [round(asks[i+1][0] - asks[i][0], 10) for i in range(min(4, len(asks)-1))]
        gaps = [g for g in gaps if g > 0]
        bgaps = [round(bids[i][0] - bids[i+1][0], 10) for i in range(min(4, len(bids)-1))]
        bgaps = [g for g in bgaps if g > 0]
        tick = min(gaps + bgaps) if (gaps or bgaps) else None
        rec = {"mid": mid, "bid": bid, "ask": ask, "spread": ask - bid,
               "spread_pct": 100 * (ask - bid) / mid, "tick": tick}
        if tick:
            rec["ticks"] = round((ask - bid) / tick, 3)
        out.setdefault(sym, []).append(rec)
    time.sleep(11)

for sym, rs in out.items():
    ticks = [r["ticks"] for r in rs if r.get("ticks")]
    print(json.dumps({
        "symbol": sym, "samples": len(rs),
        "median_mid": round(statistics.median(r["mid"] for r in rs), 4),
        "median_tick": statistics.median([r["tick"] for r in rs if r["tick"]]),
        "median_spread_pct": round(statistics.median(r["spread_pct"] for r in rs), 6),
        "spread_ticks_all": ticks,
        "median_ticks": statistics.median(ticks) if ticks else None,
        "max_ticks": max(ticks) if ticks else None,
        "median_spread_usd": round(statistics.median(r["spread"] for r in rs), 6),
    }, indent=1))
