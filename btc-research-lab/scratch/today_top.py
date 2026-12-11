import json
from vision_lab import config

rows = []
for line in (config.DATA / "research_registry.jsonl").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if line:
        try:
            rows.append(json.loads(line))
        except Exception:
            pass


def monthly(net_pct, days):
    if not net_pct or not days:
        return None
    return ((1 + net_pct / 100.0) ** (30.4 / days) - 1) * 100


def usd_per_trade(r):
    folds = r.get("folds") or []
    net = sum((f.get("sum_usd_net") or 0) for f in folds)
    tr = sum((f.get("trades") or 0) for f in folds)
    return (net / tr) if tr else None


tod = [r for r in rows if str(r.get("ts", "")).startswith("2026-12-08")]
picks = [r for r in tod if (r.get("trades") or 0) >= 30 and (r.get("max_dd_pct") or 999) <= 30]
picks.sort(key=lambda r: (r.get("avg_r") or -9), reverse=True)
seen = set()
print("today's best (>=30 trades, dd<=30%), one row per rule+chart:")
for r in picks:
    k = (r.get("family"), r.get("timeframe"))
    if k in seen:
        continue
    seen.add(k)
    print("%-16s %-4s tr=%4d usd/trade=%s total%%=%s dd%%=%s folds=%s/%s monthly%%=%.2f" % (
        r.get("family"), r.get("timeframe"), r.get("trades") or 0,
        ("%.2f" % usd_per_trade(r)) if usd_per_trade(r) is not None else "?",
        r.get("net_pct"), r.get("max_dd_pct"), r.get("folds_positive"), r.get("folds_total"),
        monthly(r.get("net_pct"), r.get("days")) or 0))
    if len(seen) >= 8:
        break
