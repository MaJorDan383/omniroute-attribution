"""Pin the owner's new objective so the lab cannot drift back to the scarcer scalp bar."""
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "tests_regress.py"

TEST = '''# --------------- 5u the bar is the owner's: a few trades a week, money, not years
def test_weekday_objective() -> None:
    """The objective changed on 2026-12-02 and every surface must agree.

    Scalping is no longer required. The bar is: 0.5-20 trades a week, positive after
    costs, at least 20% a year, and not dependent on one stretch of history. A scalp-only
    gate graded 43 fast rules and let 3 through, which is how the lab spent days chasing
    a target the owner had already left behind.
    """
    from vision_lab import grade, inventory, research

    check("bar:trade-rate", grade.MIN_TRADES_PER_WEEK == 0.5
          and grade.MAX_TRADES_PER_WEEK == 20.0,
          "the per-week window moved: %s-%s" % (grade.MIN_TRADES_PER_WEEK,
                                                grade.MAX_TRADES_PER_WEEK))
    check("bar:annual-floor", grade.MIN_ANNUAL_RETURN_PCT >= 15.0,
          "a rule needing decades to double would pass")
    check("bar:sample-floor", grade.MIN_TRADES >= 20, "too few trades to grade")

    # a rule that makes money slowly must pass; one that only works in one regime must not
    good = {"family": "x", "timeframe": "60", "folds_positive": 4, "folds_total": 6,
            "scalp": {"metrics": {"trades": 300, "trades_per_day": 0.5,
                                   "net_per_trade_usd": 1.5, "net_usd": 450.0,
                                   "span_days": 365.0}}}
    g = grade.grade(good)
    check("bar:passes-a-good-rule", g["passes"], str(g["reasons"]))
    check("bar:states-annual", (g["annual_return_pct"] or 0) > 40,
          "annualised wrong: %s" % g["annual_return_pct"])

    bad = {**good, "folds_positive": 1,
           "scalp": {"metrics": {**good["scalp"]["metrics"], "net_per_trade_usd": -0.2}}}
    check("bar:rejects-loser", not grade.grade(bad)["passes"], "a losing rule passed")

    # the surfaces that report it must agree
    note = inventory.weekday_grade_note()
    check("bar:report-speaks-it", "a week" in note, note[:90])
    board = grade.board(research.load())
    check("bar:board-runs", isinstance(board, list), "the board did not run")
    if board:
        check("bar:board-sorted", board[0]["annual_return_pct"]
              == max(b["annual_return_pct"] or 0 for b in board),
              "the board is not sorted by annual return")
        check("bar:board-passes-only", all(b["passes"] for b in board),
              "an entry that failed the bar is on the board")


'''

ANCHOR = "# ---------------- 5q a spec is measured by the harness"
REGISTER = "        test_cost_model_and_budget()"


def main() -> int:
    src = TESTS.read_text(encoding="utf-8")
    if "test_weekday_objective" in src:
        print("already pinned")
        return 0
    src = src.replace(ANCHOR, TEST + ANCHOR, 1)
    src = src.replace(REGISTER, REGISTER + "\n        test_weekday_objective()", 1)
    TESTS.write_text(src, encoding="utf-8", newline="")
    print("pinned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
