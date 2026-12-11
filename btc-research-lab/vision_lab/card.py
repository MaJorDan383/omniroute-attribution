"""Live status card: one HTML view of the rule, its history and current state.

The card is the artefact a human reads, so it has to answer the question the lab
is actually graded on — how often does this rule trade, how long does it hold,
and what share of the gross does the cost bill take — not merely how much it made
over five years. Those numbers are *measured at render time* from the trade list
`families.run` produces (the same code path the registry uses), never copied from
a stored field: `live_config.json` carries no scalp block at all, so a card that
only printed what it found would silently omit the four numbers that decide
whether a rule is a scalp — and flatter a swing rule in a scalping lab.

Two surfaces, one source:

* `render()`  the full page (dashboard `/card`, `runs/live_card.html`);
* `widget()`  a chat-sized fragment (verdict, KPI chips, equity line, period
  bars) for the agent to paste when asked what the rule is doing.

Nothing here places orders, and every number is traceable to a re-runnable run.
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from . import config
from .scalp import MAX_COST_RATIO, MAX_HOLD_MINUTES, MIN_TRADES_PER_DAY

CACHE = config.RUNS / "live_card_scalp.json"
# 3: the block carries per-stretch money (`folds_money`), so a page that used to
# print "+12.02R" can print what each stretch paid. A cached block from schema 2
# has no such field, and reusing it would leave the page in the old unit.
CACHE_SCHEMA = 3


def _chip(label: str, value: str, tone: str = "") -> str:
    return (f'<div class="chip {tone}"><span class="k">{html.escape(label)}</span>'
            f'<span class="v">{html.escape(value)}</span></div>')


def funding_note(fb: dict | None) -> str:
    """Plain words for where the funding bill's rates actually came from.

    The card used to say "funding from Pionex's 8h history" as a fixed claim. The
    venue only publishes about 166 days of its own rates, so on the live 2-hour
    rule 190 of 2,598 charged settlements (7%) came from Pionex and the other
    2,408 came from the proxy series carrying older history: an assumed cost
    presented as a measured one. Say the share the run actually paid.
    """
    fb = fb or {}
    basis = str(fb.get("basis") or "")
    n = int(fb.get("settlements") or 0)
    venue = int(fb.get("venue_settlements") or 0)
    if not fb or not basis:
        # No stamp at all: the rule was never measured with a funding block, or
        # its scoreboard is unavailable. Saying "no funding was charged" here
        # would be a claim we cannot support.
        return ""
    if basis == "fees-only":
        return "fees only, no funding charged"
    if basis == "injected":
        return f"funding from a supplied rate series ({n:,} settlements)"
    if basis == "none":
        return "no funding series was charged"
    if n <= 0:
        return "no funding settlement fell inside a trade"
    share = 100.0 * venue / n
    if basis == "venue":
        return f"funding at Pionex's own 8-hour rates ({n:,} settlements)"
    if basis == "proxy-only":
        return (f"funding is an <b>estimate</b>: Pionex's own rate history does not "
                f"reach this window, so all {n:,} settlements used a proxy series")
    return (f"funding: <b>{venue:,} of {n:,} settlements ({share:.0f}%)</b> at Pionex's own "
            f"8-hour rate, the other {n - venue:,} from a proxy series for older history")



# ------------------------------------------------------------------ measuring
def measure_scalp(live: dict, bars: list[dict]) -> dict:
    """Re-measure the live rule's scalp scoreboard on `bars` (pure, no cache).

    Returns `{"ok": False, "error": ...}` rather than guessing when the rule is not
    a ported family: the card then says the scoreboard is unavailable instead of
    showing a number measured for some other rule.
    """
    from . import families

    family = live.get("family")
    if live.get("strategy") != "family" or family not in families.FAMILIES:
        return {"ok": False,
                "error": "not a ported family — no scalp measurement for this rule type"}
    if not bars:
        return {"ok": False, "error": "no cached bars to measure on"}
    stop_atr = float(live.get("stop_atr") or 3.0)
    stats = families.run(bars, family, params=live.get("params"), stop_atr=stop_atr)
    block = stats.get("scalp") or {}
    curve = stats.get("curve") or []
    # Sample to at most ~180 points (ceil, so a 899-point curve gives 180, not 225).
    step = max(1, -(-len(curve) // 180))
    # The six stretches in MONEY, measured on this same run. `live_config` stores
    # the stretches only in risk units ("+12.02R"), which is the lab's shorthand
    # rather than a number a reader can weigh, so the page rebuilt the bars from
    # the trade list. Enlightening on the live rule: its fourth stretch paid
    # $965.90 on 22 trades and its newest paid $11.10 on 40 — the same page used
    # to print "+45.31R" and "+3.25R" beside a legend nobody outside this repo
    # can read.
    folds_money = []
    try:
        from . import wf
        folds_money = wf._fold_stats(bars, {"trade_list": stats.get("trade_list") or []},
                                     wf.folds_by_time(bars, 6))
    except Exception:            # a broken fold pass must not blank the page
        folds_money = []
    return {
        "ok": True,
        "family": family, "interval": str(live.get("interval")),
        "params": stats.get("params"), "stop_atr": stop_atr,
        "as_of_bar": bars[-1]["t"], "bars": len(bars),
        "trades": stats.get("trades"), "avg_r": round(stats.get("avg_r") or 0.0, 3),
        "net_pct": round(stats.get("net_pct") or 0.0, 1),
        "win_rate": round(stats.get("win_rate") or 0.0, 1),
        "metrics": block.get("metrics") or {},
        # Where the funding bill's rates came from, so the card can print the share
        # it actually paid instead of asserting the venue supplied all of them.
        "funding": stats.get("funding") or {},
        "verdict": block.get("verdict") or {},
        "folds": (live.get("backtest") or {}).get("folds") or [],
        "folds_money": folds_money,
        "equity": [round(curve[i], 2) for i in range(0, len(curve), step)],
    }


def _cache_key(live: dict) -> str:
    return json.dumps({"s": live.get("strategy"), "f": live.get("family"),
                       "p": live.get("params"), "x": live.get("stop_atr"),
                       "i": str(live.get("interval"))}, sort_keys=True)


def _real(doc, name: str) -> dict:
    """Load `name` from data/ unless `doc` was supplied (keeps types narrow)."""
    if doc is not None:
        return doc
    path = config.DATA / name
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _meta_stamp(live: dict) -> int | None:
    """Last bar timestamp from the cache sidecar, without reading 24k CSV rows.

    The dashboard repaints `/status` on a timer, and a cache hit must not cost a
    full series load: the sidecar records the same `last` ms the CSV ends on.
    """
    try:
        from . import data, venue
        path = venue.cache_path(data.perp_symbol(live.get("symbol") or "PIONEX:BTCUSDT.P"),
                                data.normalise_interval(str(live.get("interval") or "120")))
        meta = json.loads(venue.meta_path(path).read_text(encoding="utf-8"))
        return int(meta.get("last"))
    except Exception:
        return None


def live_scalp(live: dict | None = None, bars: list[dict] | None = None,
               use_cache: bool = True) -> dict:
    """The live rule's scalp block, memoised on rule identity + last bar.

    A render may cost one cached CSV read (24k rows) but not a re-measure of a rule
    that has not changed and a bar that has not closed, since the dashboard repaints
    `/status` and `/card` on demand.
    """
    live = _real(live, "live_config.json")
    key = _cache_key(live)

    # Cheap path first: the sidecar says which bar the cached CSV ends on, so a
    # cache hit costs one small JSON read instead of the whole series.
    if bars is None and use_cache and CACHE.exists():
        stamp = _meta_stamp(live)
        if stamp is not None:
            try:
                cached = json.loads(CACHE.read_text(encoding="utf-8"))
                if (cached.get("schema") == CACHE_SCHEMA and cached.get("key") == key
                        and cached.get("as_of_bar") == stamp):
                    return cached.get("scalp") or {"ok": False, "error": "empty cache"}
            except (json.JSONDecodeError, OSError):
                pass

    if bars is None:
        try:
            from . import data
            path = data.fetch(live.get("symbol") or "PIONEX:BTCUSDT.P",
                              str(live.get("interval") or "120"),
                              int(live.get("history_days") or 2000))
            bars = data.load_csv(path)
        except Exception as exc:                 # offline: say so, never invent
            return {"ok": False, "error": f"could not load bars: {exc}"}
    if not bars:
        return {"ok": False, "error": "no cached bars to measure on"}

    stamp = bars[-1]["t"]
    if use_cache and CACHE.exists():
        try:
            cached = json.loads(CACHE.read_text(encoding="utf-8"))
            if (cached.get("schema") == CACHE_SCHEMA and cached.get("key") == key
                    and cached.get("as_of_bar") == stamp):
                return cached.get("scalp") or {"ok": False, "error": "empty cache"}
        except (json.JSONDecodeError, OSError):
            pass

    scalp = measure_scalp(live, bars)
    if scalp.get("ok") and use_cache:
        try:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps({"schema": CACHE_SCHEMA, "key": key,
                                         "as_of_bar": stamp, "scalp": scalp},
                                        indent=1), encoding="utf-8")
        except OSError:
            pass
    return scalp


def clear_cache() -> None:
    """Drop the memoised measurement (tests, and after the live rule changes)."""
    try:
        CACHE.unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ rendering
def _hold(mins) -> str:
    mins = float(mins or 0)
    return f"{mins / 60:.1f} h" if mins >= 180 else f"{mins:.0f} min"


def _ratio(v) -> str:
    return "—" if v is None else f"{v * 100:.0f}%"


def _verdict_line(scalp: dict) -> tuple[str, str]:
    """(tone, one sentence). Never softens a failure into a neutral phrase."""
    if not scalp.get("ok"):
        return "warn", ("has no scalp scoreboard — "
                        + html.escape(str(scalp.get("error") or "not measured")))
    v = scalp.get("verdict") or {}
    m = scalp.get("metrics") or {}
    if v.get("scalp"):
        return "good", (f"<b>is a scalp</b>: {m.get('trades_per_day')} trades/day, median hold "
                        f"{_hold(m.get('median_hold_minutes'))}, costs "
                        f"{_ratio(m.get('cost_ratio'))} of gross")
    return "bad", ("<b>is not a scalp</b> — "
                   + "; ".join(html.escape(r) for r in (v.get("reasons") or ["no verdict"])))


def _spark(equity: list[float], w: int = 420, h: int = 64, label: str = "equity") -> str:
    if not equity or len(equity) < 2:
        return '<div class="muted">no equity path</div>'
    lo, hi = min(equity), max(equity)
    span = (hi - lo) or 1.0
    n = len(equity)
    pts = [f"{3 + i * (w - 6) / (n - 1):.1f},{h - 3 - (v - lo) * (h - 6) / span:.1f}"
           for i, v in enumerate(equity)]
    colour = "#2fb344" if equity[-1] >= equity[0] else "#e5484d"
    base = h - 3 - (equity[0] - lo) * (h - 6) / span
    delta = (equity[-1] / equity[0] - 1) * 100 if equity[0] else 0.0
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" role="img" '
            f'aria-label="{html.escape(label)} curve, {delta:+.1f}%">'
            f'<line x1="3" y1="{base:.1f}" x2="{w - 3}" y2="{base:.1f}" '
            f'stroke="rgba(128,128,128,.45)" stroke-dasharray="3 3"/>'
            f'<polyline fill="none" stroke="{colour}" stroke-width="1.5" '
            f'points="{" ".join(pts)}"/></svg>')


def _dollars_per_r(scalp: dict) -> float | None:
    """What one unit of risk was worth in dollars on this run, or None.

    The setup buckets are stored in risk units, and the page printed them as
    "+1.10R". Both the per-trade dollars and the per-trade risk multiple are
    averages of the same trade list, so their ratio converts one into the other
    without borrowing a scale from another rule. Returns None rather than a guess
    when either side is missing, and the table then says the money was not
    recorded instead of falling back to the shorthand.
    """
    m = scalp.get("metrics") or {}
    avg_r = scalp.get("avg_r")
    net = m.get("net_per_trade_usd")
    if net is None or not avg_r:
        return None
    return float(net) / float(avg_r)


def _setup_table_rows(live: dict, scalp: dict) -> str:
    buckets = live.get("calibration", {}).get("buckets") or []
    scale = _dollars_per_r(scalp)
    out = []
    for b in buckets:
        if scale is None or b.get("avg_r") is None:
            avg = '<td class="n muted">not recorded</td>'
        else:
            usd = float(b["avg_r"]) * scale
            avg = ('<td class="n %s">%s$%.2f</td>'
                   % ("good" if usd >= 0 else "bad", "+" if usd >= 0 else "−",
                      abs(usd)))
        out.append("<tr><td>%s</td><td class=n>%s</td><td class=n>%s%%</td>%s"
                   "<td class=muted>%s</td></tr>"
                   % (html.escape(str(b.get("bucket", "—"))), b.get("trades", "—"),
                      b.get("win_rate", "—"), avg,
                      "usable" if b.get("reliable") else "too few to trust"))
    return "".join(out)


def _period_bars(folds: list[dict], w: int = 420, h: int = 56) -> str:
    """One bar per grading period, sized in DOLLARS, so a losing period is visible.

    It used to be sized and titled in R. R is a risk multiple: a reader has to know
    what the account risked per trade before "+45.31R" means anything, and the two
    rules this lab once cleared were never quoted to the owner that way. `folds`
    here is the money version (`sum_usd_net`), and a stretch with no money recorded
    is titled as such rather than drawn at a fabricated zero.
    """
    if not folds:
        return ""
    vals = [f.get("sum_usd_net") for f in folds]
    known = [abs(float(v)) for v in vals if v is not None]
    if not known or max(known) <= 0:
        return ""
    peak = max(known)
    n = len(vals)
    slot = (w - 6) / n
    mid = h / 2
    rects = []
    for i, v in enumerate(vals):
        if v is None:                     # no money recorded for this stretch
            rects.append(f'<rect x="{3 + i * slot + slot * 0.15:.1f}" y="{mid - 0.5:.1f}" '
                         f'width="{slot * 0.7:.1f}" height="1" fill="rgba(128,128,128,.6)">'
                         f'<title>period {folds[i].get("fold")}: not recorded</title></rect>')
            continue
        bh = min(abs(float(v)), peak) / peak * (mid - 2)
        y = mid - bh if v >= 0 else mid
        colour = "#2fb344" if v >= 0 else "#e5484d"
        x = 3 + i * slot + slot * 0.15
        rects.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{slot * 0.7:.1f}" '
                     f'height="{max(bh, 0.8):.1f}" fill="{colour}" rx="1.5">'
                     f'<title>period {folds[i].get("fold")}: '
                     f'{"made" if v >= 0 else "lost"} ${abs(float(v)):,.2f}</title></rect>')
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" role="img" '
            f'aria-label="result by period, in dollars">'
            f'<line x1="3" y1="{mid:.1f}" x2="{w - 3}" y2="{mid:.1f}" '
            f'stroke="rgba(128,128,128,.45)"/>{"".join(rects)}</svg>')


def _money_folds(scalp: dict) -> list[dict]:
    """The six stretches that carry money, or [] when the run recorded none.

    Used for anything that draws or counts: a stretch with no money cannot be
    drawn at a height or counted as won, and inventing a zero for it would read
    as "that stretch broke even", which is a measurement it does not have.
    """
    rows = scalp.get("folds_money") or []
    return [f for f in rows if f.get("sum_usd_net") is not None]


def _all_folds(scalp: dict) -> list[dict]:
    """Every stretch the run knows about, money or not, for the period table.

    The table is where a reader looks for the ones that went wrong, so a stretch
    with no money recorded belongs in it — labelled as unrecorded, not omitted.
    """
    rows = scalp.get("folds_money") or []
    return rows if rows else [dict(f, sum_usd_net=None)
                              for f in (scalp.get("folds") or [])]


def _usd_text(usd: float | None) -> str:
    """'+$120.50' / '−$30.25' / 'not recorded' — one wording for every surface."""
    if usd is None:
        return "not recorded"
    return "%s$%s" % ("+" if usd >= 0 else "−", format(abs(float(usd)), ",.2f"))


def _stretch_money_line(scalp: dict) -> str:
    """The chat-sized form of the period table: every stretch, in dollars."""
    rows = _all_folds(scalp)
    if not rows:
        return ""
    return "By stretch: " + " · ".join(_usd_text(f.get("sum_usd_net")) for f in rows)


def _money_per_trade(scalp: dict, bt: dict) -> float | None:
    """Dollars a typical trade kept, after fees, funding and spread.

    Preferred from the live measurement (it is charged on the same trade list as
    everything else on the page); `avg_r` is NOT a fallback, because a risk
    multiple is the unit this page is being taken out of.
    """
    m = scalp.get("metrics") or {}
    if m.get("net_per_trade_usd") is not None:
        return float(m["net_per_trade_usd"])
    return None


def _money_chip(scalp: dict, bt: dict) -> str:
    value = _money_per_trade(scalp, bt)
    if value is None:
        return _chip("per trade after costs", "not recorded")
    return _chip("per trade after costs", "%s$%.2f" % ("+" if value >= 0 else "−", abs(value)),
                 "good" if value > 0 else "bad")


def _period_table_rows(scalp: dict, bt: dict) -> str:
    """The period table, in dollars where the run recorded money.

    Falls back to "not recorded" per stretch rather than to the stored R figure:
    printing "+12.02R" under a dollars heading would be the same defect in the
    opposite direction.
    """
    rows = _all_folds(scalp)
    if not rows:
        rows = [dict(f, sum_usd_net=None) for f in (bt.get("folds") or [])]
    out = []
    for f in rows:
        usd = f.get("sum_usd_net")
        cls = "n" if usd is None else ("n good" if usd >= 0 else "n bad")
        out.append("<tr><td>%s → %s</td><td class=n>%s</td><td class=%s>%s</td>"
                   "<td class=n>%s%%</td></tr>"
                   % (f.get("start", "—"), f.get("end", "—"), f.get("trades", "—"),
                      cls, _usd_text(usd), f.get("win_rate", "—")))
    return "".join(out)


def _stretch_line(scalp: dict) -> str:
    """'won money in 5 of 6 stretches', counted in the unit the page shows.

    Counts only the stretches that recorded money, and says how many did not:
    an unrecorded stretch is neither a win nor a loss, and counting it as a loss
    is the kind of quiet deflation that makes a rule look worse than it measured.

    The count is this page's own: it is folded from the trade list this run
    produced, on the bars this page prints. The inventory folds the store's six
    stretches, which were cut from a measurement ending on a different day, so the
    two can differ by one on the same rule (2026-12-05: this page counted 6 of 6
    for the live 2-hour rule, the inventory 5 of 6). Saying which cut it counted is
    what keeps two honest pages from reading as a contradiction.
    """
    rows = _all_folds(scalp)
    if len(rows) < 2:
        return ""
    scored = [f for f in rows if f.get("sum_usd_net") is not None]
    missing = len(rows) - len(scored)
    if not scored:
        return ("None of the %d stretches it was measured over has money recorded."
                % len(rows))
    won = sum(1 for f in scored if float(f["sum_usd_net"]) > 0)
    if won == len(scored):
        said = ("It won money in all %d stretches of the history on this page."
                % len(scored))
    else:
        said = ("It won money in %d of the %d stretches of the history on this page."
                % (won, len(scored)))
    if missing:
        said += (" %d stretch%s has no money recorded and is not counted either way."
                 % (missing, "" if missing == 1 else "es"))
    return said


def _scalp_section(scalp: dict) -> str:
    if not scalp.get("ok"):
        return (f'<div class="note warn">scalp scoreboard unavailable: '
                f'{html.escape(str(scalp.get("error") or "not measured"))}</div>')
    m = scalp.get("metrics") or {}
    tpd = m.get("trades_per_day") or 0
    hold = m.get("median_hold_minutes") or 0
    ratio = m.get("cost_ratio")
    per_trade = m.get("net_per_trade_usd") or 0
    chips = [
        _chip("trades / day", f"{tpd:.2f}", "good" if tpd >= MIN_TRADES_PER_DAY else "bad"),
        _chip("median hold", _hold(hold), "good" if hold <= MAX_HOLD_MINUTES else "bad"),
        _chip("costs / gross", _ratio(ratio),
              "good" if ratio is not None and ratio <= MAX_COST_RATIO else "bad"),
        _chip("net / trade", f"${per_trade:+.2f}", "good" if per_trade > 0 else "bad"),
        _chip("fees", f"${m.get('fees_usd', 0):,.0f}"),
        _chip("funding", f"${m.get('funding_usd', 0):,.0f}"),
    ]
    fund = funding_note(scalp.get("funding"))
    return ('<div class="chips">' + "".join(chips) + "</div>"
            '<div class="note">Measured now from this rule\'s own trade list: 0.05% taker on '
            'both legs' + ("" if not fund else ", " + fund) + '. A scalp needs '
            f'≥{MIN_TRADES_PER_DAY:g} trades/day, median hold ≤{MAX_HOLD_MINUTES:g} min and '
            f'costs ≤{MAX_COST_RATIO * 100:.0f}% of gross.</div>')


def widget(live: dict | None = None, status: dict | None = None,
           scalp: dict | None = None) -> str:
    """A chat-sized fragment: verdict, scalp KPIs, equity line, period bars."""
    live = _real(live, "live_config.json")
    status = _real(status, "watch_status.json")
    if scalp is None:
        scalp = live_scalp(live)

    bt = live.get("backtest") or {}
    rule = live.get("rule_text") or live.get("family") or "rule"
    pos = status.get("position")
    if pos:
        state = f"in a {pos['dir']} from {pos['entry_px']:,.0f}, trail {pos['stop']:,.0f}"
    else:
        state = "flat"

    tone, line = _verdict_line(scalp)
    ok = bool(scalp.get("ok"))
    net_pct = scalp.get("net_pct") if ok else bt.get("net_pct")
    chips = [
        _money_chip(scalp, bt),
        _chip("win rate", f"{scalp.get('win_rate', bt.get('win_rate', 0))}%"),
        _chip("trades", str(scalp.get("trades", bt.get("trades", 0)))),
        _chip("net", f"{(net_pct or 0):+.1f}%"),
    ]
    span = live.get("data") or {}
    return f"""<div class="wrap">
<style>
 .wrap {{ font-family: inherit; font-size: 13px; line-height: 1.5; }}
 .wrap .chip {{ border:1px solid rgba(128,128,128,.35); border-radius:8px; padding:5px 9px; min-width:88px; }}
 .wrap .chips {{ display:flex; flex-wrap:wrap; gap:7px; margin:8px 0 2px; }}
 .wrap .chip .k {{ display:block; font-size:10px; text-transform:uppercase; letter-spacing:.05em; opacity:.65; }}
 .wrap .chip .v {{ display:block; font-size:15px; font-weight:600; font-variant-numeric:tabular-nums; }}
 .wrap .chip.good .v {{ color:#2fb344; }} .wrap .chip.bad .v {{ color:#e5484d; }}
 .wrap .good {{ color:#2fb344; }} .wrap .bad {{ color:#e5484d; }} .wrap .warn {{ color:#d99a00; }}
 .wrap .note {{ font-size:11px; opacity:.7; margin-top:6px; }}
 .wrap .hdr {{ font-size:10px; text-transform:uppercase; letter-spacing:.06em; opacity:.65; margin:14px 0 3px; }}
</style>
<div style="font-size:15px;font-weight:600">BTC perpetual · {html.escape(str(live.get('symbol') or 'PIONEX:BTCUSDT.P'))}</div>
<div class="note">{html.escape(str(live.get('interval')))}m · {html.escape(rule)}
 · last bar {html.escape(str(status.get('last_bar') or '—'))} UTC
 at {(status.get('last_close') or 0):,.1f}</div>
<div class="note">Right now: <b>{html.escape(state)}</b>
 · confidence {confidence_line(live)}</div>
<div class="{tone}" style="margin-top:8px">This rule {line}.</div>
{_scalp_section(scalp)}
<div class="chips">{''.join(chips)}</div>
<div class="hdr">Equity, 1,000 start · {(net_pct or 0):+.1f}%</div>
{_spark(scalp.get('equity') or [])}
<div class="hdr">Result by period, in dollars</div>
{_period_bars(_money_folds(scalp) or bt.get('folds') or [])}
<div class="note">{html.escape(_stretch_line(scalp))}</div>
<div class="note">{html.escape(_stretch_money_line(scalp))}</div>
<div class="note">{html.escape(str(span.get('start') or '—'))} → {html.escape(str(span.get('end') or '—'))}
 · {scalp.get('bars') or span.get('bars') or 0:,} bars · {live.get('risk_pct', 1)}% risk/trade
 · 0.05% taker both legs · {funding_note(scalp.get('funding')) or 'funding basis not stated'}</div>
</div>"""


# What each breadth label licenses, in the words a reader needs rather than the
# label's own name. The card printed the raw token — "confidence LUCKY" reads as a
# promise to someone who has not been following the labels, when it is the opposite:
# the record stops paying once a few trades are removed. One gloss per verdict, and
# an unknown label passes through unglossed rather than being given a meaning.
CONFIDENCE_GLOSS = {
    "HIGH": "it replicated across symbols and through time",
    "MODERATE": "it replicated on BTC and partly elsewhere",
    "BTC-ONLY": "it worked on BTC and nowhere else",
    "LUCKY": "most of its result is a few trades",
    "SPIKE": "one small change to its settings and the edge goes",
    "FADED": "the edge was there earlier and is gone lately",
    "SELECTION-RISK": "it may be the best of too many attempts",
    "UNPROVEN": "not proven out of its own history yet",
    "NO-DATA": "not measured on enough symbols to say",
}


def confidence_line(live: dict) -> str:
    """The 'confidence' fragment: the label plus what it means, as HTML."""
    conf = live.get("confidence") or {}
    label = str(conf.get("label") or "—")
    gloss = CONFIDENCE_GLOSS.get(label)
    if not gloss:
        return html.escape(label)
    return "%s <span class=\"muted\">— %s</span>" % (html.escape(label), html.escape(gloss))


def render(live: dict | None = None, status: dict | None = None,
           scalp: dict | None = None) -> str:
    live = _real(live, "live_config.json")
    status = _real(status, "watch_status.json")
    if scalp is None:
        scalp = live_scalp(live)

    bt = live["backtest"]
    if live.get("strategy") == "family":
        rule = live.get("rule_text", live.get("family", "rule"))
    else:
        cfg = live["cfg"]
        rule = (f"{cfg['donchian']}-bar Donchian breakout, "
                f"{'long+short' if cfg['allow_short'] else 'long only'}, "
                f"{cfg['atr_mult']:g}×ATR({cfg['atr_len']}) trailing stop")

    pos = status.get("position")
    if pos:
        state_txt = (f"<b>in a {pos['dir']} from {pos['entry_px']:,.0f}</b>, trail now "
                     f"{pos['stop']:,.0f}")
    else:
        state_txt = "<b>flat</b> — no position, waiting for the rule to flip"

    folds = _period_table_rows(scalp, bt)

    buckets = live.get("calibration", {}).get("buckets") or []
    cal_rows = _setup_table_rows(live, scalp)
    setup_section = ""
    if buckets:
        setup_section = (
            '<h2>Which setups worked</h2><table><thead><tr><th>setup shape</th>'
            '<th class=n>trades</th><th class=n>win rate</th><th class=n>per trade, after costs</th>'
            "<th>trust</th></tr></thead><tbody>" + cal_rows + "</tbody></table>")

    tone, line = _verdict_line(scalp)
    chips = [
        _chip("trades", str(bt["trades"])),
        _chip("win rate", f"{bt['win_rate']}%"),
        _money_chip(scalp, bt),
        _chip("net", f"{bt['net_pct']}%"),
        _chip("max drawdown", f"{bt['max_dd_pct']}%"),
    ]
    _stretches = _stretch_line(scalp)

    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
 .wrap {{ color: inherit; font-size: 13px; line-height: 1.5; }}
 h1 {{ font-size: 16px; margin: 0 0 2px; font-weight: 600; }}
 h2 {{ font-size: 11px; margin: 18px 0 6px; font-weight: 600; letter-spacing: .06em;
       text-transform: uppercase; color: var(--muted-foreground, #999); }}
 .sub {{ color: var(--muted-foreground, #999); font-size: 12px; }}
 .chip {{ border: 1px solid var(--border, rgba(128,128,128,.35)); border-radius: 8px; padding: 6px 10px; min-width: 96px; }}
 .chips {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 2px; }}
 .chip .k {{ display: block; font-size: 10px; text-transform: uppercase; letter-spacing: .05em;
             color: var(--muted-foreground, #999); }}
 .chip .v {{ display: block; font-size: 15px; font-weight: 600; font-variant-numeric: tabular-nums; }}
 .chip.good .v {{ color: #2fb344; }} .chip.bad .v {{ color: #e5484d; }}
 .box {{ border: 1px solid var(--border, rgba(128,128,128,.35)); border-radius: 10px; padding: 10px 12px; }}
 .good {{ color: #2fb344; }} .bad {{ color: #e5484d; }} .warn {{ color: #d99a00; }}
 table {{ border-collapse: collapse; width: 100%; max-width: 100%; font-variant-numeric: tabular-nums; }}
 th, td {{ text-align: left; padding: 5px 8px; border-bottom: 1px solid var(--border, rgba(128,128,128,.25)); }}
 th {{ font-size: 10px; text-transform: uppercase; letter-spacing: .05em;
       color: var(--muted-foreground, #999); }}
 td.n, th.n {{ text-align: right; }}
 .muted {{ color: var(--muted-foreground, #999); }}
 .note {{ font-size: 11px; color: var(--muted-foreground, #999); margin-top: 6px; }}
 .foot {{ margin-top: 14px; font-size: 11px; color: var(--muted-foreground, #999); }}
</style></head><body><div class="wrap">

 <h1>BTC perpetual · live rule watcher</h1>
 <div class="sub">{html.escape(live['symbol'])} · {html.escape(rule)} · checked every 15 min by cron</div>

 <div class="box" style="margin-top:10px"><b>Right now:</b> {state_txt}
   <span class="muted"> · last closed bar {html.escape(str(status.get('last_bar', '—')))} UTC
   at {status.get('last_close', 0):,.1f}</span>
   <div class="muted" style="font-size:11px;margin-top:4px">Confidence in this rule:
   {confidence_line(live)}</div></div>

 <div class="{tone}" style="margin-top:10px">Is it a scalp? This rule {line}.</div>
 <h2>Scalp scoreboard (measured now)</h2>
 {_scalp_section(scalp)}

 <h2>What the rule did over {live['data']['start']} → {live['data']['end']}</h2>
 <div class="chips">{''.join(chips)}</div>
 <div class="muted" style="font-size:11px;margin-top:6px">{html.escape(_stretches)}
   Measured at {live.get('risk_pct', 1)}% risk per trade on a
   {live.get('equity_usdt', 1000):,.0f} account, 0.05% fees each way. {live.get('chosen_because', '')}</div>

 <h2>Period by period, in dollars after costs</h2>
 <table><thead><tr><th>period</th><th class=n>trades</th><th class=n>result</th>
 <th class=n>win rate</th></tr></thead><tbody>{folds}</tbody></table>

 {setup_section}

 <div class="foot">
   Rule: {html.escape(rule)}. Signals are decided on a closed bar and filled at the next
   open; the watcher is silent unless a new signal appears. Re-fitted weekly by cron.
 </div>
</div></body></html>"""


def write(path: Path | None = None) -> Path:
    path = path or (config.RUNS / "live_card.html")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(), encoding="utf-8")
    return path
