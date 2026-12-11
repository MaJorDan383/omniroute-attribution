"""Does the equity curve reconcile with the trade list? Read-only audit.

execution-model: every dollar in `equity` should be explained by a trade row.
If start + sum(pnl - fee - funding) != final equity, something charges the
account without booking a row (or books a row without charging).
"""
import json
import sys

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import data, families

CASES = [
    ("ha_trend", "5m", {"n": 3}, 2.0, "taker", "taker"),
    ("ha_trend", "15m", {"n": 3}, 2.0, "taker", "taker"),
    ("ha_trend", "15m", {"n": 3}, 2.0, "maker", "taker"),
    ("ha_trend", "15m", {"n": 3}, 2.0, "taker", "maker"),
    ("psar", "15m", None, 2.0, "taker", "taker"),
]

out = []
for fam, iv, params, sa, entry, exit_ in CASES:
    bars = data.load_csv(data.fetch("BTCUSDT", iv, days=200))
    st = families.run(bars, fam, params=params, stop_atr=sa, funding="auto",
                      entry_fill=entry, exit_fill=exit_)
    tl = st["trade_list"]
    pnl = sum(t.get("pnl") or 0.0 for t in tl)
    fees = sum(t.get("fee") or 0.0 for t in tl)
    fund = sum(t.get("funding") or 0.0 for t in tl)
    eq = (st.get("curve") or [None])[-1]
    start = 1000.0
    predicted = start + pnl - fees - fund
    out.append({
        "case": f"{fam} {iv} {entry}/{exit_}",
        "trades": len(tl),
        "keys": sorted(k for k in st.keys() if "eq" in k.lower() or "curve" in k.lower()),
        "final_equity": round(eq, 4) if isinstance(eq, (int, float)) else eq,
        "predicted": round(predicted, 4),
        "gap": round((eq - predicted), 4) if isinstance(eq, (int, float)) else None,
        "sum_pnl": round(pnl, 2), "sum_fee": round(fees, 2), "sum_funding": round(fund, 4),
    })
print(json.dumps(out, indent=1))
