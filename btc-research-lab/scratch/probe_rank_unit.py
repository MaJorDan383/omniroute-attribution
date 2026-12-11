"""Is 'closest to working' ranked by edge or by position size?

net_per_trade_usd is dollars on a $1,000 book at 1% risk, so it moves with the
stop width (wider stop -> smaller notional -> smaller dollars) and with the 10x
leverage cap. Two rules with identical skill can therefore differ 5x in dollars.

This prints, for every scalp-shaped family/timeframe cell, the size-free numbers
beside the dollar one and tests whether the ordering agrees. Read-only.
"""
import sys

sys.path.insert(0, ".")
from vision_lab import research  # noqa: E402

rows = [r for r in research.load() if r.get("trades") and (r.get("scalp") or {}).get("metrics")]

cells = {}
for r in rows:
    m = r["scalp"]["metrics"]
    fam, tf = r.get("family"), str(r.get("timeframe"))
    tpd = m.get("trades_per_day") or 0
    hold = m.get("median_hold_minutes")
    if not (tpd >= 2.0 and hold is not None and hold <= 240.0) or (m.get("trades") or 0) < 40:
        continue
    npt = m.get("net_per_trade_usd")
    if npt is None:
        continue
    key = (fam, tf)
    if key not in cells or npt > cells[key]["net_pt"]:
        cells[key] = {"fam": fam, "tf": tf, "net_pt": npt,
                      "avg_r": r.get("avg_r"), "trades": m["trades"], "tpd": tpd,
                      "hold": hold, "gross_pt": m.get("gross_per_trade_usd"),
                      "fees_pt": (m.get("fees_usd") or 0) / m["trades"],
                      "stop": r.get("stop_atr")}

print("scalp-shaped cells (best reading each):", len(cells))
by_money = sorted(cells.values(), key=lambda c: -c["net_pt"])
by_r = sorted(cells.values(), key=lambda c: -(c["avg_r"] or -9))

print("\nrank  by MONEY per trade            by R per trade (size-free)")
for i in range(8):
    a, b = by_money[i], by_r[i]
    print(" %2d   %-14s %-4s %+7.3f USD   |  %-14s %-4s %+6.3f R"
          % (i + 1, a["fam"], a["tf"], a["net_pt"], b["fam"], b["tf"], b["avg_r"] or 0))

# Does the money ranking track R at all? Spearman on the common set.
pairs = [(c["net_pt"], c["avg_r"]) for c in cells.values() if c["avg_r"] is not None]
n = len(pairs)
if n > 3:
    def rank(v):
        s = sorted(range(len(v)), key=lambda i: v[i])
        out = [0] * len(v)
        for pos, i in enumerate(s):
            out[i] = pos
        return out
    rx, ry = rank([p[0] for p in pairs]), rank([p[1] for p in pairs])
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    print("\nrank correlation between money/trade and R/trade: %.3f  (n=%d)" % (num / den, n))
    # how far apart can two cells be in money for the same R band?
    print("\nspread of dollars per trade at similar R (R in [-0.050,-0.020]):")
    band = [c for c in cells.values() if c["avg_r"] is not None and -0.05 <= c["avg_r"] <= -0.02]
    if band:
        lo = min(band, key=lambda c: c["net_pt"])
        hi = max(band, key=lambda c: c["net_pt"])
        print("   same R band: %-14s %-4s R %+.3f -> %+.3f USD   vs   %-14s %-4s R %+.3f -> %+.3f USD"
              % (lo["fam"], lo["tf"], lo["avg_r"], lo["net_pt"],
                 hi["fam"], hi["tf"], hi["avg_r"], hi["net_pt"]))

print("\nstop width vs dollars lost, the three 'closest' cells:")
for c in by_money[:6]:
    print("   %-14s %-4s stop %s xATR  trades %5d  R %+.3f  net %+.3f USD  gross %+.4f  fees %.4f"
          % (c["fam"], c["tf"], c["stop"], c["trades"], c["avg_r"] or 0, c["net_pt"],
             c["gross_pt"] or 0, c["fees_pt"]))
