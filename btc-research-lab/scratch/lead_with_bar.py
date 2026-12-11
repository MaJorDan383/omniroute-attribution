"""Lead the inventory report with what the owner asked for: strategies that work."""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "inventory.py"

OLD_HEAD = '''    kpis = [
        ("distinct tests", str(inv["distinct_measurements"])),'''

NEW_HEAD = '''    from . import grade as grade_mod
    passed = grade_mod.board(rows)

    kpis = [
        ("clear the bar", str(len(passed))),
        ("best per year", ("%.0f%%" % (passed[0]["annual_return_pct"] or 0))
         if passed else "none"),
        ("distinct tests", str(inv["distinct_measurements"])),'''

ADD_SECTION = '''
    if passed:
        head.append('<h3>Strategies that trade a few times a week and make money</h3>')
        head.append('<div class="lead">The bar: 0.5–20 trades a week, positive after '
                    'fees, funding and spread, and at least %.0f%% a year so it does not '
                    'take years to double.</div>' % grade_mod.MIN_ANNUAL_RETURN_PCT)
        head.append('<table><tr><th>rule</th><th>chart</th><th>trades</th>'
                    '<th>per week</th><th>per trade</th><th>total</th><th>per year</th>'
                    '<th>stretches won</th></tr>')
        for g in passed[:10]:
            head.append('<tr><td>%s</td><td>%s</td><td>%d</td><td>%.1f</td>'
                        '<td class="pos">%s</td><td>%.0f%%</td><td class="pos">%.1f%%</td>'
                        '<td>%s</td></tr>'
                        % (html.escape((g["rule"] or "").replace("_", " ")),
                           html.escape(_tf(g["timeframe"])), g["trades"],
                           g["trades_per_week"],
                           html.escape(plain.money(g["net_per_trade_usd"])),
                           g["total_return_pct"] or 0, g["annual_return_pct"] or 0,
                           html.escape(g["folds"])))
        head.append("</table>")
    else:
        head.append('<div class="verdict"><strong>Nothing clears the bar yet.</strong><br>'
                    'Every measurement either loses after costs, trades too rarely to '
                    'count, or needs too long to double.</div>')

    if inv["profitable_scalps"]:'''


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "clear the bar" in src:
        print("already leads with the bar")
        return 0
    if OLD_HEAD not in src:
        print("ANCHOR 1 NOT FOUND")
        return 1
    src = src.replace(OLD_HEAD, NEW_HEAD, 1)
    if "    if inv[\"profitable_scalps\"]:" not in src:
        print("ANCHOR 2 NOT FOUND")
        return 1
    src = src.replace('    if inv["profitable_scalps"]:', ADD_SECTION, 1)
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("report leads with the bar")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
