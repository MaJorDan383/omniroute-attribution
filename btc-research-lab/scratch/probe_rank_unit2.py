"""Is 'closest to working' ranked by edge, or by how big a position the rule
happens to size? And is the dollar figure even consistent with the R figure?

Facts being tested:
  * a row's `avg_r` is GROSS (price move), while its folds are NET. Mixing them
    would be my own error, so net R is rebuilt here from the folds.
  * net_per_trade_usd is dollars on a $1,000 book at 1% risk, so if sizing were
    honest it should equal net R x $10. Where it does not, the leverage cap or
    the stop width is moving the number, not the rule.

Read-only.
"""
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402

rows = [r for r in research.load() if r.get("trades") and (r.get("scalp") or {}).get("metrics")]


def net_r_of(r):
    """Per-trade R after both legs, rebuilt from the folds (the row's avg_r is gross)."""
    folds = r.get("folds") or []
    tot = sum((f.get("trades") or 0) for f in folds)
    if not tot:
        return None
    s = 0.0
    for f in folds:
        if f.get("sum_r_net") is not None:
            s += f["sum_r_net"]
        else:
            s += (f.get("mean_r") or 0.0) * (f.get("trades") or 0)
    return s / tot


cells = {}
for r in rows:
    m = r["scalp"]["metrics"]
    fam, tf = r.get("family"), str(r.get("timeframe"))
    tpd = m.get("trades_per_day") or 0
    hold = m.get("median_hold_minutes")
    if not (tpd >= 2.0 and hold is not None and hold <= 240.0) or (m.get("trades") or 0) < 40:
        continue
    npt = m.get("net_per_trade_usd")
    nr = net_r_of(r)
    if npt is None or nr is None:
        continue
    key = (fam, tf)
    if key not in cells or npt > cells[key]["net_pt"]:
        cells[key] = {"fam": fam, "tf": tf, "net_pt": npt, "net_r": nr,
                      "gross_r": r.get("avg_r"), "trades": m["trades"], "tpd": tpd,
                      "hold": hold, "stop": r.get("stop_atr"),
                      "gross_pt": m.get("gross_per_trade_usd"),
                      "fees_pt": (m.get("fees_usd") or 0) / m["trades"]}

print("scalp-shaped cells (best reading each):", len(cells), "\n")
print("%-16s %-4s %6s %7s %7s %8s %8s %7s" %
      ("family", "tf", "stop", "trades", "netR", "grossR", "netUSD", "USD/R"))
for c in sorted(cells.values(), key=lambda c: -c["net_r"]):
    usd_per_r = (c["net_pt"] / c["net_r"]) if c["net_r"] else float("nan")
    print("%-16s %-4s %6s %7d %+7.3f %+7.3f %+8.3f %8.2f" %
          (c["fam"], c["tf"], c["stop"], c["trades"], c["net_r"], c["gross_r"] or 0,
           c["net_pt"], usd_per_r))

print("\nIf a trade risks $10 (1% of a $1,000 book), USD/R should be 10.")
vals = [c["net_pt"] / c["net_r"] for c in cells.values() if c["net_r"]]
vals.sort()
print("   USD per R actually observed: min %.2f  median %.2f  max %.2f  (n=%d)"
      % (vals[0], vals[len(vals) // 2], vals[-1], len(vals)))

by_money = sorted(cells.values(), key=lambda c: -c["net_pt"])
by_r = sorted(cells.values(), key=lambda c: -c["net_r"])
print("\nrank  ranked by MONEY per trade        ranked by NET R per trade")
for i in range(10):
    a, b = by_money[i], by_r[i]
    print(" %2d   %-14s %-4s %+7.3f USD   |  %-14s %-4s %+6.3f R"
          % (i + 1, a["fam"], a["tf"], a["net_pt"], b["fam"], b["tf"], b["net_r"]))

n = len(cells)
def rank(v):
    s = sorted(range(len(v)), key=lambda i: v[i])
    out = [0] * len(v)
    for pos, i in enumerate(s):
        out[i] = pos
    return out
xs = [c["net_pt"] for c in cells.values()]
ys = [c["net_r"] for c in cells.values()]
rx, ry = rank(xs), rank(ys)
mx, my = sum(rx) / n, sum(ry) / n
num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
print("\nrank correlation money/trade vs NET R/trade: %.3f (n=%d)" % (num / den, n))
