"""Is the spread always one tick, and what does it cost in R on real trades?"""
import json
import statistics
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import data, families

DEPTH = "https://api.pionex.com/api/v1/market/depth"
PAIRS = {"BTCUSDT": "BTC_USDT_PERP", "ETHUSDT": "ETH_USDT_PERP", "SOLUSDT": "SOL_USDT_PERP"}


def top(pair):
    url = DEPTH + "?" + urllib.parse.urlencode({"symbol": pair, "limit": 3})
    req = urllib.request.Request(url, headers={"User-Agent": "probe/1.0"})
    with urllib.request.urlopen(req, timeout=20) as fh:
        p = json.load(fh)
    d = p.get("data") or {}
    bids = sorted(((float(a), float(b)) for a, b in d.get("bids") or []), key=lambda r: -r[0])
    asks = sorted(((float(a), float(b)) for a, b in d.get("asks") or []), key=lambda r: r[0])
    return bids, asks


print("--- spread samples (each one tick?)")
samples = {k: [] for k in PAIRS}
for _ in range(10):
    for sym, pair in PAIRS.items():
        try:
            bids, asks = top(pair)
        except Exception as exc:
            print(sym, "ERR", exc)
            continue
        bid, ask = bids[0][0], asks[0][0]
        mid = (bid + ask) / 2
        tick = min(b - a for (a, _), (b, _) in zip(asks, asks[1:])) if len(asks) > 1 else None
        samples[sym].append({"mid": mid, "spread": ask - bid, "spread_pct": (ask - bid) / mid * 100,
                             "tick": tick})
    time.sleep(15)

for sym, rows in samples.items():
    if not rows:
        continue
    sp = [r["spread_pct"] for r in rows]
    tks = [r["tick"] for r in rows if r["tick"]]
    one_tick = sum(1 for r in rows if r["tick"] and abs(r["spread"] - r["tick"]) < 1e-12)
    print(f"{sym:9s} mid={statistics.median(r['mid'] for r in rows):.4f} "
          f"spread_pct min/med/max = {min(sp):.6f}/{statistics.median(sp):.6f}/{max(sp):.6f} "
          f"tick={statistics.median(tks):.6f} spread==tick on {one_tick}/{len(rows)}")

print()
print("--- what it costs in R on a measured scalp, per symbol")
out = {}
for sym in PAIRS:
    spread_pct = statistics.median(r["spread_pct"] for r in samples[sym]) if samples[sym] else None
    for iv, days, sa in (("5m", 200, 2.0), ("15m", 200, 2.0)):
        try:
            bars = data.load_csv(data.fetch(sym, iv, days=days))
        except Exception as exc:
            out[f"{sym}_{iv}"] = {"error": str(exc)}
            continue
        st = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=sa,
                          funding="auto", symbol=sym)
        cr = st.get("cost_r") or {}
        n = len(st["trade_list"])
        if not n or spread_pct is None:
            out[f"{sym}_{iv}"] = {"trades": n}
            continue
        # round-trip spread in price pct, as a fraction of R: fee_r is the same
        # conversion at 0.10% round trip, so scale it.
        spread_r = (cr.get("fee_r") or 0) * (spread_pct / 0.10)
        out[f"{sym}_{iv}"] = {
            "trades": n,
            "spread_pct": round(spread_pct, 6),
            "fee_r": cr.get("fee_r"),
            "gross_r": cr.get("gross_r"),
            "net_r": cr.get("net_r"),
            "spread_r": round(spread_r, 4),
            "net_r_after_spread": round((cr.get("net_r") or 0) - spread_r, 4),
            "spread_share_of_fees_pct": round(100 * spread_r / cr["fee_r"], 2) if cr.get("fee_r") else None,
        }
print(json.dumps(out, indent=1))
