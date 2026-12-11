"""Is the 10x cap enforced - and does leverage actually help?

The owner's question (2026-12-07): "Has the 10x leverage rule for starts been enforced,
or not because it has large drawdown that can be circumvented by appropriate stoploss if
it has a good enough winrate".

Two separate questions, and they have different answers:

  A. IS THE CAP ENFORCED?  This is mechanical and checkable.
  B. DOES LEVERAGE HELP?    This must be measured, and the answer depends on how the
                            account bleeds when a stop is hit.

B is the interesting one. Risk-based sizing (`qty = equity * risk_pct / 100 / risk_unit`)
sizes the position so a stop costs exactly `risk_pct` of equity. That means the account
loses the SAME dollars per stopped trade whatever the stop width. Leverage changes how
much notional you can carry for that fixed risk - which changes how much profit a winning
trade makes, and how much room the stop has before the venue liquidates you.

So the question "does 10x help" is really: at 10x, does the rule still fit inside its
stop before liquidation, and does the extra notional earn more than the extra
liquidation risk costs?
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

# ---------------------------------------------------------------- A. the cap itself
print("A. IS THE 10x CAP ENFORCED?")
print("   MAX_LEVERAGE constant:", families.MAX_LEVERAGE)
print()

# ask the simulator for 25x on a rule that trades, and see what it reports
bars, _ = research._bars("120", 800)
for asked in (1, 3, 10, 25, 100):
    try:
        s = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=3.0,
                         max_leverage=asked)
        m = ((s.get("scalp") or {}).get("metrics")) or {}
        v = s.get("venue") or {}
        print("   asked %3dx -> simulator used %sx  (trades %s)"
              % (asked, v.get("max_leverage"), m.get("trades")))
    except Exception as exc:
        print("   asked %3dx -> ERROR %s" % (asked, exc))

print()
print("B. DOES LEVERAGE ACTUALLY HELP?")
print("   risk-based sizing: qty = equity * risk_pct / 100 / risk_unit")
print("   so a stop always costs the same dollars, whatever the stop width.")
print()

# The binding constraint is `too_wide`: a stop wider than 1/leverage is a liquidation
# before the stop. This counts how many signals each leverage level must refuse.
print("   %-8s %8s %8s %12s" % ("rate", "notional", "liquidation", "stop refused?"))
for lev in (1, 2, 3, 5, 10):
    liq_dist = 1.0 / lev                       # adverse move that liquidates
    # a 3xATR stop at BTC's typical 2h ATR is ~2% of price
    for atr_pct in (0.02, 0.05):
        verdict = "REFUSED" if atr_pct >= liq_dist else "ok"
        if atr_pct == 0.02:
            print("   %-8s %8.2f %11.1f%%  %s (2%% stop)"
                  % ("%dx" % lev, float(lev), liq_dist * 100, verdict))
