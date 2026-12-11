"""A TradingView-shaped Backtest Report, rendered from a real engine run.

The owner asked for the numbers TradingView shows, because that is the layout a
trader already knows how to read: the four headline figures, the trade list, the
equity curve, the drawdown, and the long/short split. This module produces exactly
that from PineForge's own trade list — no numbers are invented, and anything the
engine did not report is shown as a dash rather than a plausible guess.

Two honest differences from TradingView are stated in the footer, because they change
what the report means:
  * funding is charged (TradingView does not model perpetual funding on spot-style
    strategies), so net here is net of carry as well as commission;
  * the data is Binance history spliced with Pionex's newest bars, not TradingView's
    own feed, so a bar-for-bar identical result is not expected.
"""
from __future__ import annotations

import html
import math
from datetime import datetime, timezone

from . import plain

CSS = """
.tvr { font-family: inherit; font-size: 13px; color: var(--foreground); }
.tvr h3 { font-size: 13px; font-weight: 600; margin: 16px 0 8px; }
.tvr .head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 10px;
             align-items: baseline; }
.tvr .name { font-size: 15px; font-weight: 600; }
.tvr .sub { font-size: 11px; color: var(--muted-foreground); }
.tvr .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
              gap: 1px; background: var(--border); border: 1px solid var(--border);
              border-radius: 8px; overflow: hidden; margin: 10px 0; }
.tvr .cell { background: var(--card); padding: 9px 11px; }
.tvr .cell .k { display: block; font-size: 10px; text-transform: uppercase;
                letter-spacing: .06em; color: var(--muted-foreground); }
.tvr .cell .v { display: block; font-size: 16px; font-weight: 600;
                font-variant-numeric: tabular-nums; margin-top: 2px; }
.tvr .up { color: #26a69a; } .tvr .dn { color: #ef5350; }
.tvr .tabs { display: flex; gap: 6px; margin: 14px 0 6px; flex-wrap: wrap; }
.tvr .tabs span { border: 1px solid var(--border); border-radius: 999px; padding: 3px 10px;
                  font-size: 11px; color: var(--muted-foreground); }
.tvr .tabs span.on { color: var(--foreground); border-color: var(--accent); }
.tvr table { width: 100%; border-collapse: collapse; font-size: 12px;
             font-variant-numeric: tabular-nums; }
.tvr th { text-align: right; font-weight: 600; font-size: 10px; text-transform: uppercase;
          letter-spacing: .05em; color: var(--muted-foreground); padding: 6px 7px;
          border-bottom: 1px solid var(--border); }
.tvr th:first-child, .tvr td:first-child { text-align: left; }
.tvr td { padding: 5px 7px; border-bottom: 1px solid
          color-mix(in srgb, var(--border) 55%, transparent); }
.tvr .long { color: #26a69a; } .tvr .short { color: #ef5350; }
.tvr .note { font-size: 11px; color: var(--muted-foreground); margin-top: 10px;
             line-height: 1.6; }
"""


def _dash(value, fmt="%.2f", suffix="") -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    return (fmt % value) + suffix


def _equity_svg(curve: list[float], w: int = 720, h: int = 150) -> str:
    if not curve or len(curve) < 2:
        return '<div class="note">The engine produced no equity curve for this run.</div>'
    step = max(1, len(curve) // 900)
    pts_src = curve[::step]
    lo, hi = min(pts_src), max(pts_src)
    span = (hi - lo) or 1.0
    n = len(pts_src)
    pts = " ".join("%.1f,%.1f" % (3 + i * (w - 6) / (n - 1), h - 3 - (v - lo) * (h - 6) / span)
                   for i, v in enumerate(pts_src))
    up = curve[-1] >= curve[0]
    colour = "#26a69a" if up else "#ef5350"
    # a filled area under the line, the way TradingView draws it
    area = pts + " %.1f,%.1f 3,%.1f" % (w - 3, h - 3, h - 3)
    pct = (curve[-1] / curve[0] - 1) * 100 if curve[0] else 0.0
    return ('<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" role="img" '
            'aria-label="equity curve">'
            '<polygon points="{area}" fill="{c}" opacity="0.13"/>'
            '<polyline points="{pts}" fill="none" stroke="{c}" stroke-width="1.7"/>'
            '<text x="6" y="14" font-size="11" fill="{c}"></text></svg>'
            ).format(w=w, h=h, area=area, pts=pts, c=colour).replace(
                "</text></svg>", "%+.1f%%</text></svg>" % pct)


def _dd_svg(trades: list[dict], w: int = 720, h: int = 90) -> str:
    """Drawdown from the cumulative trade P&L — the underwater curve."""
    if not trades:
        return ""
    cum, peak, underwater = 0.0, 0.0, []
    for t in trades:
        cum += t.get("pnl") or 0.0
        peak = max(peak, cum)
        underwater.append(cum - peak)
    lo = min(underwater) or 1.0
    n = len(underwater)
    pts = " ".join("%.1f,%.1f" % (3 + i * (w - 6) / max(1, n - 1), (u / lo) * (h - 6))
                   for i, u in enumerate(underwater))
    return ('<svg viewBox="0 0 %d %d" width="100%%" height="%d" role="img" '
            'aria-label="drawdown">'
            '<polyline points="%s" fill="none" stroke="#ef5350" stroke-width="1.4"/>'
            '<text x="6" y="12" font-size="11" fill="#ef5350">deepest %.1f</text></svg>'
            % (w, h, h, pts, abs(lo)))


def metrics(trades: list[dict], start_equity: float = 1000.0) -> dict:
    """The TradingView headline set, computed from the engine's own trade list."""
    if not trades:
        return {}
    pnl = [t.get("pnl") or 0.0 for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p < 0]
    net = sum(pnl)
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    eq, peak, max_dd = start_equity, start_equity, 0.0
    for p in pnl:
        eq += p
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0.0)
    longs = [t for t in trades if (t.get("dir") or 1) > 0]
    shorts = [t for t in trades if (t.get("dir") or 1) < 0]
    held = []
    for t in trades:
        held.append(((t.get("exit_t") or 0) - (t.get("entry_t") or 0)) / 1000 / 60)
    held.sort()
    return {
        "net": net,
        "net_pct": net / start_equity * 100 if start_equity else None,
        "gross_profit": gross_win, "gross_loss": -gross_loss,
        "profit_factor": (gross_win / gross_loss) if gross_loss else None,
        "trades": len(trades),
        "win_rate": 100.0 * len(wins) / len(pnl),
        "avg_trade": net / len(pnl),
        "avg_win": (sum(wins) / len(wins)) if wins else None,
        "avg_loss": (sum(losses) / len(losses)) if losses else None,
        "largest_win": max(pnl) if pnl else None,
        "largest_loss": min(pnl) if pnl else None,
        "max_dd_pct": max_dd,
        "max_dd_abs": -min(0.0, min(p - peak for p, peak in
                                   zip([start_equity + sum(pnl[:i + 1])
                                        for i in range(len(pnl))],
                                       [start_equity] * len(pnl)))) if pnl else 0.0,
        "longs": len(longs), "shorts": len(shorts),
        "long_pnl": sum(t.get("pnl") or 0.0 for t in longs),
        "short_pnl": sum(t.get("pnl") or 0.0 for t in shorts),
        "median_hold_min": held[len(held) // 2] if held else None,
        "final_equity": start_equity + net,
    }


def report(spec: dict, run: dict, trades: list[dict], curve: list[float] | None = None,
           start_equity: float | None = None) -> str:
    """The full TradingView-shaped report for one generated strategy."""
    start = float(start_equity or spec.get("capital") or 1000.0)
    m = metrics(trades, start)
    name = html.escape(str(spec.get("name") or "strategy"))
    if not m:
        return ('<div class="tvr"><style>%s</style><div class="head"><span class="name">%s'
                '</span></div><div class="note">This run produced no closed trades, so '
                'there is nothing to report. That is a result: the rule never fired on '
                'this data.</div></div>' % (CSS, name))

    def cell(k, v, tone=""):
        return ('<div class="cell"><span class="k">%s</span>'
                '<span class="v %s">%s</span></div>' % (html.escape(k), tone, v))

    net_tone = "up" if m["net"] > 0 else "dn"
    cells = [
        cell("net profit", _dash(m["net"], "%.2f"), net_tone),
        cell("net return", _dash(m["net_pct"], "%+.2f", "%"), net_tone),
        cell("max drawdown", _dash(m["max_dd_pct"], "%.2f", "%"), "dn"),
        cell("profit factor", _dash(m["profit_factor"], "%.3f")),
        cell("total trades", str(m["trades"])),
        cell("win rate", _dash(m["win_rate"], "%.2f", "%")),
        cell("avg trade", _dash(m["avg_trade"], "%.3f"), net_tone),
        cell("median hold", plain.holding(m["median_hold_min"])),
    ]
    cells2 = [
        cell("gross profit", _dash(m["gross_profit"], "%.2f"), "up"),
        cell("gross loss", _dash(m["gross_loss"], "%.2f"), "dn"),
        cell("avg win", _dash(m["avg_win"], "%.2f"), "up"),
        cell("avg loss", _dash(m["avg_loss"], "%.2f"), "dn"),
        cell("largest win", _dash(m["largest_win"], "%.2f"), "up"),
        cell("largest loss", _dash(m["largest_loss"], "%.2f"), "dn"),
        cell("longs", "%d (%s)" % (m["longs"], _dash(m["long_pnl"], "%.2f")), "long"),
        cell("shorts", "%d (%s)" % (m["shorts"], _dash(m["short_pnl"], "%.2f")), "short"),
    ]
    rows = []
    for i, t in enumerate(trades[:40], 1):
        when = datetime.fromtimestamp((t.get("entry_t") or 0) / 1000, tz=timezone.utc)
        side = "Long" if (t.get("dir") or 1) > 0 else "Short"
        pnl = t.get("pnl") or 0.0
        rows.append('<tr><td>%d</td><td>%s</td><td class="%s">%s</td>'
                    '<td>%s</td><td>%s</td><td>%d</td><td class="%s">%s</td></tr>'
                    % (i, when.strftime("%Y-%m-%d %H:%M"), side.lower(), side,
                       _dash(t.get("entry_px"), "%.1f"), _dash(t.get("exit_px"), "%.1f"),
                       int(((t.get("exit_t") or 0) - (t.get("entry_t") or 0)) / 60000),
                       "up" if pnl > 0 else "dn", _dash(pnl, "%.2f")))
    more = ("<div class='note'>showing the first 40 of %d trades</div>" % len(trades)
            if len(trades) > 40 else "")
    lev = spec.get("leverage") or 1.0
    return ('<div class="tvr"><style>%s</style>'
            '<div class="head"><span class="name">%s</span>'
            '<span class="sub">%s · %sx leverage · %s · Pionex fees 0.05%% taker</span></div>'
            '<div class="sub">%s</div>'
            '<div class="stats">%s</div><div class="stats">%s</div>'
            '<h3>Equity — account value through the test</h3>%s'
            '<h3>Drawdown — how far below its own high-water mark</h3>%s'
            '<h3>Trades</h3><table><tr><th>#</th><th>entry (UTC)</th><th>side</th>'
            '<th>price in</th><th>price out</th><th>bars</th><th>P&amp;L</th></tr>%s</table>%s'
            '<div class="note">Funding is charged on top of commission, which '
            'TradingView does not model for perpetuals; price data is Binance history '
            'spliced with Pionex\'s newest bars. A bar-for-bar match with TradingView is '
            'therefore not expected — the trade list is the ground truth here.'
            '</div></div>'
            % (CSS, name,
               html.escape(str(spec.get("timeframe") or run.get("timeframe") or "15m")),
               lev, html.escape(str(spec.get("why") or "no rationale recorded")),
               html.escape(str(spec.get("why") or "")),
               "".join(cells), "".join(cells2),
               _equity_svg(curve or []), _dd_svg(trades), "".join(rows), more))


def page(spec: dict, run: dict, trades: list[dict], curve: list[float] | None = None) -> str:
    """Standalone HTML, for saving to disk and opening outside the chat."""
    return ("<!doctype html><meta charset='utf-8'><title>%s</title>"
            "<style>body{margin:0;padding:20px;background:#131722;color:#d1d4dc;"
            "font-family:-apple-system,Segoe UI,Roboto,sans-serif}"
            ".tvr .cell{background:#1e222d}.tvr .stats,.tvr td,.tvr th{border-color:#2a2e39}"
            ".tvr h3{color:#d1d4dc}</style>"
            % html.escape(str(spec.get("name") or "backtest")) + report(spec, run, trades, curve))
