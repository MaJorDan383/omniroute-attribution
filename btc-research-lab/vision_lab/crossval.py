"""Cross-asset validation: a rule that only works on BTC is an overfit, not an edge.

Every shipped rule used to be graded on BTC alone, so a BTC-specific fit could
carry the label "HIGH". This module re-measures the exact same family,
parameters and stop on independent symbols and grades the *breadth* of the edge
instead of its BTC size:

    HIGH     every symbol positive in every fold
    MODERATE BTC all folds positive, and at least one other symbol clears
             +0.05R with >= 4/6 folds positive
    BTC-ONLY BTC all folds positive, no other symbol clears that bar
    LUCKY    BTC all folds positive, but they stop being positive once each
             stretch's few best trades are removed: the fold record rests on a
             handful of fills rather than on the rule
    SPIKE    BTC all folds positive, but the config is a point and not a
             plateau: one click along one of its own knobs and the edge goes
    SELECTION-RISK BTC all folds positive, but its deflated Sharpe does not clear
             the best-of-N threshold
    FADED    BTC all folds positive, but the edge is gone on the newest slice of
             the forward walk (it belonged to a regime that has passed)
    UNPROVEN BTC itself is not positive in every fold

The label is what the watcher prints and what the ship gate checks, so a rule
cannot be advertised as robust when the edge has not replicated.

Cost control: each measurement is cached per config, and the cache is invalidated
when the underlying CSV changes, so re-gating the same candidate is free.
"""
from __future__ import annotations

import json

from . import config, data, families, metrics, wf

# BTC is the home venue; the alts are independent tests of the same claim.
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
PRIMARY = "BTCUSDT"
STRONG_ALT_AVG_R = 0.05      # an alt "supports" the edge only above fees/noise
STRONG_ALT_MIN_FOLDS = 4     # ...and in most regimes, not one lucky stretch
# Bump when a per-symbol measurement gains/changes a field: cached rows measured
# under an older schema must not be re-graded by a gate that now reads the new one.
# 13 = breadth is graded on a per-trade R after costs
# 14 = and on `luck`, the leave-the-best-trades-out re-grade. A row without it
#      would otherwise keep a verdict the gate can no longer check (2026-12-03:
#      6 of the 16 all-fold-positive BTC configs lose that status when each
#      stretch's best trades are removed, so the stale rows are not "probably
#      fine" — a third of them are the exact case this reads).
# 15 is NOT needed for the 2026-12-04 change to surface axes: `surface_grid`
#      (below) already names the grid each row walked, so a family whose
#      neighbourhood now walks its own knobs retires exactly its own rows. A
#      global bump here would discard every sound measurement in the cache to
#      invalidate one family's.
SCHEMA = 14
# NB: a family declaring new surface axes no longer needs a global bump — the
# cache key names the grid it walked (see `_cache_key`), so only that family's
# rows retire. A global bump here would discard every sound measurement in the
# cache to invalidate the rows of one family.
CACHE = config.DATA / "crossval_cache.json"
# An alt made on a shorter slice of history than the primary is describing is not
# corroborating it, whatever its number says: share of the primary's span an alt
# must cover before it may contribute breadth.
WINDOW_MATCH = 0.9


def _window(bars: list[dict], days: int) -> list[dict]:
    """The bars inside the window this row claims to measure, newest-anchored.

    The cache is *shared across lookbacks* — `data.fetch(sym, "15", 400)` returns
    whatever the file holds, so asking for 400 days of 15-minute bars handed BTC
    2,001 days of them. Every symbol was therefore graded over a different era
    while the row said one number, and a rule tuned on BTC's long history could be
    "corroborated" by an alt measured over the last 13 months alone. Anchored to
    the newest bar (the tape being traded today) so all symbols end together.
    """
    if not bars or days <= 0:
        return bars
    start = bars[-1]["t"] - int(days) * 86_400_000
    clipped = [b for b in bars if b["t"] >= start]
    # Never hand the simulator an empty slice: a venue whose whole history is
    # younger than the request is short but sound, and the window check below
    # reports that honestly instead of grading zero bars.
    return clipped or bars


def shared_days(raw: dict[str, list[dict]], wanted: int) -> int:
    """How many days every symbol can be measured on, newest-anchored.

    The breadth label is a claim that independent venues agree about one period of
    one tape. Cache files disagree — a 30-minute request found 801 days of BTC and
    300 of ETH/SOL — so the only honest comparison is the overlap: the shortest
    history any symbol actually holds, capped at what was asked for. Returns
    `wanted` untouched when all symbols already cover it (the common case), so
    nothing changes for a full-history row.
    """
    if not raw:
        return wanted
    shortest = None
    for bars in raw.values():
        if not bars:
            return wanted                  # nothing to clip: let the thin check speak
        days_held = (bars[-1]["t"] - bars[0]["t"]) / 86_400_000
        shortest = days_held if shortest is None else min(shortest, days_held)
    have = int(shortest) if shortest is not None else wanted
    return max(1, min(int(wanted), have))


def _measure(symbol: str, family: str, timeframe: str, params: dict | None,
             stop_atr: float, days: int, max_age_h: float, trials: int = 1,
             bars: list[dict] | None = None, arm: dict | None = None) -> dict:
    if bars is None:
        bars = data.load_csv(data.fetch(symbol, timeframe, days, max_age_h=max_age_h))
    bars = _window(bars, days)
    folds = wf.folds_by_time(bars, 6)
    # The simulator must be told which asset it is trading. Without it, `run`
    # defaults to BTCUSDT and the alt cell is charged BTC's funding series (and
    # stamped as a BTC position): measured 2026-12-02, ETH ha_trend paid $42.35
    # of BTC-rate funding where its own series owed $47.86, and SOL $18.44 where
    # it owed $35.33 — a -0.19R-per-trade error the grade then read as evidence.
    #
    # The same argument applies to *how the trade was paid for*. This function used
    # to take no cost arm at all, so it re-ran every rule at the default
    # taker-entry/taker-exit no matter which arm the row it was corroborating was
    # measured under. Measured 2026-12-03: 8 of the 18 live candidates sit on a
    # maker arm, and bb_walk 15m n=40 k=3 confirm=5 stop 5xATR grades BTC +0.119R
    # at taker but +0.174R at maker/maker and the first alt moves from -0.002R to
    # +0.000R across the same three symbols — i.e. the gate was reporting a
    # different experiment's breadth under the row's name.
    fill = {"entry_fill": (arm or {}).get("entry_fill") or "taker",
            "exit_fill": (arm or {}).get("exit_fill") or "taker",
            "maker_fill": (arm or {}).get("maker_fill") or "touch"}
    stats = families.run(bars, family, params=params, stop_atr=stop_atr,
                         symbol=symbol, entry_fill=fill["entry_fill"],
                         exit_fill=fill["exit_fill"], maker_fill=fill["maker_fill"])
    if not stats["trades"]:
        return {"symbol": symbol, "trades": 0, "avg_r": 0.0, "avg_r_net": 0.0,
                "folds_positive": 0, "folds_total": len(folds), "worst_fold_r": 0.0,
                "bars": len(bars), "thin": True}
    fr = wf._fold_stats(bars, {"trade_list": stats["trade_list"]}, folds)
    # The same stretches counted in money, stamped beside the per-risk count so a
    # report can print the count in the unit its own per-trade figure is in. The
    # label below keeps reading the per-risk count: position sizing is a choice
    # the reader makes, and a breadth claim must not depend on it. No SCHEMA bump
    # for the same reason — no gate reads this field, and a cached row without it
    # grades exactly as before.
    folds_money = wf.folds_positive_money_count(fr)
    # The per-trade number the *breadth* question is asked in: after both cost
    # legs, the same unit the folds are graded on. `stats["avg_r"]` is a gross
    # price multiple — fees, funding and the bid-ask are booked against equity,
    # not against R — so comparing it to a "above fees/noise" bar graded a fee
    # the venue had already taken. Measured 2026-12-02: bb_walk 120 k=2.5 has
    # ETH at +0.066R gross and +0.034R net, which is MODERATE on the gross
    # reading and BTC-ONLY on the net one. Stamped beside `avg_r` (which stays
    # for the audit trail and the leaderboard that was built on it).
    net = wf.net_rs(stats["trade_list"])
    avg_r_net = (sum(net) / len(net)) if net else 0.0
    # How much of this Sharpe is bought by the search that found it. Measured on
    # the trade list, because the selection was made between trade distributions —
    # and on the *net* series, because the edge the search competed over is the
    # one that survived both cost legs, not the gross multiple before them.
    selection = metrics.deflate(wf.net_rs(stats["trade_list"]), trials)
    return {
        "symbol": symbol, "trades": stats["trades"],
        "win_rate": round(stats["win_rate"], 1),
        "avg_r": round(stats["avg_r"], 3),
        # The same trade, after both cost legs — the unit the breadth gate reads.
        "avg_r_net": round(avg_r_net, 4),
        "profit_factor": (round(stats["profit_factor"], 2)
                          if stats["profit_factor"] else None),
        "net_pct": round(stats["net_pct"], 1),
        "max_dd_pct": round(stats["max_dd_pct"], 1),
        "folds_positive": wf.folds_positive_count(fr),
        "folds_positive_money": folds_money,
        "folds_total": len(fr),
        "worst_fold_r": round(wf.fold_worst_r(fr) or 0.0, 3),
        "fold_r": [f["mean_r_net"] for f in fr],
        "bars": len(bars),
        # The days of tape this symbol was actually graded on. Breadth is a claim
        # that two symbols agree about the *same* period; without this field the
        # row could say "400 days" while holding 2,001 of them.
        "span_days": round((bars[-1]["t"] - bars[0]["t"]) / 86_400_000, 1),
        "thin": stats["trades"] < 40,
        "selection": selection,
        # The same trades under shifted fold boundaries: a 6/6 that only exists
        # on one partition must not carry the rule across the ship gate.
        "boundary": wf.fold_sweep(bars, stats["trade_list"], len(fr)),
        # And the neighbourhood: one click along each knob the queue itself
        # searches. The folds and the sweep both grade *this* config; neither can
        # see that n=2 earns a sixth of what n=3 does, because they never leave
        # the point. This does, and it is the only read here that costs extra
        # simulations — one per neighbour, one axis at a time.
        #
        # Probed on THIS symbol and THIS cost leg. A surface is a statement about
        # the row's own neighbourhood, and a probe run at the default taker book
        # on BTC's funding series grades a different experiment: measured
        # 2026-12-04, 121 of the 160 stored symbol-surfaces were probed on a book
        # their own trades never paid (106 on ETH/SOL bars charged BTC's funding,
        # 15 BTC rows with a resting limit entry graded as takers). Both are
        # stamped on the row and checked on read.
        "surface": wf.surface(bars, family, stats["params"], stop_atr, len(fr),
                              symbol=symbol, arm=fill),
        # How many of those folds are a rule rather than a few lucky fills. Costs
        # one pass over trades already simulated, plus a set of random books with
        # the same shape to grade that pass against (LUCK_VERSION 2).
        "luck": wf.luck_vs_control(bars, stats["trade_list"], stop_atr, len(fr)),
        # And the same trades sliced forward rather than partitioned: the rule is
        # fixed here (it was chosen elsewhere), so this asks only one question --
        # does its edge keep showing up as the future arrives? A rule that pays in
        # the first slice and dries up is the signature of a fit.
        "forward": wf.walk_forward(bars, {"fixed": (stats["trade_list"], {})}),
    }



def _is_thin(r: dict) -> bool:
    """Thin = too few trades for its numbers to mean anything (derived, not trusted)."""
    return bool(r.get("thin")) or r.get("trades", 0) < 40


def _sweep_holds(r: dict) -> bool:
    """Did this record survive shifted fold boundaries, when it was measured?

    A separate question from `_all_folds`: that one demands *every* fold positive,
    which is the primary's bar. An alt only has to corroborate at
    `STRONG_ALT_MIN_FOLDS`, so it is held to the same sweep but not to 6/6.
    Records measured before the sweep existed have no `boundary` and pass, so an
    older cached result stays readable instead of silently flipping label.

    The verdict is recomputed with `wf.sweep_holds` rather than trusting the
    stored `robust` boolean. The boolean is a snapshot of whatever rule was in
    force when the row was written, and this cache outlives the rule: every row
    stored before 2026-12-08 carries a verdict from the old "all folds positive
    in two thirds of the cuts" test, which refuses a rule that keeps 5 of 6
    stretches in every cut while the bar it is graded on asks only for half.
    Recomputing from the phases the row already holds is free and cannot go
    stale; a row without phases falls back to its stored word.
    """
    b = r.get("boundary")
    if isinstance(b, dict) and b.get("phase_count"):
        if b.get("phases"):
            return wf.sweep_holds(b)
        return bool(b.get("robust"))
    return True



def _all_folds(r: dict) -> bool:
    """Every fold positive — and, when measured, under shifted boundaries too.

    `folds_positive == folds_total` is one partition's verdict. When the record
    carries a `boundary` sweep the claim has to survive it as well, because a
    6/6 that collapses to 3/6 when the cuts move is where the history was cut, not
    an edge. Records measured before the sweep existed fall back to the canonical
    folds alone, so older cached results stay readable instead of silently
    flipping label.
    """
    if r.get("folds_positive", 0) != r.get("folds_total", 0):
        return False
    b = r.get("boundary")
    if isinstance(b, dict) and b.get("phase_count"):
        # Same reader as `_sweep_holds`, for the same reason: the stored
        # boolean is a snapshot of the rule that wrote it and this cache
        # outlives that rule. Recomputing is free.
        if b.get("phases"):
            return wf.sweep_holds(b)
        return bool(b.get("robust"))
    return True


def _forward_faded(r: dict) -> dict | None:
    """Did this config's edge stop paying as the tape moved forward?

    The six folds partition one history; the `forward` record slices it in time
    order and reports what each successive slice earned. A rule that made +3.36R
    on the oldest slice and +0.008R on the newest is not a rule with a +0.49R
    edge — it is a rule whose edge belonged to a regime that has gone. Two ways to
    fail: the newest slice is not profitable at all, or it keeps less than
    `wf.WF_MIN_RETAINED` of the rule's own out-of-sample edge. Returns the evidence
    when it faded, else None (so an older record without the field still grades on
    the folds alone).
    """
    fwd = r.get("forward")
    if not isinstance(fwd, dict) or not fwd.get("slice_count"):
        return None
    last = fwd.get("last_slice_r")
    if last is None:
        return None
    faded = last <= 0
    retained = fwd.get("retained")
    if not faded and retained is not None and retained < wf.WF_MIN_RETAINED:
        faded = True
    if not faded:
        return None
    return {"last_slice_r": last, "last_slice_trades": fwd.get("last_slice_trades"),
            "first_slice_r": fwd.get("first_slice_r"), "oos_r": fwd.get("oos_r"),
            "retained": retained, "decay": fwd.get("decay")}


def _surface_spike(r: dict) -> dict | None:
    """Did this config pay only at the coordinates the search happened to pick?

    The six folds and the boundary sweep both grade the *point*. A config that
    earns +0.57R/trade there while its own neighbour at n=2 earns +0.09R is not a
    rule with a +0.57R edge — it is a rule whose edge lives on one grid step, and
    the grid is a thing the search chose. `surface.plateau` answers that question
    once, in `wf.surface`, and this reports the evidence when the answer is no.

    Returns None for a record that predates the surface (or whose neighbourhood
    was unscorable), so an older cached row still grades on the folds alone —
    missing evidence must not silently become a refusal or a pass.
    """
    s = r.get("surface")
    if not isinstance(s, dict) or s.get("plateau") is not False:
        return None
    return {"floor_label": s.get("floor_label"), "floor_r": s.get("floor_r"),
            "centre_r": (s.get("centre") or {}).get("mean_r_net"),
            "support": s.get("support"), "retention": s.get("retention"),
            "scorable": s.get("scorable"), "control_points": s.get("control_points"),
            "why": s.get("why")}


def _covers_same_era(r: dict, primary: dict | None) -> bool:
    """Was this symbol graded over the period the primary was graded on?

    Breadth is only evidence if both symbols were measured over the same tape.
    Measured 2026-12-02: a 15-minute row asked for 400 days, the cache handed BTC
    2,001 days and SOL the 400 it asked for, so the label compared a two-year BTC
    result against a thirteen-month SOL result and read the agreement as
    corroboration. Records without `span_days` predate the field and pass, so an
    older cached row stays readable instead of silently flipping label.
    """
    if not isinstance(primary, dict):
        return True
    mine, theirs = r.get("span_days"), primary.get("span_days")
    if mine is None or theirs is None or theirs <= 0:
        return True
    return mine >= theirs * WINDOW_MATCH


def _net_avg_r(r: dict) -> float:
    """The per-trade expectancy a breadth comparison is entitled to read.

    After both cost legs, because that is the question: "does this alt make money
    on its own tape at the venue's prices", not "is the price move positive before
    anything was paid". `avg_r` is a gross price multiple (costs are booked against
    equity), and comparing it to `STRONG_ALT_AVG_R` — documented as *above
    fees/noise* — graded an edge the venue had already taken a share of.

    Measured 2026-12-02: `bb_walk` 120 k=2.5 has ETH at +0.066R gross and +0.034R
    net. The gate called that configuration MODERATE (an alt supporting BTC's
    edge); net of fees and the bid-ask the alt does not clear the bar and the
    honest label is BTC-ONLY. A second case sat the other way: `swing_structure`
    240 SOL is -0.120R gross and -0.143R net, so the net reading is stricter at
    both ends rather than merely more generous.

    Falls back to `avg_r` for a record with no net field, so a synthetic or
    pre-field row still grades instead of crashing — but `_measure` stamps the
    field on every real measurement, and a test pins that it does, so the fallback
    cannot quietly become the production path again.
    """
    v = r.get("avg_r_net")
    if isinstance(v, (int, float)):
        return float(v)
    return float(r.get("avg_r") or 0.0)


def _luck_held(r: dict) -> dict | None:
    """Does this rule pay in a stretch with its few best trades taken out?

    The six folds are separate stretches of history, and a fold's average clears
    zero if its good trades outnumber its bad ones. That is a real property of a
    working rule — and it is also what four outstanding fills in a thin stretch
    look like. `wf.leave_best_out` re-grades the same trades without each fold's
    best few and the label reads it, because a rule that cannot pay without them
    has no edge to advertise as a region.

    Measured 2026-12-05: the raw fold count cannot carry that refusal. Random-entry
    books with the same count, sides, holds, stop and toll fail the same bar 60-70%
    of the time, so a whole class of rule (anything positively skewed — every trend
    follower) is refused for its shape rather than for its luck. The stamp now
    carries `bar` = `wf.LUCK_VERSION` and `shaky` derived from a comparison against
    those books. A stamp below that version was graded on the old bar and is NOT
    readable as a refusal: this returns None for it, which is the same "not checked"
    state every other missing-evidence path uses.

    Returns the evidence when the record is that thin, else None. Missing evidence
    must not become a refusal.
    """
    luck = r.get("luck")
    if not isinstance(luck, dict) or not luck.get("folds_total"):
        return None
    # A pre-calibration stamp is not evidence either way. The row keeps the stamp
    # for the audit trail; the label just stops reading it.
    if luck.get("bar") != wf.LUCK_VERSION:
        return None
    if not luck.get("shaky"):
        return None
    return {"folds_positive": luck.get("folds_positive"),
            "folds_total": luck.get("folds_total"),
            "kept_r": luck.get("kept_r"), "removed": luck.get("removed"),
            "p_control": luck.get("p_control"),
            "why": luck.get("why")}


def label_of(rows: dict) -> str:
    """Grade breadth from per-symbol records (pure, so it is testable offline).

    Breadth is necessary but not sufficient. A rule can replicate on three symbols
    and still be the best of hundreds of configs that were tried, so the primary
    (BTC) record also has to clear the deflated-Sharpe bar against the size of the
    search that produced it. When it does not, the label says so instead of
    printing a confidence the numbers do not support.

    The order of the primary's gates is deliberate, cheapest structural objection
    first: is there an edge at all (UNPROVEN), is the edge still there now
    (FADED), does it survive taking its best trades away (LUCKY), does it survive
    one click off its own coordinates (SPIKE), and only then the statistical
    question of whether the search bought it (SELECTION-RISK). A config that fails
    two of these is reported by the more specific one, because "it is a point" is
    actionable and "your Sharpe is deflated" is not. LUCKY sits ahead of SPIKE
    because a record that rests on a few fills is not a region to walk: there is
    no edge to probe.
    """
    measured = {s: r for s, r in rows.items() if r.get("trades")}
    primary = measured.get(PRIMARY)
    if not primary:
        return "NO-DATA"
    btc_all = _all_folds(primary) and _net_avg_r(primary) > 0 and not _is_thin(primary)
    if not btc_all:
        return "UNPROVEN"
    if _forward_faded(primary):
        return "FADED"
    if _luck_held(primary):
        return "LUCKY"
    if _surface_spike(primary):
        return "SPIKE"
    selection = primary.get("selection") or {}
    if selection and selection.get("dsr") is not None and not selection.get("passes"):
        return "SELECTION-RISK"
    others = {s: r for s, r in measured.items() if s != PRIMARY and not _is_thin(r)}
    mismatched = {s: r for s, r in others.items() if not _covers_same_era(r, primary)}
    others = {s: r for s, r in others.items() if s not in mismatched}
    if not others:
        return "BTC-ONLY"
    # Only symbols graded over the primary's own period can corroborate it. A
    # shorter alt history is not evidence about this rule; it is evidence about a
    # different tape, and HIGH is not available on one either.
    comparable = {s: r for s, r in measured.items()
                  if not _is_thin(r) and _covers_same_era(r, primary)}
    all_folds = all(_all_folds(r) and _net_avg_r(r) > 0 for r in comparable.values())
    if all_folds and len(comparable) == len(rows) and not mismatched:
        return "HIGH"
    # An alt corroborates on the same evidence the primary had to clear: a
    # positive per-trade edge, most folds positive, AND — since the primary is
    # held to it — the boundary sweep. Otherwise a 6/6 that collapses to 3/6 once
    # the cuts move is quoted as support while the identical BTC result is refused.
    strong = [s for s, r in others.items()
              if _net_avg_r(r) >= STRONG_ALT_AVG_R
              and _sweep_holds(r)
              and r["folds_positive"] >= min(STRONG_ALT_MIN_FOLDS, r["folds_total"])]
    return "MODERATE" if strong else "BTC-ONLY"


def _cache_key(family: str, timeframe: str, params: dict | None, stop_atr: float,
               days: int, symbols: tuple[str, ...], trials: int | None = None,
               bars_stamp: dict | None = None, arm: dict | None = None) -> str:
    """Cache identity, including the measurement schema that produced the row.

    Bumping `SCHEMA` when a measurement gains a field (as it did when the boundary
    sweep was added) retires every entry measured under the older rules. Without
    it a cached row would be graded by the new gate using the old — and absent —
    evidence, which is exactly the silent pass this cache exists to avoid. `days`
    is already in the identity, so a row measured over 400 days can never be
    served to a 2,000-day request; `bars_stamp` names the bars themselves, so a
    row measured before the file grew is retired the moment it does.

    The surface grid is deliberately NOT part of this key. It changes the
    *evidence* a row carries without changing the config, so naming it here would
    retire every row in the cache — including the sound ones — the first time the
    field was added, which is the same blast radius as a global bump. It is
    stamped into the row instead (`surface_grid` below) and checked on read, so
    only a family whose declared grid actually moved is re-measured.

    The cost arm IS part of the key, for the opposite reason: entry/exit fill is a
    different experiment, not different evidence about the same one. Two rows that
    differ only in how the trades were paid for must never be served to each other.
    """
    return json.dumps({"schema": SCHEMA,
                       "family": family, "timeframe": str(timeframe),
                       "params": params or {}, "stop_atr": stop_atr,
                       "days": days, "symbols": list(symbols),
                       "bars": bars_stamp,
                       "arm": {"entry_fill": (arm or {}).get("entry_fill") or "taker",
                               "exit_fill": (arm or {}).get("exit_fill") or "taker",
                               "maker_fill": (arm or {}).get("maker_fill") or "touch"},
                       "trials": trials}, sort_keys=True)


def _grid_stale(row: dict, family: str) -> bool:
    """Was this row's surface walked on a different grid than the one declared now?

    The `surface` field records a neighbourhood, and a neighbourhood is only as
    good as the axes it was allowed to walk. Declaring a family's axes therefore
    changes the evidence without changing the config: measured 2026-12-02,
    `vol_squeeze`'s probe returned 2 neighbours (stop only) where the queue
    proposes 5 (n/q/max_bars), so a cached "plateau" there was a statement about
    the stop axis and nothing else.

    A row with no stamp predates the field; it is treated as current so an older
    cache keeps working, and today that is honest — every stored row was measured
    under the grid still in force. Only a grid that moves *after* the stamp
    existed can retire a row.

    The stop half is narrower on purpose. A grid that gains a value does not
    invalidate a surface that already stepped the axis from a value it contained:
    a row measured at 3xATR with stops 1-5 walked 2 and 4 and said something true.
    What it does invalidate is a row whose OWN stop was outside the walked list,
    because then the probe stepped nothing at all and the surface was reported as
    unproven (or, worse, was scored on the param axes alone). That is the 8xATR
    case of 2026-12-03, and it is the only case this test fires on, so the cache
    is not discarded wholesale to fix it.
    """
    stored = row.get("surface_grid")
    if not isinstance(stored, dict):
        return False
    if "params" in stored:                      # current two-half shape
        if stored.get("params") != (wf.axes_for(family) or {}):
            return True
        # The control table is part of the neighbourhood: declaring a family's
        # control arm, or moving it, changes what the probe counts, so a row
        # walked before the table named it is not certifiable against the gate
        # that now reads the table. Rows measured under the old rule carry no
        # `controls` stamp and are retired by `_control_floor_stale` instead —
        # only the ones whose verdict actually turned on a control (2026-12-08:
        # 24 stored symbol-surfaces named one as their floor, 23 of them
        # supertrend `arm=band`; those are the refusals this fix corrects).
        if "controls" in stored and stored.get("controls") != wf.control_arms_for(family):
            return True
        walked = list(stored.get("stops") or [])
        try:
            own = float(str(row.get("stop_atr")))
        except (TypeError, ValueError):
            return False
        return bool(walked) and own not in [float(str(s)) for s in walked]
    return stored != (wf.axes_for(family) or {})


def _control_floor_stale(row: dict, family: str) -> bool:
    """Was this row's stability verdict decided by its own declared control arm?

    Rows measured before `wf.CONTROL_ARMS` existed counted a family's deliberate
    counterfactual as a neighbour, so a refusal that names one as the worst
    neighbour is a refusal of the wrong question. Measured 2026-12-08: on
    supertrend 15m the paying region (every real setting positive) was called a
    point because `arm=band` — the same ATR bands with the ratchet deleted on
    purpose — sat at -0.149R, and 23 stored symbol-surfaces carry `arm=band` as
    their floor.

    Narrow on purpose, like the stop half of `_grid_stale`: only a verdict whose
    NAMED floor is a control retires. A row refused by a real setting keeps its
    verdict — that refusal was earned by the neighbourhood the fix is about, and
    throwing it away would discard sound evidence to repair a different case.
    A row with no floor at all (a pass, or no data) is untouched here.
    """
    surf = row.get("surface")
    if not isinstance(surf, dict):
        return False
    floor_label = surf.get("floor_label")
    if not floor_label or "=" not in str(floor_label):
        return False
    axis, raw = str(floor_label).split("=", 1)
    # The label prints its value with "%s" from the axis grid, so a numeric arm
    # arrives as "16" and a label arm as "band". Compare the way `is_control_cell`
    # compares, not by string equality.
    try:
        value: object = float(raw)
    except ValueError:
        value = raw
    if not wf.is_control_cell(family, axis, value):
        return False
    # Only a REFUSAL is re-read. A pass never named a floor, so a pass reaching
    # here would be a record whose text and verdict disagree — retire it too.
    return True


def _surface_stale(row: dict, symbol: str, arm: dict | None) -> bool:
    """Was this row's neighbourhood simulated on a different book than its trades?

    `wf.surface` used to re-simulate every neighbour under the default cost arm
    (cross the book both ways) and with no symbol, so an alt symbol's
    neighbourhood was charged BTC's funding series and a maker row was graded on
    a taker book its own trades never paid. Cached rows measured that way carry a
    surface that answers a question nobody asked, and the label reads it.

    `surface.arm` is the stamp that settles it, and only rows measured after
    2026-12-04 have it. A row without the stamp was walked by the old probe,
    whose book was always (BTC, taker entry, taker exit), so it is stale exactly
    when this experiment is anything else — 121 of the 160 stored symbol-surfaces
    today. Rows measured at the default are NOT retired: the old probe and the new
    one produce identical trades for them (pinned by a test), and throwing those
    away to fix a handful would cost more evidence than it buys.

    "We are not sure" is not a reason to discard evidence, so this fires only on
    a demonstrable disagreement between the stamp and the experiment.
    """
    surf = row.get("surface")
    if not isinstance(surf, dict):
        return False
    stamp = surf.get("arm")
    want = {"symbol": symbol or "BTCUSDT", **wf._surface_fill(arm)}
    if not isinstance(stamp, dict):
        default = {"symbol": "BTCUSDT", "entry_fill": "taker",
                   "exit_fill": "taker", "maker_fill": "touch"}
        return any(want[k] != v for k, v in default.items())
    return any(stamp.get(k) != v for k, v in want.items())


def _cache() -> dict:
    if not CACHE.exists():
        return {}
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def search_size(family: str, timeframe: str, rows: list[dict] | None = None,
                params: dict | None = None, stop_atr: float = 3.0,
                days: int | None = None) -> dict:
    """How big the search was that produced this cell, the candidate included.

    `overall` counts every distinct hypothesis in the registry (the leaderboard
    competes across all of them); `within` counts only this family/timeframe cell.
    Both are reported so a candidate's selection correction can be read both ways
    rather than assuming the flattering one.
    """
    # The trials a candidate must be deflated by. This is an in-process lookup, not
    # a measurement, so it must count *hypotheses* — see metrics.trials_of. The
    # candidate itself is passed in so a repeat measurement of a config already in
    # the registry does not add a phantom trial.
    from . import research
    rows = rows if rows is not None else research.load()
    me = {"family": family, "timeframe": str(timeframe), "params": params or {},
          "stop_atr": stop_atr, "days": days}
    overall, within = metrics.trials_of(rows, family, str(timeframe), candidate=me)
    return {"overall": overall, "within": within}


def validate(family: str, timeframe: str = "120", params: dict | None = None,
             stop_atr: float = 3.0, days: int | None = None,
             symbols: tuple[str, ...] = SYMBOLS, use_cache: bool = True,
             max_age_h: float = 6.0, trials: int | None = None,
             arm: dict | None = None) -> dict:
    """Measure one rule config across independent symbols and grade its breadth.

    `trials` is the number of configurations the candidate beat to be chosen. It
    defaults to the registry's own count, so the correction is applied to the
    search that actually happened rather than a number someone typed.

    `arm` is the cost side of the config — `entry_fill` / `exit_fill` /
    `maker_fill`. It is part of the experiment: a maker-entry rule and a
    taker-entry rule are different measurements, so a breadth verdict earned under
    one arm says nothing about the other. Before this parameter existed the gate
    silently graded every rule taker/taker, which mismatched 8 of the 18 candidates
    on 2026-12-03. Left as None the old behaviour is reproduced exactly
    (taker/taker), so every historical verdict still means what it said, and the
    arm is stamped into the row either way.
    """
    from .research import TIMEFRAMES
    days = days or TIMEFRAMES.get(str(timeframe), 2000)
    arm = {"entry_fill": (arm or {}).get("entry_fill") or "taker",
           "exit_fill": (arm or {}).get("exit_fill") or "taker",
           "maker_fill": (arm or {}).get("maker_fill") or "touch"}
    size = search_size(family, str(timeframe), params=params, stop_atr=stop_atr, days=days)
    trials = int(trials or size["overall"])
    # The bars are read once, here: the cache identity has to name the tape the
    # row was measured on (a row measured before the file grew cannot grade the
    # rule in front of it), and the same bars are what the measurement uses.
    raw = {sym: data.load_csv(data.fetch(sym, str(timeframe), days, max_age_h=max_age_h))
           for sym in symbols}
    stamp = {sym: [len(b), b[-1]["t"] if b else None] for sym, b in raw.items()}
    key = _cache_key(family, str(timeframe), params, stop_atr, days, tuple(symbols),
                     trials, bars_stamp=stamp, arm=arm)
    store = _cache() if use_cache else {}
    if key in store:
        hit = dict(store[key])
        # A cached row is only re-usable if it was measured the way the gate now
        # reads it. A row whose symbols were clipped to different windows carries
        # `window_mismatch` and is re-measured rather than served with the label
        # it earned under the old, mixed-window rules; a row whose surface was
        # walked on a grid that has since moved is the same fault one level down,
        # and so is one whose surface was probed on a different book than its own
        # trades paid (see `_surface_stale`).
        surface_stale = any(_surface_stale(r, s, arm)
                            for s, r in (hit.get("symbols") or {}).items())
        # ...and one whose stability verdict was decided by counting the family's
        # own control arm, which `wf.CONTROL_ARMS` no longer counts as a neighbour.
        control_stale = any(_control_floor_stale(r, family)
                            for r in (hit.get("symbols") or {}).values())
        if not (hit.get("basis") or {}).get("window_mismatch") \
                and not _grid_stale(hit, family) \
                and not control_stale \
                and not surface_stale:
            hit["cached"] = True
            return hit

    # One tape, or no comparison. A venue whose history is younger than the
    # request would otherwise be graded on its own short slice while BTC is
    # graded on the full window, and the label would compare two eras.
    common = shared_days(raw, days)
    rows = {sym: _measure(sym, family, str(timeframe), params, stop_atr, common,
                          max_age_h, trials=trials, bars=raw[sym], arm=arm)
            for sym in symbols}
    label = label_of(rows)
    result = {
        "family": family, "timeframe": str(timeframe),
        "params": {**families.FAMILIES[family][1], **(params or {})} if family in
                  families.FAMILIES else (params or {}),
        "stop_atr": stop_atr, "days": common, "requested_days": days,
        # The cost side these symbols were measured under. Without it a reader
        # cannot tell a breadth verdict earned with a resting limit entry from one
        # earned by crossing the book, and the two are different experiments.
        "arm": arm,
        "label": label,
        # The grid this row's `surface` was walked on. Read on the way back out
        # (`_grid_stale`) so a family whose neighbourhood changes retires exactly
        # that family's rows and nothing else. ASPECTS counts too: the param grid
        # is only half of the neighbourhood, and a row measured when the stop axis
        # could not reach 8xATR carries a surface that never stepped a stop.
        # Without this the stop-grid fix would leave every cached row falsely
        # certified.
        #
        # `axes_for`, not `PARAM_AXES`: a family with no hand-declared grid is now
        # walked off the queue's own grid, so stamping the empty table would make
        # a row measured before that (stop-only) look current forever.
        "surface_grid": {"params": wf.axes_for(family),
                         "stops": list(wf.STOP_AXES),
                         # The family's declared control arms at measurement time.
                         # Part of the neighbourhood the gate reads: a row walked
                         # before the table named a control counted it, so it must
                         # retire when the table moves rather than inherit a new
                         # reading it never earned.
                         "controls": wf.control_arms_for(family)},
        "primary": PRIMARY, "symbols": rows, "trials": trials,
        "basis": {
            "btc_all_folds": bool(rows.get(PRIMARY, {}).get("folds_positive")
                                  == rows.get(PRIMARY, {}).get("folds_total")),
            "strong_alts": [s for s, r in rows.items()
                            if s != PRIMARY and not r.get("thin")
                            and _net_avg_r(r) >= STRONG_ALT_AVG_R
                            and r.get("folds_positive", 0) >= STRONG_ALT_MIN_FOLDS
                            and _covers_same_era(r, rows.get(PRIMARY))],
            # Symbols graded over a different slice of history: they cannot
            # corroborate or refuse the primary, and their disagreement must be
            # visible rather than silently averaging into the label.
            "window_mismatch": {s: {"span_days": r.get("span_days"),
                                     "primary_span_days": (rows.get(PRIMARY) or {}).get("span_days")}
                                 for s, r in rows.items()
                                 if s != PRIMARY and not _covers_same_era(
                                     r, rows.get(PRIMARY))},
            "selection": (rows.get(PRIMARY) or {}).get("selection"),
            "forward": (rows.get(PRIMARY) or {}).get("forward"),
            "faded": _forward_faded(rows.get(PRIMARY) or {}),
            "luck": _luck_held(rows.get(PRIMARY) or {}),
            "surface": _surface_spike(rows.get(PRIMARY) or {}),
            "trials": size,
            "criteria": (f"HIGH=all symbols all-fold positive and net-positive per trade; "
                         f"MODERATE=BTC all folds + an "
                         f"alt >= {STRONG_ALT_AVG_R}R after costs with >= "
                         f"{STRONG_ALT_MIN_FOLDS} folds; "
                         f"BTC-ONLY=no alt support; LUCKY=BTC all folds but fewer than "
                         f"{wf.LEAVE_BEST_MIN_FOLDS:.0%} of the stretches stay positive "
                         f"once each one's best {wf.LEAVE_BEST_SHARE:.0%} of trades is "
                         f"removed (the fold record rests on a few fills); SPIKE=one step "
                         f"along one of the config's "
                         f"own knobs and the edge goes (support < "
                         f"{wf.SURFACE_MIN_SUPPORT:.0%} or worst neighbour < "
                         f"{wf.SURFACE_MIN_RETENTION:.0%} of the centre); SELECTION-RISK=BTC "
                         f"all folds but the deflated Sharpe (best of {trials}) does not "
                         f"clear {metrics.DSR_MIN:.2f}; FADED=BTC all folds but the newest "
                         f"forward slice is not positive; 'all folds' also has to survive "
                         f"moving the six cuts: the worst cut must keep at least "
                         f"{wf.SWEEP_FOLD_FLOOR:.0%} of the stretches positive and the "
                         f"count may slip by at most 1 in 6 from the canonical cut; a "
                         f"symbol graded on less than "
                         f"{WINDOW_MATCH:.0%} of BTC's tape cannot corroborate it"),
        },
    }
    if use_cache:
        store[key] = result
        try:
            CACHE.write_text(json.dumps(store, indent=1), encoding="utf-8")
        except OSError:
            pass
    result["cached"] = False
    return result


def summary(cross: dict) -> str:
    """One line, symbols in a fixed order, so the alert reads like a quote.

    Each symbol prints the same number the label was decided on — after costs —
    so the line a human reads cannot say "MODERATE" beside an alt whose posted
    figure is a price move the fees have since eaten.
    """
    if not cross or not cross.get("symbols"):
        return ""
    parts = []
    for sym, r in cross["symbols"].items():
        if not r.get("trades"):
            parts.append(f"{sym.replace('USDT', '')} no trades")
            continue
        parts.append(f"{sym.replace('USDT', '')} {_net_avg_r(r):+.2f}R "
                     f"{r['folds_positive']}/{r['folds_total']}")
    line = f"{cross.get('label', '?')} — " + ", ".join(parts)
    luck = (cross.get("basis") or {}).get("luck")
    if isinstance(luck, dict) and luck.get("folds_total"):
        line += " (best trades out: %d/%d stretches still pay)" % (
            luck.get("folds_positive") or 0, luck["folds_total"])
    spike = (cross.get("basis") or {}).get("surface")
    if isinstance(spike, dict) and spike.get("floor_label"):
        line += " (one step to %s is %+.2fR)" % (spike["floor_label"],
                                                spike.get("floor_r") or 0.0)
    return line
