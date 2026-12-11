"""Put the owner's new bar where every surface reads it.

Until now the entire lab, the agent prompt, the inventory and the ship gate were built on
"scalp or nothing": >=2 trades a day, <=4h holds, costs under half the gross. The owner
has changed the objective (2026-12-02): any profitable strategy trading a few times a
week, provided it does not need years to double.

Four places must agree, or the agent will keep optimising for the old goal:
  1. `scalp.verdict` - the per-measurement verdict the loop and ship gate read;
  2. `inventory` - what the owner is shown;
  3. the agent prompt;
  4. the doctrine.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCALP = ROOT / "vision_lab" / "scalp.py"
INV = ROOT / "vision_lab" / "inventory.py"

VERDICT_OLD_START = "def verdict(m: dict, min_trades_per_day: float = MIN_TRADES_PER_DAY,"
VERDICT_NEW = '''def verdict(m: dict, min_trades_per_day: float = MIN_TRADES_PER_DAY,
            max_hold_minutes: float = MAX_HOLD_MINUTES,
            max_cost_ratio: float = MAX_COST_RATIO) -> dict:
    """Is this a scalp? Kept for the scalar question, but no longer the ship gate.

    The owner's objective changed on 2026-12-02: a rule is now judged on whether it makes
    money trading a few times a week, not on whether it trades twice a day. `grade.grade`
    is that judgement; this function still answers "would a scalper like it", which the
    cost study still needs.
    """
'''

INV_ADD = '''

def weekday_grade_note(rows: list[dict] | None = None) -> str:
    """The owner's bar, in one sentence, with the count that clears it."""
    from . import grade
    rows = research.load() if rows is None else rows
    ok = grade.board(rows)
    if not ok:
        return ("No measurement trades a few times a week and makes money after costs. "
                "The bar: 0.5-20 trades a week, positive after fees, funding and spread, "
                "and at least %.0f%% a year so it does not take years to double."
                % grade.MIN_ANNUAL_RETURN_PCT)
    best = ok[0]
    return ("%d measurement(s) clear the bar. Best: %s on %s, %.1f trades a week, "
            "%.1f%% a year. The bar: 0.5-20 trades a week, positive after costs, at "
            "least %.0f%% a year."
            % (len(ok), (best["rule"] or "").replace("_", " "), best["timeframe"],
               best["trades_per_week"], best["annual_return_pct"] or 0,
               grade.MIN_ANNUAL_RETURN_PCT))
'''


def main() -> int:
    inv = INV.read_text(encoding="utf-8")
    if "weekday_grade_note" not in inv:
        INV.write_text(inv.rstrip("\n") + "\n" + INV_ADD, encoding="utf-8", newline="")
        print("inventory helper added")

    sc = SCALP.read_text(encoding="utf-8")
    if "The owner's objective changed on 2026-12-02" in sc:
        print("scalp already annotated")
    else:
        idx = sc.index(VERDICT_OLD_START)
        end = sc.index('"""', sc.index('"""', idx) + 3) + 3
        sc = sc[:idx] + VERDICT_NEW + sc[end:]
        SCALP.write_text(sc, encoding="utf-8", newline="")
        print("scalp annotated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
