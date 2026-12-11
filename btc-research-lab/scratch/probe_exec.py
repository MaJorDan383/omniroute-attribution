"""Read-only probes of the execution model. Nothing here writes state."""
import json, sys, statistics
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import data, families, costmodel, config

out = {}

for iv, days in (("5m", 60), ("15m", 120), ("2h", 900), ("120m", 900)):
    try:
        path = data.fetch("BTCUSDT", iv, days=days)
        bars = data.load_csv(path)
    except Exception as e:
        out[iv] = {"error": str(e)}
        continue
    if not bars:
        out[iv] = {"error": "no bars"}
        continue
    st = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=2.0,
                      funding="auto", symbol="BTCUSDT")
    tl = st["trade_list"]
    cr = st.get("cost_r") or {}
    # a) reconciliation
    pnl = sum(t["pnl"] for t in tl)
    fee = sum(t.get("fee") or 0.0 for t in tl)
    fund = sum(t.get("funding") or 0.0 for t in tl)
    start = 1000.0
    end = st.get("final_equity") or (start + pnl - fee - fund)
    recon = (start + pnl - fee - fund) - end
    # b) cost_r population
    no_risk = sum(1 for t in tl if not t.get("risk_usd"))
    # c) hurdle vs actual fee in R
    fees_r = [(t.get("fee") or 0.0) / t["risk_usd"] for t in tl if t.get("risk_usd")]
    out[iv] = {
        "bars": len(bars), "trades": len(tl),
        "trades_in_cost_r": cr.get("trades"), "no_risk_rows": no_risk,
        "recon_mismatch_usd": round(recon, 6),
        "avg_fee_r_actual": round(statistics.fmean(fees_r), 4) if fees_r else None,
        "cost_r_fee_r": cr.get("fee_r"), "hurdle_r": cr.get("hurdle_r"),
        "hurdle_basis": cr.get("hurdle_basis"),
        "funding_usd": round(fund, 2), "fees_usd": round(fee, 2),
        "funding_stamp": st.get("funding"),
    }

print(json.dumps(out, indent=1, default=str))
