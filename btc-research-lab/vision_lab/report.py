"""Plain-English report: did this chart call work, and is the idea repeatable?"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from pathlib import Path

THIS_TRADE = "this exact trade"
SETUP = "this setup, over history"
CONTROL = "random timing (control)"


def _spark(equity: list[float], w: int = 560, h: int = 80) -> str:
    if not equity:
        return '<div class="muted">no trades taken</div>'
    if len(equity) == 1:
        delta = equity[0] - 1000.0
        tone = "good" if delta >= 0 else "bad"
        return ('<div class="muted">one trade: <span class="%s">%+.2f</span> '
                'on a 1,000 account</div>' % (tone, delta))
    lo, hi = min(equity), max(equity)
    span = (hi - lo) or 1.0
    n = len(equity)
    pts = [f"{4 + i * (w - 8) / (n - 1):.1f},{h - 4 - (v - lo) * (h - 8) / span:.1f}"
           for i, v in enumerate(equity)]
    color = "#2fb344" if equity[-1] >= equity[0] else "#e5484d"
    zero_y = h - 4 - (equity[0] - lo) * (h - 8) / span
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" role="img">'
            f'<line x1="4" y1="{zero_y:.1f}" x2="{w-4}" y2="{zero_y:.1f}" '
            f'stroke="var(--border,#2a2a2a)" stroke-dasharray="3 3"/>'
            f'<polyline fill="none" stroke="{color}" stroke-width="1.6" '
            f'points="{" ".join(pts)}"/></svg>')


def _chip(label: str, value: str, tone: str = "") -> str:
    return (f'<div class="chip {tone}"><span class="k">{html.escape(label)}</span>'
            f'<span class="v">{html.escape(value)}</span></div>')


def _d(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%d %b %Y")


def _verdict(setup: dict, control: dict | None) -> tuple[str, str, str]:
    """(tone, headline, one-line reason)."""
    n = setup.get("trades", 0)
    folds = setup.get("folds") or []
    good_folds = sum(1 for f in folds if f["sum_r"] > 0)
    exp = setup.get("expectancy_r") or 0.0
    if n < 20:
        return ("warn", "NOT ENOUGH TRADES TO JUDGE",
                f"the setup only fired {n} times in the data — too few to tell skill from luck")
    ctrl_exp = (control or {}).get("expectancy_r")
    edge = exp - ctrl_exp if ctrl_exp is not None else None
    if edge is not None and edge <= 0:
        return ("bad", "REJECTED",
                f"the same trade taken at random times did as well or better "
                f"({exp:+.2f}R vs {ctrl_exp:+.2f}R per trade)")
    if len(folds) >= 3 and good_folds < 2:
        return ("warn", "WEAK — NOT REPEATABLE",
                f"it only made money in {good_folds} of {len(folds)} periods, "
                f"so the result depends on when you happened to trade")
    return ("good", "SUPPORTED",
            f"it beat random timing by {edge:+.2f}R per trade and made money in "
            f"{good_folds} of {len(folds)} periods")


def render(run: dict) -> str:
    hyp = run["hypothesis"]
    variants = run.get("variants") or []
    primary = run.get("primary") or {}
    plan_name = primary.get("plan", "")
    plan = next((p for p in hyp.get("plans", []) if p.get("name") == plan_name),
                (hyp.get("plans") or [{}])[0])
    setup = primary
    control = next((v for v in variants
                    if v.get("plan") == plan_name and v["variant"] == CONTROL), None)
    literal = next((v for v in variants
                    if v.get("plan") == plan_name and v["variant"] == THIS_TRADE), None)

    tone, headline, reason = _verdict(setup, control)
    validation = run.get("validation") or {}
    check = validation.get("check", {})
    ctrl_check = validation.get("negative_control", {})

    direction = plan.get("direction", "long").upper()
    zone = plan.get("entry_zone") or [0, 0]
    targets = plan.get("targets") or []

    if literal is None:
        trade_line = "not tested"
    elif not literal.get("trades"):
        trade_line = ("<b>never filled</b> — price did not come back into the entry zone "
                      "inside the trade window, so nothing was risked")
    else:
        r = literal.get("expectancy_r", 0)
        usd = literal.get("net_pnl") or 0
        word = "made" if r > 0 else "lost"
        trade_line = (f"<b>{word} {abs(r):.2f}R</b> "
                      f"({usd:+.2f} on a 1,000 account) on this one occurrence")

    chips = [
        _chip("trades analysed", str(setup.get("trades", 0))),
        _chip("win rate", f"{setup.get('win_rate', 0)}%"),
        _chip("average per trade", f"{setup.get('expectancy_r', 0):+.2f}R",
              "good" if (setup.get("expectancy_r") or 0) > 0 else "bad"),
        _chip("profit factor", str(setup.get("profit_factor"))),
        _chip("total result", f"{setup.get('sum_r', 0):+.1f}R"),
        _chip("worst drawdown", f"{setup.get('max_dd_pct', 0)}%"),
    ]

    rows = []
    for v in variants:
        if v.get("plan") != plan_name:
            continue
        folds = v.get("folds") or []
        pos = sum(1 for f in folds if f["sum_r"] > 0)
        rows.append(
            "<tr>"
            f"<td>{html.escape(v['variant'])}</td>"
            f"<td class=n>{v.get('trades', 0)}</td>"
            f"<td class=n>{v.get('win_rate', 0)}%</td>"
            f"<td class='n {'good' if (v.get('expectancy_r') or 0) > 0 else 'bad'}'>"
            f"{v.get('expectancy_r', 0):+.2f}R</td>"
            f"<td class=n>{v.get('profit_factor') or '-'}</td>"
            f"<td class=n>{v.get('sum_r', 0):+.2f}R</td>"
            f"<td class=n>{pos}/{len(folds) or 0}</td>"
            "</tr>")

    curves = ""
    for v in variants:
        if v.get("plan") != plan_name:
            continue
        curves += (f'<div class="curve"><div class="ctitle">{html.escape(v["variant"])}'
                   f'<span class="muted"> · {v.get("trades", 0)} trades · '
                   f'{(v.get("expectancy_r") or 0):+.2f}R each</span></div>'
                   f'{_spark(v.get("equity") or [])}</div>')

    fold_rows = "".join(
        f"<tr><td>{_d(f['start'])} → {_d(f['end'])}</td>"
        f"<td class=n>{f['trades']}</td>"
        f"<td class='n {'good' if f['sum_r'] > 0 else 'bad'}'>{f['sum_r']:+.1f}R</td>"
        f"<td class=n>{f['win_rate']}%</td></tr>"
        for f in (setup.get("folds") or []))

    summary_rows = []
    for name in [p.get("name") for p in hyp.get("plans", [])]:
        st = next((v for v in variants if v.get("plan") == name and v["variant"] == SETUP), None)
        ct = next((v for v in variants if v.get("plan") == name and v["variant"] == CONTROL), None)
        if not st:
            continue
        t, h, _ = _verdict(st, ct)
        cls = {"good": "good", "bad": "bad", "warn": "warn"}.get(t, "")
        summary_rows.append(
            f"<tr><td>{html.escape(str(name))}</td>"
            f"<td class='{cls}'>{h}</td>"
            f"<td class=n>{st.get('trades', 0)}</td>"
            f"<td class=n>{(st.get('expectancy_r') or 0):+.2f}R</td>"
            f"<td class=n>{(ct.get('expectancy_r') or 0):+.2f}R</td></tr>")
    summary_table = ""
    if len(summary_rows) > 1:
        summary_table = (
            '<h2>Every plan in this call</h2><table><thead><tr><th>plan</th><th>verdict</th>'
            '<th class=n>trades</th><th class=n>setup avg</th><th class=n>random avg</th>'
            '</tr></thead><tbody>' + "".join(summary_rows) + '</tbody></table>')

    b_compile = ('<span class="badge good">rules compiled by TradingView</span>'
                 if check.get("compiled") else '<span class="badge bad">compile failed</span>')
    b_ctrl = ('<span class="badge good">compiler self-test passed</span>'
              if ctrl_check.get("ok") else '<span class="badge bad">compiler self-test FAILED</span>')

    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
 .wrap {{ color: inherit; font-size: 13px; line-height: 1.5; }}
 h1 {{ font-size: 16px; margin: 0 0 2px; font-weight: 600; }}
 h2 {{ font-size: 11px; margin: 20px 0 6px; font-weight: 600; letter-spacing: .06em;
       text-transform: uppercase; color: var(--muted-foreground, #999); }}
 .sub {{ color: var(--muted-foreground, #999); font-size: 12px; }}
 .verdict {{ border: 1px solid currentColor; border-radius: 10px; padding: 10px 12px;
             margin: 12px 0 8px; }}
 .verdict .h {{ font-size: 15px; font-weight: 700; letter-spacing: .02em; }}
 .verdict .r {{ font-size: 12px; opacity: .85; margin-top: 2px; }}
 .good {{ color: #2fb344; }} .bad {{ color: #e5484d; }} .warn {{ color: #d99a00; }}
 .chips {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 2px; }}
 .chip {{ border: 1px solid var(--border, rgba(128,128,128,.35)); border-radius: 8px; padding: 6px 10px; min-width: 96px; }}
 .chip .k {{ display: block; font-size: 10px; text-transform: uppercase; letter-spacing: .05em;
             color: var(--muted-foreground, #999); }}
 .chip .v {{ display: block; font-size: 15px; font-weight: 600; font-variant-numeric: tabular-nums; }}
 .chip.good .v {{ color: #2fb344; }} .chip.bad .v {{ color: #e5484d; }}
 .box {{ border: 1px solid var(--border, rgba(128,128,128,.35)); border-radius: 10px; padding: 10px 12px; }}
 table {{ border-collapse: collapse; width: 100%; max-width: 100%; max-width: 100%; font-variant-numeric: tabular-nums; }}
 th, td {{ text-align: left; padding: 5px 8px; border-bottom: 1px solid var(--border, rgba(128,128,128,.25)); }}
 th {{ font-size: 10px; text-transform: uppercase; letter-spacing: .05em;
       color: var(--muted-foreground, #999); }}
 td.n, th.n {{ text-align: right; }}
 .muted {{ color: var(--muted-foreground, #999); }}
 .curves {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; }}
 .curve {{ border: 1px solid var(--border, rgba(128,128,128,.35)); border-radius: 8px; padding: 8px 10px; }}
 .ctitle {{ font-size: 11px; margin-bottom: 4px; }}
 .badge {{ display: inline-block; border-radius: 999px; padding: 1px 8px; font-size: 10px;
           border: 1px solid currentColor; margin-right: 6px; }}
 .foot {{ margin-top: 14px; font-size: 11px; color: var(--muted-foreground, #999); }}
 .note {{ font-size: 11px; color: var(--muted-foreground, #999); margin-top: 6px; }}
</style></head><body><div class="wrap">

 <h1>Did this chart call work?</h1>
 <div class="sub">{html.escape(hyp['symbol'])} · {html.escape(str(hyp['interval']))}-minute chart ·
    called on {html.escape(str(hyp['as_of']))} · featured plan: "{html.escape(plan_name)}"</div>

 <div class="verdict {tone}">
   <div class="h">{headline}</div>
   <div class="r">{reason}</div>
 </div>

 {summary_table}

 <div class="box">
   <b>The trade I called:</b> {direction} from {zone[0]:,.0f}–{zone[1]:,.0f},
   stop {plan.get('stop', 0):,.0f}, targets {', '.join(f"{t:,.0f}" for t in targets)}.<br>
   <b>What actually happened:</b> {trade_line}.
 </div>

 <h2>Same idea, taken many times before</h2>
 <div class="chips">{''.join(chips)}</div>
 <div class="note">R = the amount risked on the trade. +1R means it made what it risked,
   −1R means it lost it. Everything is measured after 0.05% fees each way.</div>

 <h2>Compared with taking the same trade at random times</h2>
 <table><thead><tr><th>how it was entered</th><th class=n>trades</th><th class=n>win rate</th>
 <th class=n>average</th><th class=n>profit factor</th><th class=n>total</th>
 <th class=n>profitable periods</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
 <div class="note">The control uses the identical stop and targets — the only difference is
   that it fires at random moments instead of on this setup. If the setup cannot beat the
   control, the chart reading added nothing.</div>

 <h2>Period by period</h2>
 <table><thead><tr><th>period</th><th class=n>trades</th><th class=n>result</th>
 <th class=n>win rate</th></tr></thead>
 <tbody>{fold_rows or '<tr><td colspan=4 class=muted>no trades</td></tr>'}</tbody></table>

 <h2>Money curve (1,000 account)</h2>
 <div class="curves">{curves}</div>

 <div class="foot">
   {b_compile}{b_ctrl}<br>
   {html.escape(run.get('data', {}).get('source', ''))} ·
   {run.get('data', {}).get('bars', 0):,} hourly bars ·
   buy &amp; hold over the same stretch: {run.get('data', {}).get('buy_hold_pct', 'n/a')}% ·
   fees 0.05% each way · orders fill on the next bar (no peeking ahead)
 </div>
</div></body></html>"""


def write(run: dict, path: Path) -> Path:
    path.write_text(render(run), encoding="utf-8")
    return path
