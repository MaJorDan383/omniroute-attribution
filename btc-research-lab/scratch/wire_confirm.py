"""Wire confirmation into the CLI and pin the timeframe policy in tests."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "vision_lab" / "cli.py"
TESTS = ROOT / "tests_regress.py"

CLI_HANDLER = '''
def cmd_confirm(args) -> int:
    """Measure a rule with and without higher-timeframe confirmation."""
    from . import confirm as confirm_mod, plain
    fam = args.family
    tf = str(args.timeframe)
    frames = [args.confirm] if args.confirm else list(confirm_mod.allowed_confirmations(tf))
    if not frames:
        print("%s cannot be confirmed: no slower timeframe is available" % tf)
        return 1
    for frame in frames:
        r = confirm_mod.measure(fam, tf, frame, ema_len=args.ema)
        if not r.get("ok"):
            print("%-10s +%-4s skipped: %s" % (fam, frame, r.get("why")))
            continue
        u, k = r["unfiltered"], r["confirmed"]
        print("%-10s %-3s confirmed by %-4s  %5d trades %s  ->  %5d trades %s  (kept %.0f%%)"
              % (fam, tf, frame, u["trades"], plain.per_trade(u["net_per_trade_usd"]),
                 k["trades"], plain.per_trade(k["net_per_trade_usd"]),
                 r["traded_share"] * 100))
    return 0


'''

CLI_PARSER = '''    cf = sub.add_parser("confirm", help="measure a rule with and without higher-timeframe confirmation")
    cf.add_argument("--family", required=True)
    cf.add_argument("--timeframe", default="15")
    cf.add_argument("--confirm", default=None, help="240, D, W or M (default: all allowed)")
    cf.add_argument("--ema", type=int, default=50)
    cf.set_defaults(func=cmd_confirm)

'''

TEST = '''# ---------------------- 5s every strategy is >=5m and may only use CLOSED higher frames
def test_timeframe_policy() -> None:
    """The owner's rule: nothing faster than 5m, 15m scalp focus, causal confirmation.

    The causality check is the important one. A higher-frame bar stamped 12:00 is only
    knowable after it closes at 16:00; if a 15m bar at 13:00 could see the 4h bar that
    opens at 12:00, every confirmed result would contain lookahead and be worthless.
    """
    from vision_lab import confirm as c, research

    check("tf:no-1-minute", "1" not in research.TRADING_TIMEFRAMES,
          "1m is still a trading timeframe")
    check("tf:floor-is-5m", min(int(t) for t in research.TRADING_TIMEFRAMES if t.isdigit()) >= 5,
          str(research.TRADING_TIMEFRAMES))
    check("tf:15m-leads", research.TIMEFRAME_ORDER[0] == "15",
          "the scalp target is not first: %s" % (research.TIMEFRAME_ORDER,))
    check("tf:keeps-control-group", "240" in research.TIMEFRAME_ORDER
          and "D" in research.TIMEFRAME_ORDER,
          "the slow control group was dropped")

    # confirmation frames must be strictly slower
    check("confirm:15m-allowed", c.allowed_confirmations("15") == ("240", "D", "W", "M"),
          str(c.allowed_confirmations("15")))
    check("confirm:4h-cannot-confirm-4h", c.allowed_confirmations("240") == ("D", "W", "M"),
          str(c.allowed_confirmations("240")))
    check("confirm:monthly-has-none", c.allowed_confirmations("M") == (),
          str(c.allowed_confirmations("M")))

    # resample must aggregate, not duplicate
    bars = [{"t": i * 900_000, "o": 1, "h": 2 + i, "l": 0, "c": 1 + i, "v": 1}
            for i in range(64)]
    htf = c.resample(bars, "15", "240")
    check("confirm:resample-count", len(htf) == 4, "expected 4 4h bars, got %d" % len(htf))
    check("confirm:resample-close-time", all(b["close_t"] == b["t"] + 14_400_000
                                            for b in htf),
          "a resampled bar does not carry the moment it completed")

    # THE causal check, on real data
    real, _ = research._bars("15", 20)
    a = c.align(real, "15", "240")
    check("confirm:aligns", a.get("ok"), a.get("why"))
    if a.get("ok"):
        htf_real = c.resample(real, "15", "240")
        j, leaked = -1, 0
        for bar, _mask in zip(real, a["mask"]):
            while j + 1 < len(htf_real) and htf_real[j + 1]["close_t"] <= int(bar["t"]):
                j += 1
            if j >= 0 and htf_real[j]["close_t"] > int(bar["t"]):
                leaked += 1
        check("confirm:no-lookahead", leaked == 0,
              "%d trading bars saw a higher-frame bar that had not closed" % leaked)


'''

CLI_REGISTER = "        test_agent_can_audit_itself()"


def main() -> int:
    cli = CLI.read_text(encoding="utf-8")
    if "cmd_confirm" in cli:
        print("cli already has confirm")
    else:
        cli = cli.replace("def cmd_inventory(args) -> int:", CLI_HANDLER + "def cmd_inventory(args) -> int:", 1)
        cli = cli.replace('    iv = sub.add_parser("inventory"', CLI_PARSER + '    iv = sub.add_parser("inventory"', 1)
        CLI.write_text(cli, encoding="utf-8", newline="")
        print("cli confirm added")

    t = TESTS.read_text(encoding="utf-8")
    if "test_timeframe_policy" in t:
        print("tests already pinned")
    else:
        anchor = "# ---------------- 5q a spec is measured by the harness"
        t = t.replace(anchor, TEST + anchor, 1)
        t = t.replace(CLI_REGISTER, CLI_REGISTER + "\n        test_timeframe_policy()", 1)
        TESTS.write_text(t, encoding="utf-8", newline="")
        print("test pinned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
