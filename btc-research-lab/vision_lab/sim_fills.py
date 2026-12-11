"""How much of a scalp's edge is the fill assumption? Measured, not asserted.

The executor charges one fee per leg, and *which* fee depends entirely on how the
order reaches the book. Every measurement before this module assumed a taker
entry at the next open — the most expensive assumption available, and on a
5-minute frame the fee bill is larger than the account (`sma_cross` 5m: 1133 USD
of 1000). A rule that would be viable with a passive entry, or one that only
survives because a maker fill was quietly assumed, cannot be told apart until
both arms are run on the same bars.

Two arms, same bars, same rule, same stop, same funding:

    taker   entry at the next open,                      0.05% each leg
    maker   entry at the decision bar's close,  0.02% in + 0.05% out, no touch = no trade

Notes on reading the comparison, because two of the numbers are not what they
look like:

* **trade counts are not a retention rate.** A better entry price moves the stop
  level, so a path that stopped out under the taker arm can run on under the
  maker arm; the two arms then diverge and the maker arm can finish with *more*
  trades. `trades_ratio` is a count ratio, not "share kept".
* **total fees can rise under the maker arm** for the same reason, even though
  each entry costs less. `fee_delta_usd` is the difference in the bill, signed,
  never an assumed saving.
* `fill_rate` is the honest retention measure: filled / (filled + missed).

Every comparison is appended to `data/fill_model.jsonl` so the delta shows up as
a series per (symbol, interval, family) rather than a one-off snapshot.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import config, families

LEDGER = config.DATA / "fill_model.jsonl"
EXIT_LEDGER = config.DATA / "exit_model.jsonl"
QUEUE_LEDGER = config.DATA / "queue_model.jsonl"
BOOK_LEDGER = config.DATA / "fill_book.jsonl"

# The four fill legs, in the order they compose. Each one is a decision about how
# an order meets the book, and each has been measured on its own; the ladder below
# adds them one at a time so the joint book is a measurement, not a sum.
#
#   entry   taker at the next open            -> maker resting at the decision close
#   exit    taker at the next open            -> maker resting at the decision close
#   queue   a rest fills on a touch           -> a rest fills only on a trade through
#   stop    booked at the stop level          -> priced from the 1-minute tape
LEG_ORDER = ("entry", "exit", "queue", "stop")


def _leg_kwargs(legs: dict, stop_index=None) -> dict:
    """Executor kwargs for a set of chosen legs (taker/level is the null)."""
    kw = {}
    if "entry" in legs:
        kw["entry_fill"] = "maker"
    if "exit" in legs:
        kw["exit_fill"] = "maker"
    if "queue" in legs:
        kw["maker_fill"] = "through"
    if "stop" in legs and stop_index is not None:
        kw["stop_fill"] = "subbar"
        kw["stop_index"] = stop_index
    return kw


def _per_trade(stats: dict) -> dict:
    """The two numbers a fill leg is allowed to move: net per trade and its count."""
    m = (stats.get("scalp") or {}).get("metrics") or {}
    n = int(stats.get("trades") or 0)
    return {"trades": n,
            "net_pct": round(stats.get("net_pct") or 0.0, 2),
            "avg_r": round(stats.get("avg_r") or 0.0, 4),
            "net_per_trade_usd": m.get("net_per_trade_usd"),
            "cost_per_trade_usd": (round(((m.get("fees_usd") or 0.0)
                                          + (m.get("funding_usd") or 0.0)) / n, 4)
                                   if n else None),
            "median_hold_minutes": m.get("median_hold_minutes")}


def compare_book(bars: list[dict], name: str, params: dict | None = None,
                 stop_atr: float = 3.0, symbol: str = "BTCUSDT", funding="off",
                 stop_index=None, legs: tuple = LEG_ORDER) -> dict:
    """Price the fill legs *jointly*: a ladder, plus each leg's marginal claim.

    Every leg so far was measured one at a time, with the other three at their
    baseline. That answers "is a maker entry worth it" but not "is the book of all
    four worth it", and the two are different quantities: a maker entry moves the
    entry price, which moves the stop level, which changes whether a bar stops out
    at all, which changes *which* exits even exist. The composition is the number
    that would actually pay, so it is measured rather than added up.

    Three readings are reported per leg, and the third is the one that matters:

    * **marginal** (`marg`) — the leg alone, against the all-taker baseline. This
      is what the earlier modules measured, and it is what a naive sum would use.
    * **incremental** (`inc`) — the joint book minus the book without this leg.
      This is the leg's actual contribution *given the others*.
    * **interaction** (`inc - marg`) — non-zero means the legs are not
      independent. A negative interaction is the usual case and the useful one:
      the entry and exit legs both cut the same fee bill, so the second one is
      partly paid for by the first, and the sum overstates the prize.

    `survival` = joint / Σ marginal is the honesty ratio. A value near 1.0 means
    the separate measurements composed cleanly; below 1.0 means the sum was
    optimistic and the joint figure is the one to quote. A leg whose marginal and
    incremental have opposite signs is marked `flip`: the leg helps alone and
    hurts in company (or the reverse), and neither reading alone is the answer.
    """
    base_stats = families.run(bars, name, params=params, stop_atr=stop_atr,
                              funding=funding, symbol=symbol)
    base = _per_trade(base_stats)

    chosen = [leg for leg in LEG_ORDER if leg in legs]
    full_kw = _leg_kwargs({leg: True for leg in chosen}, stop_index)
    full = _per_trade(families.run(bars, name, params=params, stop_atr=stop_atr,
                                   funding=funding, symbol=symbol, **full_kw))

    rows = {}
    naive = 0.0
    for leg in chosen:
        alone = _per_trade(families.run(bars, name, params=params, stop_atr=stop_atr,
                                        funding=funding, symbol=symbol,
                                        **_leg_kwargs({leg: True}, stop_index)))
        rest = dict(full_kw)
        for key, val in _leg_kwargs({leg: True}, stop_index).items():
            rest.pop(key, None)
        without = _per_trade(families.run(bars, name, params=params, stop_atr=stop_atr,
                                          funding=funding, symbol=symbol, **rest))
        npt = lambda s: s.get("net_per_trade_usd") or 0.0          # noqa: E731
        marg = npt(alone) - npt(base)
        inc = npt(full) - npt(without)
        naive += marg
        rows[leg] = {
            "marginal_usd": round(marg, 4),
            "incremental_usd": round(inc, 4),
            "interaction_usd": round(inc - marg, 4),
            "flip": bool(marg * inc < 0),
            "trades_alone": alone["trades"],
            "trades_without": without["trades"],
        }
    joint = (full.get("net_per_trade_usd") or 0.0) - (base.get("net_per_trade_usd") or 0.0)
    step = (bars[1]["t"] - bars[0]["t"]) if len(bars) > 1 else 0
    return {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "symbol": symbol, "family": name, "stop_atr": stop_atr,
        "bars": len(bars),
        "step_minutes": round(step / 60_000, 1) if step else None,
        "first": bars[0]["t"] if bars else None, "last": bars[-1]["t"] if bars else None,
        "legs": list(chosen),
        "taker_book": base, "full_book": full,
        "joint_usd": round(joint, 4),
        "sum_marginal_usd": round(naive, 4),
        "interaction_usd": round(joint - naive, 4),
        "survival": (round(joint / naive, 3) if abs(naive) > 1e-9 else None),
        "leg_detail": rows,
        "still_negative": (full.get("net_per_trade_usd") or 0.0) <= 0,
        "stop_fill": {"mode": "subbar" if ("stop" in chosen and stop_index is not None)
                      else "stop"},
    }


def record_book(row: dict) -> dict:
    """Append one joint-book row to its own ledger (never rewrites history)."""
    BOOK_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with BOOK_LEDGER.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def sweep_book(bars: list[dict], names=None, stop_atr: float = 3.0,
               symbol: str = "BTCUSDT", funding="off", stop_index=None,
               legs: tuple = LEG_ORDER) -> list[dict]:
    """Run the joint-book comparison for every (or the named) family and record it."""
    out = []
    for name in (names or list(families.FAMILIES)):
        row = compare_book(bars, name, stop_atr=stop_atr, symbol=symbol,
                           funding=funding, stop_index=stop_index, legs=legs)
        record_book(row)
        out.append(row)
    return out


def book_history(symbol: str | None = None,
                 family: str | None = None) -> list[dict]:
    if not BOOK_LEDGER.exists():
        return []
    rows = []
    for line in BOOK_LEDGER.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if symbol and row.get("symbol") != symbol:
            continue
        if family and row.get("family") != family:
            continue
        rows.append(row)
    return rows


def book_drift(symbol: str, interval_minutes: float, family: str) -> dict | None:
    """Is the joint book's survival ratio stable across samples of one series?"""
    rows = [r for r in book_history(symbol, family)
            if r.get("step_minutes") and abs(r["step_minutes"] - interval_minutes) < 0.01]
    if len(rows) < 2:
        return None
    first, last = rows[0], rows[-1]
    return {"symbol": symbol, "family": family, "interval_minutes": interval_minutes,
            "samples": len(rows),
            "survival_first": first.get("survival"),
            "survival_last": last.get("survival"),
            "joint_usd_last": last.get("joint_usd"),
            "still_negative_last": last.get("still_negative")}

# The taker arm is the null hypothesis: a passive entry has to earn its machinery.
ARMS = ("taker", "maker")
# Same null for the other leg: a passive exit has to earn the hold it costs.
EXIT_ARMS = ("taker", "maker")



def compare_exits(bars: list[dict], name: str, params: dict | None = None,
                  stop_atr: float = 3.0, symbol: str = "BTCUSDT", funding="off",
                  entry_fill: str = "taker", limit_bars: int = 3,
                  stop_index=None) -> dict:
    """Run one family under both exit models and return the delta.

    The entry comparison above asks how the order gets *in*; this asks how it gets
    *out*, which is where the fee bill actually lives on a signal-driven family —
    most exits are the target going flat, not a stop. The entry arm is held fixed
    so the change is one variable (doctrine: one-variable-per-change).

    Reading the numbers, since three of them are easy to misread:

    * **trades can differ** between arms. A passive exit holds longer, so the
      position still open when a stop or a new entry would have arrived is a
      different path; `trades_ratio` is a count ratio, not a retention rate.
    * **a longer hold is a real cost**, not a footnote: it shows in
      `median_hold_minutes` and in the funding charge, and it is the reason a
      maker exit can lose to a taker exit even with a smaller fee.
    * `maker_share` is the honest fill measure: of the exits the arm attempted
      passively, how many a bar actually reached.
    """
    runs = {}
    for arm in EXIT_ARMS:
        stats = families.run(bars, name, params=params, stop_atr=stop_atr,
                             funding=funding, symbol=symbol, entry_fill=entry_fill,
                             exit_fill=arm, exit_limit_bars=limit_bars,
                             stop_index=stop_index,
                             stop_fill="subbar" if stop_index is not None else "stop")
        m = (stats.get("scalp") or {}).get("metrics") or {}
        v = stats.get("venue") or {}
        passive = int(v.get("exits_maker") or 0) + int(v.get("exits_expired") or 0)
        runs[arm] = {
            "trades": int(stats.get("trades") or 0),
            "net_pct": round(stats.get("net_pct") or 0.0, 2),
            "avg_r": round(stats.get("avg_r") or 0.0, 4),
            "fees_usd": m.get("fees_usd"),
            "funding_usd": m.get("funding_usd"),
            "cost_ratio": m.get("cost_ratio"),
            "net_per_trade_usd": m.get("net_per_trade_usd"),
            "trades_per_day": m.get("trades_per_day"),
            "median_hold_minutes": m.get("median_hold_minutes"),
            "exits_maker": passive,
            "exits_crossed": v.get("exits_crossed"),
            "exits_expired": v.get("exits_expired"),
            "exits_cancelled": v.get("exits_cancelled"),
            "exit_fill": v.get("exit_fill"),
            "stops_sampled": v.get("stops_sampled"),
        }
    step = (bars[1]["t"] - bars[0]["t"]) if len(bars) > 1 else 0
    t, k = runs["taker"], runs["maker"]
    row = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "symbol": symbol, "family": name, "stop_atr": stop_atr,
        "entry_fill": entry_fill, "limit_bars": limit_bars,
        "bars": len(bars), "step_minutes": round(step / 60_000, 1) if step else None,
        "first": bars[0]["t"] if bars else None, "last": bars[-1]["t"] if bars else None,
        "arms": runs,
        "trades_ratio": round(k["trades"] / t["trades"], 3) if t["trades"] else None,
        "fee_delta_usd": round((k["fees_usd"] or 0.0) - (t["fees_usd"] or 0.0), 2),
        "hold_delta_minutes": (round((k["median_hold_minutes"] or 0.0)
                                     - (t["median_hold_minutes"] or 0.0), 1)),
        "net_gain_pct": round((k["net_pct"] or 0.0) - (t["net_pct"] or 0.0), 2),
        "maker_share": (round(k["exits_maker"] / (k["exits_maker"] + (k["exits_expired"] or 0)), 4)
                        if (k["exits_maker"] + (k["exits_expired"] or 0)) else None),
        "cost_ratio_taker": t["cost_ratio"], "cost_ratio_maker": k["cost_ratio"],
        "stop_fill": {"mode": "subbar" if stop_index is not None else "stop",
                      "sampled": int(k.get("stops_sampled") or 0)},
    }
    return row


def record_exit(row: dict) -> dict:
    """Append one exit comparison to its own ledger (never rewrites history)."""
    EXIT_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with EXIT_LEDGER.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def exit_history(symbol: str | None = None, family: str | None = None) -> list[dict]:
    if not EXIT_LEDGER.exists():
        return []
    rows = []
    for line in EXIT_LEDGER.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if symbol and row.get("symbol") != symbol:
            continue
        if family and row.get("family") != family:
            continue
        rows.append(row)
    return rows


def sweep_exits(bars: list[dict], names=None, stop_atr: float = 3.0,
                symbol: str = "BTCUSDT", funding="off", limit_bars: int = 3,
                stop_index=None) -> list[dict]:
    """Compare the exit arms for every (or the named) family on one series."""
    out = []
    for name in (names or list(families.FAMILIES)):
        row = compare_exits(bars, name, stop_atr=stop_atr, symbol=symbol,
                            funding=funding, limit_bars=limit_bars,
                            stop_index=stop_index)
        row["verdict"] = exit_verdict(row)
        record_exit(row)
        out.append(row)
    return out


def exit_verdict(row: dict) -> dict:
    """Which exit arm earns per trade, and what the passive one bought."""
    t = (row["arms"]["taker"].get("net_per_trade_usd") or 0.0) > 0
    k = (row["arms"]["maker"].get("net_per_trade_usd") or 0.0) > 0
    label = {(True, True): "both", (False, True): "maker-only",
             (True, False): "taker-only", (False, False): "neither"}[(t, k)]
    return {"label": label, "taker_profitable": t, "maker_profitable": k,
            "net_gain_pct": row.get("net_gain_pct"),
            "fee_delta_usd": row.get("fee_delta_usd"),
            "hold_delta_minutes": row.get("hold_delta_minutes"),
            "maker_share": row.get("maker_share")}


def compare(bars: list[dict], name: str, params: dict | None = None,
            stop_atr: float = 3.0, symbol: str = "BTCUSDT", funding="off",
            stop_index=None) -> dict:
    """Run one family under both entry models on the same bars and return the delta.

    When a 1-minute tape is supplied (`sim_stops.Index`), the taker arm is also
    re-run with stop exits priced from that tape, and the difference is reported
    under `stop_fill`. That is the second half of the fill question the entry
    comparison leaves open: a rule is not "costed" if its stop is booked at the
    level the market never let it have.
    """
    runs = {}
    for arm in ARMS:
        stats = families.run(bars, name, params=params, stop_atr=stop_atr,
                             funding=funding, symbol=symbol, entry_fill=arm)
        m = (stats.get("scalp") or {}).get("metrics") or {}
        missed = (stats.get("venue") or {}).get("entries_unfilled", 0)
        filled = int(stats.get("trades") or 0)
        runs[arm] = {
            "trades": filled,
            "missed_entries": missed,
            "fill_rate": round(filled / (filled + missed), 4) if (filled + missed) else None,
            "net_pct": round(stats.get("net_pct") or 0.0, 2),
            "avg_r": round(stats.get("avg_r") or 0.0, 4),
            "fees_usd": m.get("fees_usd"),
            "cost_ratio": m.get("cost_ratio"),
            "net_per_trade_usd": m.get("net_per_trade_usd"),
            "trades_per_day": m.get("trades_per_day"),
            "median_hold_minutes": m.get("median_hold_minutes"),
            "stops_exited": (stats.get("venue") or {}).get("stops_exited"),
        }
    step = (bars[1]["t"] - bars[0]["t"]) if len(bars) > 1 else 0
    t, k = runs["taker"], runs["maker"]
    row = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "symbol": symbol, "family": name, "stop_atr": stop_atr,
        "bars": len(bars), "step_minutes": round(step / 60_000, 1) if step else None,
        "first": bars[0]["t"] if bars else None, "last": bars[-1]["t"] if bars else None,
        "arms": runs,
        "trades_ratio": round(k["trades"] / t["trades"], 3) if t["trades"] else None,
        "fee_delta_usd": round((k["fees_usd"] or 0.0) - (t["fees_usd"] or 0.0), 2),
        "net_gain_pct": round((k["net_pct"] or 0.0) - (t["net_pct"] or 0.0), 2),
        "cost_ratio_taker": t["cost_ratio"], "cost_ratio_maker": k["cost_ratio"],
        "stop_fill": {"mode": "stop", "sampled": 0},
    }
    if stop_index is not None:
        honest = families.run(bars, name, params=params, stop_atr=stop_atr,
                              funding=funding, symbol=symbol, entry_fill="taker",
                              stop_fill="subbar", stop_index=stop_index)
        v = honest.get("venue") or {}
        row["stop_fill"] = {
            "mode": "subbar", "sampled": v.get("stops_sampled", 0),
            "unsampled": v.get("stops_unsampled", 0),
            "slip_r": v.get("stop_slip_r"),
            "net_pct": round(honest.get("net_pct") or 0.0, 2),
            "net_delta_pct": round((honest.get("net_pct") or 0.0) - (t["net_pct"] or 0.0), 3),
            "coverage": stop_index.doc(),
        }
    return row


def record(row: dict) -> dict:
    """Append one comparison to the ledger (never rewrites history)."""
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def history(symbol: str | None = None, family: str | None = None) -> list[dict]:
    if not LEDGER.exists():
        return []
    rows = []
    for line in LEDGER.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if symbol and row.get("symbol") != symbol:
            continue
        if family and row.get("family") != family:
            continue
        rows.append(row)
    return rows


def verdict(row: dict) -> dict:
    """Which arm the rule is profitable on, after both cost legs.

    Four plain labels and no invention: a rule is profitable per trade under
    neither arm, both, or exactly one. Anything else (a gross-only edge, a rule
    rescued by trading less) stays visible in the numbers beside the label
    instead of being hidden inside a fifth category.
    """
    t = (row["arms"]["taker"].get("net_per_trade_usd") or 0.0) > 0
    k = (row["arms"]["maker"].get("net_per_trade_usd") or 0.0) > 0
    label = {(True, True): "both", (False, True): "maker-only",
             (True, False): "taker-only", (False, False): "neither"}[(t, k)]
    return {"label": label, "taker_profitable": t, "maker_profitable": k,
            "net_gain_pct": row.get("net_gain_pct"),
            "fee_delta_usd": row.get("fee_delta_usd"),
            "fill_rate": row["arms"]["maker"].get("fill_rate")}


def sweep(bars: list[dict], names=None, stop_atr: float = 3.0,
          symbol: str = "BTCUSDT", funding="off", stop_index=None) -> list[dict]:
    """Compare every (or the named) family on one series and record each row.

    `stop_index` (a `sim_stops.Index`) prices the stop exits from the 1-minute
    tape; without it every row carries the old level-fill assumption and says so.
    """
    out = []
    for name in (names or list(families.FAMILIES)):
        row = compare(bars, name, stop_atr=stop_atr, symbol=symbol, funding=funding,
                      stop_index=stop_index)
        row["verdict"] = verdict(row)
        record(row)
        out.append(row)
    return out


def _main(argv: list[str] | None = None) -> int:
    """Re-runnable command for the exit-arm comparison (doctrine: evidence needs one).

        python -m vision_lab.sim_fills --interval 60 --days 300 --funding auto

    Prices every family under both exit arms on the same bars, prints the delta
    and appends a row per family to `data/exit_model.jsonl`. `--book` additionally
    prices all four fill legs *jointly* (`data/fill_book.jsonl`), which is the only
    reading that shows whether their separate savings actually compose.
    """
    import argparse

    from . import data as data_mod, sim_stops

    ap = argparse.ArgumentParser(prog="exit-fills", description=__doc__)
    ap.add_argument("--symbol", default="PIONEX:BTCUSDT.P")
    ap.add_argument("--interval", default="5")
    ap.add_argument("--days", type=int, default=300)
    ap.add_argument("--family", default="", help="comma list; default every family")
    ap.add_argument("--stop-atr", type=float, default=3.0)
    ap.add_argument("--limit-bars", type=int, default=3,
                    help="how long a resting exit waits before it is crossed")
    ap.add_argument("--funding", default="off")
    ap.add_argument("--no-tape", action="store_true", help="skip the 1-minute stop tape")
    ap.add_argument("--queue", action="store_true",
                    help="also compare touch vs through maker fills (queue_model.jsonl)")
    ap.add_argument("--book", action="store_true",
                    help="price all four fill legs jointly, not one at a time "
                         "(fill_book.jsonl)")
    args = ap.parse_args(argv)

    bars = data_mod.load_csv(data_mod.fetch(args.symbol, args.interval, args.days))
    base = args.symbol.split(":")[-1].replace(".P", "")
    idx = None
    if not args.no_tape:
        idx = sim_stops.index_for(base, days=args.days)
        print(f"tape: {idx.doc()}")
    rows = sweep_exits(bars, names=args.family.split(",") if args.family else None,
                       stop_atr=args.stop_atr, symbol=base, funding=args.funding,
                       limit_bars=args.limit_bars, stop_index=idx)
    print(f"{'family':16s} {'tr':>5s} {'fee$':>9s} {'holdΔ':>7s} {'netΔ%':>8s} "
          f"{'maker%':>7s} {'exp':>4s} {'verdict':>11s}")
    for row in rows:
        t, k = row["arms"]["taker"], row["arms"]["maker"]
        print(f"{row['family']:16s} {k['trades']:5d} {row['fee_delta_usd']:9.1f} "
              f"{row['hold_delta_minutes']:7.1f} {row['net_gain_pct']:8.1f} "
              f"{100 * (row['maker_share'] or 0):7.1f} {k['exits_expired'] or 0:4d} "
              f"{row['verdict']['label']:>11s}")
        print(f"{'':16s} taker net {t['net_pct']:+.1f}% · maker net {k['net_pct']:+.1f}% · "
              f"cost ratio {t['cost_ratio']} -> {k['cost_ratio']}")
    if args.queue:
        qrows = sweep_queue(bars, names=args.family.split(",") if args.family else None,
                            stop_atr=args.stop_atr, symbol=base, funding=args.funding,
                            stop_index=idx)
        print()
        print(f"{'queue (touch -> through)':24s} {'tr':>5s} {'rej':>5s} {'net%':>9s} "
              f"{'Δnet%':>8s} {'Δ/pt':>8s} {'holdΔ':>7s}")
        for row in qrows:
            t, s = row["arms"]["touch"], row["arms"]["through"]
            print(f"{row['family']:24s} {s['trades']:5d} {s['touches_rejected']:5d} "
                  f"{t['net_pct']:8.1f}->{s['net_pct']:7.1f} {row['net_delta_pct']:8.2f} "
                  f"{row['net_per_trade_delta']:8.4f} {row['hold_delta_minutes']:7.1f}")
    if args.book:
        brows = sweep_book(bars, names=args.family.split(",") if args.family else None,
                           stop_atr=args.stop_atr, symbol=base, funding=args.funding,
                           stop_index=idx)
        print()
        print(f"{'joint fill book':20s} {'base/pt':>9s} {'full/pt':>9s} {'joint':>8s} "
              f"{'Σmarg':>8s} {'surv':>6s} {'still<0':>7s}  legs that flip")
        for row in brows:
            flips = [leg for leg, d in row["leg_detail"].items() if d.get("flip")]
            print(f"{row['family']:20s} "
                  f"{row['taker_book']['net_per_trade_usd'] or 0:9.4f} "
                  f"{row['full_book']['net_per_trade_usd'] or 0:9.4f} "
                  f"{row['joint_usd']:8.4f} {row['sum_marginal_usd']:8.4f} "
                  f"{(row['survival'] if row['survival'] is not None else float('nan')):6.2f} "
                  f"{str(row['still_negative']):>7s}  {','.join(flips) or '-'}")
    return 0


def drift(symbol: str, interval_minutes: float, family: str) -> dict | None:
    """First vs latest comparison for one series: is the fill edge stable or drifting?"""
    rows = [r for r in history(symbol, family)
            if r.get("step_minutes") and abs(r["step_minutes"] - interval_minutes) < 0.01]
    if len(rows) < 2:
        return None
    first, last = rows[0], rows[-1]
    return {"symbol": symbol, "family": family, "interval_minutes": interval_minutes,
            "samples": len(rows),
            "net_gain_pct_first": first.get("net_gain_pct"),
            "net_gain_pct_last": last.get("net_gain_pct"),
            "fill_rate_last": last["arms"]["maker"].get("fill_rate"),
            "label_last": (last.get("verdict") or verdict(last)).get("label")}


def exit_drift(symbol: str, interval_minutes: float, family: str) -> dict | None:
    """Is the exit-leg saving stable or drifting across samples of one series?"""
    rows = [r for r in exit_history(symbol, family)
            if r.get("step_minutes") and abs(r["step_minutes"] - interval_minutes) < 0.01]
    if len(rows) < 2:
        return None
    first, last = rows[0], rows[-1]
    return {"symbol": symbol, "family": family, "interval_minutes": interval_minutes,
            "samples": len(rows),
            "net_gain_pct_first": first.get("net_gain_pct"),
            "net_gain_pct_last": last.get("net_gain_pct"),
            "maker_share_last": last.get("maker_share"),
            "hold_delta_last": last.get("hold_delta_minutes"),
            "label_last": (last.get("verdict") or exit_verdict(last)).get("label")}


def compare_queue(bars: list[dict], name: str, params: dict | None = None,
                  stop_atr: float = 3.0, symbol: str = "BTCUSDT", funding="off",
                  stop_index=None) -> dict:
    """Run one family under both queue models and return the delta.

    The entry arm's maker fill has always been credited on a *touch* of the limit
    price. That is the optimistic side of the queue question: a resting order at
    a price the bar merely grazed may still be behind size that the bar did not
    clear. The strict arm only credits a rest when the bar trades *through* the
    limit, i.e. the liquidity at that price was demonstrably consumed.

    Both arms pay the same maker fee, use the same stop pricing and the same
    funding, so the difference is entirely 'which fills count'. `touch_only` rows
    are the trades the strict arm declined; on BTC those are exactly the bars
    that reversed off the level, which is why the strict arm typically shows a
    *lower* net — the optimistic arm was paid for by the best subset.
    """
    runs = {}
    for mode in ("touch", "through"):
        stats = families.run(bars, name, params=params, stop_atr=stop_atr,
                             funding=funding, symbol=symbol, entry_fill="maker",
                             maker_fill=mode, stop_index=stop_index,
                             stop_fill="subbar" if stop_index is not None else "stop")
        m = (stats.get("scalp") or {}).get("metrics") or {}
        v = stats.get("venue") or {}
        runs[mode] = {
            "trades": int(stats.get("trades") or 0),
            "touches_rejected": int(v.get("touches_rejected") or 0),
            "net_pct": round(stats.get("net_pct") or 0.0, 2),
            "avg_r": round(stats.get("avg_r") or 0.0, 4),
            "fees_usd": m.get("fees_usd"),
            "cost_ratio": m.get("cost_ratio"),
            "net_per_trade_usd": m.get("net_per_trade_usd"),
            "trades_per_day": m.get("trades_per_day"),
            "median_hold_minutes": m.get("median_hold_minutes"),
            "stops_sampled": int(v.get("stops_sampled") or 0),
            "stops_unsampled": int(v.get("stops_unsampled") or 0),
        }
    step = (bars[1]["t"] - bars[0]["t"]) if len(bars) > 1 else 0
    t, s = runs["touch"], runs["through"]
    row = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "symbol": symbol, "family": name, "stop_atr": stop_atr,
        "bars": len(bars), "step_minutes": round(step / 60_000, 1) if step else None,
        "first": bars[0]["t"] if bars else None, "last": bars[-1]["t"] if bars else None,
        "arms": runs,
        "touch_only_trades": t["trades"] - s["trades"],
        "touch_only_share": (round((t["trades"] - s["trades"]) / t["trades"], 4)
                             if t["trades"] else None),
        "net_delta_pct": round(s["net_pct"] - t["net_pct"], 2),
        "net_per_trade_delta": (round((s["net_per_trade_usd"] or 0.0)
                                      - (t["net_per_trade_usd"] or 0.0), 4)),
        "hold_delta_minutes": (round((s["median_hold_minutes"] or 0.0)
                                     - (t["median_hold_minutes"] or 0.0), 1)),
        "stop_fill": {"mode": "subbar" if stop_index is not None else "stop",
                      "sampled": s["stops_sampled"]},
    }
    return row


def record_queue(row: dict) -> dict:
    """Append one queue comparison to its own ledger (never rewrites history)."""
    QUEUE_LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with QUEUE_LEDGER.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def sweep_queue(bars: list[dict], names=None, stop_atr: float = 3.0,
                symbol: str = "BTCUSDT", funding="off", stop_index=None) -> list[dict]:
    """Compare every (or the named) family under both queue models and record each."""
    out = []
    for name in (names or list(families.FAMILIES)):
        row = compare_queue(bars, name, stop_atr=stop_atr, symbol=symbol,
                            funding=funding, stop_index=stop_index)
        record_queue(row)
        out.append(row)
    return out


def queue_history(symbol: str | None = None, family: str | None = None) -> list[dict]:
    if not QUEUE_LEDGER.exists():
        return []
    rows = []
    for line in QUEUE_LEDGER.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if symbol and row.get("symbol") != symbol:
            continue
        if family and row.get("family") != family:
            continue
        rows.append(row)
    return rows


def queue_drift(symbol: str, interval_minutes: float, family: str) -> dict | None:
    """Is the queue penalty stable across samples of the same series?"""
    rows = [r for r in queue_history(symbol, family)
            if r.get("step_minutes") and abs(r["step_minutes"] - interval_minutes) < 0.01]
    if len(rows) < 2:
        return None
    first, last = rows[0], rows[-1]
    return {"symbol": symbol, "family": family, "interval_minutes": interval_minutes,
            "samples": len(rows), "net_delta_pct_first": first.get("net_delta_pct"),
            "net_delta_pct_last": last.get("net_delta_pct"),
            "touch_only_share_last": last.get("touch_only_share")}


if __name__ == "__main__":
    raise SystemExit(_main())

