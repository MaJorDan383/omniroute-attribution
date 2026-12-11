"""Sweep the EMA offset pairs across timeframes and report honestly."""
import sys

sys.path.insert(0, ".")

from vision_lab import ema_offset, families, research

families.FAMILIES["ema_offset"] = (ema_offset.fam_ema_offset,
                                   {"fast": 7, "offset": 2, "buffer": 0.0})

TFS = ("5", "15", "30", "60", "120", "240", "D")
rows = []
for tf in TFS:
    for p in ema_offset.PAIRS:
        e = research.run_one("ema_offset", tf, params=p, stop_atr=3.0)
        m = ((e.get("scalp") or {}).get("metrics")) or {}
        if not m.get("trades"):
            continue
        days = m.get("span_days") or 1
        per_mo = ((m.get("net_usd") or 0) / 1000 * 100) / (days / 30.44)
        rows.append({
            "tf": tf, "fast": p["fast"], "offset": p["offset"],
            "buffer": p["buffer"], "trades": m["trades"],
            "per_week": round((m.get("trades_per_day") or 0) * 7, 1),
            "net": m.get("net_per_trade_usd"), "per_mo": round(per_mo, 2),
            "win": e.get("win_rate"),
            "folds": "%s/%s" % (e.get("folds_positive"), e.get("folds_total")),
            "hold": round(m.get("median_hold_minutes") or 0),
        })

rows.sort(key=lambda r: -(r["per_mo"] or -99))
print("%-4s %-8s %7s %7s %6s %10s %9s %6s %6s %s" % (
    "tf", "pair", "trades", "/week", "win%", "$/trade", "%/month", "hold", "folds", "buf"))
for r in rows[:24]:
    print("%-4s 7+%-6d %7d %7.1f %5.1f%% %+10.3f %8.2f%% %5.0fm %-5s %.4f" % (
        r["tf"], r["offset"], r["trades"], r["per_week"], r["win"] or 0,
        r["net"] or 0, r["per_mo"] or 0, r["hold"], r["folds"], r["buffer"]))

print("\nPositive cells: %d of %d" % (sum(1 for r in rows if (r["net"] or 0) > 0), len(rows)))
print("\nTHE 7/9 PAIR THE OWNER ASKED FOR")
for r in rows:
    if r["fast"] == 7 and r["offset"] == 2 and r["buffer"] == 0.0:
        print("  %-4s %5d trades %6.1f/wk  %+.3f/trade  %+.2f%%/mo  folds %s" % (
            r["tf"], r["trades"], r["per_week"], r["net"] or 0, r["per_mo"] or 0,
            r["folds"]))
print("\nOFFSET COMPARISON AT 15m (7/8 vs 7/9 vs 7/10)")
for r in rows:
    if r["tf"] == "15" and r["fast"] == 7 and r["buffer"] == 0.0:
        print("  7/%-3d %5d trades  %+.3f/trade  %+.2f%%/mo" % (
            7 + r["offset"], r["trades"], r["net"] or 0, r["per_mo"] or 0))
