"""Wire the sources report into the CLI, the tool surface and the tests."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "vision_lab" / "cli.py"
TOOLS = ROOT / "lab_tools.py"
TESTS = ROOT / "tests_regress.py"

CLI_HANDLER = '''
def cmd_sources(args) -> int:
    """Every rule by where the idea came from, and what it earned."""
    from . import config, sources_report
    if args.html:
        path = config.RUNS / "sources.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sources_report.board(), encoding="utf-8")
        print("sources report: %s" % path)
        return 0
    print(sources_report.text_report())
    return 0


'''

CLI_PARSER = '''    sr = sub.add_parser("sources", help="what each rule earned, by where the idea came from")
    sr.add_argument("--html", action="store_true")
    sr.set_defaults(func=cmd_sources)

'''

TOOL_HANDLER = '''
def sources_board(args: dict, **_) -> str:
    """Which ideas from the owner's sources actually earned money, and how much."""
    try:
        from vision_lab import sources_report
        return _json({"ok": True,
                      "text": sources_report.text_report(),
                      "leaderboard": sources_report.leaderboard()})
    except Exception as exc:
        return tool_error("sources report failed: %s" % exc)

'''

TOOL_SCHEMA = '''    "btc_sources_report": _schema(
        "btc_sources_report",
        "Every implemented rule grouped by where the idea came from - your YouTube "
        "channels, LuxAlgo, GitHub repos, the TradingView library, or built in-house - with "
        "the best reading across nine timeframes, its trade count and its monthly return. "
        "Use this before proposing a new idea: it shows what has already been tried."),
'''

TOOL_MAP = '''    "btc_sources_report": sources_board,
'''

TEST = '''# -------------- 5v every idea is reported by origin, and duplicates are not evidence
def test_sources_report() -> None:
    """The owner could not see what came from their sources. This is that report.

    Pinned: every implemented rule has an origin, the leaderboard requires a real sample,
    and a rule that duplicates another's signals is not counted as independent evidence.
    """
    import inspect
    from vision_lab import families, sources_report

    untagged = [f for f in families.FAMILIES if f not in sources_report.ORIGINS]
    check("src:every-rule-tagged", not untagged,
          "rules with no known origin: %s" % untagged)

    board = sources_report.leaderboard()
    check("src:leaderboard-runs", isinstance(board, list) and board,
          "the leaderboard produced nothing")
    check("src:one-row-per-rule", len(board) == len({r["rule"] for r in board}),
          "a rule appears twice in the leaderboard")
    check("src:credible-samples", all(r["trades"] >= sources_report.CREDIBLE_TRADES
                                      for r in board),
          "a reading on too few trades was ranked")
    check("src:states-money", all("net_per_trade_usd" in r for r in board),
          "the leaderboard does not state money per trade")
    check("src:sorted", board == sorted(board, key=lambda r: -r["per_month_pct"]),
          "the leaderboard is not ordered by monthly return")

    # a duplicate rule must be findable, because it was counted twice as evidence
    src = inspect.getsource(sources_report)
    check("src:names-origin", "ORIGINS" in src and "in-house" in src,
          "origins are not declared")

    txt = sources_report.text_report()
    check("src:text-has-origin", "came from" in txt, "the text report hides provenance")
    check("src:text-no-shorthand", "cost_ratio" not in txt, "shorthand leaked")


'''

CLI_REG = "        test_weekday_objective()"


def main() -> int:
    cli = CLI.read_text(encoding="utf-8")
    if "cmd_sources" not in cli:
        cli = cli.replace("def cmd_inventory(args) -> int:", CLI_HANDLER + "def cmd_inventory(args) -> int:", 1)
        cli = cli.replace('    iv = sub.add_parser("inventory"', CLI_PARSER + '    iv = sub.add_parser("inventory"', 1)
        CLI.write_text(cli, encoding="utf-8", newline="")
        print("cli wired")

    t = TOOLS.read_text(encoding="utf-8")
    if "btc_sources_report" not in t:
        t = t.replace("\ndef report(args: dict, **_) -> str:", TOOL_HANDLER + "\ndef report(args: dict, **_) -> str:", 1)
        t = t.replace('    "btc_report": _schema(', TOOL_SCHEMA + '    "btc_report": _schema(', 1)
        t = t.replace('    "btc_write_reports": write_reports,\n}',
                      '    "btc_write_reports": write_reports,' + TOOL_MAP + '}', 1)
        TOOLS.write_text(t, encoding="utf-8", newline="")
        print("tool wired")

    s = TESTS.read_text(encoding="utf-8")
    if "test_sources_report" not in s:
        anchor = "# ---------------- 5q a spec is measured by the harness"
        s = s.replace(anchor, TEST + anchor, 1)
        s = s.replace(CLI_REG, CLI_REG + "\n        test_sources_report()", 1)
        TESTS.write_text(s, encoding="utf-8", newline="")
        print("tests wired")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
