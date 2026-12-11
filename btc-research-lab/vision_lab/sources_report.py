"""Report every rule by where it came from, and what it earned.

The owner's complaint (2026-12-04): "the YouTube channel subtitles, luxalgo indicators,
github indicators - I have seen no reports on those". They WERE tested - 14 of 25 rules
came from a source, swept across 9 timeframes each - but the inventory reported one flat
list of 4,373 rows, so the provenance was invisible.

This module fixes the reporting, and adds the split that makes it honest:
  * each rule is tagged with its origin (a named lead, a repo, or built in-house);
  * the best reading per rule is shown with its SAMPLE SIZE, because a $15/trade result
    on one trade and $1.22/trade on 1,452 trades are not the same claim;
  * rows too small to mean anything are marked, not silently ranked above the rest.

No new measurement happens here. This is the report the owner asked for.
"""
from __future__ import annotations

import html

from . import plain, research

# Which rule came from where. A rule is a "source" port when it implements a lead that
# was found in a video, a repo or the TradingView library; the rest were built here.
ORIGINS: dict[str, tuple[str, str]] = {
    # rule: (origin, the lead it implements)
    "liquidity_sweep": ("PineTrades / JPT video", "Volume Map + Liquidity Taken"),
    "sweep_grade": ("TradingView library", "Liquidity Sweep Grade Map [JPT]"),
    "drift_trend": ("TradingView library", "Quant Drift Kelly (Kalman filter drift)"),
    "gmma": ("TradingView library", "Guppy Multiple Moving Average"),
    "wyckoff_break": ("TradingView library", "Wyckoff accumulation/distribution"),
    "order_block": ("LuxAlgo / video", "order block and fair-value gap"),
    "choch_sweep": ("TradingView library", "CHoCH sweep"),
    "fib_retrace": ("TradingView library", "fibonacci retracement"),
    "session_map": ("Secret Mindset video", "session ranges and killzones"),
    "grid_fade": ("GitHub repo", "grid fade"),
    "supertrend": ("GitHub repo", "supertrend ATR band"),
    "vwap_reclaim": ("Secret Mindset video", "VWAP has a hidden rule"),
    "range_fade": ("PineTrades video", "breakout acceptance / range retest"),
    "trail_ride": ("TradingView library", "trailing ride"),
    "swing_structure": ("TradingView library", "market structure swing profiles"),
    "holdout_channel": ("TradingView library", "channel breakout holdout"),
    "vol_shelves": ("in-house", "volume shelves"),
    "vol_squeeze": ("in-house", "volatility compression"),
    "ha_trend": ("in-house", "Heikin-Ashi trend"),
    "sma_cross": ("in-house", "SMA cross"),
    "ao_cross": ("in-house", "Awesome Oscillator cross"),
    "bb_walk": ("in-house", "Bollinger band walk"),
    "rsi_reversion": ("in-house", "RSI mean reversion"),
    "rsi_confirm": ("in-house", "RSI with confirmation"),
    "psar": ("in-house", "parabolic SAR"),
}

# A reading on fewer than this many trades is an anecdote, whatever it earned.
CREDIBLE_TRADES = 30


# Human-readable label per provenance kind. The recorded kind is the machine answer;
# this is only how it is printed.
KIND_LABEL = {
    "github": "GitHub repo",
    "tradingview": "TradingView library",
    "video": "video",
    "paper": "paper",
    "quantpedia": "Quantpedia catalogue",
    "in-house": "in-house",
}


def origin_of(rule: str) -> tuple[str, str]:
    """Where a rule came from: recorded provenance, then the legacy hand table.

    2026-12-06: ORIGINS held 25 of the 36 defined rules, so eleven - including the top
    earner, ema_channel at 37%/yr - reported "untagged" and the sources report credited
    nobody for the best result. Provenance is now recorded when a rule is created
    (vision_lab/provenance.py); this reads that first and keeps the hand table for the
    rules written before the store existed. A rule with no record at all still says
    "untagged" - the gap is reported, never filled in by guessing.
    """
    try:
        from . import provenance
        rec = provenance.get(rule)
        if rec:
            label = KIND_LABEL.get(rec.get("kind") or "", rec.get("kind") or "untagged")
            return (label, rec.get("lead") or "")
    except Exception:
        # a missing or unreadable store must not break the report
        pass
    return ORIGINS.get(rule, ("untagged", ""))


def _best(rows: list[dict], credible_only: bool) -> dict:
    """Best reading per rule by per-month return, optionally requiring a sample."""
    best: dict = {}
    for r in rows:
        m = ((r.get("scalp") or {}).get("metrics")) or {}
        trades = m.get("trades") or 0
        if not trades or m.get("net_usd") is None:
            continue
        if credible_only and trades < CREDIBLE_TRADES:
            continue
        days = m.get("span_days") or 0
        # Compounded monthly growth of the book, not the arithmetic average of the
        # profit against the starting stake. The arithmetic form overstates the rate
        # about threefold on a volatile rule (supertrend 1h read 9.6%/mo there against
        # 3.1%/mo actually compounded), and the inventory page grades on the compounded
        # rate, so two pages saying "%/month" must not mean two different things.
        months = (days / 30.44) if days else 0.0
        total = (m["net_usd"] / 1000.0) if m.get("net_usd") is not None else None
        if months > 0 and total is not None:
            base = 1.0 + total
            per_month = (((base ** (1.0 / months)) - 1.0) * 100.0) if base > 0 else -100.0
        else:
            per_month = 0.0
        rule = r.get("family")
        if rule not in best or per_month > best[rule]["per_month_pct"]:
            origin, lead = origin_of(rule)
            best[rule] = {
                "rule": rule, "origin": origin, "lead": lead,
                "timeframe": str(r.get("timeframe")), "trades": trades,
                "per_week": round((m.get("trades_per_day") or 0) * 7, 2),
                "net_per_trade_usd": m.get("net_per_trade_usd"),
                "per_month_pct": round(per_month, 1),
                "total_pct": round(m["net_usd"] / 1000.0 * 100, 1),
                "months": round(days / 30.44, 1),
                "max_dd_pct": r.get("max_dd_pct"),
                "credible": trades >= CREDIBLE_TRADES,
            }
    return best


def leaderboard(rows: list[dict] | None = None, credible_only: bool = True) -> list[dict]:
    """One row per rule, best reading, best per-month first."""
    rows = research.load() if rows is None else rows
    out = list(_best(rows, credible_only).values())
    out.sort(key=lambda r: -r["per_month_pct"])
    return out


def by_origin(rows: list[dict] | None = None) -> list[dict]:
    """Group the leaderboard by where each rule came from."""
    board = leaderboard(rows)
    groups: dict[str, list[dict]] = {}
    for r in board:
        groups.setdefault(r["origin"], []).append(r)
    return [{"origin": k, "rules": v, "better_than_in_house":
             sum(1 for r in v if r["per_month_pct"] > 0)}
            for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))]


CSS = """
.src { font-family: inherit; font-size: 13px; color: var(--foreground); }
.src h3 { font-size: 13px; font-weight: 600; margin: 18px 0 4px; }
.src .lead { font-size: 12px; color: var(--muted-foreground); margin-bottom: 8px; }
.src table { width: 100%; border-collapse: collapse; font-size: 12px;
             font-variant-numeric: tabular-nums; }
.src th { text-align: right; font-size: 10px; text-transform: uppercase;
          letter-spacing: .05em; color: var(--muted-foreground); font-weight: 600;
          padding: 6px; border-bottom: 1px solid var(--border); }
.src th:first-child, .src td:first-child { text-align: left; }
.src td { padding: 4px 6px; border-bottom: 1px solid
          color-mix(in srgb, var(--border) 50%, transparent); }
.src .pos { color: #26a69a; font-weight: 600; }
.src .neg { color: #ef5350; }
.src .thin { opacity: .55; }
.src .note { font-size: 11px; color: var(--muted-foreground); margin-top: 8px;
             line-height: 1.55; }
"""


def _table(rows: list[dict]) -> str:
    out = ['<table><tr><th>rule</th><th>where it came from</th><th>chart</th>'
           '<th>trades</th><th>per week</th><th>per trade</th><th>per month</th>'
           '<th>drawdown</th></tr>']
    for r in rows:
        out.append('<tr class="%s"><td>%s</td><td>%s</td><td>%s</td><td>%d</td>'
                   '<td>%.1f</td><td class="%s">%s</td><td class="%s">%+.1f%%</td>'
                   '<td>%s</td></tr>'
                   % ("thin" if not r["credible"] else "",
                      html.escape((r["rule"] or "").replace("_", " ")),
                      html.escape(r["origin"]),
                      html.escape(_tf(r["timeframe"])), r["trades"], r["per_week"],
                      "pos" if (r["net_per_trade_usd"] or 0) > 0 else "neg",
                      html.escape(plain.per_trade(r["net_per_trade_usd"])),
                      "pos" if r["per_month_pct"] > 0 else "neg", r["per_month_pct"],
                      html.escape(plain.percent(r["max_dd_pct"] or 0))))
    out.append("</table>")
    return "".join(out)


def _tf(tf: str) -> str:
    if tf.isdigit():
        n = int(tf)
        return "%dm" % n if n < 60 else "%dh" % (n // 60)
    return {"D": "daily", "W": "weekly", "M": "monthly"}.get(tf, tf)


def board(rows: list[dict] | None = None) -> str:
    """The sources report: every rule, where it came from, and what it earned."""
    rows = research.load() if rows is None else rows
    credible = leaderboard(rows, credible_only=True)
    all_rows = leaderboard(rows, credible_only=False)
    thin = [r for r in all_rows if not r["credible"]]
    groups = by_origin(rows)

    from_source = [r for r in credible if r["origin"] != "in-house"]
    in_house = [r for r in credible if r["origin"] == "in-house"]

    head = ['<div class="src"><style>%s</style>' % CSS,
            '<div class="lead">Every rule this lab has implemented, by where the idea '
            'came from, with the best reading found across nine timeframes. Only rules '
            'with at least %d trades are shown — a result on one trade is not a result.'
            % CREDIBLE_TRADES, '</div>']

    def kpi(label, value):
        return ('<div class="kpi"><span class="k">%s</span><span class="v">%s</span></div>'
                % (html.escape(label), html.escape(value)))

    head.append('<div style="display:flex;gap:8px;flex-wrap:wrap;margin:8px 0 12px">%s%s%s%s'
                '</div>'
                % (kpi("from a source", str(len(from_source))),
                   kpi("built in-house", str(len(in_house))),
                   kpi("best from a source",
                       ("%.1f%%/mo" % from_source[0]["per_month_pct"])
                       if from_source else "none profitable"),
                   kpi("best in-house",
                       ("%.1f%%/mo" % in_house[0]["per_month_pct"])
                       if in_house else "none profitable")))

    if from_source:
        head.append('<h3>Ideas from your sources (LuxAlgo, PineTrades, GitHub, '
                    'TradingView library)</h3>')
        head.append(_table(from_source))
    else:
        head.append('<h3>Ideas from your sources</h3><div class="note">None of the '
                    'source-derived rules has produced a profitable reading on a sample '
                    'large enough to quote.</div>')

    if in_house:
        head.append('<h3>Built in-house</h3>')
        head.append(_table(in_house))

    head.append('<div class="note">%d rule(s) were measured only on samples under %d '
                'trades. Their numbers are shown greyed out in the full list and are not '
                'ranked here, because a 1-trade result is an anecdote: %s.</div>'
                % (len(thin), CREDIBLE_TRADES,
                   html.escape(", ".join(r["rule"] for r in thin[:8]) or "none")))
    head.append("</div>")
    return "".join(head)


def text_report(rows: list[dict] | None = None) -> str:
    rows = research.load() if rows is None else rows
    credible = leaderboard(rows, credible_only=True)
    if not credible:
        return ("No rule has a profitable reading on %d+ trades yet." % CREDIBLE_TRADES)
    lines = ["BEST READING PER RULE, BY WHERE THE IDEA CAME FROM",
             "  (at least %d trades; %%/month is what a 1,000 dollar account grows by "
             "each month, after fees, funding and spread)" % CREDIBLE_TRADES, ""]
    lines.append("  %-20s %-26s %-5s %6s %7s %9s %8s"
                 % ("rule", "came from", "chart", "trades", "/week", "per trade",
                    "%/month"))
    for r in credible:
        lines.append("  %-20s %-26s %-5s %6d %7.1f %9s %7.1f%%"
                     % ((r["rule"] or "")[:20], r["origin"][:26],
                        _tf(r["timeframe"]), r["trades"], r["per_week"],
                        plain.per_trade(r["net_per_trade_usd"]), r["per_month_pct"]))
    return "\n".join(lines)
