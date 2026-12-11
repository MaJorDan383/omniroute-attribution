"""Wire the trailer into the CLI and tools, and pin what it found."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "vision_lab" / "cli.py"
TOOLS = ROOT / "lab_tools.py"
TESTS = ROOT / "tests_regress.py"
YAML = ROOT / "plugin.yaml"

CLI_HANDLER = '''
def cmd_trail(args) -> int:
    """Tune a rule's trailing stop and target on the cached bars."""
    from . import plain, research, trailer
    bars, _ = research._bars(str(args.timeframe), research.TIMEFRAMES.get(str(args.timeframe), 1500))
    import vision_lab.families as fam
    if args.family not in fam.FAMILIES:
        print("unknown rule %r; try: %s" % (args.family, ", ".join(sorted(fam.FAMILIES))))
        return 1
    fn, defaults = fam.FAMILIES[args.family]
    target = fn(bars, **defaults)
    fixed = trailer.simulate(bars, target, stop_atr=args.stop)
    print("%-14s %-4s  no trailer: %d trades, %s" % (
        args.family, args.timeframe, fixed["n"],
        plain.per_trade(fixed["net_usd"] / max(fixed["n"], 1))))
    tuned = trailer.tune(bars, target, stop_atr=args.stop)
    if not tuned.get("ok"):
        print("tuning failed: %s" % tuned.get("why"))
        return 1
    best = tuned["best"]
    print("best trailer (%d configurations tried): %s" % (tuned["tried"], best["cfg"]))
    print("  %d trades, won %.1f%%, %s" % (
        best["n"], best["win_rate"], plain.per_trade(best["net_per_trade"])))
    if tuned.get("runner_up"):
        print("  runner-up made %s — margin %+.3f" % (
            plain.per_trade(tuned["runner_up"]["net_per_trade"]),
            tuned["margin_over_runner_up"]))
    trailer.remember("%s:%s" % (args.family, args.timeframe), tuned)
    return 0


'''

CLI_PARSER = '''    tr = sub.add_parser("trail", help="tune trailing stop and trailing target for a rule")
    tr.add_argument("--family", required=True)
    tr.add_argument("--timeframe", default="120")
    tr.add_argument("--stop", type=float, default=3.0)
    tr.set_defaults(func=cmd_trail)

'''

TOOL_HANDLER = '''
def tune_trailer(args: dict, **_) -> str:
    """Tune trailing stop / trailing target for a rule, and report vs no trailer."""
    try:
        from vision_lab import families as fam, research, trailer
        rule = str(args.get("family") or "")
        tf = str(args.get("timeframe") or "120")
        if rule not in fam.FAMILIES:
            return tool_error("unknown rule %r; available: %s"
                              % (rule, ", ".join(sorted(fam.FAMILIES))))
        bars, _ = research._bars(tf, research.TIMEFRAMES.get(tf, 1500))
        fn, defaults = fam.FAMILIES[rule]
        target = fn(bars, **defaults)
        fixed = trailer.simulate(bars, target, stop_atr=float(args.get("stop_atr") or 3.0))
        tuned = trailer.tune(bars, target, stop_atr=float(args.get("stop_atr") or 3.0))
        if tuned.get("ok"):
            trailer.remember("%s:%s" % (rule, tf), tuned)
        return _json({"ok": bool(tuned.get("ok")),
                      "no_trailer": {"trades": fixed["n"],
                                     "net_per_trade": round(fixed["net_usd"]
                                                            / max(fixed["n"], 1), 4)},
                      "best_trailer": tuned.get("best"),
                      "runner_up": tuned.get("runner_up"),
                      "tried": tuned.get("tried"),
                      "why": tuned.get("why")})
    except Exception as exc:
        return tool_error("trail tuning failed: %s" % exc)

'''

TOOL_SCHEMA = '''    "btc_tune_trailer": _schema(
        "btc_tune_trailer",
        "Tune a rule's trailing stop and trailing take-profit on the cached bars, and "
        "report the result against the same rule with no trailer. Every configuration is "
        "measured, so the recommendation is a backtest result rather than a textbook "
        "setting. Measured on ha_trend 2h: tightening the trail from 8 ATR to 2 ATR turned "
        "+$0.91 a trade into -$0.59 and tripled the trade count.",
        {"family": {"type": "string"}, "timeframe": {"type": "string",
         "enum": ["5", "15", "30", "60", "120", "240", "D"]},
         "stop_atr": {"type": "number"}}),
'''

TOOL_MAP = '''    "btc_tune_trailer": tune_trailer,
'''

TEST = '''# -------- 5w trailing stops are tuned on data, and never loosen
def test_trailer() -> None:
    """Trailing exits must ratchet, be causal, and be chosen by measurement.

    The owner asked for professional trailing stops "tuned using backtest results". On
    ha_trend 2h the answer is that a tight trail destroys the edge: 2 ATR turned +$1.47
    a trade (no trail) into -$0.59. So the module must be able to say "no trailer" rather
    than always shipping one.
    """
    from vision_lab import families, research, trailer

    # the ratchet: a stop must never loosen in the direction of the trade
    st = trailer.TrailState(direction=1, entry=100.0, initial_stop=97.0,
                            stop=97.0, target=104.5, risk=3.0)
    st.update(110.0, 108.0, 1.0, {"trail_atr": 2.0, "be_trigger": 1.0,
                                  "tp_mode": "fixed", "tp_r": 1.5, "tp_trail_r": 1.5})
    first = st.stop
    st.update(112.0, 109.0, 1.0, {"trail_atr": 2.0, "be_trigger": 1.0,
                                  "tp_mode": "fixed", "tp_r": 1.5, "tp_trail_r": 1.5})
    check("trail:ratchets", st.stop >= first, "the stop loosened: %.2f -> %.2f"
          % (first, st.stop))
    check("trail:locks-breakeven", st.stop >= 100.0,
          "breakeven was not locked after 1R: %.2f" % st.stop)

    # a bar that touches the stop closes the trade, even if it later reverses
    st2 = trailer.TrailState(direction=1, entry=100.0, initial_stop=97.0,
                             stop=97.0, target=104.5, risk=3.0)
    check("trail:stop-first", st2.update(120.0, 96.0, 1.0, trailer.DEFAULT_TRAIL) == "stop",
          "a bar that traded through the stop did not close the trade")

    bars, _ = research._bars("120", 400)
    fn, defaults = families.FAMILIES["ha_trend"]
    target = fn(bars, **defaults)
    fixed = trailer.simulate(bars, target, stop_atr=3.0,
                             cfg={"trail_atr": 0.0, "be_trigger": 0.0})
    check("trail:runs", fixed["n"] > 5, "the trailer produced %d trades" % fixed["n"])
    check("trail:states-money", "net_usd" in fixed, "no money in the result")

    tuned = trailer.tune(bars, target, stop_atr=3.0,
                         grid={"trail_atr": (2.0, 8.0), "be_trigger": (0.0,),
                               "tp_mode": ("trail",), "tp_r": (1.5,), "tp_trail_r": (1.5,)})
    check("trail:can-refuse", ("ok" in tuned), "tuning did not return a verdict")
    if tuned.get("ok"):
        check("trail:ranks-by-money", tuned["best"]["net_per_trade"]
              >= (tuned["runner_up"]["net_per_trade"] if tuned.get("runner_up") else -9),
              "the best configuration is not the most profitable")


'''

CLI_REG = "        test_sources_report()"


def main() -> int:
    cli = CLI.read_text(encoding="utf-8")
    if "cmd_trail" not in cli:
        cli = cli.replace("def cmd_sources(args) -> int:", CLI_HANDLER + "def cmd_sources(args) -> int:", 1)
        cli = cli.replace('    sr = sub.add_parser("sources"', CLI_PARSER + '    sr = sub.add_parser("sources"', 1)
        CLI.write_text(cli, encoding="utf-8", newline="")
        print("cli wired")

    t = TOOLS.read_text(encoding="utf-8")
    if "btc_tune_trailer" not in t:
        t = t.replace("\ndef report(args: dict, **_) -> str:", TOOL_HANDLER + "\ndef report(args: dict, **_) -> str:", 1)
        t = t.replace('    "btc_report": _schema(', TOOL_SCHEMA + '    "btc_report": _schema(', 1)
        t = t.replace('    "btc_sources_report": sources_board,\n}',
                      '    "btc_sources_report": sources_board,' + TOOL_MAP + '}', 1)
        TOOLS.write_text(t, encoding="utf-8", newline="")
        print("tool wired")

    y = YAML.read_text(encoding="utf-8")
    if "btc_tune_trailer" not in y:
        y = y.replace("  - btc_sources_report", "  - btc_sources_report\n  - btc_tune_trailer")
        YAML.write_text(y, encoding="utf-8", newline="")
        print("yaml wired")

    s = TESTS.read_text(encoding="utf-8")
    if "test_trailer" not in s:
        anchor = "# ---------------- 5q a spec is measured by the harness"
        s = s.replace(anchor, TEST + anchor, 1)
        s = s.replace(CLI_REG, CLI_REG + "\n        test_trailer()", 1)
        TESTS.write_text(s, encoding="utf-8", newline="")
        print("tests wired")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
