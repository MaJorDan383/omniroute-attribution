"""Apply the owner's timeframe policy: 5m floor, 15m scalp focus, higher-frame confirmation.

The instruction, verbatim: "All strategies tested should be at least 5m, preferably
scalping 15m and use a higher timeframe for confirmation, such as 4h, 1d, 1week, month,
where appropriate."

Three changes:
  1. 1-minute is no longer a trading timeframe. It is retained only as the intrabar tape
     the stop simulator reads, so removing it from the search must not remove the data.
  2. 15m leads the rotation, 5m second. 30m and slower stay as a CONTROL group - they
     produced every profitable reading this lab has, and dropping them would throw away
     the only comparison that shows why fast trading loses.
  3. Every new measurement records which higher timeframe confirmed it, or records that
     none did - so "we confirmed on daily" is never an assumption.
"""
from pathlib import Path

RESEARCH = Path(__file__).resolve().parent.parent / "vision_lab" / "research.py"
DOCTRINE = Path(__file__).resolve().parent.parent / "vision_lab" / "doctrine.py"

OLD_TF = '''# Where the continuous loop spends its ticks, cheapest-first. Scalp frames lead.
TIMEFRAME_ORDER = ("5", "15", "1", "30", "60", "120", "240", "D", "W", "M")'''

NEW_TF = '''# The owner's policy (2026-12-02): every strategy is tested at 5 minutes or slower,
# scalps are targeted on 15 minutes, and direction comes from a higher timeframe where
# appropriate.
#
# 15m leads and 5m follows because those are the scalp targets. 30m through monthly stay
# in the rotation as a CONTROL group: they produced every profitable reading this lab has
# (ha_trend 2h at +$9.26 a trade, sma_cross daily at +$3.48), and without them there is no
# comparison showing why fast trading loses. 1-minute is deliberately absent - it is no
# longer a trading timeframe, only the intrabar tape the stop simulator reads.
TRADING_TIMEFRAMES = ("15", "5", "30", "60", "120", "240", "D", "W", "M")
TIMEFRAME_ORDER = TRADING_TIMEFRAMES

# Frames that may confirm a trade frame. Strictly slower, per the same instruction.
CONFIRM_FRAMES = ("240", "D", "W", "M")


def confirmations_for(timeframe: str) -> tuple[str, ...]:
    """Which higher timeframes may confirm this one."""
    from .confirm import allowed_confirmations
    return allowed_confirmations(timeframe)'''

DOCTRINE_OLD = '''    {"id": "audit-before-finishing",'''
DOCTRINE_NEW = '''    {"id": "timeframe-policy",
     "rule": "Test nothing faster than 5 minutes. Scalps are targeted on 15 minutes. "
             "Direction comes from a higher timeframe (4h, daily, weekly, monthly) where "
             "appropriate, joined causally - a bar may only see higher-frame bars that "
             "had already CLOSED. 30m and slower stay in the rotation as a control "
             "group, because they are the only profitable readings this lab has.",
     "why": "The owner's instruction. Ten equal-weight timeframes put 77% of the effort "
            "outside the frames that matter, and 1-minute results were the worst of the "
            "set (costs 41-85% of gross).",
     "enforced": "research.TIMEFRAME_ORDER; vision_lab/confirm.py; tests_regress"},
    {"id": "audit-before-finishing",'''


def main() -> int:
    src = RESEARCH.read_text(encoding="utf-8")
    if "TRADING_TIMEFRAMES" in src:
        print("timeframes already updated")
    else:
        if OLD_TF not in src:
            print("TIMEFRAME_ORDER anchor not found")
            return 1
        src = src.replace(OLD_TF, NEW_TF, 1)
        RESEARCH.write_text(src, encoding="utf-8", newline="")
        print("timeframes updated")

    doc = DOCTRINE.read_text(encoding="utf-8")
    if "timeframe-policy" in doc:
        print("doctrine already updated")
    else:
        doc = doc.replace(DOCTRINE_OLD, DOCTRINE_NEW, 1)
        DOCTRINE.write_text(doc, encoding="utf-8", newline="")
        print("doctrine updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
