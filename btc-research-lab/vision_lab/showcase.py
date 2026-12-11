"""The report a person actually reads: what was found, what it measured, what to do.

Built for the chat/preview frame: KPI chips, an equity line with a legend, one bar per
graded period, and a plain-English verdict. No framework, no build step, no external
assets — the frame injects the theme variables and this file uses them.

The one rule that matters: a number appears only if a run produced it. Anything
missing is shown as missing, because a report that quietly omits an unmeasured claim
is worse than one that admits the gap.
"""
from __future__ import annotations

import html
from datetime import datetime, timezone

from . import inventory as inventory_mod
from . import plain

CSS = """
.rp { font-family: inherit; font-size: 13px; line-height: 1.5; color: var(--foreground); }
.rp h3 { font-size: 13px; font-weight: 600; margin: 18px 0 6px; letter-spacing: .02em; }
.rp .sub { opacity: .7; font-size: 12px; margin-bottom: 10px; }
.rp .chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 4px; }
.rp .chip { border: 1px solid var(--border); border-radius: 9px; padding: 6px 10px; min-width: 92px; }
.rp .chip .k { display: block; font-size: 10px; text-transform: uppercase;
              letter-spacing: .06em; color: var(--muted-foreground); }
.rp .chip .v { display: block; font-size: 16px; font-weight: 600;
              font-variant-numeric: tabular-nums; }
.rp .good .v { color: #2fb344; }
.rp .bad .v { color: #e5484d; }
.rp .warn .v { color: #e5a000; }
.rp td.warn { color: #e5a000; font-weight: 600; }
.rp .verdict { border-left: 3px solid var(--accent); padding: 8px 12px; margin: 12px 0;
               background: color-mix(in srgb, var(--accent) 8%, transparent); border-radius: 0 8px 8px 0; }
.rp .legend { display: flex; gap: 14px; font-size: 11px; color: var(--muted-foreground);
              margin-top: 4px; }
.rp .legend i { display: inline-block; width: 9px; height: 9px; border-radius: 2px; margin-right: 5px; }
.rp table { border-collapse: collapse; width: 100%; font-size: 12px; margin-top: 6px; }
.rp th { text-align: left; font-weight: 600; color: var(--muted-foreground);
         border-bottom: 1px solid var(--border); padding: 5px 6px; font-size: 11px;
         text-transform: uppercase; letter-spacing: .05em; }
.rp td { padding: 5px 6px; border-bottom: 1px solid color-mix(in srgb, var(--border) 50%, transparent);
         font-variant-numeric: tabular-nums; }
.rp .muted { color: var(--muted-foreground); }
.rp .note { font-size: 11px; color: var(--muted-foreground); margin-top: 8px; }
"""


def _chip(label: str, value: str, tone: str = "") -> str:
    return ('<div class="chip %s"><span class="k">%s</span><span class="v">%s</span></div>'
            % (tone, html.escape(label), html.escape(value)))


def _equity(equity: list[float], w: int = 720, h: int = 130) -> str:
    """Equity line, drawn from the run's own curve. Nothing invented."""
    if not equity or len(equity) < 2:
        return '<div class="muted">No equity path was produced for this run.</div>'
    lo, hi = min(equity), max(equity)
    span, n = (hi - lo) or 1.0, len(equity)
    pts = " ".join("%.1f,%.1f" % (3 + i * (w - 6) / (n - 1),
                                  h - 3 - (v - lo) * (h - 6) / span)
                   for i, v in enumerate(equity[:: max(1, n // 900)]))
    up = equity[-1] >= equity[0]
    colour = "#2fb344" if up else "#e5484d"
    delta = (equity[-1] / equity[0] - 1) * 100 if equity[0] else 0.0
    base = h - 3 - (equity[0] - lo) * (h - 6) / span
    return ('<svg viewBox="0 0 %d %d" width="100%%" height="%d" role="img" '
            'aria-label="account value over the test, %+.1f%%">'
            '<line x1="3" y1="%.1f" x2="%d" y2="%.1f" stroke="rgba(128,128,128,.4)" '
            'stroke-dasharray="4 4"/>'
            '<polyline fill="none" stroke="%s" stroke-width="1.8" points="%s"/>'
            '<text x="4" y="12" font-size="11" fill="%s">%+.1f%%</text></svg>'
            % (w, h, h, base, w - 3, base, colour, pts, colour, delta))


def _periods(folds: list[dict], w: int = 720, h: int = 90) -> str:
    """One bar per stretch of history, so a single bad stretch cannot hide."""
    if not folds:
        return ""
    vals = [float(f.get("sum_r") or 0.0) for f in folds]
    peak = max(abs(v) for v in vals) or 1.0
    slot, mid, n = (w - 6) / len(vals), h / 2, len(vals)
    bars = []
    for i, v in enumerate(vals):
        bh = abs(v) / peak * (mid - 8)
        y = mid - bh if v >= 0 else mid
        colour = "#2fb344" if v >= 0 else "#e5484d"
        bars.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" rx="2">'
                    '<title>stretch %d: %+.2f</title></rect>'
                    % (3 + i * slot + slot * 0.18, y, slot * 0.64, max(bh, 1.0), colour,
                       folds[i].get("fold", i + 1), v))
    won = sum(1 for v in vals if v > 0)
    return ('<svg viewBox="0 0 %d %d" width="100%%" height="%d" role="img" '
            'aria-label="result per stretch of history">'
            '<line x1="3" y1="%.1f" x2="%d" y2="%.1f" stroke="rgba(128,128,128,.4)"/>%s</svg>'
            '<div class="legend"><span><i style="background:#2fb344"></i>won (%d)</span>'
            '<span><i style="background:#e5484d"></i>lost (%d)</span></div>'
            % (w, h, h, mid, w - 3, mid, "".join(bars), won, n - won))


MIN_TRADES = inventory_mod.MIN_TRADES
"""
One floor for every surface. It used to be declared here and separately in the
inventory, which is how two reports can disagree about the same row; it now
lives in `inventory` (the base module) and this file reads it.
"""


def entry_report(entry: dict) -> str:
    """One measured rule, in full: the verdict, the money, the path, the periods."""
    m = ((entry.get("scalp") or {}).get("metrics")) or {}
    verdict = (entry.get("scalp") or {}).get("verdict") or {}
    name = (entry.get("family") or "rule").replace("_", " ")
    tf = str(entry.get("timeframe") or "?")
    tf_txt = ("every %s minutes" % tf if tf.isdigit() and int(tf) < 60
              else ("every %s hours" % (int(tf) // 60) if tf.isdigit() else "on %s bars" % tf))

    net = m.get("net_per_trade_usd")
    tone = "good" if (net or 0) > 0 else "bad"
    ratio = m.get("cost_ratio")
    if ratio is None:
        ratio_txt, ratio_tone = "not measurable", ""
    elif ratio < 0:
        ratio_txt, ratio_tone = "funding was paid to the holder", "good"
    else:
        ratio_txt, ratio_tone = plain.percent(ratio * 100), ("bad" if ratio > 0.5 else "good")
    chips = [
        _chip("trades", str(m.get("trades") or entry.get("trades") or 0)),
        _chip("per day", "%.1f" % (m.get("trades_per_day") or 0)),
        _chip("typical hold", plain.holding(m.get("median_hold_minutes"))),
        _chip("per trade after fees", plain.per_trade(net), tone),
        _chip("fees paid", "$%.0f" % abs(m.get("fees_usd") or 0)),
        _chip("costs vs winnings", ratio_txt, ratio_tone),
    ]
    # Does the per-trade figure survive its own error bar? The one-rule report is
    # where a reader goes to decide whether to trust a number, so the verdict and
    # its 95% range belong here more than anywhere — and the same reader decides
    # whether the money in this row is real.
    edge_txt, edge_cls = inventory_mod.edge_cell(entry)
    edge_note = inventory_mod.edge_note(dict(entry, net_per_trade_usd=net,
                                             trades=m.get("trades"),
                                             per_day=m.get("trades_per_day")))
    if edge_txt != "not tested":
        chips.append(_chip("is that real?", edge_txt,
                           "good" if edge_cls == "pos" else
                           ("bad" if edge_cls == "neg" else "")))
    why = plain.refusal(entry) if not verdict.get("scalp") else "it clears every scalp test"
    if net is not None and m.get("gross_per_trade_usd") is not None:
        total = (m.get("net_usd") or 0.0)
        if abs((net or 0) * (m.get("trades") or 1) - total) > max(0.5, abs(total) * 0.05):
            why += (" Note: the per-trade average and the total do not reconcile, so treat "
                    "this row as provisional until they do.")
    if (m.get("trades") or 0) < MIN_TRADES:
        why += (" With only %d trades this is an anecdote, not a measurement." % m["trades"])
    curve = entry.get("curve") or []
    return ('<div class="rp"><style>%s</style>'
            '<h3>%s · %s</h3>'
            '<div class="sub">%s</div>'
            '<div class="chips">%s</div>'
            '<div class="verdict"><strong>%s</strong><br>%s%s</div>'
            '<h3>Account value through the test</h3>%s'
            '<h3>Result per stretch of history</h3>%s'
            '<div class="note">Costs are Pionex 0.02%% maker / 0.05%% taker per leg plus '
            '8-hourly funding. Price data is Binance history with the newest bars from '
            'Pionex itself.</div></div>'
            % (CSS, html.escape(name.capitalize()), html.escape(tf_txt),
               html.escape(plain.verdict(entry)),
               "".join(chips),
               html.escape("Rejected" if not verdict.get("scalp") else "Passed"), html.escape(why),
               (("<br>" + html.escape(edge_note)) if edge_note else ""),
               _equity(curve), _periods(entry.get("folds") or [])))


MIN_TRADES = 30
"""
Below this many trades an average per-trade result is an anecdote: one lucky position
on a decade of daily bars outranked a rule with 221 measured trades and was headlined
as the nearest thing to working (2026-12-03). The same threshold decides what the
one-rule report calls an anecdote, so the two surfaces cannot disagree.
"""


def _m(row: dict) -> dict:
    return ((row.get("scalp") or {}).get("metrics")) or {}


def _npt(row: dict) -> float:
    return _m(row).get("net_per_trade_usd")


reading_of = inventory_mod.reading_of


def best_per_cell(rows: list[dict]) -> list[dict]:
    """One reading per rule and timeframe: the rule, not its luckiest setting.

    The registry keeps every setting ever tried, so a raw sort shows the same rule
    six times in its six stop distances and crowds out everything else. A cell is
    the unit a person compares: this rule, on this chart.

    WHICH reading speaks for the cell is decided by `inventory.anchored_cells`, the
    single producer the inventory's money table uses too, because the stand-up
    report and the inventory are read side by side off the same registry. Measured
    2026-12-07: built independently here, this table quoted ema channel on 2h at
    $27.48 and supertrend on 1h at $11.94 while the inventory quoted the same two
    cells at $12.00 and $5.28 — and on ha_trend on 15m they differed by 16 cents a
    trade. The $27.48 figure is the top of a search, the selection bias the cleared
    table had just been fixed for.

    Within a cell the settled ladder already prefers a reading that carries the
    random-entry control, so the entry column still describes a timed
    measurement; a sibling's error bar is kept beside the row for the same reason
    as before.
    """
    cells: dict = dict(inventory_mod.settled_rows(rows))
    # Keep each cell's barred reading beside the one it shows, so the money column
    # can be qualified with the verdict the lab actually measured for that rule and
    # chart — even when the bar landed on a different stop distance.
    siblings = inventory_mod._sibling_bars(rows)
    for key, cell in cells.items():
        if cell.get("net_edge"):
            continue
        alt = siblings.get(key)
        if alt is not None:
            cell = dict(cell)
            cell["edge_alt"] = inventory_mod._as_edge_alt(alt)
            cells[key] = cell
    return list(cells.values())


def closest(rows: list[dict], min_trades: int = MIN_TRADES) -> dict:
    """The rule worth calling 'closest to working', and the honest caveat.

    Two filters, in this order, because either one alone has already produced a
    headline that was true of the arithmetic and false of the evidence:

    1. enough trades to be a reading (not one lucky daily bar described as
       "$41.89 a trade" while the real reading had 221 trades at $9.26);
    2. the shape this lab is for — at least twice a day, held under four hours.
       A rule that makes $9.26 a trade but holds two days is not a scalp, and
       naming it "closest to working" under a scalping objective points at the
       wrong business.

    Falls back honestly: a firm sample of any shape, then a thin reading, each
    reported with `basis` so the caller can say which bar was used.
    """
    cells = best_per_cell(rows)
    firm = [r for r in cells if (_m(r).get("trades") or 0) >= min_trades]
    thin = [r for r in cells if (_m(r).get("trades") or 0) < min_trades]
    by_money = lambda r: -(_npt(r) or -99)          # noqa: E731 - tiny local key
    tiers = [
        ("firm scalp", sorted([r for r in firm if _is_scalp_cell(r)], key=by_money), False),
        ("firm reading of any shape", sorted(firm, key=by_money), False),
        ("too few trades", sorted(thin, key=by_money), True),
    ]
    for basis, ranked, is_thin in tiers:
        if ranked:
            return {"entry": ranked[0], "trades": _m(ranked[0]).get("trades"),
                    "thin": is_thin, "basis": basis, "runners_up": ranked[1:4],
                    "cells": len(cells), "skipped_thin": len(thin),
                    "min_trades": min_trades}
    return {"entry": None, "trades": 0, "thin": True, "basis": "nothing measured",
            "runners_up": [], "cells": 0, "skipped_thin": 0, "min_trades": min_trades}


def _is_scalp_cell(row: dict) -> bool:
    """The same shape test the inventory uses, so two reports cannot disagree."""
    m = _m(row)
    return ((m.get("trades_per_day") or 0.0) >= inventory_mod.SCALP_MIN_TRADES_PER_DAY
            and (m.get("median_hold_minutes") or 0.0) <= inventory_mod.SCALP_MAX_HOLD_MIN)


def _cell_row(r: dict) -> str:
    m = _m(r)
    net = m.get("net_per_trade_usd")
    entry_txt, entry_cls = inventory_mod.entry_word(r)
    # Does the money column survive its own error bar? Same reader as the
    # inventory, so the two tables cannot qual the same row differently.
    edge_txt, edge_cls = inventory_mod.edge_cell(r)
    cost_txt, cost_cls = inventory_mod.cost_word(
        dict(r, net_per_trade_usd=net, gross_per_trade_usd=m.get("gross_per_trade_usd"),
             cost_ratio=m.get("cost_ratio")))
    note = inventory_mod.edge_note(dict(r, trades=m.get("trades"),
                                        per_day=m.get("trades_per_day")))
    return ('<tr><td>%s</td><td>%s</td><td>%d</td><td>%.1f</td><td>%s</td>'
            '<td class="%s">%s</td><td class="%s">%s%s</td><td class="%s">%s</td>'
            '<td class="%s">%s</td></tr>'
            % (html.escape((r.get("family") or "").replace("_", " ")),
               html.escape(_tf_label(str(r.get("timeframe")))),
               m.get("trades") or 0,
               m.get("trades_per_day") or 0,
               html.escape(plain.holding(m.get("median_hold_minutes"))),
               "good" if (net or 0) > 0 else "",
               html.escape(plain.per_trade(net)),
               edge_cls, html.escape(edge_txt),
               ('<br><span style="font-size:10px;opacity:.75">%s</span>'
                % html.escape(note)) if note else "",
               cost_cls, html.escape(cost_txt),
               entry_cls, html.escape(entry_txt)))


HEAD = ('<tr><th>rule</th><th>chart</th><th>trades</th><th>per day</th>'
        '<th>hold</th><th>per trade</th><th>is that real?</th>'
        '<th>costs vs winnings</th><th>entries vs a dart</th></tr>')


def board(rows: list[dict], found: dict | None = None, limit: int = 12) -> str:
    """The research stand-up: where ideas come from, what was measured, what won."""
    found = found or {}
    measured = [r for r in rows if r.get("verdict") not in (None, "refused")]
    passed = [r for r in measured if ((r.get("scalp") or {}).get("verdict") or {}).get("scalp")]
    distinct = len({(r.get("family"), str(r.get("timeframe")), str(r.get("params")),
                     r.get("stop_atr")) for r in measured})
    pick = closest(measured)
    cells = best_per_cell(measured)
    firm = [r for r in cells if (_m(r).get("trades") or 0) >= pick["min_trades"]]
    thin_all = [r for r in cells if (_m(r).get("trades") or 0) < pick["min_trades"]]
    # Scalp shape first, then money. Under a scalping objective a table ranked on
    # money alone is topped by rules holding two days, which is the wrong business
    # and it also buries the entry column: every scalp-shaped reading was pushed
    # off the list, so the owner never saw the one fact that decides whether a
    # family should be refined or dropped.
    scalp_first = sorted([r for r in firm if _is_scalp_cell(r)], key=lambda r: -(_npt(r) or -99))
    rest = sorted([r for r in firm if not _is_scalp_cell(r)], key=lambda r: -(_npt(r) or -99))
    best = (scalp_first + rest)[:limit]
    thin = sorted(thin_all, key=lambda r: -(_npt(r) or -99))[:4]

    source_chips = [
        _chip("found and queued", str(found.get("queued_from_sources", 0))),
        _chip("repos read", str(found.get("repos_seen", 0))),
        _chip("papers noted", str(found.get("papers_seen", 0))),
        _chip("distinct tests", str(distinct)),
        _chip("passed the scalp test", str(len(passed)),
              "good" if passed else "warn"),
    ]
    head = ('<div class="rp"><style>%s</style>'
            '<h3>Where the ideas come from</h3>'
            '<div class="chips">%s</div>' % (CSS, "".join(source_chips)))
    if found.get("unavailable"):
        head += ('<div class="note">Unavailable right now: %s</div>'
                 % html.escape("; ".join("%s — %s" % kv for kv in found["unavailable"].items())))
    if not cells:
        return head + '</div>'

    # The heading said "best per-trade result first", which is no longer what the
    # table does: since 2026-12-07 each row is quoted at the middle of its own
    # measured settings (`inventory.settled_rows`), the same reading the main report
    # uses. Ranking is still by the figure shown, so a losing rule can top a table of
    # losers — that has always been true of this section and is why it is called
    # "closest".
    body = ['<h3>Closest to working (ranked on what each rule makes per trade, '
            'quoted at the middle of the settings it has been measured at)</h3>']
    if pick["skipped_thin"]:
        body.append('<div class="note">%d rule-and-chart combinations are excluded here '
                    'because they placed fewer than %d trades — too few to be a reading, '
                    'however good the average. They are listed at the bottom.</div>'
                    % (pick["skipped_thin"], pick["min_trades"]))
    body.append(HEAD)
    for r in best:
        body.append(_cell_row(r))
    body.append("</table>")
    # What the entry column actually licenses, said once in one sentence. The
    # three states are not interchangeable: a rule measurably worse than a dart
    # is a broken entry, a rule that cannot be told apart from a dart is
    # unfinished evidence at this sample size, and a rule whose edge is smaller
    # than its toll is a cost problem. Calling the middle one "uninformative"
    # told the owner to stop searching when nothing had been ruled out.
    shown = [r for r in best if (_m(r).get("trades") or 0) >= pick["min_trades"]]
    timed = [r for r in shown if reading_of(r)]
    worse = [r for r in timed if reading_of(r) == "worse than random"]
    unsaid = [r for r in timed if reading_of(r) in inventory_mod.NULL_NO_SKILL]
    live = [r for r in timed if reading_of(r) in inventory_mod.NULL_INFORMATIVE]
    if timed:
        parts = ["%d of the %d readings above %s had their entries timed against a dart "
                 "with the same stop and hold."
                 % (len(timed), len(shown), "has" if len(timed) == 1 else "have")]
        if worse:
            parts.append("%d are measurably worse than the dart, which is a defect in the "
                         "entry rather than a cost problem." % len(worse))
        if unsaid:
            parts.append("%d cannot be told apart from the dart at this sample size — that "
                         "is a shortage of evidence, not proof the entry is worthless."
                         % len(unsaid))
        if live:
            parts.append("%d carry a real edge that the round trip is larger than, so they "
                         "are worth attacking on the exit or the fees." % len(live))
        # The bar this column is graded on, so a reader is not left assuming two
        # sigma. One shared sentence with the inventory board.
        _note = inventory_mod.null_bar_note(rows)
        if _note:
            parts.append(_note)
        body.append('<div class="note">%s</div>' % html.escape(" ".join(parts)))
    # The money column is a point estimate. Say how many of the readings above have
    # been tested against their own noise, and how many had not been measured for it
    # yet — a column that is silent about its coverage invites the reader to assume
    # "not tested" means "fine".
    barred = [r for r in shown if inventory_mod.edge_cell(r)[0] != "not tested"]
    if shown:
        one = len(barred) == 1
        parts2 = ["%d of these %d readings %s an error bar on the money per trade"
                  % (len(barred), len(shown), "carries" if one else "carry")]
        inside = [r for r in barred
                  if inventory_mod.edge_cell(r)[0].startswith("inside its noise")]
        weak = [r for r in barred
                if inventory_mod.edge_cell(r)[0].startswith("too weak to judge")]
        refuted = [r for r in barred
                   if inventory_mod.edge_cell(r)[0].startswith("measurably loses")]
        proven = [r for r in barred if inventory_mod.edge_cell(r)[0].startswith("real")]
        if weak:
            parts2.append((("%d were traded too thinly for the test to see an edge as small "
                            "as their fees, so they are open questions rather than "
                            "rejections" % len(weak)) if len(weak) > 1 else
                           "it was traded too thinly for the test to see an edge as small "
                           "as its fees, so it is an open question rather than a rejection"))
        if inside:
            parts2.append("%d cannot be told apart from zero at this sample size" % len(inside)
                          if len(inside) > 1 else
                          "it cannot be told apart from zero at this sample size")
        if refuted:
            other = any("other stop" in inventory_mod.edge_cell(r)[0] for r in refuted)
            parts2.append((("%d lose by more than their own scatter, which is a refutation "
                            "rather than a shortage of data" % len(refuted)) if len(refuted) > 1
                           else "it loses by more than its own scatter, which is a refutation "
                                "rather than a shortage of data")
                          + (" (measured at a different stop distance from the one shown)"
                             if other else ""))
        if proven:
            parts2.append(("%d are larger than their scatter, which is what an edge looks "
                           "like" % len(proven)) if len(proven) > 1 else
                          "it is larger than its own scatter, which is what an edge looks like")
        if len(barred) < len(shown):
            parts2.append("the rest were measured before the bar existed and say so")
        body.append('<div class="note">%s.</div>' % html.escape("; ".join(parts2)))
    if thin:
        body.append('<h3>Too few trades to judge</h3>'
                    '<div class="note">Listed so nothing is hidden, not as candidates: '
                    'an average over a handful of trades is luck, not an edge.</div>'
                    '<table>' + HEAD + "".join(_cell_row(r) for r in thin) + "</table>")
    if not passed:
        lead = "Nothing has cleared the scalp bar yet."
        if pick["entry"] is not None:
            said = {"firm scalp": "The nearest rule that trades twice a day and holds "
                                  "under four hours is",
                    "firm reading of any shape": "No rule trades often and briefly "
                                                 "enough to be a scalp, so the best "
                                                 "measured reading of any shape is",
                    "too few trades": "Nothing has been measured often enough to judge; "
                                      "the best reading so far is",
                    }.get(pick["basis"], "The nearest is")
            lead += (" %s %s on %s at %d trades, %s."
                     % (said,
                        (pick["entry"].get("family") or "").replace("_", " "),
                        _tf_label(str(pick["entry"].get("timeframe"))),
                        _m(pick["entry"]).get("trades") or 0,
                        plain.per_trade(_npt(pick["entry"]))))
        body.append('<div class="verdict"><strong>%s</strong>'
                    '<br>Every rule above still loses money on the average trade after '
                    'fees, or holds positions far too long to be a scalp. That is the '
                    'honest result so far.</div>' % html.escape(lead))
    return head + "".join(body) + "</div>"


def _tf_label(tf: str) -> str:
    if tf.isdigit():
        n = int(tf)
        return "%dm" % n if n < 60 else "%dh" % (n // 60)
    return {"D": "daily", "W": "weekly", "M": "monthly"}.get(tf, tf)


def render(entry: dict) -> str:
    """Standalone HTML page, for saving or opening outside the chat frame."""
    return ("<!doctype html><meta charset='utf-8'><title>BTC lab report</title>"
            "<style>body{margin:0;padding:18px;background:#0d1117;color:#e6edf3;"
            "font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif}"
            ".rp .chip .k,.rp .muted{color:#8b949e}.rp .chip{border-color:#30363d}"
            ".rp td,.rp th{border-color:#21262d}</style>" + entry_report(entry))
