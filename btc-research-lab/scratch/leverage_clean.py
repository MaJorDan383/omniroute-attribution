"""Separate the three things that were tangled in the 10x row.

At 10x with margin_pct=50, the requested notional is 0.50 * 10 = 5.0x the account. The
venue ceiling clamps anything above max_leverage x equity, so those trades are scaled
DOWN - which is why 10x appeared to earn a third of 5x. That is not leverage failing, it
is the position being silently reduced.

The clean test holds the REQUESTED notional constant and varies only leverage, so the only
thing changing is how much room the stop has before liquidation.

Constant notional is also the honest way to answer the owner's question, because the claim
is "leverage's drawdown can be circumvented by an appropriate stop" - and whether that is
true depends entirely on whether the stop is reachable at that leverage.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

RULE, TF = "ha_trend", "120"
bars, _ = research._bars(TF, 1500)
TARGET_NOTIONAL = 1.0        # 1x the account, held constant across every row


def measure(lev, stop_atr):
    # margin_pct chosen so margin_pct% * lev == TARGET_NOTIONAL exactly
    margin_pct = TARGET_NOTIONAL / lev * 100.0
    s = families.run(bars, RULE, params={"n": 3}, stop_atr=stop_atr,
                     size_mode="margin", margin_pct=margin_pct, max_leverage=lev)
    m = ((s.get("scalp") or {}).get("metrics")) or {}
    v = s.get("venue") or {}
    scaled = v.get("size_capped_share")
    return {
        "trades": m.get("trades") or 0, "win": s.get("win_rate") or 0,
        "per": m.get("net_per_trade_usd") or 0,
        "total": (m.get("net_usd") or 0) / 10.0,
        "scaled": scaled, "refused": s.get("too_wide") or 0,
        "lev_used": v.get("max_leverage"),
    }


print("CONSTANT 1x NOTIONAL, varying leverage only (margin_pct = 100/lev)")
print("%-5s %-8s %6s %6s %9s %9s %8s %8s" % (
    "lev", "stop", "trades", "win%", "$/trade", "total", "scaled", "refused"))
for lev in (1, 2, 4, 5, 10):
    for stop in (3.0, 5.0):
        r = measure(lev, stop)
        print("%-5s %-8s %6d %6.1f %+9.3f %+8.1f%% %7s%% %8s"
              % ("%dx" % lev, "%.0fxATR" % stop, r["trades"], r["win"], r["per"],
                 r["total"], r["scaled"], r["refused"]))

print()
print("THE OWNER'S QUESTION: is the stop still reachable?")
print("%-5s %10s %12s %s" % ("lev", "liquidate at", "stop distance", "reachable"))
for lev in (1, 2, 3, 5, 10):
    liq = 100.0 / lev
    for stop_pct in (2.0, 5.0):
        ok = stop_pct < liq
        if stop_pct == 2.0:
            print("%-5s %9.1f%% %11.1f%%  %s (2%% stop)"
                  % ("%dx" % lev, liq, stop_pct, "yes" if ok else "NO - liquidated first"))
for lev in (1, 2, 3, 5, 10):
    liq = 100.0 / lev
    print("%-5s %9.1f%% %11.1f%%  %s (5%% stop)"
          % ("%dx" % lev, liq, 5.0, "yes" if 5.0 < liq else "NO - liquidated first"))
