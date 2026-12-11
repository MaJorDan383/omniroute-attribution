"""Make the text report lead with the owner's objective, like the HTML one does.

After the objective change, `lab.py inventory` still opened with
    scalp-shaped: 41 | scalps that make money: 0
which is exactly the framing the owner moved away from. The HTML board leads with the
strategies that clear the bar; the CLI did not. Same data, opposite message.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "inventory.py"

OLD = '''    inv = inventory(rows)
    lines = [
        "TESTED: %d distinct measurements across %d rules and %d rule/timeframe cells"
        % (inv["distinct_measurements"], len(inv["rules"]), inv["cells"]),
        "scalp-shaped: %d | scalps that make money: %d | slow rules that make money: %d"
        % (len(inv["scalps"]), len(inv["profitable_scalps"]), len(inv["profitable_slow"])),
        "",
        "CLOSEST SCALP-SHAPED READINGS",
    ]'''

NEW = '''    inv = inventory(rows)
    from . import grade as grade_mod
    passed = grade_mod.board(rows)
    lines = [
        "TESTED: %d distinct measurements across %d rules and %d rule/timeframe cells"
        % (inv["distinct_measurements"], len(inv["rules"]), inv["cells"]),
        "",
        "THE BAR: 0.5-20 trades a week, positive after costs, at least %.0f%% a year."
        % grade_mod.MIN_ANNUAL_RETURN_PCT,
    ]
    if passed:
        lines.append("")
        lines.append("STRATEGIES THAT CLEAR IT (%d)" % len(passed))
        lines.append("  %-14s %-4s %6s %7s %10s %9s %9s %s"
                     % ("rule", "chart", "trades", "/week", "per trade", "total",
                        "per year", "stretches"))
        for g in passed[:10]:
            lines.append("  %-14s %-4s %6d %7.2f %10s %8.0f%% %8.1f%% %s"
                         % (g["rule"], _tf(g["timeframe"]), g["trades"],
                            g["trades_per_week"],
                            plain.money(g["net_per_trade_usd"]),
                            g["total_return_pct"] or 0, g["annual_return_pct"] or 0,
                            g["folds"]))
    else:
        lines.append("")
        lines.append("Nothing clears it yet: every measurement either loses after costs, "
                     "trades too rarely, or needs too long to double.")
    lines.append("")
    lines.append("CLOSEST SCALP-SHAPED READINGS (no longer the goal, kept for comparison)")'''

ANCHOR = "    inv = inventory(rows)\n    lines = [\n        \"TESTED:"


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "STRATEGIES THAT CLEAR IT" in src:
        print("already leads with the bar")
        return 0
    if OLD not in src:
        print("ANCHOR NOT FOUND")
        return 1
    TARGET.write_text(src.replace(OLD, NEW, 1), encoding="utf-8", newline="")
    print("text report now leads with the bar")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
