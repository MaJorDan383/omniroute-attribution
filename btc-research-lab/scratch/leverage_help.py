"""Does leverage help, and can a stop keep its drawdown in bounds?

The owner's point (2026-12-07): leverage's large drawdown might be "circumvented by
appropriate stoploss if it has a good enough winrate". That is testable, and it separates
into two mechanisms that this lab supports:

  * size_mode="risk"   qty = equity * risk_pct / 100 / risk_unit
                       -> a stop always costs `risk_pct` of equity. Leverage does NOT
                          enter the size at all; it only shrinks the set of stops the
                          venue can reach (a stop beyond 1/leverage is a liquidation).
  * size_mode="margin" qty = equity * margin_pct% * leverage / price
                       -> leverage sets the notional directly, which is what the owner
                          asked to test. Drawdown scales with it.

The measured question: at each leverage, what does the rule earn, what is the drawdown,
and does it survive the venue's liquidation distance?
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

RULE, TF = "ha_trend", "120"
bars, _ = research._bars(TF, 1500)


def report(label, **kw):
    s = families.run(bars, RULE, params={"n": 3}, stop_atr=kw.pop("stop_atr", 3.0), **kw)
    m = ((s.get("scalp") or {}).get("metrics")) or {}
    d = s.get("drawdown") or {}
    v = s.get("venue") or {}
    n = m.get("trades") or 0
    return {
        "label": label, "lev": v.get("max_leverage"), "trades": n,
        "per_trade": m.get("net_per_trade_usd"), "win": s.get("win_rate"),
        "net": m.get("net_usd"), "dd_pct": d.get("max_pct"),
        "refused": s.get("too_wide") or s.get("skipped"),
        "total_pct": (m.get("net_usd") or 0) / 10.0,
    }


print("RISK SIZING  (qty = equity * risk% / risk_unit; leverage does not size the trade)")
print("%-10s %6s %6s %6s %10s %9s %8s" % ("leverage", "trades", "win%", "refused",
                                          "$/trade", "total", "maxDD"))
for lev in (1, 3, 5, 10, 25):
    r = report("%dx" % lev, max_leverage=lev)
    print("%-10s %6d %6.1f %8s %+10.3f %+8.1f%% %7s%%"
          % ("%dx" % lev, r["trades"], r["win"] or 0, r["refused"] or 0,
             r["per_trade"] or 0, r["total_pct"], r["dd_pct"]))

print()
print("MARGIN SIZING  (qty = equity * margin% * leverage / price; leverage sets notional)")
print("%-10s %6s %6s %10s %9s %8s" % ("leverage", "trades", "win%", "$/trade",
                                      "total", "maxDD"))
for lev in (1, 2, 3, 5, 10):
    r = report("%dx" % lev, size_mode="margin", margin_pct=50.0, max_leverage=lev)
    print("%-10s %6d %6.1f %+10.3f %+8.1f%% %7s%%"
          % ("%dx" % lev, r["trades"], r["win"] or 0, r["per_trade"] or 0,
             r["total_pct"], r["dd_pct"]))
