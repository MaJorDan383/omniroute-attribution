"""What single loss does the owner's sizing imply, and can any rule survive it?

`sma_cross 15m` at 80% of equity and 10x came back "net -100%" with 94,211 signals skipped
as dust. That is not a loss, it is a wipeout: the account reached zero and every remaining
signal was too small to place, so most of the test never traded.

The number that decides this is the loss on ONE stopped trade, as a fraction of equity:

    loss per stop  =  notional/equity  x  stop distance as % of price
                   =  (margin% x leverage)  x  (stop_atr x ATR / price)

At 80% x 10x the notional is 8x the account, so a 1.5% stop costs 12% of equity. Eight
consecutive stops and the account is gone - which is exactly what a rule with a 40% win
rate produces routinely.

This measures that trade-off for the sizings the owner allows, so the survivable band is a
number rather than an opinion.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

RULE, TF = "ha_trend", "120"
bars, _ = research._bars(TF, 1200)
atr = None
from vision_lab import alpha
atr = alpha._atr(bars, 14)
px = bars[-1]["c"]
atr_pct = (sum(atr[-500:]) / 500) / px * 100

print("ha_trend 120m, typical ATR %.3f%% of price" % atr_pct)
print()
print("LOSS ON ONE STOPPED TRADE, as %% of equity (3xATR stop = %.2f%% of price)"
      % (3 * atr_pct))
print("%-12s %10s %12s %14s" % ("sizing", "notional", "loss/stop", "stops to zero"))
for mp, lev in ((50, 5), (80, 5), (50, 10), (80, 10)):
    notional = (mp / 100.0) * lev
    loss = notional * (3 * atr_pct)
    print("%-12s %9.1fx %11.1f%% %13.1f"
          % ("%d%% @ %dx" % (mp, lev), notional, loss, 100.0 / loss))

print()
print("WHAT ACTUALLY HAPPENED, measured")
print("%-14s %8s %10s %10s %s" % ("sizing", "trades", "equity", "net", "survived"))
for mp, lev in ((50, 5), (80, 5), (50, 10), (80, 10)):
    s = families.run(bars, RULE, params={"n": 3}, stop_atr=3.0,
                     size_mode="margin", margin_pct=float(mp), max_leverage=float(lev))
    tl = s.get("trade_list") or []
    m = ((s.get("scalp") or {}).get("metrics")) or {}
    v = s.get("venue") or {}
    eq = [t["equity_at_entry"] for t in tl if t.get("equity_at_entry")] or [1000]
    print("%-14s %8d %10.0f %+9.0f%% %s"
          % ("%d%% @ %dx" % (mp, lev), len(tl), eq[-1], (m.get("net_usd") or 0) / 10.0,
             "yes" if eq[-1] > 1.0 else "WIPED OUT (dust %s)" % v.get("skipped_dust")))
