"""Why does hurdle_r (median trade) sit so far below fee_r (mean)? Read-only."""
import json, sys, statistics
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import data, families

out = {}
for iv, days, sa in (("5m", 60, 2.0), ("5m", 60, 3.0), ("15m", 120, 2.0)):
    bars = data.load_csv(data.fetch("BTCUSDT", iv, days=days))
    st = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=sa, funding="auto")
    tl = [t for t in st["trade_list"] if t.get("risk_usd")]
    npr = sorted(t["notional"] / t["risk_usd"] for t in tl)
    fees = sorted((t.get("fee") or 0.0) for t in tl)
    fee_r = sorted((t.get("fee") or 0.0) / t["risk_usd"] for t in tl)
    cr = st["cost_r"]
    n = len(tl)
    # how much of the fee bill comes from the top decile of trades?
    top = fees[int(n * 0.9):]
    out[f"{iv}_s{sa}"] = {
        "trades": n,
        "fee_usd_total": round(sum(fees), 2),
        "fee_usd_top10pct_share": round(sum(top) / sum(fees), 3),
        "fee_usd_per_trade_mean": round(statistics.fmean(fees), 4),
        "npr_median": round(npr[n // 2], 1),
        "npr_mean": round(statistics.fmean(npr), 1),
        "hurdle_reported": cr["hurdle_r"],
        "fee_r_charged": cr["fee_r"],
        "understated_pct": round(100 * (1 - cr["hurdle_r"] / cr["fee_r"]), 1),
        "net_per_trade_usd": round((st["net_pct"] / 100 * 1000) / n, 3),
    }
print(json.dumps(out, indent=1))
