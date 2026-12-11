"""At which leverage does Pionex liquidate before the stop is reached?

The margin-sizing table showed total return rising 1x->5x (130% -> 947%) then COLLAPSING
at 10x (337%). That is the signature of liquidation: the account is closed at 1/leverage
of adverse move, which is a LOSS the stop never gets to cap.

This walks the equity curve at each leverage and reports the honest drawdown plus how many
trades ended in liquidation rather than at their stop.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

RULE, TF = "ha_trend", "120"
bars, _ = research._bars(TF, 1500)

print("%-6s %7s %8s %10s %9s %10s %10s" % (
    "lev", "trades", "win%", "$/trade", "total", "maxDD", "liq'd"))
for lev in (1, 2, 3, 5, 10):
    s = families.run(bars, RULE, params={"n": 3}, stop_atr=3.0,
                     size_mode="margin", margin_pct=50.0, max_leverage=lev)
    m = ((s.get("scalp") or {}).get("metrics")) or {}
    trades = s.get("trade_list") or []
    # the equity curve, so drawdown is measured not guessed
    eq = [t.get("equity_after") for t in trades if t.get("equity_after") is not None]
    peak, dd = -1e18, 0.0
    for v in eq:
        peak = max(peak, v)
        if peak > 0:
            dd = max(dd, (peak - v) / peak * 100)
    kinds = {}
    for t in trades:
        kinds[t.get("exit_kind")] = kinds.get(t.get("exit_kind"), 0) + 1
    liq = kinds.get("liquidation") or kinds.get("liquidated") or 0
    print("%-6s %7d %8.1f %+10.3f %+8.1f%% %9.1f%% %10d"
          % ("%dx" % lev, m.get("trades") or 0, s.get("win_rate") or 0,
             m.get("net_per_trade_usd") or 0,
             (m.get("net_usd") or 0) / 10.0, dd, liq))
    if lev == 10:
        print("   exit kinds at 10x:", kinds)
        print("   final equity: %.2f (started 1000)" % (eq[-1] if eq else float("nan")))
