"""Which statistic describes the fee a trade actually pays? Read-only."""
import json, sys, statistics
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import data, families, alpha

out = {}
for iv, days, stop_atr in (("5m", 60, 2.0), ("15m", 120, 2.0), ("2h", 900, 2.0),
                           ("5m", 60, 3.0), ("15m", 120, 3.0)):
    path = data.fetch("BTCUSDT", iv, days=days)
    bars = data.load_csv(path)
    atr = alpha._atr(bars, 14)
    all_npr = sorted(bars[i]["c"] / atr[i] / stop_atr
                     for i in range(len(bars)) if atr[i] > 0)
    st = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=stop_atr, funding="auto")
    tl = st["trade_list"]
    trade_npr = sorted((t["notional"] / t["risk_usd"]) for t in tl if t.get("risk_usd"))
    fee_r = [t["fee"] / t["risk_usd"] for t in tl if t.get("risk_usd")]
    q = lambda a, p: a[min(len(a) - 1, int(len(a) * p))]
    out[f"{iv}_s{stop_atr}"] = {
        "trades": len(tl),
        "bars_npr_median": round(q(all_npr, .5), 1),
        "bars_npr_mean": round(statistics.fmean(all_npr), 1),
        "bars_npr_p75": round(q(all_npr, .75), 1),
        "bars_npr_p90": round(q(all_npr, .90), 1),
        "trade_npr_median": round(q(trade_npr, .5), 1),
        "trade_npr_mean": round(statistics.fmean(trade_npr), 1),
        "hurdle_from_bars_median": round(0.1 / 100 * q(all_npr, .5), 4),
        "hurdle_from_bars_mean": round(0.1 / 100 * statistics.fmean(all_npr), 4),
        "hurdle_from_trade_mean": round(0.1 / 100 * statistics.fmean(trade_npr), 4),
        "fee_r_actually_paid": round(statistics.fmean(fee_r), 4),
    }
print(json.dumps(out, indent=1))
