"""The fill model charges fees and funding but never the spread you cross.

Measure it from Pionex's own order book, and measure whether the book is deep
enough to fill a 10x position. Read-only; no research state touched.
"""
import json
import statistics
import time
import urllib.parse
import urllib.request

DEPTH = "https://api.pionex.com/api/v1/market/depth"
PAIRS = {"BTCUSDT": "BTC_USDT_PERP", "ETHUSDT": "ETH_USDT_PERP", "SOLUSDT": "SOL_USDT_PERP"}
# A $1,000 book at the 10x cap is $10,000 of notional; a $5,000 account is $50,000.
NOTIONALS = (10_000.0, 50_000.0)


def book(pair: str, size: int = 50):
    url = DEPTH + "?" + urllib.parse.urlencode({"symbol": pair, "limit": size})
    req = urllib.request.Request(url, headers={"User-Agent": "probe/1.0"})
    with urllib.request.urlopen(req, timeout=20) as fh:
        p = json.load(fh)
    d = p.get("data") or {}
    bids = [(float(a), float(b)) for a, b in (d.get("bids") or [])]
    asks = [(float(a), float(b)) for a, b in (d.get("asks") or [])]
    bids.sort(key=lambda r: -r[0])
    asks.sort(key=lambda r: r[0])
    return bids, asks


def walk(levels, notional):
    """VWAP to fill `notional` walking the book; None if it runs out."""
    spent = qty = 0.0
    for px, sz in levels:
        take = min(sz, (notional - spent) / px)
        spent += take * px
        qty += take
        if spent >= notional - 1e-9:
            return spent / qty, qty
    return None, qty


rows = []
for _ in range(6):
    for sym, pair in PAIRS.items():
        bids, asks = book(pair)
        if not bids or not asks:
            continue
        bid, ask = bids[0][0], asks[0][0]
        mid = (bid + ask) / 2
        spread_pct = (ask - bid) / mid * 100
        rec = {"sym": sym, "bid": bid, "ask": ask, "spread_pct": round(spread_pct, 6),
               "tick_pct": round(abs(asks[1][0] - ask) / mid * 100, 6)}
        for n in NOTIONALS:
            buy, _ = walk(asks, n)
            sell, _ = walk(bids, n)
            if buy and sell:
                rec[f"slip_buy_{int(n)}"] = round((buy - ask) / ask * 100, 6)
                rec[f"slip_sell_{int(n)}"] = round((sell - bid) / bid * 100, 6)
                # round-trip cost actually paid crossing the book, vs the mid
                rec[f"rt_pct_{int(n)}"] = round((buy - sell) / mid * 100, 6)
        rows.append(rec)
    time.sleep(12)

by = {}
for r in rows:
    by.setdefault(r["sym"], []).append(r)

print(f"{'sym':9s} {'mid':>10s} {'spread%':>9s} {'rt$10k%':>9s} {'rt$50k%':>9s} "
      f"{'buySlip$50k':>12s}")
for sym, rs in by.items():
    mid = statistics.median((r["bid"] + r["ask"]) / 2 for r in rs)
    sp = statistics.median(r["spread_pct"] for r in rs)
    rt10 = statistics.median(r["rt_pct_10000"] for r in rs)
    rt50 = statistics.median(r["rt_pct_50000"] for r in rs)
    sl = statistics.median(r["slip_buy_50000"] for r in rs)
    print(f"{sym:9s} {mid:10.4f} {sp:9.5f} {rt10:9.5f} {rt50:9.5f} {sl:12.6f}")

# What this costs in dollars on the live rule's own trades, and as a share of fees.
print()
LIVE = {"sym": "BTCUSDT", "fee_usd_per_trade": 4.29, "net_usd_per_trade": -0.88}
sp = statistics.median(r["spread_pct"] for r in by["BTCUSDT"])
notional = 10_000.0
rt_usd = sp / 100 * notional
print(json.dumps({"btc_spread_pct": round(sp, 6),
                  "round_trip_usd_on_10k": round(rt_usd, 4),
                  "fee_bill_usd_per_trade_live_5m": LIVE["fee_usd_per_trade"],
                  "spread_as_share_of_fees_pct": round(100 * rt_usd / LIVE["fee_usd_per_trade"], 3),
                  "samples": len(by.get("BTCUSDT", []))}, indent=1))
