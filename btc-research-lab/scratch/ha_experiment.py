"""Run the Heikin-Ashi variants against the harness and the raw-candle null."""
import sys

sys.path.insert(0, ".")

from vision_lab import families, ha_variants, research

# register the variants into the harness for this experiment only
for name, (fn, defaults) in ha_variants.VARIANTS.items():
    families.FAMILIES[name] = (fn, defaults)

TFS = ("15", "30", "60", "120", "240", "D")
results = []
for name in ha_variants.VARIANTS:
    for tf in TFS:
        for params in ha_variants.GRID[name]:
            e = research.run_one(name, tf, params=params, stop_atr=3.0, days=None)
            m = ((e.get("scalp") or {}).get("metrics")) or {}
            if not m.get("trades"):
                continue
            days = m.get("span_days") or 1
            per_mo = ((m.get("net_usd") or 0) / 1000 * 100) / (days / 30.44)
            results.append({
                "variant": name, "tf": tf, "params": str(params),
                "trades": m["trades"],
                "per_week": round((m.get("trades_per_day") or 0) * 7, 2),
                "net_trade": m.get("net_per_trade_usd"),
                "per_month": round(per_mo, 2),
                "win": e.get("win_rate"),
                "folds": "%s/%s" % (e.get("folds_positive"), e.get("folds_total")),
            })

results.sort(key=lambda r: -(r["per_month"] or -99))
print("%-12s %-4s %7s %6s %10s %9s %6s %s" % (
    "variant", "tf", "trades", "/week", "$/trade", "%/month", "win", "folds"))
for r in results[:30]:
    print("%-12s %-4s %7d %6.1f %+10.3f %8.2f%% %5.1f%% %s" % (
        r["variant"], r["tf"], r["trades"], r["per_week"], r["net_trade"] or 0,
        r["per_month"] or 0, r["win"] or 0, r["folds"]))

# the null comparison, like-for-like on timeframe+params
print("\nHA vs RAW CANDLES (identical rule, smoothing is the only difference)")
pairs = {}
for r in results:
    pairs.setdefault((r["tf"], r["params"]), {})[r["variant"]] = r
for (tf, params), d in sorted(pairs.items()):
    ha, raw = d.get("ha_trend"), d.get("ha_control")
    if ha and raw:
        edge = (ha["per_month"] or 0) - (raw["per_month"] or 0)
        print("  %-4s %-18s HA %+7.2f%%  RAW %+7.2f%%  edge %+7.2f%%  %s" % (
            tf, params, ha["per_month"] or 0, raw["per_month"] or 0, edge,
            "HA wins" if edge > 0 else "raw wins"))
