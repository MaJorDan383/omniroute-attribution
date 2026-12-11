"""Where does a scalp cell's money go? gross per trade vs each cost leg on the
registry's scalp-shaped rows. Read-only."""
import json
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402

rows = research.load()
print("rows read:", len(rows))

pick, bad = [], []
for r in rows:
    if not r.get("trades"):
        continue
    sc = r.get("scalp") or {}
    m = sc.get("metrics") or {}
    if not m.get("trades"):
        continue
    missing = [k for k in ("net_per_trade_usd", "trades_per_day", "median_hold_minutes",
                           "cost_ratio", "gross_per_trade_usd") if k not in m]
    if missing:
        bad.append((r.get("family"), r.get("timeframe"), missing))
    v = sc.get("verdict") or {}
    pick.append({
        "family": r.get("family"), "tf": str(r.get("timeframe")),
        "trades": m.get("trades"), "tpd": m.get("trades_per_day"),
        "hold": m.get("median_hold_minutes"),
        "gross_pt": m.get("gross_per_trade_usd"),
        "fees_pt": (m.get("fees_usd") or 0) / m["trades"],
        "fund_pt": (m.get("funding_usd") or 0) / m["trades"],
        "net_pt": m.get("net_per_trade_usd"),
        "scalp": v.get("scalp"),
        "fill": (r.get("venue") or {}).get("fill") or r.get("fill_arm"),
    })

print("metric blocks missing a key scalp.verdict() indexes directly:", len(bad))
for b in bad[:10]:
    print("   ", b)

# "scalp-shaped" is the SHAPE (frequency + hold), not the verdict: the verdict
# folds in per-trade profitability, so using it here would hide every cell whose
# gross edge exists and whose costs eat it - the exact population in question.
for p in pick:
    p["shape"] = bool((p["tpd"] or 0) >= 2.0 and (p["hold"] or 1e9) <= 240.0) and p["trades"] >= 40

scalpish = [p for p in pick if p["shape"]]
scalpish.sort(key=lambda p: -(p["net_pt"] or -9))
print("\nscalp-SHAPED cells: %d | gross-positive: %d | gross-positive AND net-positive: %d"
      % (len(scalpish), len([p for p in scalpish if (p["gross_pt"] or 0) > 0]),
         len([p for p in scalpish if (p["gross_pt"] or 0) > 0 and (p["net_pt"] or 0) > 0])))
print("net-positive scalp-shaped: %d"
      % len([p for p in scalpish if (p["net_pt"] or 0) > 0]))

print("\nALL scalp-shaped, ranked by net/trade (worst->best)")
print("%-16s %-4s %7s %6s %7s %9s %8s %8s %9s" %
      ("family", "tf", "trades", "t/day", "hold_m", "gross", "fees", "fund", "NET"))
for p in reversed(scalpish):
    print("%-16s %-4s %7d %6.1f %7.0f %9.4f %8.4f %8.4f %9.4f" %
          (p["family"], p["tf"], p["trades"], p["tpd"] or 0, p["hold"] or 0,
           p["gross_pt"] or 0, p["fees_pt"], p["fund_pt"], p["net_pt"] or 0))
