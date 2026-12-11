"""Make the live signal state the sizing the owner actually chose.

The watcher computed `risk_usd = equity * risk_pct/100` and printed "risking N% = $X".
Under margin sizing that is the wrong sentence: the position is sized from margin x
leverage, and what the owner chose is "80% of my account at 10x", not "1% risked". The
stop still caps the loss, so both numbers matter - but the line has to name the choice that
produced the size, or the alert describes a decision nobody made.
"""
from pathlib import Path

W = Path("vision_lab/watch.py")
s = W.read_text(encoding="utf-8")

OLD = '''    risk_unit = abs(price - stop)
    risk_usd = live["equity_usdt"] * live["risk_pct"] / 100
    qty = risk_usd / risk_unit if risk_unit else 0.0
    notional = qty * price'''

NEW = '''    risk_unit = abs(price - stop)
    # Sizing follows the mode the owner selected (settings.size_mode, 2026-12-09). Under
    # margin sizing the position is margin% x leverage x equity and does NOT depend on the
    # stop; under risk sizing the stop sets the size. Printing one formula for both was
    # how the alert kept saying "risking 1%" long after the lab moved to 80% at 10x.
    equity = live["equity_usdt"]
    size_mode = str(live.get("size_mode") or "risk").lower()
    if size_mode == "margin":
        margin_pct = float(live.get("margin_pct") or 80.0)
        leverage = float(live.get("max_leverage") or 10.0)
        notional = equity * (margin_pct / 100.0) * leverage
        qty = notional / price if price else 0.0
        # What the stop actually costs at this size, which the owner still needs to see -
        # a wide stop at 8x notional can lose far more than 1% of the account.
        risk_usd = qty * risk_unit
        size_line = (f"size: {qty:.4f} BTC ≈ {notional:,.0f} USDT "
                     f"({notional / equity:.2f}x equity = {margin_pct:g}% margin at "
                     f"{leverage:g}x; stop costs {risk_usd:,.2f} USDT = "
                     f"{risk_usd / equity * 100:.1f}% of equity)")
    else:
        risk_usd = equity * live["risk_pct"] / 100
        qty = risk_usd / risk_unit if risk_unit else 0.0
        notional = qty * price
        size_line = (f"size: {qty:.4f} BTC ≈ {notional:,.0f} USDT "
                     f"({notional / equity:.2f}x equity, risking "
                     f"{live['risk_pct']:g}% = {risk_usd:.2f} USDT)")'''

assert OLD in s, "sizing block not found"
s = s.replace(OLD, NEW, 1)

OLD_LINE = '''        f"size: {qty:.4f} BTC ≈ {notional:,.0f} USDT ({notional/live['equity_usdt']:.2f}x equity, "
        f"risking {live['risk_pct']:g}% = {risk_usd:.2f} USDT)\\n"'''
NEW_LINE = '''        f"{size_line}\\n"'''
assert OLD_LINE in s, "size line not found"
s = s.replace(OLD_LINE, NEW_LINE, 1)

W.write_text(s, encoding="utf-8", newline="")
print("watch: signal states margin x leverage, and the stop's real cost")
