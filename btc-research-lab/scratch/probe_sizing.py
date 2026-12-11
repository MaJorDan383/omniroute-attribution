"""What shrinks a scalp's risk unit from the intended $10?

Sizing is qty = equity * risk_pct/100 / stop_distance, then floored to the
venue's lot step. So risk_usd should be exactly $10 (1% of $1,000). Measured
mean is $2.48, minimum 4.5 cents. Print the binding constraint per trade.
"""
import sys
from collections import Counter

sys.path.insert(0, ".")
from vision_lab import data, families, venue  # noqa: E402

bars = data.load_csv(data.fetch("PIONEX:BTCUSDT.P", "15", 2000))
spec = venue.specs("BTCUSDT")
print("venue spec:", spec)

for fam, stop in (("psar", 8.0), ("liquidity_sweep", 8.0), ("bb_walk", 8.0)):
    sim = families.run(bars, fam, params=families.FAMILIES[fam][1], stop_atr=stop)
    tl = sim["trade_list"]
    print("\n--- %s 15m stop %sxATR  trades %d" % (fam, stop, len(tl)))
    print("  venue:", {k: sim["venue"].get(k) for k in
                       ("capped", "skipped_dust", "too_wide", "min_notional", "base_step")})

    rows = []
    for t in tl:
        eq, ru, q = t.get("equity_at_entry"), t.get("risk_usd"), t.get("qty")
        if not eq or not ru:
            continue
        rows.append((eq, ru, q, ru / (eq * 0.01), eq * 0.01))
    if not rows:
        print("  no sized rows")
        continue
    frac = sorted(r[3] for r in rows)
    print("  risk / intended risk ($10 on $1,000):  "
          "min %.3f  p10 %.3f  median %.3f  p90 %.3f  max %.3f"
          % (frac[0], frac[int(0.1 * len(frac))], frac[len(frac) // 2],
             frac[int(0.9 * len(frac))], frac[-1]))
    qtys = Counter(round(r[2], 6) for r in rows)
    print("  most common quantities:", qtys.most_common(4))
    under = [r for r in rows if r[3] < 0.95]
    print("  trades sized below 95%% of intent: %d of %d (%.0f%%)"
          % (len(under), len(rows), 100.0 * len(under) / len(rows)))
    if under:
        print("  sample: equity %.0f  risk_unit->risk_usd %.3f (intended %.2f)  qty %.6f"
              % (under[0][0], under[0][1], under[0][4], under[0][2]))
    # is it the lot step? qty * step should be an exact multiple
    st = float(spec.get("base_step") or 0)
    if st:
        off = [r[2] / st for r in rows if st and abs((r[2] / st) - round(r[2] / st)) > 1e-6]
        print("  quantities not a multiple of step %.6f: %d" % (st, len(off)))
