"""Walk-forward grid + confidence calibration for the trend rule."""
from __future__ import annotations

import itertools
import json
import math
from datetime import datetime, timezone
from pathlib import Path

from . import alpha, config, data


def folds_by_time(bars: list[dict], n_folds: int = 6) -> list[tuple[int, int]]:
    """Contiguous, time-ordered folds over bar indices."""
    size = len(bars) // n_folds
    out = []
    for i in range(n_folds):
        lo = i * size
        hi = len(bars) if i == n_folds - 1 else (i + 1) * size
        out.append((lo, hi))
    return out


def trade_cost_r(t: dict) -> float | None:
    """The cost a single trade paid, as a fraction of the R it risked.

    `r` is a *price-move* multiple: both simulators book `fee` and `funding`
    against equity, never against the trade's own risk. So `r` is gross, and a
    fold whose gross R is positive can still have handed its whole edge to the
    venue — measurably so here: 64 of the 162 gross-positive hypotheses on the
    2026-12-01 registry lose money once the legs are charged. Returns None (not
    zero) when a row carries no risk unit, so "no cost data" is never read as
    "cost nothing".
    """
    risk = t.get("risk_usd")
    if not risk or risk <= 0:
        return None
    return ((t.get("fee") or 0.0) + (t.get("funding") or 0.0)) / risk


def net_r(t: dict) -> float:
    """What the trade kept after the legs it actually paid.

    Falls back to the gross `r` only when the trade carries no risk unit, which
    makes the fallback an explicit no-data case rather than a silent assumption.
    """
    cost = trade_cost_r(t)
    if cost is None:
        return t.get("r") or 0.0
    return (t.get("r") or 0.0) - cost


def net_usd(t: dict) -> float | None:
    """The same trade's profit in **money**, after the same legs.

    `net_r` divides by the risk the trade put up, which is the right unit for
    comparing rules and the wrong one for answering "did this make money". The
    two diverge whenever the risk unit moves, and it does: a rule that risks 1% of
    equity risks $10 at the start of the tape and $30 after the account has
    trebled, so a stretch of identical trades reads smaller and smaller in R while
    paying the same dollars.

    Fee here already carries the commission *and* the bid-ask the trade crossed
    (`families.close_pos` folds both into `fee`); funding is charged separately —
    the same split `trade_cost_r` uses, so the two units cannot disagree about
    what the venue took.

    Returns None when the trade carries no money at all (a synthetic row, or a
    hand-built trade list from a test). Missing money is not zero money: a zero
    would read as "this trade paid nothing", which is a measurement, and this is
    the absence of one.
    """
    if t.get("pnl") is None:
        return None
    return (t.get("pnl") or 0.0) - (t.get("fee") or 0.0) - (t.get("funding") or 0.0)


def net_rs(trades: list[dict] | None) -> list[float]:
    """The per-trade series every statistic is graded on: after both cost legs.

    One reader, so a consumer cannot quietly grade the gross book. Every fold
    statistic already goes through `fold_mean_r`/`net_r`; the *selection*
    correction did not, and deflating the gross series reported a Sharpe the
    venue had already taken a share of. Measured on the 2026-12-01 registry the
    two disagree by 0.05R of Sharpe at the median and 0.11 in the worst cell,
    which is a 25-60% cut to the deflated probability of the very candidates the
    ship gate ranks.
    """
    return [net_r(t) for t in (trades or [])]


# ------------------------------------------------ the random-timing control
# Doctrine says the null wins ties: a setup has to beat its own random-timing
# control. Until now the only null the *registry* carried was inside one
# family (fib_retrace's arbitrary depth) and one Pine path (a random entry run),
# so for every other rule "it lost 7 cents a trade" could mean two very
# different things, and the lab could not tell them apart:
#
#   * the entries carry NO information (a coin flip, minus the toll), or
#   * the entries DO carry information, but the toll is bigger than it.
#
# Those need opposite fixes. The first is dead and should be dropped; the second
# is a cost/exit problem that more indicator search will never solve. Measured
# on the stored 15-minute scalp cells (400 days of BTC, Pionex costs), the same
# stop, the same holds and the same side mix as each rule, but entry times drawn
# at random. Reproduce any single cell with:
#
#   python -c "from vision_lab import research, families, wf; \
#     b,_ = research._bars('15', 400); \
#     s = families.run(b, 'ha_trend', params={'n':3}, stop_atr=8.0); \
#     print(wf.random_timing(b, s['trade_list'], 8.0))"
#
#   rule                     trades   beats random by   fee+spread toll   reading
#   ha_trend n=3, 8xATR         654         +0.026R           0.053R      informative, under the toll
#   psar, 8xATR              11,683         +0.006R           0.050R      informative, under the toll
#   liquidity_sweep          9,282         +0.001R           0.050R      indistinguishable from random
#   fib_retrace              8,443         -0.001R           0.049R      worse than random
#   vwap_reclaim             5,339         -0.002R           0.047R      no timing information
#   rsi_confirm              5,421         -0.005R           0.042R      worse than random
#   grid_fade                6,198         -0.014R           0.078R      worse than random
#
# Two things this settles. First, only ha_trend and psar have an entry that beats
# a dart, and both edges are about half the round trip - which is why the closest
# rule to working loses 7 cents rather than being random. Second, five of the lead
# families the lab spent the last two days turning into rules are no better than a
# dart, and three of them are measurably worse: those are not "fees ate a small
# edge", they are actively uninformative and should be dropped rather than refined.
# That is the difference the next experiment has to be chosen on.
NULL_REPS = 8          # entry-time draws: 8 costs 0.6s even on an 11,683-trade cell
NULL_SEED = 1729       # fixed, so a re-measurement of the same config repeats
NULL_MIN_TRADES = 40   # below this the control has no population to compare
NULL_MIN_T = 2.0       # the floor: how far the edge must sit above the control's own noise
# Which error bar grades `edge_t`/`reading`. 1 = divided by the control's Monte
# Carlo error alone (wrong: 49% false-positive rate on random books); 2 = the
# error of the difference, rule book included (5% at 654 trades). A stored row
# without this stamp predates the distinction and was graded on bar 1.
#
# This stamps the DENOMINATOR only. The threshold the ratio is compared against
# is `t_bar`, which moves with the size of the search — see `null_trials_of`.
NULL_BAR_VERSION = 2


def null_trials_of(rows: list[dict], candidate: dict | None = None,
                   extra: int = 0) -> int:
    """How many entry-timing hypotheses this lab has tested: the null's own search.

    `net_edge` grades a *money* claim against the number of configurations tried,
    because the best of N noisy estimates inherits the maximum of N draws. The
    random-entry control makes a different claim — "this rule's entries carry
    information a dart's would not" — and its search is the number of rules whose
    entries were ever timed against that control. Counting the whole registry
    (1,806 configs, most of which never ran a control) charges this column for a
    search it did not do; counting one cell charges it for nothing.

    Measured 2026-12-03 on the registry: 620 configs carry the control and 97 of
    them read "informative". Their edge_t values top out at 3.19, which is inside
    the maximum 620 coin flips are expected to produce (3.12) and well inside the
    whole-lab figure (3.42). So every one of those 97 readings is the maximum of
    its own search rather than evidence of timing skill — the same arithmetic that
    the money column was corrected for the same day, one column over.

    `within` is deliberately not offered here: the claim is not "best in its own
    family/timeframe", it is "the entries time better than chance", and the lab
    tried that claim across every family it measured.
    """
    from . import research as _research      # lazy: research imports wf at module load
    seen = set()
    for row in rows or []:
        nt = row.get("null_timing")
        if isinstance(nt, dict) and nt.get("edge_t") is not None:
            # Resolved identity, not the raw params: a row written before a
            # family's defaults were filled in spells the same config differently,
            # and counting raw params undercounts the search (measured 411 vs 620
            # on the 2026-12-03 registry). `_identity` is the one owner of "same
            # experiment", so this count cannot drift from the registry's own.
            seen.add(_research._identity(row))
    if isinstance(candidate, dict):
        seen.add(_research._identity(candidate))
    return max(1, len(seen) + max(0, int(extra)))


def _identity_str(row: dict) -> str:
    """A row's config identity, stable across the registry and a candidate dict."""
    return "%s|%s|%s|%s" % (row.get("family"), row.get("timeframe"),
                            json.dumps(row.get("params") or {}, sort_keys=True),
                            row.get("stop_atr"))


def random_entry_books(bars: list[dict], trade_list: list[dict] | None, stop_atr: float,
                       atr_len: int = 14, reps: int = NULL_REPS,
                       seed: int = NULL_SEED) -> list[list[dict]]:
    """The control books `random_timing` and the luck test both grade.

    One builder, so the two nulls cannot drift apart into different experiments.
    Each book holds the same number of trades as the rule, taking the same side as
    each of the rule's trades, held the same number of bars, with the same stop
    distance in ATR and the same intrabar stop rule. Only the entry bar — and
    therefore the price — is redrawn. Each control row carries the gross multiple
    it earned (`r`) and the toll the trade it stands in for actually paid
    (`cost`), so a caller can grade either gross (the timing question) or net (the
    luck question) from the same draw.

    Returns [] rather than a degenerate book when the rule has too few trades to
    build a population from, so "no control" stays distinguishable from "a control
    that earned nothing".

    The RNG sequence is the one `random_timing` has always used (one `randrange`
    per trade, in order, across reps), which is why refactoring that function onto
    this builder cannot move a stored reading: the draws are identical.
    """
    trades = [t for t in (trade_list or []) if t.get("bars") and t.get("dir")]
    if len(trades) < NULL_MIN_TRADES or not bars:
        return []
    from . import alpha as alpha_mod

    atr = alpha_mod._atr(bars, atr_len)
    n_bars = len(bars)
    import random as _random
    rnd = _random.Random(seed)
    books = []
    for _rep in range(max(1, int(reps))):
        rows = []
        for t in trades:
            hold = max(1, int(t["bars"]))
            d = 1 if t["dir"] > 0 else -1
            j = rnd.randrange(0, max(1, n_bars - hold - 2))
            entry = bars[j + 1]["o"]
            risk = float(stop_atr) * atr[j + 1]
            if risk <= 0 or entry <= 0:
                continue
            stop = entry - d * risk
            r = None
            for k in range(j + 1, min(j + 1 + hold, n_bars)):
                b = bars[k]
                if (d > 0 and b["l"] <= stop) or (d < 0 and b["h"] >= stop):
                    r = d * (stop - entry) / risk
                    break
            if r is None:
                r = d * (bars[min(j + hold, n_bars - 1)]["c"] - entry) / risk
            rows.append({"entry_t": bars[j + 1]["t"], "r": r,
                         "cost": trade_cost_r(t) or 0.0})
        books.append(rows)
    return books


def random_timing(bars: list[dict], trade_list: list[dict], stop_atr: float,
                  atr_len: int = 14, reps: int = NULL_REPS,
                  seed: int = NULL_SEED, trials: int | None = None) -> dict | None:
    """What the same trade drawn at random times would have earned, in R.

    The control holds everything the rule controls *except the entry moment*:
    the same number of trades, the same side each trade took, the same hold in
    bars, the same stop distance in ATR, and the same intrabar stop rule. Only
    the entry bar and its price change. So the difference between the rule and
    this book is the information in its timing, not its risk, its frequency or
    the market it was tested on.

    Returns gross R (before fees) deliberately: the cost bill is already
    measured per trade on the real book, and mixing it in here would make the
    control answer "did the venue eat it" — the question the toll column
    answers — instead of "was there anything in the entry".

    None means the control could not be built (too few trades, no risk unit),
    which is reported as `unproven` rather than as a pass.
    """
    books = random_entry_books(bars, trade_list, stop_atr, atr_len=atr_len,
                               reps=reps, seed=seed)
    if not books:
        return None
    draws, per_rep = [], []
    for book in books:
        rs = [row["r"] for row in book]
        if rs:
            draws.extend(rs)
            per_rep.append(sum(rs) / len(rs))
    if not draws:
        return None
    trades = [t for t in (trade_list or []) if t.get("bars") and t.get("dir")]
    mean = sum(draws) / len(draws)
    real = sum(float(t.get("r") or 0.0) for t in trades) / len(trades)
    toll = sum((trade_cost_r(t) or 0.0) for t in trades) / len(trades)
    edge = real - mean
    # The control's own sampling error: how much one random book of this size
    # moves. This is NOT the error of the difference and must never be used as
    # one — see `NULL_BAR_VERSION` below.
    sd = ((sum((x - mean) ** 2 for x in per_rep) / (len(per_rep) - 1)) ** 0.5
          if len(per_rep) > 1 else 0.0)
    se = sd / (len(per_rep) ** 0.5) if per_rep else 0.0
    # The error of the DIFFERENCE, which is what the reading is about.
    #
    # `per_rep` means are each one random book of n trades, so their spread is
    # the sampling error of a book mean — the same quantity as the rule book's
    # own se, but measured on random entries. Comparing two books therefore
    # carries BOTH errors:
    #
    #     se_diff = sqrt( se_rule^2 + (sd/sqrt(reps))^2 )
    #
    # Until NULL_BAR_VERSION=2 this function divided by the second term alone.
    # That term is the Monte Carlo error of the control AVERAGE, which shrinks
    # with more draws, and it is about 3x too small because the rule book's own
    # dispersion (hundreds to thousands of trades) is never charged. Measured on
    # 120 books whose entries were random by construction, i.e. a true edge of
    # exactly zero, the shipped bar called 49% of them "informative" at a 2-sigma
    # threshold; it also got WORSE with more draws (73% at reps=32), which is the
    # signature of a wrong denominator. This bar fires 5% at 654 trades.
    rule_sd = 0.0
    if len(trades) > 2:
        rr = [float(t.get("r") or 0.0) for t in trades]
        mu = sum(rr) / len(rr)
        rule_sd = ((sum((x - mu) ** 2 for x in rr) / (len(rr) - 1)) ** 0.5)
    se_rule = rule_sd / (len(trades) ** 0.5) if trades else 0.0
    se_diff = (se_rule ** 2 + se ** 2) ** 0.5
    t_stat = (edge / se_diff) if se_diff > 0 else (None if edge == 0 else float("inf"))
    # The bar this ratio is compared against: plain two sigma for one
    # pre-registered hypothesis, and the best-of-N threshold once the lab has
    # timed the entries of N different rules. `search_bar` never returns less
    # than NULL_MIN_T, so this only ever tightens.
    t_bar = search_bar(trials, floor=NULL_MIN_T)
    informative = bool(edge > 0 and se_diff > 0
                       and edge / se_diff >= t_bar)
    # Two different questions, and answering the first with the second is how a
    # rule gets called tradeable when it is not. "Is the entry informative?" is
    # the rule's gross against random gross. "Can it pay?" is the rule's OWN
    # gross against the toll it pays — not the edge against the toll, because a
    # bad control inflates the edge without making the rule profitable. Measured
    # on ha_trend 15m with a maker entry: edge +0.147R over a control that lost
    # 0.053R gross, which reads as clearing a 0.118R toll — while the rule's own
    # gross was 0.094R and it still lost 40 cents a trade.
    net_r = real - toll
    return {
        "reps": len(per_rep), "trades": len(draws), "seed": seed,
        # Which error bar produced `edge_t` and `reading`. Bumped to 2 on
        # 2026-12-03 when the denominator changed from the control's Monte Carlo
        # error to the error of the difference (see the block above). A stored
        # reading with no version, or version 1, was graded on a bar that fired
        # on 49% of genuinely random books, so it cannot be read as evidence.
        "bar": NULL_BAR_VERSION,
        "entry_gross_r": round(mean, 4),
        "entry_gross_sd": round(sd, 4),
        "entry_gross_se": round(se, 4),
        "rule_gross_se": round(se_rule, 4),
        "diff_se": round(se_diff, 4),
        "entry_gross_r_spread": round(max(per_rep) - min(per_rep), 4),
        "rule_gross_r": round(real, 4),
        "edge_r": round(edge, 4),
        "edge_t": (round(t_stat, 2) if isinstance(t_stat, float) else t_stat),
        # The threshold `edge_t` was compared against, and the search size that
        # set it. Without these two the stored row cannot say whether "no better
        # than random" meant a 2-sigma bar (one hypothesis) or the best-of-N bar
        # (this lab's whole timing search), and those are different claims.
        "t_bar": round(t_bar, 2),
        "trials": (int(trials) if trials else None),
        "toll_r": round(toll, 4),
        "net_r": round(net_r, 4),
        # The one word the pipeline can gate on. An edge has to be real before
        # its size matters, and "real" is measured against the control's own
        # sampling error rather than against zero: an edge inside the noise is
        # `indistinguishable from random` — not a win, and not a death sentence.
        "reading": ("clears the toll" if informative and net_r > 0 else
                    "informative but under the toll" if informative else
                    "worse than random" if (edge < 0 and t_stat is not None
                                            and t_stat <= -NULL_MIN_T) else
                    "no timing information" if edge <= 0 else
                    "indistinguishable from random"),
        "unit": "gross R per trade against random entries with the same stop and hold",
    }


def fold_mean_r(f: dict) -> float:
    """The per-trade expectancy a fold is graded on: **after costs**.

    One reader for one number. Every consumer that asks "is this fold positive"
    or "what was the worst fold" goes through here, so the fold sign, the worst
    fold, the boundary sweep and the leaderboard cannot each answer the question
    in a different unit. `mean_r` (gross) stays on the row for the audit trail.
    """
    v = f.get("mean_r_net")
    if isinstance(v, (int, float)):
        return float(v)
    return float(f.get("mean_r") or 0.0)


def folds_positive_count(fr: list[dict]) -> int:
    """How many folds paid **per trade, net of both legs**. Empty buckets do not."""
    return sum(1 for f in fr if f.get("trades") and fold_mean_r(f) > 0)


def fold_mean_usd(f: dict) -> float | None:
    """What a fold paid per trade **in dollars**, after both cost legs.

    The twin of `fold_mean_r`, and a different question. `mean_r_net` averages
    each trade's money *divided by that trade's own risk*, so it answers "did the
    typical trade pay relative to what it risked"; this answers "did the typical
    trade pay money". The two are only the same when every trade in the bucket
    risked the same amount, and they are not: on the supertrend rule's own trades
    the risk unit climbs from about $10 to about $30 across the tested history as
    equity compounds, so a stretch that made money can read negative in R and a
    stretch that lost money can read positive.

    Measured 2026-12-04 on 60 phase-cuts of 10 live rules: the two units disagree
    about the sign of a stretch in 10 of them, and on the supertrend rule at mult 8
    the stretch count itself moves from 3-4 of 6 in R to 1-3 of 6 in dollars.

    Returns None when the row carries no per-trade money at all, so "not measured"
    never reads as "lost nothing".
    """
    v = f.get("mean_usd_net")
    if isinstance(v, (int, float)):
        return float(v)
    # A stored row from before this field existed can still answer, when it kept
    # the bucket's total money and its trade count.
    pnl, n = f.get("sum_usd_net"), f.get("trades")
    if isinstance(pnl, (int, float)) and n:
        return float(pnl) / float(n)
    return None


def folds_positive_money_count(fr: list[dict]) -> int | None:
    """How many folds made money per trade, in dollars, after both cost legs.

    The count a reader of the money column expects: "won money in 4 of the 6
    stretches" beside "made $1.22 a trade" should be the same question asked of
    the same trades. Until this existed the count was always in R, a per-risk
    average, and the two could disagree in sign.

    Returns None when no bucket reports money (an unmeasured row is not a row
    that won none of its stretches).
    """
    scored = [f for f in fr or [] if f.get("trades") and fold_mean_usd(f) is not None]
    if not scored:
        return None
    return sum(1 for f in scored if (fold_mean_usd(f) or 0.0) > 0)


def _fold_stats(bars: list[dict], sim: dict, folds: list[tuple[int, int]]) -> list[dict]:
    rows = []
    for k, (lo, hi) in enumerate(folds):
        start_t, end_t = bars[lo]["t"], bars[hi - 1]["t"]
        ft = [t for t in sim["trade_list"] if start_t <= t["entry_t"] <= end_t]
        rs = [t["r"] for t in ft]
        nets = [net_r(t) for t in ft]
        # Money, for the same bucket. `None` (no `pnl` on the row) drops out
        # rather than reading as a zero-money trade, so a synthetic trade list
        # yields no money figure instead of a fabricated one.
        usd = [u for u in (net_usd(t) for t in ft) if u is not None]
        rows.append({
            "fold": k + 1,
            "start": datetime.fromtimestamp(start_t / 1000, timezone.utc).strftime("%Y-%m-%d"),
            "end": datetime.fromtimestamp(end_t / 1000, timezone.utc).strftime("%Y-%m-%d"),
            "trades": len(ft),
            "sum_r": round(sum(rs), 2),
            # Per-trade expectancy in the bucket. `sum_r` is what a fold *paid*;
            # this is what it paid *per trade*, and it is the only one of the two
            # that survives the folds having different widths. See `worst_r`.
            "mean_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
            # ...and what it paid per trade once the two legs are charged. This is
            # the one the grade reads (see `fold_mean_r`): a bucket can be positive
            # gross and negative net, and calling that a winning fold is how a
            # break-even rule acquires a 6/6.
            "sum_r_net": round(sum(nets), 3),
            "mean_r_net": round(sum(nets) / len(nets), 3) if nets else 0.0,
            # The same bucket in *money*: what a typical trade paid, net of fees,
            # funding and spread. Stamped beside the R figure so a report can show
            # "won money in N of 6 stretches" in the same unit as "made $1.22 a
            # trade", instead of answering one question in per-risk terms and the
            # other in dollars and letting the reader assume they agree.
            "sum_usd_net": round(sum(usd), 3) if usd else None,
            "mean_usd_net": round(sum(usd) / len(usd), 3) if usd else None,
            "cost_r": (round(sum(trade_cost_r(t) or 0.0 for t in ft) / len(ft), 4)
                       if ft else 0.0),
            "win_rate": round(100 * sum(1 for r in nets if r > 0) / len(nets), 1) if nets else 0.0,
        })
    return rows


def net_fold_summary(fr: list[dict] | None, stored_positive: int | None = None) -> dict | None:
    """A row's fold record as ONE number, in the unit the folds are graded on.

    Every fold statistic was moved onto per-trade net R (`fold_mean_r`, `net_rs`),
    but a *stored* row's `folds_positive` is whatever counted it at write time, and
    the registry holds two generations. Measured 2026-12-02 on the live registry:
    740 rows carry `sum_r_net` on their folds (counted after both cost legs) and
    176 carry only `sum_r` (counted before costs) — for 173 of those 176, the
    stored count equals the number of GROSS-positive folds exactly. Both sorts and
    every shortlist read that column as one thing.

    This returns what the row's own folds say, in per-trade net R where they can
    say it and `graded_on="gross"` where they cannot, so a caller has to decide
    what to do with a pre-cost row instead of inheriting a number that looks the
    same as a post-cost one.

    `stored_positive` is the count the row already carries, and the returned count
    is capped by it. That cap is not decoration: the graded count is not the same
    thing as "how many of the six folds ended positive". `wf.robustness` re-cuts
    the tape into six shifted partitions and the reported count is the WORST phase,
    so a rule that wins 6/6 on the canonical cut and 5/6 under a shifted one is
    stored as 5. Recounting the canonical folds alone would silently undo that
    check and promote it back to 6 — which is what the first version of this
    function did to `ha_trend 120 2xATR` (stored 5/6, recounted 6/6). The recount
    may correct the UNIT, never the grade: it can lower a count that was taken
    before costs, and it cannot raise one that the phase sweep capped.

    Returns None for a row with no fold detail at all (no fold has trades): there
    is nothing to recount, which is different from a row that lost every fold.
    """
    folds = [f for f in (fr or []) if (f.get("trades") or 0)]
    if not folds:
        return None
    total = len(folds)

    def cap(n: int) -> int:
        return n if stored_positive is None else min(n, int(stored_positive))

    if not any(f.get("sum_r_net") is not None for f in folds):
        # Pre-cost generation: the only arithmetic this row supports is the gross
        # one, so it is reported as gross rather than silently ranked beside a
        # post-cost row as though both had paid the venue.
        sums = [float(f["sum_r"]) for f in folds if f.get("sum_r") is not None]
        if not sums:
            return None
        n = sum(f["trades"] for f in folds)
        return {"net_r": None, "gross_r": sum(sums) / n,
                "positive": cap(sum(1 for f in folds if (f.get("sum_r") or 0) > 0)),
                "total": total, "graded_on": "gross"}
    n = sum(f["trades"] for f in folds)
    total_r = sum((f["sum_r_net"] if f.get("sum_r_net") is not None
                   else (f.get("mean_r") or 0.0) * f["trades"]) for f in folds)
    pos = sum(1 for f in folds
              if ((f["sum_r_net"] / f["trades"] if f.get("sum_r_net") is not None
                   else (f.get("mean_r") or 0.0)) > 0))
    return {"net_r": total_r / n, "gross_r": None,
            "positive": cap(pos), "total": total, "graded_on": "net"}


def fold_worst_r(fr: list[dict]) -> float | None:
    """The worst fold as a **per-trade** expectancy, not as a sum of R.

    The name `worst_fold_r` promised an R and returned a sum of R, which is a
    different quantity with different units: the live `ha_trend 120 2xATR` rule
    reports worst_fold_r 3.25 against an avg_r of 0.66, i.e. the "R" was five
    times the per-trade number it sat next to.  That much is cosmetic. The
    substantive part is that a sum scales with how many trades a bucket holds
    and how many bars it spans, so it is not comparable between folds or between
    rules: under the boundary sweep the same config's worst fold spanned 6.46R
    across six partitions of one tape, while the per-trade version spanned 0.23R.
    A leaderboard whose first sort key moves 6R on a change of cut is ranking the
    cut, not the edge.

    Returns None for an empty fold list. A bucket with no trades scores 0.0,
    which is the same thing `folds_positive` already does with it (`mean_r > 0`
    is False), so the worst fold and the positive count cannot disagree about
    what a silent regime means: no trade, no demonstrated edge, neither a win.

    Read through `fold_mean_r`, so this is the worst fold **after costs**, in the
    same unit as the `net_r` the leaderboard sorts on.
    """
    if not fr:
        return None
    return min((fold_mean_r(f) if f.get("trades") else 0.0) for f in fr)



def grid(bars: list[dict], folds: list[tuple[int, int]], long_only: bool = False) -> list[dict]:
    if long_only:
        return _grid(bars, folds, allow_short=False)
    return _grid(bars, folds, allow_short=True)


def _grid(bars: list[dict], folds: list[tuple[int, int]], allow_short: bool) -> list[dict]:
    rows = []
    # vol targeting only scales position size; it cannot change R, so it is not
    # a search axis. Keep the grid on the axes that change the trades themselves.
    for dc, am, regime, vt in itertools.product([55, 100, 150, 200], [3.0, 4.0, 5.0, 6.0, 7.0],
                                                [True, False], [0.0]):
        cfg = alpha.Cfg(donchian=dc, atr_mult=am, regime=regime, vol_target=vt,
                        allow_short=allow_short)
        sim = alpha.simulate(bars, cfg, risk_pct=1.0)
        if not sim["trades"]:
            continue
        fr = _fold_stats(bars, sim, folds)
        positives = folds_positive_count(fr)
        rows.append({
            "donchian": dc, "atr_mult": am, "regime": regime, "vol_target": vt,
            "allow_short": allow_short,
            "trades": sim["trades"], "win_rate": round(sim["win_rate"], 1),
            "avg_r": round(sim["avg_r"], 3), "profit_factor": (round(sim["profit_factor"], 2)
                                                              if sim["profit_factor"] else None),
            "net_pct": round(sim["net_pct"], 1), "max_dd_pct": round(sim["max_dd_pct"], 1),
            "sharpe": round(sim["sharpe"], 2),
            "folds_positive": positives, "folds": fr,
            "worst_fold_r": round(fold_worst_r(fr) or 0.0, 3),
        })
    return rows


def rank(rows: list[dict]) -> list[dict]:
    """Worst fold first, then average R — never the headline total.

    Both keys are per-trade expectancies, so a rule that trades more often in a
    bucket cannot outrank a better edge just by summing more R into it.
    """
    return sorted(rows, key=lambda r: (r["worst_fold_r"], r["avg_r"]), reverse=True)



# ------------------------------------------------------- boundary robustness
# "Positive in 6/6 folds" is a claim about *one* arbitrary partition of the
# history. Move the boundaries by a sixth of a fold and the same trades land in
# different buckets: measured on this registry, `sma_cross D` scores 6/6 on the
# canonical split and as few as 3/6 under a shifted one, while `ha_trend 120
# 2xATR` holds 6/6 in four of six phases. The first number is a partition luck,
# the second is an edge, and the gate could not tell them apart.
PHASES = 6                   # boundary shifts tested, one fold-sixth apart
# The two-thirds share below is the bar for LUCK and for the label's own fold
# share; the boundary sweep no longer demands perfection from every cut.
ROBUST_PHASE_SHARE = 2 / 3
# Threshold in per-trade R, the same unit as `avg_r` and as the fold statistic
# above: zero, i.e. the median phase's worst bucket must not lose money per trade.
ROBUST_MEDIAN_WORST_R = 0.0
# How many of the graded stretches the WORST shifted cut must still win. Half,
# because that is the owner's own bar for a rule ("half or more of the graded
# stretches positive") and the number `grade.MIN_FOLDS_POSITIVE_SHARE` enforces.
# Demanding all six in two thirds of the cuts was stricter than the bar the lab
# is graded on, and it refused rules that lost one stretch: measured 2026-12-08
# on 42 cached configs, 31 of them paying per the forward walk, the old rule
# admitted 19 and this one 21 while refusing every one of the 9 that stopped
# paying (separation +0.58 -> +0.64). The two it frees are supertrend 60m rows
# that win 5 of 6 stretches under all six cuts.
SWEEP_FOLD_FLOOR = 0.5
# ...and how far the count may slip from the canonical cut, as a share of the
# graded stretches: one stretch in six. At six stretches that is one
# (5-of-6 still holds, 4-of-6 does not, which is the `sma_cross D` case the
# sweep was built for); at two stretches it is none, because half the evidence
# moving is not a window effect. Measured 2026-12-08, this and an absolute
# one-stretch allowance score identically on the 42 cached configs (+0.64
# separation against the forward walk), so the proportional form is chosen for
# reading honestly at small fold counts.
SWEEP_MAX_SLIP_SHARE = 1 / 6



def phase_folds(n_bars: int, n_folds: int = 6, phase: int = 0) -> list[tuple[int, int]]:
    """The same six folds with every boundary shifted by `phase` fold-sixths.

    Fold 0 always starts at the first bar and the last fold always ends at the
    final bar, so every phase grades the same history — only where the cuts fall
    changes. `phase=0` is exactly `folds_by_time`, so the canonical split is one
    of the phases and not a special case.
    """
    n_bars = max(int(n_bars), 1)
    n_folds = max(int(n_folds), 1)
    size = n_bars // n_folds
    if size <= 0:
        return [(0, n_bars)]
    off = int(round((int(phase) % n_folds) * size / n_folds))
    edges = [0]
    for k in range(1, n_folds):
        edges.append(max(edges[-1] + 1, min(k * size + off, n_bars - 1)))
    edges.append(n_bars)
    return [(edges[k], edges[k + 1]) for k in range(n_folds)]


def fold_sweep(bars: list[dict], trade_list: list[dict], n_folds: int = 6,
               phases: int = PHASES) -> dict:
    """Grade the same trades under every boundary phase — no re-simulation.

    The folds are a function of bar indices and the trade list already carries
    entry timestamps and R, so this costs one pass per phase and never touches
    the simulator. That is what makes it affordable on every measurement rather
    than an occasional audit.

    The verdict is `sweep_holds` applied to the record returned here, so the
    module's measurement and its reader cannot drift apart.
    """
    trade_list = trade_list or []
    if not bars or not trade_list:
        return {"phases": [], "phase_count": 0, "median_worst_r": None,
                "min_folds_positive": 0, "all_positive_phases": 0,
                "canonical_folds_positive": 0, "fold_floor": 0,
                "max_slip": int(math.floor(int(n_folds) * SWEEP_MAX_SLIP_SHARE)),
                "robust": False, "why": "no trades to re-partition"}
    per = []
    for ph in range(max(int(phases), 1)):
        fr = _fold_stats(bars, {"trade_list": trade_list},
                         phase_folds(len(bars), n_folds, ph))
        per.append({"phase": ph,
                    "folds_positive": folds_positive_count(fr),
                    "folds_positive_money": folds_positive_money_count(fr),
                    "folds_total": len(fr),
                    "worst_fold_r": round(fold_worst_r(fr) or 0.0, 3)})
    worsts = sorted(p["worst_fold_r"] for p in per)
    mid = len(worsts) // 2
    median = (worsts[mid] if len(worsts) % 2 else (worsts[mid - 1] + worsts[mid]) / 2.0)
    allpos = [p for p in per if p["folds_positive"] == p["folds_total"]]
    need = max(1, int(math.ceil(len(per) * ROBUST_PHASE_SHARE)))
    n_folds_here = per[0]["folds_total"] if per else int(n_folds)
    sweep = {
        "phases": per, "phase_count": len(per),
        "median_worst_r": round(median, 3),
        "min_folds_positive": min(p["folds_positive"] for p in per),
        "all_positive_phases": len(allpos),
        "needed_phases": need,
        # The count on the canonical cut (phase 0 is exactly `folds_by_time`), so
        # the slip clause can be read without re-deriving the partition.
        "canonical_folds_positive": (per[0]["folds_positive"] if per else 0),
        "fold_floor": max(1, int(math.ceil(n_folds_here * SWEEP_FOLD_FLOOR))),
        "max_slip": int(math.floor(n_folds_here * SWEEP_MAX_SLIP_SHARE)),
    }
    sweep["robust"] = sweep_holds(sweep)
    sweep["why"] = _sweep_why(sweep)
    return sweep


def sweep_holds(sweep: dict | None) -> bool:
    """Does the stretch count survive moving the cuts? One reader, three callers.

    `fold_sweep` stamps the verdict, `crossval` re-reads it from a stored row
    (whose `robust` may predate this rule), and the tests pin it. Reading the
    arithmetic in one place is what stops a stored boolean from outliving the
    rule that produced it: on 2026-12-08 every cached row carried a `robust`
    computed by the strict 'all folds positive in two thirds of the cuts' rule
    and the gate had no way to recompute it, so a rule that won 5 of 6 stretches
    under every cut was refused on stored evidence that no longer said so.

    Three clauses, and each is the question the sweep was built to ask:
      * the WORST cut still keeps at least half the stretches positive - the
        owner's own floor (`grade.MIN_FOLDS_POSITIVE_SHARE`), not perfection;
      * the TYPICAL cut's worst stretch is above zero, so the median cut is not
        being carried by one huge bucket and five losing ones;
      * the count slips by at most `SWEEP_MAX_SLIP_SHARE` of the stretches from
        the canonical cut, which is the actual "is this 6/6 a property of the
        cut" test.

    A record with no phases (or no stored minimum) is not evidence and returns
    False here; the callers that must not treat missing evidence as a refusal
    check `phase_count` first (see `crossval._sweep_holds`).
    """
    if not isinstance(sweep, dict):
        return False
    per = sweep.get("phases") or []
    if not per:
        return False
    n = per[0].get("folds_total") or 6
    minf = sweep.get("min_folds_positive")
    medw = sweep.get("median_worst_r")
    canon = sweep.get("canonical_folds_positive")
    if canon is None:
        canon = per[0].get("folds_positive") or 0
    floor = max(1, int(math.ceil(n * SWEEP_FOLD_FLOOR)))
    slip = int(math.floor(n * SWEEP_MAX_SLIP_SHARE))
    if minf is None or medw is None:
        return False
    return bool(minf >= floor and medw > ROBUST_MEDIAN_WORST_R
                and minf >= canon - slip)


def _sweep_why(sweep: dict) -> str:
    """The sentence a report prints about the sweep, in the record's own numbers."""
    per = sweep.get("phases") or []
    if not per:
        return "no trades to re-partition"
    n = per[0].get("folds_total") or 6
    minf = sweep.get("min_folds_positive") or 0
    medw = sweep.get("median_worst_r") or 0.0
    canon = sweep.get("canonical_folds_positive")
    if canon is None:
        canon = per[0].get("folds_positive") or 0
    if sweep.get("robust"):
        return ("keeps at least %d of %d stretches positive in every one of %d cut "
                "positions (worst cut %d, canonical %d), typical cut's worst stretch "
                "%+.3fR/trade" % (minf, n, len(per), minf, canon, medw))
    if minf < max(1, int(math.ceil(n * SWEEP_FOLD_FLOOR))):
        return ("the count is a property of the cut, not the edge: it falls to %d of %d "
                "stretches in the worst of %d cut positions (floor %d), typical cut's "
                "worst stretch %+.3fR/trade"
                % (minf, n, len(per), max(1, int(math.ceil(n * SWEEP_FOLD_FLOOR))), medw))
    if medw <= ROBUST_MEDIAN_WORST_R:
        return ("the typical cut still loses money in a stretch: median worst stretch "
                "%+.3fR/trade over %d cut positions (needs above zero)" % (medw, len(per)))
    return ("the count slips by more than %d of %d stretches from the canonical cut (%d -> %d), "
            "so the 6/6 is the partition rather than the edge"
            % (int(math.floor(n * SWEEP_MAX_SLIP_SHARE)), n, canon, minf))



# ---------------------------------------------------- how much rests on luck
# A fold is "positive" when its average trade paid after costs. A fold of 20
# trades can clear that bar with ONE unusually good trade in it — and the gate
# has no way to tell the two apart, so it certifies the setup on the strength of
# a handful of favourable fills. Measured 2026-12-03 on the 16 distinct BTC
# configs that were all-fold positive: take each stretch's single best trade out
# and TEN of them fall below 6/6, six of those to 4/6 or worse, and the closest
# thing to a scalp here (bb_walk on 15 minutes, 8xATR stop, 123 trades) goes from
# 6/6 to 2/6 while its per-trade result drops from 8.9 cents to 0.9 cents. The
# live rule ha_trend 120 2xATR goes 6/6 -> 4/6 and +0.57R -> +0.10R a trade.
#
# This is deliberately a *report*, not a second gate: the six-fold count is a
# statement about one partition and this is a statement about how many trades it
# rests on, and the two answer different questions. The label reads it (LUCKY),
# so a rule whose edge is six fills cannot be advertised as a region.
#
# The bar is the same two-thirds supermajority the boundary sweep already uses,
# so the two robustness questions cannot disagree about how much slack a rule
# gets. At that bar the 16 all-fold-positive BTC configs split 10 pass / 6 fail,
# and the failures are the ones whose per-trade number barely survives: the
# closest scalp-shaped rule on the board (a 15-minute band walk at an 8x stop,
# 123 trades, 6/6) falls to 2/6 and its 8.9 cents a trade becomes 0.9.
LEAVE_BEST_MIN_FOLDS = 2 / 3   # same supermajority as ROBUST_PHASE_SHARE
# Share of each stretch's trades dropped before re-grading it: a twentieth, but
# never fewer than one, so a thin stretch is asked the only question it can
# answer ("what if the single best fill had not happened"). See leave_best_out.
LEAVE_BEST_SHARE = 0.05


def leave_best_out(bars: list[dict], trade_list: list[dict] | None,
                   n_folds: int = 6, share: float = LEAVE_BEST_SHARE) -> dict:
    """Re-grade the same trades with each fold's best `share` of them removed.

    Asks the question the six-fold count cannot: does any single stretch pay
    because of a few outstanding trades, or because the rule works there? The
    removed trades are the top `share` of each fold's own results (at least one
    per non-empty fold, at most a twentieth), so a rule with four trades a year
    is not judged on the same arithmetic as one with a hundred: for the thin
    case, dropping the one best fill of five is the honest test, and for the fat
    case dropping the best twentieth asks "is this a distribution or a lottery".

    Costs nothing but a pass over the trade list — the trades are already
    measured and carry their entry times and net R — so it is stamped on every
    measurement rather than run as an occasional audit.
    """
    trade_list = trade_list or []
    if not bars or not trade_list:
        return {"folds_positive": 0, "folds_total": 0, "kept_r": None,
                "removed": 0, "trades_kept": 0, "shaky": False,
                "why": "no trades to re-grade"}
    folds = folds_by_time(bars, n_folds)
    kept = []
    removed = 0
    for lo, hi in folds:
        start_t, end_t = bars[lo]["t"], bars[hi - 1]["t"]
        ft = [t for t in trade_list if start_t <= t["entry_t"] <= end_t]
        if not ft:
            kept.append([])
            continue
        # At least one, at most a twentieth, never the whole fold: a bucket of
        # two trades minus its best is not evidence about anything.
        k = min(max(int(round(len(ft) * share)), 1), max(len(ft) - 1, 0))
        order = sorted(ft, key=lambda t: net_r(t), reverse=True)
        drop = {id(t) for t in order[:k] if net_r(t) > 0}
        removed += len(drop)
        kept.append([t for t in ft if id(t) not in drop])
    rows = []
    for k, bucket in enumerate(kept):
        nets = [net_r(t) for t in bucket]
        rows.append({"fold": k + 1, "trades": len(nets),
                     "mean_r_net": (round(sum(nets) / len(nets), 3) if nets else 0.0)})
    pos = folds_positive_count(rows)
    tot = sum(len(b) for b in kept)
    kept_r = (sum(net_r(t) for b in kept for t in b) / tot) if tot else None
    return {
        "folds_positive": pos, "folds_total": len(rows),
        "kept_r": (round(kept_r, 3) if kept_r is not None else None),
        "removed": removed, "trades_kept": tot,
        "shaky": bool(len(rows) and pos < len(rows) * LEAVE_BEST_MIN_FOLDS),
        "why": ("holds %d of %d stretches without each one's best trades"
                % (pos, len(rows))),
    }


# ------------------------------------------- is that reading better than a dart's?
# `leave_best_out` above asks a real question — "does this rule pay without its few
# best fills" — but on its own it cannot tell two very different books apart:
#
#   * a rule whose *entries* concentrate its profit into a handful of fills, which
#     the question is about; and
#   * any book of a positively skewed kind, where many small losses are paid for by
#     a few large wins. A trend follower is that by construction: it is supposed to
#     cut losers short and let winners run.
#
# Measured 2026-12-05 on BTC tape. Random-entry books with the SAME count, sides,
# holds, stop distance and toll as the rule were built and put through the identical
# cut (`leave_best_out` with each stretch's best 5% removed):
#
#   cell                      rule after the cut    200 random books after the cut
#   supertrend 1h, 3x stop    1/6, -0.275R          median 0/6, 60/200 match or beat
#   supertrend 1h, 5x stop    1/6, -0.210R          median 1/6, 69/200 match or beat
#   supertrend 15m, 5x stop   0/6, -0.277R          median 0/6, 30/60 match or beat
#
# So the reading that refused every supertrend cell is what a dart scores on this
# tape: p = 0.30, 0.35 and 0.50. It was not evidence of luck at all.
#
# The fix is the same one the timing column already got: grade the reading against
# its own control. `luck_vs_control` re-grades the rule and NULL_LUCK_REPS random
# books by the same rule, and a book is only "shaky" when the cut leaves it in the
# bottom NULL_LUCK_SHARE of books with its own shape — i.e. when removing the best
# trades hurts THIS rule materially more than it hurts a dart with the same toll.
#
# Calibrated 2026-12-05 on 250 books drawn from this builder and graded exactly as a
# rule is, on the live supertrend cell: 28 of them (11%) were refused at a 10% bar,
# and their p-values were uniform (mean 0.53, median 0.53). So the bar now fires at
# roughly the rate it claims instead of refusing a whole rule class. Two earlier
# probe numbers are NOT the calibration and were wrong for a reason worth recording:
# an early run read 12-13% by comparing darts against a control set built from rows
# that carried no fee (its controls paid no toll and so beat every real book), and a
# later run read 33% for the mirror-image mistake, handing in rows that had already
# had the toll subtracted so the rule side paid it twice. Both sides must be on one
# basis; `luck_vs_control` takes gross `r` plus a real `fee`, the same shape every
# registry row has.
NULL_LUCK_REPS = 60            # control books; 60 costs ~0.4s even on a 1,500-trade cell
NULL_LUCK_SEED = 4241          # fixed, so re-measuring a config repeats its verdict
# A book is refused as lucky only when its own best-trades-out reading is beaten by
# this share of controls. 10% = it sits in the bottom tenth of books with the same
# shape and the same toll, which is the point where "this rule's profit rests on its
# top fills" stops being a description of the rule class and starts being a fact
# about the rule. Measured on the live supertrend cells, this bar refuses none of
# them (p = 0.18, 0.20, 0.43): their readings are ordinary for a trend follower,
# which is what the old fold-count bar was punishing.
NULL_LUCK_SHARE = 0.10
# Which reading of `luck` a row carries. 2 = graded against random books of the same
# shape (`luck_vs_control`). A row stamped 1, or with no stamp, was graded by the
# fold count alone — a bar that 60-70% of random books fail, so its refusal is not
# evidence about the rule. Readers must not treat a pre-2 stamp as either a refusal
# or a pass; see `thin_record` and `crossval._luck_held`.
LUCK_VERSION = 2


def luck_vs_control(bars: list[dict], trade_list: list[dict] | None,
                    stop_atr: float, n_folds: int = 6,
                    reps: int = NULL_LUCK_REPS, seed: int = NULL_LUCK_SEED,
                    share: float = NULL_LUCK_SHARE) -> dict:
    """Re-grade the best-trades-out reading against random books of the same shape.

    Returns `leave_best_out`'s own record plus three fields, so a caller that only
    wants the plain reading keeps working unchanged:
      * ``control_kept_r``  — median control book's reading after the same cut;
      * ``p_control``       — share of control books that match or beat the rule;
      * ``beats_control``   — True when the rule is in the better ``1-share`` of
        books with its shape, i.e. the cut hurts it *less* than it hurts a dart.

    ``shaky`` is re-derived from that comparison and never from the fold count
    alone. When no control can be built (too few trades) the plain reading's
    ``shaky`` is kept, because "we could not build the control" must not become
    either a pass or a refusal.
    """
    base = leave_best_out(bars, trade_list, n_folds)
    out = dict(base)
    # Both sides must be graded on the same basis. The control books are charged the
    # toll the rule's own trades paid (`trade_cost_r`), so a trade list that carries
    # no fee or funding would build controls paying nothing and compare them against
    # a rule's net reading — a book of free trades beats every real one. Measured
    # 2026-12-05 while calibrating this: 120 of 120 synthetic no-fee books came out
    # "shaky" for exactly that reason. Missing cost data is not evidence about luck,
    # so it is reported as unmeasured rather than as a refusal.
    trades = [t for t in (trade_list or []) if t.get("bars") and t.get("dir")]
    books = random_entry_books(bars, trade_list, stop_atr, reps=reps, seed=seed)
    scored = []
    for book in books:
        graded = leave_best_out(bars, [{"entry_t": row["entry_t"],
                                        "r": row["r"] - row["cost"],
                                        "risk_usd": 1.0} for row in book], n_folds)
        if graded.get("kept_r") is not None:
            scored.append(float(graded["kept_r"]))
    # No control, no calibration: the record keeps the plain fold-count reading and
    # carries NO `bar` stamp, so every reader treats it as not-checked rather than
    # as a refusal. (Bug found while calibrating 2026-12-05: the fall-through set
    # `shaky` from `not None`, which is True, so every book whose control could not
    # be built was refused outright — missing evidence read as a refusal, the exact
    # error this file refuses everywhere else.)
    if not scored:
        out["control_kept_r"] = None
        out["p_control"] = None
        out["beats_control"] = None
        out["why"] = base.get("why")
        return out
    # Both sides price the toll through `trade_cost_r`. If the rule's own trades
    # carry no risk unit, its `kept_r` is a raw price move while the controls are
    # priced at zero — two different bases, and the free book always wins. A
    # comparison across two bases is void, so it is reported as unmeasured.
    if any(trade_cost_r(t) is None for t in trades):
        out["control_kept_r"] = None
        out["p_control"] = None
        out["beats_control"] = None
        out["why"] = "no cost data on these trades: the control cannot be priced"
        return out
    scored.sort()
    mine = base.get("kept_r")
    if mine is None:
        out["control_kept_r"] = round(scored[len(scored) // 2], 3)
        out["p_control"] = None
        out["beats_control"] = None
        out["why"] = "no trades survived the cut, so there is nothing to compare"
        return out
    better = sum(1 for v in scored if v >= float(mine))
    p = better / len(scored)
    out["control_kept_r"] = round(scored[len(scored) // 2], 3)
    out["p_control"] = round(p, 3)
    # `p` is the share of controls that MATCH OR BEAT the rule, so a HIGH p is the
    # bad news: it says most darts with this shape hold up better without their top
    # fills than the rule does. The rule has to be in the better `1 - share` of
    # books, i.e. beaten by no more than `share` of them.
    out["beats_control"] = bool(p < (1.0 - share))
    # Which reading this record is. Stamped on the row so a consumer can tell a
    # calibrated refusal from the old fold-count one; the two are not comparable.
    out["bar"] = LUCK_VERSION
    # The refusal the label reads, now measured rather than inferred: a book in the
    # bottom `share` of books with its own shape. A record with no stretches cannot
    # be graded this way, and neither can one whose control could not be priced —
    # it keeps the plain reading's `shaky`, because missing evidence is not a
    # refusal. (Bug found while calibrating 2026-12-05: `not None` is True, so an
    # unmeasurable comparison was refusing every such book outright.)
    out["shaky"] = bool((base.get("folds_total") or 0) and not out["beats_control"])
    out["why"] = ("holds %d of %d stretches without each one's best trades, which "
                  "beats %d%% of books with the same shape"
                  % (base["folds_positive"], base["folds_total"],
                     int(round(100 * (1 - p)))))
    return out


EDGE_MIN_TRADES = 30          # below this an error bar is arithmetic, not evidence
EDGE_MIN_T = 2.0              # a bar that ignores how many rules were tried
# The number of hypotheses in the shipped lab when this bar was found wanting.
EDGE_SEARCH_SEEN = 1624


def search_bar(trials: int | None, floor: float = EDGE_MIN_T) -> float:
    """The per-trade t a *winner* must clear once every rule this lab tried is counted.

    `net_edge` originally graded every row against a fixed two sigma, and that is
    the right bar for ONE pre-registered hypothesis. This lab is not that: it has
    measured 1,624 distinct configurations and ranks them against each other, so
    the best of them inherits the maximum of 1,624 noisy estimates — the same
    selection effect `metrics.deflate` already corrects for at the ship gate, in
    Sharpe units. The two bars were answering the same question and only one of
    them knew the search existed.

    Measured 2026-12-03 on the registry: 201 rows carry a bar and 4 read "edge
    clears zero" against the fixed 2.0. A one-sided 2.0 is a 2.28% tail, so 201
    tests of pure noise are expected to produce 4.6 false "real" readings — the
    four observed are, numerically, exactly the false positives a coin-flip
    search makes. A search bar of 3.39 (the expected maximum of 1,624 standard
    normals) is what those four rows would have had to beat, and none of them did.

    In t units the expected maximum of N standard normals *is* the required t: the
    deflation divides the Sharpe by sqrt(n) and the t statistic multiplies it back
    by sqrt(n), so `metrics.expected_max_sharpe(N)` is the threshold directly. One
    formula, one owner; this function does not re-derive it.

    `trials=None` returns the plain two sigma: a caller that cannot say how big
    the search was has not earned a tighter or looser claim than that.
    """
    if not trials or int(trials) <= 1:
        return float(floor)
    from . import metrics                      # lazy: metrics reads wf back at call time
    return float(max(floor, metrics.expected_max_sharpe(int(trials))))


def loss_bar() -> float:
    """The t a row must lose by before its loss is called established: plain 2 sigma.

    Deliberately NOT the search bar, and the asymmetry is the whole point.

    A search selects the *maximum*. Running 1,624 coin-flip rules and keeping the
    best one manufactures a large positive t out of nothing, so a positive reading
    has to clear the best-of-N threshold or it is the search's own reflection.
    The same search's worst result is also extreme in magnitude, so it is tempting
    to apply the bar symmetrically — but it would be wrong twice over:

    * there is no "pick the rule that loses" step. Nobody is choosing the losers
      to report, and the ranking that does choose rows is on money, not on t;
    * a losing cell here is dominated by a *deterministic* bill. Every rule pays
      0.10% round trip, so at 5-minute frequency the fee bill is tens of sigma of
      negative drift that no amount of additional testing can make go away. Held
      to a family-wise bar, 15 cells that lose 2 to 3.4 sigma over 800-3,700
      trades would be relabelled "no evidence" — which would understate what the
      lab knows, the same class of error as calling a coin-flip winner "real",
      pointed the other way.

    So: a win must survive the search it was found in, a loss only has to be
    bigger than its own scatter.
    """
    return float(EDGE_MIN_T)


def edge_summary(trades: list[dict], min_trades: int = EDGE_MIN_TRADES) -> dict | None:
    """The four numbers an error bar is made of, kept so a stored row can be re-graded.

    `net_edge` can only be computed from the TRADE list, and the registry keeps no
    trade list — so a row measured before the bar existed carries no bar and, on
    the 2026-12-03 registry, that was 1,548 of 2,031 measurable rows. The report
    then printed "not tested" beside money it was ranking against tested readings.

    Two of the four numbers are already stored in every row: the net mean per trade
    (the folds' `sum_r_net` over their trade counts) and the standard error (the
    row's own net per-trade Sharpe times sqrt(n) inverts back to it exactly). This
    function returns the same pair at MEASUREMENT time so nothing has to be
    inferred afterwards, and `edge_from_summary` does the rest.

    Returns None below `min_trades` or when every trade earned exactly the same R —
    no variance is not evidence of a tight estimate.
    """
    rows = [t for t in (trades or []) if t.get("risk_usd")]
    n = len(rows)
    if n < max(2, int(min_trades)):
        return None
    rs = [net_r(t) for t in rows]
    mean = sum(rs) / n
    var = sum((r - mean) ** 2 for r in rs) / (n - 1)
    sd = var ** 0.5
    if sd <= 0:
        return None
    return {"n": n, "mean_r": mean, "sd_r": sd, "toll_r": _per_trade_toll(rows)}


def settle_bar(mean_r: float | None, win_bar: float, loss: float | None = None) -> float:
    """The bar that would DECIDE this row, given which way its own mean points.

    The lab grades a win and a loss on different bars, deliberately (see
    `loss_bar`): a gain must survive the search that found it, because the search
    selects the maximum of thousands of noisy estimates, while a loss only has to
    be bigger than its own scatter, because the fee bill is deterministic negative
    drift rather than a selected extreme. A sample-size figure is a statement
    about *this row's* bar, so it has to use the same one the reading did.

    Measured 2026-12-03 on the registry: every one of the 1,301 rows carrying a
    negative net mean had its count computed with the winner's bar (3.43 on a
    1,898-rule search), overstating it by a median of 2.9x and up to 5.4x — and
    for the fifteen losing rows the report actually printed, it produced
    sentences like "about 184 trades, about 42 years" where the correct figure is
    63 trades. A count that does not settle the thing it names is not a
    conservative number, it is a different question.
    """
    return float(loss_bar() if loss is None else loss) if (mean_r or 0.0) < 0 \
        else float(win_bar)


def trades_to_settle(mean_r: float | None, sd_r: float | None,
                     win_bar: float, loss: float | None = None) -> int | None:
    """How many trades before this rule's own mean clears its own bar.

    `mde` scales as 1/sqrt(n), so n_needed = (bar * sd / |mean|)^2. The single
    owner of this arithmetic: `edge_from_summary` (the live path) and
    `research._rebar_edge` (the re-graded path) both call it, so the stored count
    and the sentence printed from it cannot drift apart.

    None when the mean or dispersion is missing, or the scatter is zero — a book
    with no variance has an infinitely precise estimate, not a small one.
    """
    if not mean_r or not sd_r or sd_r <= 0:
        return None
    bar = settle_bar(mean_r, win_bar, loss)
    return int(round((bar * sd_r / abs(mean_r)) ** 2))


def edge_from_summary(summary: dict | None, trials: int | None = None,
                      se_rel: float = 0.0) -> dict | None:
    """Grade a stored (n, mean, dispersion) triple — the one owner of the arithmetic.

    `net_edge` is this function applied to a trade list. A row in the registry is
    this function applied to what that row stored, which is why the two can never
    disagree about what a bar means.

    `se_rel` is how precisely the standard error itself is known, and it exists
    because a reconstructed bar's inputs are rounded: fold net sums are stored to
    3 decimals and the per-trade Sharpe to 4, so a rebuilt `se` is right to about
    1% rather than exactly. That is far too small to move a reading (measured
    2026-12-03: 0 of 1,427 reconstructed rows sit inside their own rounding band of
    a reading threshold), but it IS big enough to decide the power question the
    wrong way on a row whose smallest detectable edge lands within a percent of its
    fee bill. So `powered` is reported as None — "we did not check" — when the band
    straddles the toll, rather than claiming either answer.
    """
    if not summary:
        return None
    n = int(summary.get("n") or 0)
    mean = summary.get("mean_r")
    sd = summary.get("sd_r")
    if not n or mean is None or sd is None:
        return None
    se = sd / (n ** 0.5)
    if se <= 0:
        return None
    t_stat = mean / se
    # The bar this reading is compared against. A WIN must clear the search that
    # found it (1,600+ tried configurations manufacture a 2-sigma winner out of
    # nothing once every 44 measurements); a LOSS only has to beat its own
    # scatter, because the fee bill is deterministic negative drift rather than a
    # selected extreme. See `search_bar` / `loss_bar`.
    win_bar, loss = search_bar(trials), loss_bar()
    need = trades_to_settle(mean, sd, win_bar, loss)
    # The smallest per-trade edge this book could call with the bar that would
    # actually decide it - the search bar for a gain, the loss bar for a decline.
    # Using the winner's bar for a losing row would overstate what it could see
    # and, worse, excuse it as untestable when it was tested and lost.
    dec_bar = settle_bar(mean, win_bar, loss)
    tol = summary.get("toll_r")
    mde = dec_bar * se
    # Reconstructed bars only: when the band the rounding could have moved `se`
    # by straddles the toll, the power question is undecided — say so rather than
    # deciding it on the fourth decimal place of a stored Sharpe.
    if tol and tol > 0 and se_rel > 0:
        powered = (None if mde * (1 - se_rel) <= tol <= mde * (1 + se_rel)
                   else bool(mde <= tol))
    else:
        powered = (None if not tol or tol <= 0 else bool(mde <= tol))
    return {
        "n": n, "mean_r": round(mean, 4), "sd_r": round(sd, 3),
        "se_r": round(se, 5), "t": round(t_stat, 2),
        "lo95_r": round(mean - 1.96 * se, 4), "hi95_r": round(mean + 1.96 * se, 4),
        "trades_to_show": (int(round(need)) if need is not None else None),
        "bar": round(win_bar, 2),
        "loss_bar": round(loss, 2),
        "trials": (int(trials) if trials else None),
        # The smallest edge this sample could call real, and the bill it has to
        # beat. `powered` is None (not False) when no toll could be measured, so
        # "we did not check" never reads as "the test was too weak".
        "mde_r": round(mde, 4),
        "toll_r": (round(tol, 4) if tol is not None else None),
        # A toll of zero is not a toll that was seen: it means the book carried no
        # fee (a synthetic arm) or the fee could not be priced. Grading it would
        # answer a degenerate question, so it stays unmeasured like a missing one.
        "powered": powered,
        "trades_for_toll": (_trades_for(mde, tol, n) if tol and tol > 0 else None),
        "reading": ("edge clears zero" if t_stat >= win_bar else
                    "measurably loses" if t_stat <= -loss else
                    "indistinguishable from zero"),
    }


def net_edge(trades: list[dict], min_trades: int = EDGE_MIN_TRADES,
             trials: int | None = None) -> dict | None:
    """Is this rule's per-trade edge distinguishable from zero at this sample size?

    Every statistic this lab prints is a *point estimate* — `avg_r`, `net_r`, the
    per-trade money in the report — and none of them carried an error bar, while
    the two tests that decide whether a rule ships (the random-entry control and
    the deflated-Sharpe correction) both already grade at two sigma. So a cell
    could read "+0.027R a trade" and be read as an edge when 2 sigma on the same
    trades spans zero, and a reader had no way to tell which case they were
    looking at.

    Computed from the TRADE list, not from the six fold means, and the difference
    is not cosmetic. Each fold mean averages hundreds of trades, so the spread of
    six means is the spread of the *buckets*, not of the trades: measured on this
    registry it understates the real standard error by 6x on `ha_trend 2h`
    (0.043 vs 0.257) and 25x on `bb_walk 15m` (0.0013 vs 0.033). Hence
    `edge_summary` stores the pair at measurement time, and `edge_from_summary`
    re-grades a stored row from it — this function is the two of them in sequence,
    so there is one spelling of the arithmetic and not three.

    `trades_to_show` is the actionable half: how many trades the same rule would
    need before its own mean cleared the bar, i.e. how long the owner would have
    to run it to learn anything. It is reported even when the current cell is too
    thin for a verdict, because "this needs 4,000 trades and it fires 7 times a
    day" is a reason not to trust the cell.

    Returns None below `min_trades` trades or when every trade earned exactly the
    same R (no variance is not evidence of a tight estimate).
    """
    return edge_from_summary(edge_summary(trades, min_trades=min_trades), trials)



def _per_trade_toll(rows: list[dict]) -> float | None:
    """The average fee+funding bill of these trades, as a fraction of their risk.

    Deliberately the SAME unit as `net_r`: both are charged against the trade's
    own risk, so "the test could see 0.42R" and "the toll is 0.03R" compare like
    with like. None when the trades carry no risk unit — a book priced in
    dollars cannot be compared with an edge in R, and inventing a zero would make
    every such row look like it had ample power.
    """
    costs = [trade_cost_r(t) for t in rows]
    got = [c for c in costs if c is not None]
    if not got or len(got) < len(costs) * 0.9:
        return None
    return sum(got) / len(got)


def _trades_for(mde: float, toll: float, n: int) -> int | None:
    """How many trades the same rule needs before the bar shrinks to the toll.

    `mde` scales as 1/sqrt(n), so to bring it down to `toll`:
    n_needed = n * (mde / toll)^2. The report prints this beside a rule that was
    measured too thinly to see its own fee bill, because "this needs 40,000
    trades and it fires twice a day" is the operative fact, not its six-stretch
    fold count.
    """
    if not toll or toll <= 0 or not mde or mde <= toll:
        return None
    return int(round(n * (mde / toll) ** 2))


def grade(bars: list[dict], trade_list: list[dict], n_folds: int = 6,
          phases: int = PHASES) -> dict:
    """Grade one trade list into a fold record that every consumer can read.

    The same trades are cut two ways and both answers are reported in *one* unit
    (per-trade R). Before this existed, `research.run_one` re-partitioned under
    shifted boundaries while `review.build_family` took the canonical cut's
    `sum_r`, so `live_config.json` and the registry disagreed about the very same
    rule: ha_trend 120 read worst fold 3.25 in the config and 0.08 in the
    registry — 40x, and in different units, on identical trades. A number that
    two artefacts dispute is not evidence, so the arithmetic lives here once.

    Returns the canonical record, the boundary sweep, and the *reported* pair
    (conservative: the flattering partition never wins):
      * folds_positive  — the canonical count, capped by the worst phase when the
        sweep does not hold;
      * worst_fold_r    — min(canonical, median phase) as a per-trade R.
    """
    folds = folds_by_time(bars, n_folds) if bars else []
    fr = _fold_stats(bars, {"trade_list": trade_list or []}, folds) if folds else []
    canonical_positive = folds_positive_count(fr)
    canonical_money = folds_positive_money_count(fr)
    canonical_worst = fold_worst_r(fr) or 0.0
    sweep = fold_sweep(bars, trade_list or [], len(fr) or n_folds, phases)
    robust = bool(sweep.get("robust"))
    reported_positive = (canonical_positive if robust or not sweep.get("phase_count")
                         else min(canonical_positive, sweep["min_folds_positive"]))
    # The money count, capped the same way: if the reported R count is limited by
    # the worst phase, the dollar count may not claim more stretches than that
    # phase's own dollar record supports. The two are separate quantities but
    # they answer one question about one partition, so the discipline must match.
    money_caps = [p["folds_positive_money"] for p in (sweep.get("phases") or [])
                  if isinstance(p.get("folds_positive_money"), int)]
    reported_money = (canonical_money if canonical_money is None else
                      (min([canonical_money] + money_caps) if money_caps
                       else canonical_money))
    median_worst = sweep.get("median_worst_r")
    reported_worst = (min(canonical_worst, median_worst)
                      if isinstance(median_worst, (int, float)) else canonical_worst)
    return {"folds": fr, "folds_total": len(fr),
            "folds_positive": reported_positive,
            "folds_positive_canonical": canonical_positive,
            # The same six stretches counted in money instead of per-risk. Sits
            # beside the R count because a report prints "made $1.22 a trade" and
            # "won money in N of the 6 stretches" in one sentence, and until this
            # existed the two were different questions that could disagree in sign.
            "folds_positive_money": reported_money,
            "worst_fold_r": round(reported_worst, 3),
            "worst_fold_r_canonical": round(canonical_worst, 3),
            # Which question `folds_positive` answers, in one place. Every report
            # that shows a stretch count reads this rather than assuming.
            "fold_unit": "per-trade R, net of both legs",
            "fold_unit_money": "per-trade dollars, net of fees, funding and spread",
            # Whether the per-trade edge this whole record summarises is
            # distinguishable from zero. Every fold statistic above is a point
            # estimate; this is the only one that says how much of it is sample.
            "net_edge": net_edge(trade_list or []),
            # The four numbers the bar is made of, kept beside it so a reader that
            # does not hold the trade list can re-grade the row against a search
            # that has grown since. `net_edge` alone is a verdict; this is the
            # arithmetic behind it, and it costs eight bytes.
            "edge_summary": edge_summary(trade_list or []),
            "boundary": sweep}


# ------------------------------------------------------------------ walk-forward
# The six folds answer "would this rule have worked, split in six?". They do not
# answer "would *choosing* this rule have worked?", because the choice was made by
# looking at all six folds at once. Measured here: `ha_trend n=3 stop 2xATR` is
# the top of every cell in the registry, and a walk-forward that only sees the
# data before each cut still picks it — but its out-of-sample expectancy decays
# from +3.36R on the first slice to +0.01R on the last, i.e. the +0.66R headline
# is mostly the earliest regime, not something the choice could have known.
#
# So the sequence is simulated: for each cut, pick the config with the best
# realised R using only trades that *closed* before the cut (minus a purge gap),
# then score that config's trades inside the next slice. Nothing from the test
# window enters the choice, and the purge gap is there because a trade's R is not
# known until it exits: a position open at the cut would leak its own outcome.
WF_PURGE_BARS = 14           # bars dropped between train and test (leak gap)
WF_MIN_TRAIN_TRADES = 20     # below this, a slice cannot choose anything
WF_CUT_FRACTIONS = (0.4, 0.55, 0.7, 0.85)   # progressive: each slice gets a longer past
# How much of its own out-of-sample edge a rule must still be earning on the newest
# slice. Measured on this registry: `ha_trend 120 n=3` averages +0.84R across the
# forward walk but its latest slice earns +0.008R — 1% of it. Requiring merely
# "positive" on the last slice would wave that through, and half of the edge gone is
# the natural line between "cooled off" and "was a fit".
WF_MIN_RETAINED = 0.5


def walk_forward(bars: list[dict], candidates: dict, n_folds: int = 6,
                 cuts: tuple[float, ...] = WF_CUT_FRACTIONS,
                 purge_bars: int = WF_PURGE_BARS,
                 min_train_trades: int = WF_MIN_TRAIN_TRADES) -> dict:
    """Choose on the past, score on the future — with a purge gap in between.

    `candidates` maps a label to ``(trade_list, extra)``: the trades that config
    produced over the *whole* series (simulated once, index-based) plus anything
    the caller wants carried through. Using one simulation per config and slicing
    it by bar index is what keeps this cheap enough to run on every measurement.

    Returns the per-slice record plus an aggregate. The aggregate is the number a
    gate should read: it is out-of-sample by construction, and it is the only
    number here that reflects having to *choose* the rule rather than being told
    which one to grade.
    Costs are charged before the grade: `train` and `test` are read through
    `net_r`, so the walk-forward picks and scores on the same after-cost R the
    folds are graded in. Reading gross `r` here let a config win a slice on an
    edge the venue had already taken.
    """
    bars = bars or []
    n = len(bars)
    picked: list[dict] = []
    if n < 2 or not candidates:
        return {"slices": [], "slice_count": 0, "trades": 0, "sum_r": 0.0,
                "avg_r": None, "win_rate": None, "positive_slices": 0,
                "oos_r": None, "why": "no bars or no candidate configs"}

    edges = []
    for f in cuts:
        idx = min(max(int(round(n * float(f))), 2), n - 1)
        edges.append(idx)
    tested = set()
    all_r: list[float] = []
    for k, cut in enumerate(edges):
        hi = edges[k + 1] if k + 1 < len(edges) else n
        stop = max(2, cut - max(int(purge_bars), 0))
        scored = []
        for label, payload in candidates.items():
            trades, extra = payload if isinstance(payload, tuple) else (payload, {})
            train = [net_r(t) for t in trades if int(t.get("exit_i", 0)) < stop]
            if len(train) < int(min_train_trades):
                continue
            scored.append((sum(train) / len(train), label, len(train), extra))
        if not scored:
            continue
        scored.sort(key=lambda row: row[0], reverse=True)
        best_r, label, n_train, extra = scored[0]
        test = [net_r(t) for t in candidates[label][0] if cut <= int(t.get("entry_i", 0)) < hi]
        row = {"slice": k + 1, "cut_bar": cut,
               "train_from": bars[0]["t"], "train_to": bars[min(stop, n - 1)]["t"],
               "test_from": bars[cut]["t"], "test_to": bars[min(hi, n) - 1]["t"],
               "chosen": label, "train_trades": n_train,
               "train_avg_r": round(best_r, 3),
               "trades": len(test),
               "avg_r": round(sum(test) / len(test), 3) if test else None,
               "sum_r": round(sum(test), 2) if test else 0.0,
               "win_rate": (round(100 * sum(1 for r in test if r > 0) / len(test), 1)
                            if test else None),
               "chosen_extra": extra}
        pitch = sorted({str(s[1]) for s in scored})
        row["distinct_chosen"] = pitch
        picked.append(row)
        tested.add(label)
        all_r.extend(test)

    if not picked:
        return {"slices": [], "slice_count": 0, "trades": 0, "sum_r": 0.0,
                "avg_r": None, "win_rate": None, "positive_slices": 0, "oos_r": None,
                "why": "no slice had a config with %d closed trades before its cut"
                       % int(min_train_trades)}
    good = sum(1 for s in picked if (s["avg_r"] or 0) > 0)
    scored_rows = [s for s in picked if s["avg_r"] is not None]
    last = scored_rows[-1]["avg_r"] if scored_rows else None
    first = scored_rows[0]["avg_r"] if scored_rows else None
    return {
        "slices": picked, "slice_count": len(picked),
        "trades": len(all_r),
        "sum_r": round(sum(all_r), 2),
        "avg_r": round(sum(all_r) / len(all_r), 3) if all_r else None,
        "win_rate": (round(100 * sum(1 for r in all_r if r > 0) / len(all_r), 1)
                     if all_r else None),
        "positive_slices": good,
        "oos_r": round(sum(all_r) / len(all_r), 3) if all_r else None,
        # Recency, because a decayed edge and a young edge look identical in the
        # aggregate. Here `ha_trend 3xATR` earns +3.36R on the first slice and
        # +0.01R on the last: the +0.49R headline is mostly the oldest regime, and
        # an averaged out-of-sample number hides that entirely.
        "first_slice_r": first,
        "last_slice_r": last,
        "last_slice_trades": (scored_rows[-1]["trades"] if scored_rows else 0),
        "decay": (round(last / first, 3) if first not in (None, 0) and last is not None
                  else None),
        # Share of its own average edge the rule still earns on the newest slice. This
        # is the number the gate reads: a rule at 1% is not "cooling", it is over.
        "retained": (round(last / (sum(all_r) / len(all_r)), 3)
                     if all_r and last is not None and sum(all_r) else None),
        # When the walk-forward keeps re-picking one config from the earliest
        # slice on, the choice is stable — which is the good outcome. A run of
        # different winners says the "best" config is a property of the slice.
        "stable_choice": len({s["chosen"] for s in picked}) == 1,
        "chosen": [s["chosen"] for s in picked],
        "purge_bars": int(purge_bars),
        "why": ("out-of-sample %+.3fR over %d trades in %d/%d slices; latest slice "
                "%+.3fR over %d trades" % (sum(all_r) / len(all_r), len(all_r), good,
                                           len(picked), last or 0.0,
                                           scored_rows[-1]["trades"] if scored_rows else 0)
                if all_r else "the walk-forward sliced nothing it could score"),
    }


# ----------------------------------------------------- parameter stability
# Six folds answer "did this rule pay?" and the boundary sweep answers "was the
# 6/6 a property of the cut?". Neither answers "is this rule a *place* or a
# *point*?" — and on this tape the chosen configs are mostly points. Measured
# 2026-12-01 on BTC 120m: `ha_trend n=3 stop 2xATR` earns +0.570R/trade and pays
# in 6/6 folds, but one step away n=2 earns +0.094R (16% of it) and n=5 loses
# -0.359R. `bb_walk 120 k=2.5` reads 5/6 at +0.134R while k=2.0 reads 3/6 at
# +0.056R. A parameter that only works at the value the search picked is the
# search, not the market. Of 22 all-fold-positive configs swept here, 12 also
# survive the boundary sweep and only 3 of those are plateaus.
#
# The probe is deliberately cheap-minded: one move on one axis at a time (so a
# bad reading has one cause), only on rows that already survived the folds (the
# same condition that pays for the walk-forward), and every neighbour is scored
# in the unit the fold grade uses — per-trade R after both cost legs.
PARAM_AXES = {
    # Every list here must contain every value `loop.PARAM_GRID` proposes for that
    # family, not just a sample around the family default. Measured 2026-12-03:
    # ha_trend declared n=[2..6] while the queue searched n=1,8,10,13,21, so 270
    # of 1,131 distinct measured configs sat off their own declared grid and
    # `neighbours` skipped the axis as "not in the declared grid". The probe then
    # walked the stop alone and `surface` reported `plateau: True` from it — a
    # robustness certificate issued without moving a single knob of the rule it
    # was certifying. Decisive case: the live rule (ha_trend 120 n=3) asked with
    # its n axis withheld reads plateau=True, retention 0.867 (worst neighbour the
    # 4xATR stop); with n walkable the same config is plateau=False, retention
    # 0.249, because n=2 keeps only a quarter of the edge. The values below are
    # the queue's own, merged with the previous lists so a stored config does not
    # change meaning; a single grid step still costs two simulations per axis.
    "ha_trend": {"n": [1, 2, 3, 4, 5, 6, 8, 10, 13, 21]},
    "sma_cross": {"fast": [1, 2, 3, 5, 8, 9, 13, 21, 34, 55, 89, 144],
                  "slow": [2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233]},
    "ao_cross": {"fast": [1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144],
                 "slow": [2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233]},
    "bb_walk": {"n": [10, 15, 20, 25, 30, 40], "k": [1.5, 2.0, 2.5, 3.0],
                "confirm": [1, 2, 3, 4, 5]},
    "rsi_reversion": {"n": [7, 14, 21], "low": [10, 20, 25, 30, 35],
                      "high": [65, 70, 75, 80, 90]},
    "psar": {"af0": [0.01, 0.02, 0.03], "step": [0.01, 0.02, 0.04],
             "afmax": [0.1, 0.2, 0.3]},
    # The two lead families arrived with an exemption instead of axes, so the
    # surface could only walk their stop. Measured 2026-12-02 on BTC 5m: that
    # half-probe read 2 neighbours where the rule has 5 (vwap_reclaim) and 4
    # (range_fade), so a `dev`/`n` spike would have been scored on the stop axis
    # alone. The values are the ones `loop.PARAM_GRID` already searches, plus the
    # family default, so the neighbourhood stays the space the queue proposes
    # from rather than a range invented for the check.
    "vwap_reclaim": {"dev": [0.5, 1.0, 1.5, 2.0, 2.5], "max_bars": [6, 12, 24, 48]},
    "range_fade": {"n": [10, 20, 40, 80], "retest_bars": [1, 3, 6],
                   "confirm": [False, True]},
    # swing_structure arrived the same way and was given an exemption instead of
    # axes, so its surface probed the stop alone. Measured 2026-12-02 on BTC 4h
    # for n=5 / 24-bar time stop / HH-HL filter on: the stop-only probe returned
    # 2 neighbours and called the config a *plateau* at 98% retention. Adding the
    # family's own three knobs gives 7 neighbours and the opposite verdict —
    # support 1.0 but retention 0.19, because dropping the HH/HL filter (the one
    # distinguishing part of the lead) falls from +0.173R/trade to +0.033R. The
    # exemption was not a missing detail; it was the difference between passing
    # and being refused. Values are the ones `loop.PARAM_GRID` already searches.
    # The two knobs the PASSING cell of this family is actually made of were the
    # two it could not walk. Measured 2026-12-06 on BTC 2h over 2,000 days at a
    # 2xATR stop, the row `n=5 / max_bars=0 / exit_n=20` (the only cell in this
    # family that clears the owner's bar, $6.93 a trade and 6 of 6 stretches)
    # came back `plateau: true, support 1.0, retention 0.82` from a probe that
    # stepped ONLY n, structure and the stop. Adding the two knobs the cell is
    # built from gives the opposite verdict: `plateau: false, support 0.833,
    # retention -0.065`, because a 6-bar time stop makes -$0.03 a trade and a
    # 10-bar exit lens makes $0.21 against the centre's $0.46. The certificate
    # was describing a rule the config is not.
    #
    #   * `exit_n` was absent entirely, so the second scale — the whole idea of
    #     the rule — was never stepped. Its values are the widths already
    #     measured and stored in the registry (0/10/20/30/40/60), not a range
    #     invented for the check.
    #   * `max_bars=0` ("no time stop") is the value the passing cell uses and
    #     the grid only held 6/12/24/48, so the probe reported the axis as
    #     skipped rather than stepping it. 0 is now on the axis: it is the one
    #     value at which the time stop cannot bind, which is exactly the case
    #     the two-scale rule needs and exactly the case that was unscored.
    "swing_structure": {"n": [2, 3, 5, 8], "max_bars": [0, 6, 12, 24, 48],
                        "structure": [False, True],
                        "exit_n": [0, 10, 20, 30, 40, 60]},
    # vol_shelves is the third family to arrive with an exemption instead of axes,
    # and the exclusion was costliest here: measured 2026-12-02 on BTC 5m, the
    # family loses about $0.88 a trade net while gross is flat-to-slightly
    # positive, so the entire question is the exit/target knob — and a stop-only
    # probe cannot score the exit at all. Values are the ones `loop.PARAM_GRID`
    # already searches plus the family default; nothing is invented for the check.
    "vol_shelves": {"look": [288, 576], "min_touches": [4, 8, 12],
                    "max_bars": [6, 12], "target_atr": [0.0, 1.0]},
    # vol_squeeze is the fourth family to arrive with an exemption instead of
    # axes, and here the missing knobs *are* the idea: `q` is the compression
    # gate and `q=0` is the control arm the family exists to be measured
    # against. Measured 2026-12-02 on BTC: the stop-only probe returns 2
    # neighbours where the grid proposes 5 (n/q/max_bars), so "does the gate
    # still pay one step away, or only at the one `q` the search landed on?" —
    # the family's central question — was unscorable by construction. A
    # stop-only probe can only say whether a *different stop* rescues it.
    #
    # The values are the ones `loop.PARAM_GRID` already searches, plus the
    # family default, so the neighbourhood stays the space the queue proposes
    # from. `look` (the percentile window) and `min_hold` are deliberately NOT
    # declared: the queue never varies them, and probing a point no queued cell
    # can ever occupy would say nothing about the choice the queue made.
    "vol_squeeze": {"n": [20, 55], "q": [0.0, 0.25, 0.5], "max_bars": [12, 24]},
    # dual_thrust arrived 2026-12-10 with its grid in `loop.PARAM_GRID` and is
    # declared here in the same pass, so the surface can walk the two knobs the
    # claim names instead of the stop alone. `k` is the multiple of the mixed range
    # that has to be cleared and `look_days` the window that prices it; `carry` is
    # the family's own control (hold through the level reset), so a neighbour there
    # asks whether the day-end exit — not the position — is where the money is.
    # Values are exactly what the queue proposes, plus the default.
    "dual_thrust": {"look_days": [2, 4, 8], "k": [0.3, 0.5, 0.8],
                    "carry": [False, True]},
    # CP1's two-bar undercut arrived 2026-12-10. Its own knobs are the direction and
    # the hold: `reverse` is the rule's shipped default versus the reclaim taken with
    # the signal, and `max_bars` is the time exit the script does not have. Walking
    # the stop alone would report a surface for a rule whose two real choices were
    # never moved.
    "undercut_reclaim": {"reverse": [True, False], "max_bars": [0, 6, 24]},
    # `liquidity_sweep` and `grid_fade` are NOT declared here yet, and the reason
    # is structural rather than a judgement on the families. Declaring them makes
    # `families.NO_PARAM_AXES` false text, and the suite rightly refuses to let an
    # exemption shadow a walkable grid — but that row lives in families.py, which
    # the validation area may not touch. So the two queued orders asking this area
    # to "declare the axes, then delete the families-side exemption" could never be
    # completed here: the second clause is another area's file. Filed as
    # surface_grid_cross_area_coupling. Measured 2026-12-03 anyway, by holding the
    # grid in memory: `liquidity_sweep` gains 4 scored neighbours (6 vs 2) and
    # `grid_fade` gains 3 (5 vs 2), and neither verdict flips — every neighbour
    # loses money on 5m and 15m under both probes, so the families are refused
    # either way and nothing in the record is wrong for the want of this grid.
}

# Every stop distance the QUEUE proposes must be walkable here, for the same
# reason `PARAM_AXES` had to contain every value `loop.PARAM_GRID` proposes.
# Measured 2026-12-03: `loop.STOP_GRID` searches 2-5 and `loop.WIDE_STOPS` adds
# 5 and 8, but this table stopped at 5 — so a config measured at 8xATR, which is
# where the only non-negative scalp cells on the board sit, got NO stop neighbour
# at all. `neighbours` silently drops a current value that is not in the list, so
# 1,099 of the 3,202 stored rows had a neighbourhood of literally nothing, and the
# 206 of those in a family without a declared param grid (trail_ride, fib_retrace,
# sweep_grade, liquidity_sweep, rsi_confirm, grid_fade, order_block, choch_sweep,
# gmma, session_map) were ungradeable by construction: the surface reported
# "the config has no declared neighbourhood to probe" for a row that had just been
# graded on its folds. 8 is the only value the queue proposes and this grid lacked;
# the 1.5/4.0 stops in the registry came from hand probes, not the queue, and are
# deliberately not added — a step here costs one simulation per neighbour.
STOP_AXES = (1.0, 2.0, 3.0, 4.0, 5.0, 8.0)
# A neighbour is only evidence if it traded enough to have an expectancy at all.
# Same bar as the fold gate's own thinness rule, so "too few trades" is never
# read here as "negative".
SURFACE_MIN_TRADES = 40
# Plateau, not spike. Measured: the three ha_trend 120 stops retain 0.13-0.17 of
# the centre's edge at their worst neighbour and bb_walk/sma_cross retain
# 0.38-0.42 — so a half is well clear of every headline config here, while still
# refusing a rule that only survives on the exact step the search landed on.
SURFACE_MIN_SUPPORT = 0.75     # share of scorable neighbours that pay per trade
SURFACE_MIN_RETENTION = 0.5    # worst neighbour / centre, in per-trade net R

# Which neighbour is a family's own DELIBERATE counterfactual rather than a
# neighbouring setting.
#
# A "one knob move" plateau check asks whether the edge survives a change to the
# rule. Some cells in a family's grid are not a change to the rule: they are the
# rule with its one idea deleted, built so the idea can be charged for. Counting
# them as neighbours asks a different and unanswerable question — "does the rule
# still work when it is not the rule" — and by construction the answer is the
# family's whole reason for existing, so the check refuses it.
#
# Measured 2026-12-08 on supertrend 15m, maker entry / taker exit, 5xATR stop,
# BTC over 2,000 days (the row the owner's report leads with): 6 of 8 scorable
# neighbours pay. The two that lose are `arm=band` (-0.149R, the same ATR bands
# with the one-sided ratchet deleted on purpose) and `max_bars=16` (-0.034R, a
# 4-hour clock on a rule whose profit is a multi-day trend). The surface named
# `arm=band` as "the worst neighbour", reported retention -164%, and called a
# wide paying region a point: every real setting — band width 5 (+0.007R) and 7
# (+0.037R), ATR length 7 (+0.059R) and 14 (+0.069R), stop 4xATR (+0.090R, 6/6
# stretches) and 8xATR (+0.072R, 6/6) — pays. Excluding the control gives
# support 6/7 and retention 0.40, i.e. the honest reading of the same numbers.
#
# Only a cell the family's own docstring calls its control belongs here, and the
# value must be a setting the queue actually proposes (a test pins both), so this
# table cannot become a list of "settings I do not like". A control cell is still
# measured and still reported (`control_points`) — it is the comparison the
# family was built on — it is simply not a neighbour.
CONTROL_ARMS: dict[str, list[tuple[str, object]]] = {
    # "``arm=\"band\"`` — the identical bands, the identical flip test and the
    # identical exits, with the ratchet deleted. This is the control the lead
    # cannot answer without" (fam_supertrend).
    "supertrend": [("arm", "band")],
    # "``off`` — the control, and the arm every verdict rests on" (fam_sweep_grade).
    "sweep_grade": [("arm", "off")],
    # "``q=0`` disables the gate and is the control arm" (fam_vol_squeeze).
    "vol_squeeze": [("q", 0.0)],
    # "``target_atr=0`` is the control arm: the same entries, exited only when
    # price returns to the anchor" (fam_grid_fade).
    "grid_fade": [("target_atr", 0.0)],
    # "``exit_n=0`` is the control and every stored row" (fam_swing_structure).
    "swing_structure": [("exit_n", 0)],
    # "at 0 the gate is off and the family is the plain sweep fade — which is the
    # control arm the gate is judged against" (fam_liquidity_sweep).
    "liquidity_sweep": [("vol_mult", 0.0)],
    # "``mult=0`` is the control the family cannot do without" (fam_rel_volume).
    "rel_volume": [("mult", 0)],
    # "``slope=False`` is the control the whole family exists to have" (fam_holdout_channel).
    "holdout_channel": [("slope", False)],
    # "`body=0` is the control arm" (fam_sr_break).
    "sr_break": [("body", 0)],
    # "``pair`` — the control, and the reason this family can answer anything" (fam_gmma).
    "gmma": [("arm", "pair")],
    # "``arm=\"flip\"`` is the control and reproduces the supertrend rule bar for
    # bar" (fam_trend_zones).
    "trend_zones": [("arm", "flip")],
    # "``arm=\"fade\"`` — the mirror..." / the price-only control (fam_volume_flow).
    "volume_flow": [("arm", "price")],
    # "``arm=\"flat\"`` its control" and "``gate=\"off\"`` is the identical rule
    # without a permission" / "``gate=\"far\"`` is its mirror" (fam_cloud_break).
    "cloud_break": [("arm", "flat"), ("gate", "off"), ("gate", "far")],
    # "``deg=1`` is the control..." and "``pick=False`` is the control"
    # (fam_poly_trend).
    "poly_trend": [("deg", 1), ("pick", False)],
    # "``min_squeeze=0`` is the ungated control" (fam_squeezebox).
    "squeezebox": [("min_squeeze", 0)],
    # "``arm=\"displacement\"`` (the control)" and "`min_atr=0` is the ungated
    # control" (fam_fvg).
    "fvg": [("arm", "displacement"), ("min_atr", 0)],
    # "arm=\"solo\" — every break of a confirmed swing, no witness required. This
    # is ... the identical break without it is the control" (fam_confluence_break).
    "confluence_break": [("arm", "solo")],
    # "``random_d=<seed>`` — ... the D point is drawn from a fixed seed"
    # (fam_harmonic). 167 is the seeded arm the queue measures.
    "harmonic": [("random_d", 167)],
    # "``retest=False`` (the control)" (fam_order_block).
    "order_block": [("retest", False)],
    # "``arm=\"touch\"`` — the identical zones and exits ... This is the control"
    # (fam_swing_zone).
    "swing_zone": [("arm", "touch")],
    # "``arm=\"break`` — enter on the breakout close itself. This is every channel
    # rule this file already has" (fam_ribbon_retest).
    "ribbon_retest": [("arm", "break")],
    # "``arm=\"break`` — the **mirror** ... It is the control the model cannot be
    # without" (fam_crt).
    "crt": [("arm", "break")],
    # "``arm=\"breakdown`` (the control)" (fam_wyckoff_break).
    "wyckoff_break": [("arm", "breakdown")],
    # "``arm=\"escape`` — the control" (fam_ema_channel).
    "ema_channel": [("arm", "escape")],
    # "``off`` is the identical channel and the identical ratchet with no
    # slower-frame permission (the control every filter here is graded against)"
    # and "``trend`` is its mirror" (fam_regime_break).
    "regime_break": [("gate", "off"), ("gate", "trend")],
    # "``arm=\"cloud\"`` is the lead and ``arm=\"flat\"`` its control" and
    # "``gate=\"off\"`` is the identical rule without a permission" / "``gate=\"far``
    # is its mirror" (fam_cloud_break).
    "cloud_break": [("arm", "flat"), ("gate", "off"), ("gate", "far")],
    # "``mean`` is a plain average over the filter's own steady-state memory"
    # — the arm the weighting is charged against (fam_drift_trend).
    "drift_trend": [("arm", "mean")],
    # "``random`` — same barriers, same session boundaries, but the entry bar
    # inside the session and its direction are both drawn from a fixed seed"
    # and "``barrier`` ... ``atr`` takes a fixed 1-ATR stop and 3.5-ATR target"
    # (fam_session_map).
    "session_map": [("arm", "random"), ("barrier", "atr")],
    # "`random_depth` draws the line from a seeded value between 10% and 90% of
    # the same swing, so the control differs in one thing: which line was
    # chosen" (fam_fib_retrace).
    "fib_retrace": [("random_depth", True)],
}


def control_arms_for(family: str) -> list[list]:
    """The family's declared counterfactual arms, in a JSON-safe shape.

    One owner for the shape, because it is stamped into the cache row and read
    back by `crossval._grid_stale`: a tuple on one side and a list on the other
    would read as a changed table and retire sound rows.
    """
    return [[ax, val] for ax, val in CONTROL_ARMS.get(family, ())]


def is_control_cell(family: str, axis: str | None, value) -> bool:
    """Is this neighbour the family's own counterfactual rather than a setting?

    Only what the family's docstring declares as its control is listed, and the
    match is exact on both the axis and the value, so a cell can never be
    excused by resemblance. `axis` is None for a probe point that carries no
    label, which is never a control.
    """
    if not axis:
        return False
    for ax, val in CONTROL_ARMS.get(family, ()):
        if ax != axis:
            continue
        if isinstance(val, bool) or isinstance(value, bool):
            if val is value:
                return True
            continue
        if isinstance(val, (int, float)) and isinstance(value, (int, float)):
            if float(val) == float(value):
                return True
            continue
        if val == value:
            return True
    return False



def _is_metric(vals: list) -> bool:
    """Are these axis values ordered numbers, so that "one step" has a meaning?

    A list of numbers is a metric (band widths, ATR lengths, wait bars). A list of
    labels is not: there is no "next" arm, so an index is arbitrary. A list mixing
    the two is treated as a metric only if every member is a number, because that
    is the only case where one index step is one setting step.
    """
    return bool(vals) and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                              for v in vals)


def _bracketing(vals: list, cur) -> list | None:
    """The declared settings immediately either side of an off-grid number.

    `neighbours` steps an axis by list index. A value the search landed on that is
    not one of the declared steps — a band width of 5.5 when the grid declares
    2,3,4,5,6,7,8 — used to be skipped outright, so the row reported "not
    measured" and could not be certified, even though 5.0 and 6.0 were both
    measured minutes earlier.

    Returns the nearest declared value strictly below and strictly above `cur`, in
    grid order, or None when the value has no such pair (it is outside the grid's
    range, or the axis is not numeric). A caller reading None reports a skip, so a
    value the grid never covers can never be silently probed.

    Deliberately does NOT pick a single "nearest" value: a point between two steps
    is one step from both, and clamping to the closer one would call a half-letter
    move a whole one.
    """
    if not _is_metric(vals):
        return None
    try:
        x = float(cur)
    except (TypeError, ValueError):
        return None
    below = [v for v in sorted(vals) if v < x]
    above = [v for v in sorted(vals) if v > x]
    if not below or not above:
        return None                    # outside the declared range: no neighbour
    return [below[-1], above[0]]


def _ordered(vals: list) -> list:
    """Axis values in a canonical order, so a neighbour is the ADJACENT setting.

    `neighbours` steps an axis by list index, which is only a "one click away"
    move if the list is ordered. Two ways it was not:

    * NUMERIC axes came out in first-appearance order — the order the queue
      happened to type its cells. Measured 2026-12-05: `fvg.wait` was typed
      24, 6, 12, 96, so the passing cell at wait=24 got a single neighbour
      (6, a four-fold jump) and never 12, while wait=12 was probed against 6
      and 96 and never against 24. The probe was testing an arbitrary pair of
      settings, not the rule's neighbourhood, and which pair it tested depended
      on how the grid literal happened to be written. Sorting ascending makes
      index adjacency the same thing as numeric adjacency.
    * LABEL axes (`arm`, `gate`, `reject`, `slope`) have no metric: there is no
      "next" arm, so two of them being adjacent in a list is meaningless. Those
      are returned whole and `neighbours` walks every other value. Probing two
      arbitrary arms reports a neighbourhood the rule does not have —
      `supertrend`'s `band` control was reachable only because it happened to be
      typed before `supertrend`, and a third arm would have been invisible.

    A mixed list (a stray bool among numbers) keeps its order rather than
    raising: a mis-typed grid is the families area's problem, and this function
    must not turn it into a crash inside a grading run.
    """
    if len(vals) < 2:
        return list(vals)
    if _is_metric(vals):
        return sorted(vals)
    if all(not (isinstance(v, (int, float)) and not isinstance(v, bool)) for v in vals):
        # Canonical, not alphabetical by accident: (type name, value) so two
        # runs and two machines agree and the order is stable across versions.
        return sorted(vals, key=lambda v: (type(v).__name__, str(v)))
    return list(vals)


def axes_for(family: str) -> dict:
    """The knobs a stability probe may walk for this family.

    `PARAM_AXES` holds the hand-declared grids. Every other family used to be
    exempt — 15 of the 25 implemented families by 2026-12-04, including the rule
    this lab's own report leads with (`supertrend`) — so `surface` could only walk
    the catastrophe stop and reported `plateau: None`, "no own knob was walkable".
    A family that can never be probed is not one that passed the check: it is one
    the check never reached. The queued orders that would have fixed it asked one
    area to declare the grid AND delete an exemption row that lives in another
    area's file, so neither half could ever verify, and the queue kept re-billing
    an area for a job its own gate refuses.

    So the fallback is the queue itself: `loop.PARAM_GRID` is the exact set of
    values the loop proposes for that family, which is the space the check is
    supposed to explore. Deriving it here needs no edit to any other area's file
    and adds no new numbers — it walks values the queue already measures.

    A mis-declared axis is still caught: `neighbours` skips and names any axis
    whose current value is not on the grid, so an invented range cannot silently
    stand in for the search.
    """
    declared = PARAM_AXES.get(family)
    if family in PARAM_AXES:
        # A family PRESENT with an empty dict is a deliberate "nothing here is
        # walkable" — the suite uses it to prove a stop-only probe cannot pass.
        # Only an ABSENT family falls back to the queue, which is the case that
        # was silently exempt.
        return ({k: _ordered(v) for k, v in declared.items()} if declared else {})
    try:
        from . import loop as loop_mod
    except Exception:                        # no queue available: nothing to walk
        return {}
    grid = loop_mod.PARAM_GRID.get(family) or []
    out: dict[str, list] = {}
    for point in grid:
        for axis, value in point.items():
            vals = out.setdefault(axis, [])
            if value not in vals:
                vals.append(value)
    return {k: _ordered(v) for k, v in out.items()}


def neighbours(family: str, params: dict | None, stop_atr: float,
               axes: dict | None = None, stops: tuple[float, ...] = STOP_AXES) -> list[dict]:
    """Every config one click away from this one, on one axis at a time.

    Values are read off `axes_for`, so the neighbourhood is the space the lab
    actually searches rather than a range invented for the check. An axis whose
    current value is not in that list is skipped and reported — unless the value
    is a NUMBER sitting between two declared settings, which has a real one-step
    neighbourhood either side of it (`_bracketing`). Probing a point the queue
    never proposes proves nothing about the choice the queue made; stepping to a
    value it does propose proves the choice was not a single lucky landing.
    """
    fn = None
    try:
        from . import families as families_mod
        fn = families_mod.FAMILIES.get(family)
    except Exception:
        fn = None
    if fn is None:
        # An unknown family has no neighbourhood to probe: the stop axis is the
        # only family-independent one, and a probe that cannot be simulated is
        # not evidence. Empty, so `surface` reports it as unproven.
        return []
    resolved = {**(fn[1] if fn else {}), **(params or {})}
    axes = axes_for(family) if axes is None else axes
    out, skipped = [], []
    for axis, vals in axes.items():
        cur = resolved.get(axis)
        if cur is None or cur not in vals:
            # An off-grid NUMBER that sits between two declared settings still has
            # a neighbourhood: probe the two declared values that bracket it. Only
            # a value outside the grid's range (or a label the grid never names)
            # has no neighbour to step to, and that is reported, not invented.
            #
            # Measured 2026-12-07 on the live registry: the search landed on band
            # widths 5.5, 5.75, 6.25 and 6.5 for `supertrend` while the declared
            # grid held integers 2..8. `neighbours` skipped the axis, so the 1-hour
            # row at 5.5 read "not measured" in the report beside a number whose
            # neighbours at 5.0 and 6.0 were both stored, and `surface` could not
            # certify it either. Bracketing is the smallest fix: it invents no
            # value, it steps only to settings the grid already declares, and a
            # genuine typo outside the range is still named as a skip.
            near = _bracketing(vals, cur)
            if near is None:
                skipped.append({"axis": axis, "value": cur,
                                "why": "not in the declared grid"})
                continue
        elif _is_metric(vals):
            # Ordered numbers: "one step" means the adjacent setting, and its two
            # sides are the neighbours. Index arithmetic is only valid here.
            i = vals.index(cur)
            near = [vals[j] for j in (i - 1, i + 1) if 0 <= j < len(vals)]
        else:
            # A label axis (`arm`, `gate`, `reject`) has no metric, so no value is
            # "next to" another: every other value is one step away, and probing
            # the two a list literal happened to put on either side reports a
            # neighbourhood the rule does not have.
            near = [v for v in vals if v != cur]
        for v in near:
            out.append({"axis": axis, "value": v, "params": {**resolved, axis: v},
                        "stop_atr": float(stop_atr),
                        "label": "%s=%s" % (axis, v)})
    try:
        cur_stop = float(stop_atr)
    except (TypeError, ValueError):
        cur_stop = None
    if cur_stop is not None and cur_stop in stops:
        i = stops.index(cur_stop)
        for j in (i - 1, i + 1):
            if 0 <= j < len(stops):
                out.append({"axis": "stop_atr", "value": stops[j], "params": dict(resolved),
                            "stop_atr": float(stops[j]),
                            "label": "stop=%gxATR" % stops[j]})
    # Two axes can land on the same config (a stop move plus a param move that
    # resolves equal); one simulation each is enough and the second is noise.
    seen, uniq = set(), []
    for n in out:
        key = json.dumps([n["params"], n["stop_atr"]], sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(n)
    # ...and the knobs the grid does not name AT ALL are reported too, because
    # they are the ones a certificate can be issued without ever touching. The
    # loop above only sees axes the declared grid knows: an axis absent from the
    # grid was invisible, not skipped. Measured 2026-12-06: swing_structure's
    # `exit_n` — the second scale, the whole idea of the rule — was never
    # declared, so `skipped_axes` did not mention it and a config whose money
    # comes from that knob was certified as a plateau by a probe that stepped n,
    # structure and the stop. Only knobs the config actually MOVED off the
    # family default are reported: a knob left at its default has chosen nothing,
    # and reporting it would make every row of every family look unproven.
    try:
        import inspect
        fn_sig = inspect.signature(fn[0])
        accepts = {k for k, v in fn_sig.parameters.items()
                   if k not in ("bars", "stop_atr")
                   and not k.startswith("_")
                   and v.kind is not inspect.Parameter.VAR_KEYWORD}
    except (TypeError, ValueError):
        accepts = set()
    defaults = (fn[1] or {}) if fn else {}
    for axis in sorted(accepts):
        if axis in axes:
            continue                      # declared: handled above, skipped or stepped
        cur = resolved.get(axis)
        if cur is None or cur == defaults.get(axis):
            continue
        skipped.append({"axis": axis, "value": cur,
                        "why": "not on the declared grid at all, so this choice was never "
                               "stepped (family default %s)" % (defaults.get(axis),)})
    return [{"skipped_axes": skipped}] + uniq if skipped else uniq


def _surface_fill(arm: dict | None) -> dict:
    """The cost arm a surface probe must be simulated under, resolved exactly as
    `crossval._measure` resolves it.

    One owner for the defaults, so a probe and the row it is probing cannot
    disagree about how the trades were paid for. Defaults are the historical
    assumption (cross the book both ways, a rest fills on a touch) and reproduce
    every stored reading exactly.
    """
    arm = arm or {}
    return {"entry_fill": arm.get("entry_fill") or "taker",
            "exit_fill": arm.get("exit_fill") or "taker",
            "maker_fill": arm.get("maker_fill") or "touch"}


def _surface_point(bars: list[dict], family: str, params: dict, stop_atr: float,
                   folds: list[tuple[int, int]] | None,
                   symbol: str | None = None, arm: dict | None = None) -> dict:
    """One config's own reading, in the fold grade's unit: per-trade net R.

    `symbol` and `arm` are not cosmetic. A surface is a statement about *this*
    row's neighbourhood, and the neighbour has to be simulated the way the row
    was: same asset (so the funding bill is its own, not BTC's) and same cost leg.
    Measured 2026-12-04: 121 of the 160 stored symbol-surfaces were probed on a
    book their own trades never paid — 106 of them on ETH/SOL bars charged BTC's
    funding series, and 15 BTC rows measured with a resting limit entry graded on
    a taker book. Two 15-minute band-walk configs move their worst neighbour from
    -0.46R to -0.20R on their own arm; the plateau verdict itself survives, so no
    label flips, which is why this is a correctness fix rather than a new result.
    """
    from . import families as families_mod
    try:
        sim = families_mod.run(bars, family, params=params, stop_atr=stop_atr,
                               symbol=symbol or "BTCUSDT", **_surface_fill(arm))
    except Exception as exc:                      # a broken neighbour must not fake a pass
        return {"trades": 0, "mean_r_net": None, "error": str(exc)}
    if not sim.get("trades"):
        return {"trades": 0, "mean_r_net": None}
    nets = net_rs(sim["trade_list"])
    fr = _fold_stats(bars, {"trade_list": sim["trade_list"]},
                     folds if folds is not None else folds_by_time(bars, 6))
    return {"trades": sim["trades"],
            "mean_r_net": round(sum(nets) / len(nets), 3),
            "folds_positive": folds_positive_count(fr), "folds_total": len(fr)}


def surface(bars: list[dict], family: str, params: dict | None, stop_atr: float,
            n_folds: int = 6, min_trades: int = SURFACE_MIN_TRADES,
            symbol: str | None = None, arm: dict | None = None) -> dict:
    """Is the graded config a plateau or a spike? Measure its neighbours.

    Returns the centre, every one-step neighbour, and the two numbers a gate can
    read: `support` (share of scorable neighbours that earn per trade net of
    both legs) and `retention` (worst neighbour / centre). A config whose
    neighbours are unscorable is reported as `unproven`, never as a pass —
    "no data" and "no edge" are different answers.

    `symbol` and `arm` are the experiment being probed: every neighbour is
    simulated on the same asset and the same cost leg as the row, and both are
    stamped on the result so a cached surface can be recognised as having been
    walked under a different book (see `crossval._surface_stale`).
    """
    bars = bars or []
    fill = _surface_fill(arm)
    stamp = {"symbol": symbol or "BTCUSDT", **fill}
    if not bars:
        return {"plateau": None, "why": "no bars", "points": [], "skipped_axes": [],
                "arm": stamp}
    folds = folds_by_time(bars, n_folds)
    from . import families as families_mod
    defaults = (families_mod.FAMILIES.get(family) or (None, {}))[1]
    resolved = {**defaults, **(params or {})}
    centre = _surface_point(bars, family, resolved, float(stop_atr), folds,
                            symbol=symbol, arm=arm)
    probe = neighbours(family, resolved, stop_atr)
    skipped = []
    if probe and isinstance(probe[0], dict) and probe[0].get("skipped_axes"):
        skipped = probe[0]["skipped_axes"]
        probe = probe[1:]
    points = []
    for n in probe:
        row = _surface_point(bars, family, n["params"], n["stop_atr"], folds,
                             symbol=symbol, arm=arm)
        points.append({"label": n["label"], "axis": n["axis"], "value": n["value"],
                       "params": n["params"], "stop_atr": n["stop_atr"], **row})
    if not points:
        return {"plateau": None, "centre": centre, "points": [], "skipped_axes": skipped,
                "support": None, "retention": None, "scorable": 0, "arm": stamp,
                "why": "the config has no declared neighbourhood to probe"}
    scorable = [p for p in points if (p.get("mean_r_net") is not None
                                      and p.get("trades", 0) >= int(min_trades))]
    # A family's declared control arm is measured and reported but is NOT a
    # neighbour: it is the rule with its one idea deleted, so it is supposed to
    # lose and its loss says nothing about whether the edge survives a change to
    # the rule. Counting it refused a wide paying region as a point — measured
    # 2026-12-08 on supertrend 15m, where `arm=band` (the ratchet deleted on
    # purpose) sat at -0.149R and the surface called 6-of-8-paying a spike while
    # every real setting paid. See `CONTROL_ARMS`.
    controls = [p for p in scorable if is_control_cell(family, p.get("axis"), p.get("value"))]
    graded = [p for p in scorable if p not in controls]

    # "Too few trades" and "the simulator broke" are different facts and are kept
    # apart. A neighbour that simply never fired in this window is a market fact:
    # it is excluded from the share and counted in the text. A neighbour that
    # *raised* is a defect in the measurement — we could not look at the grid we
    # declared — so the surface is unproven, never a pass on the rest.
    failed = [{"label": p["label"], "why": p.get("error")} for p in points if p.get("error")]
    unscorable = [{"label": p["label"], "trades": p.get("trades", 0),
                   "why": "%d trades is below the %d-trade bar"
                          % (p.get("trades", 0), int(min_trades))}
                  for p in points
                  if not p.get("error") and p not in scorable]
    c_r = centre.get("mean_r_net")
    if failed:
        return {"plateau": None, "centre": centre, "points": points, "skipped_axes": skipped,
                "unscorable": unscorable, "failed": failed, "arm": stamp,
                "support": None, "retention": None, "scorable": len(scorable),
                "why": ("%d of %d neighbours could not be simulated (%s), so the "
                        "neighbourhood is unmeasured"
                        % (len(failed), len(points),
                           ", ".join("%s: %s" % (f["label"], f["why"]) for f in failed[:2])))}
    if not scorable:
        return {"plateau": None, "centre": centre, "points": points, "skipped_axes": skipped,
                "unscorable": unscorable, "support": None, "retention": None, "scorable": 0,
                "arm": stamp,
                "why": "no neighbour traded enough to score (%d unscorable)" % len(unscorable)}
    if not graded:
        # Every scorable point was a control arm. The neighbourhood of the rule
        # has no scored member, so there is nothing to certify: unproven, with the
        # reason named, never a pass on the family's own counterfactual.
        return {"plateau": None, "centre": centre, "points": points,
                "skipped_axes": skipped, "unscorable": unscorable,
                "support": None, "retention": None, "scorable": 0,
                "control_points": [p["label"] for p in controls], "arm": stamp,
                "why": ("every scorable neighbour is this family's control arm (%s), which "
                        "is the rule with its idea removed — there is no setting to grade"
                        % ", ".join(p["label"] for p in controls))}
    paying = [p for p in graded if p["mean_r_net"] > 0]
    support = len(paying) / len(graded)
    floor_p = min(graded, key=lambda p: p["mean_r_net"])
    floor = floor_p["mean_r_net"]
    retention = (round(floor / c_r, 3) if isinstance(c_r, (int, float)) and c_r > 0 else None)
    # A knob the config MOVED but the probe could not walk is a hole in the
    # neighbourhood, and it must not be filled with a pass. Measured
    # 2026-12-06: swing_structure 2h `n=5 / max_bars=0 / exit_n=20` — the one
    # cell in that family clearing the owner's bar — came back
    # `plateau: true, support 1.0, retention 0.82` from a probe that stepped n,
    # structure and the stop while `max_bars=0` (a setting it had chosen, and
    # not the family default of 24) sat in `skipped_axes` and `exit_n` was not
    # declared at all. Walking both knobs gives `plateau: false, retention
    # -0.065`. So the distinction is not "an axis was skipped" — a config
    # sitting on a family default that the grid omits has chosen nothing — it
    # is "a knob this config actually moved was never stepped". That is missing
    # evidence about the rule this row is, and it is reported as unproven.
    moved_unwalked = []
    for s in skipped:
        axis = s.get("axis")
        if not axis or axis == "stop_atr":
            continue
        cur, dflt = resolved.get(axis), defaults.get(axis)
        if axis in resolved and cur != dflt:
            moved_unwalked.append("%s=%s (default %s)" % (axis, cur, dflt))
    # A pass must rest on a step along the rule's OWN knob. A probe that only
    # walked the catastrophe stop has said something about position sizing, not
    # about whether the edge survives a change to the rule — and it can say it
    # flatteringly: the live rule with its n axis withheld reads plateau=True at
    # 0.867 retention, while the same config with n walkable is a refusal at
    # 0.249. So "no own knob was walkable" is reported as unproven rather than as
    # a pass, in the same spirit as an unscorable neighbour: missing evidence is
    # not a verdict. Refusal (plateau False) still needs a real paying check,
    # because a stop-only probe that DOES lose money is evidence of a point.
    own_knobs = {p["axis"] for p in graded if p.get("axis") not in (None, "stop_atr")}
    would_pass = bool(c_r is not None and c_r > 0
                      and support >= SURFACE_MIN_SUPPORT
                      and retention is not None and retention >= SURFACE_MIN_RETENTION)
    control_note = (" (control arm%s %s measured, not counted as a neighbour)"
                    % ("s" if len(controls) > 1 else "",
                       ", ".join(p["label"] for p in controls)) if controls else "")
    if would_pass and moved_unwalked:
        # The numbers pass, but a knob this config chose was never stepped, so
        # the neighbourhood that produced the pass is not the neighbourhood of
        # the rule. Missing evidence is not a certificate.
        return {"plateau": None, "centre": centre, "points": points,
                "skipped_axes": skipped, "unscorable": unscorable,
                "support": round(support, 3), "retention": retention,
                "floor_r": floor, "floor_label": floor_p["label"],
                "scorable": len(graded), "control_points": [p["label"] for p in controls],
                "own_axes_walked": sorted(own_knobs),
                "moved_unwalked": moved_unwalked, "arm": stamp,
                "unit": "per-trade R, net of both legs",
                "why": ("the neighbourhood passes, but %s was set off the family default "
                        "and the probe could not walk it, so the edge was never tested "
                        "against that choice — unproven, not a plateau"
                        % ", ".join(moved_unwalked))}
    if would_pass and not own_knobs:
        # The numbers pass, but nothing about the *rule* was varied: the whole
        # neighbourhood was different stop distances. That is not a plateau, and
        # it is not a refusal either — it is the missing check this function
        # exists to perform, so it is reported as unproven with the reason named.
        named = ["%s=%s" % (s["axis"], s.get("value")) for s in skipped] or [
            "no knob of this family is on the declared grid"]
        return {"plateau": None, "centre": centre, "points": points,
                "skipped_axes": skipped, "unscorable": unscorable,
                "support": round(support, 3), "retention": retention,
                "floor_r": floor, "floor_label": floor_p["label"],
                "scorable": len(graded), "control_points": [p["label"] for p in controls],
                "own_axes_walked": [], "arm": stamp,
                "unit": "per-trade R, net of both legs",
                "why": ("only the stop axis could be walked (%s), so the edge was never "
                        "tested against a change to the rule itself — unproven, not a plateau"
                        % ", ".join(named))}
    plateau = bool(would_pass and own_knobs)
    if c_r is None:
        why = "the centre config produced no scorable trades"
    elif not plateau:
        if support < SURFACE_MIN_SUPPORT:
            why = ("%d of %d neighbours lose money per trade (needs %.0f%% paying): the "
                   "edge is a point, not a region — worst %s at %+.3fR%s"
                   % (len(graded) - len(paying), len(graded),
                      100 * SURFACE_MIN_SUPPORT, floor_p["label"], floor, control_note))
        else:
            # `support` is only demanded to clear 75%, so this branch can fire with
            # a quarter of the neighbourhood underwater. It used to open "every
            # neighbour pays", which the same numbers contradict: measured
            # 2026-12-04 on supertrend 15m, 6 of 8 neighbours paid and the sentence
            # printed "every neighbour pays but the worst keeps only -197%". Count
            # the paying ones instead of asserting them.
            losers = len(graded) - len(paying)
            head = ("every one of the %d neighbours pays" % len(graded) if not losers
                    else "%d of %d neighbours pay" % (len(paying), len(graded)))
            why = ("%s, but the worst keeps only %.0f%% of the centre's "
                   "%+.3fR (%s at %+.3fR, needs %.0f%%): one knob move costs most of "
                   "the edge%s"
                   % (head, 100 * (retention or 0.0), c_r, floor_p["label"], floor,
                      100 * SURFACE_MIN_RETENTION, control_note))
    else:
        why = ("plateau: %d/%d neighbours pay and the worst keeps %.0f%% of the centre's "
               "%+.3fR (%s at %+.3fR)%s"
               % (len(paying), len(graded), 100 * (retention or 0.0), c_r,
                  floor_p["label"], floor, control_note))
    return {"plateau": plateau, "centre": centre, "points": points,
            "skipped_axes": skipped, "unscorable": unscorable,
            "support": round(support, 3), "retention": retention,
            "floor_r": floor, "floor_label": floor_p["label"],
            "scorable": len(graded), "control_points": [p["label"] for p in controls],
            "arm": stamp,
            "unit": "per-trade R, net of both legs",
            "criteria": ("support >= %.0f%% of neighbours paying and worst neighbour >= %.0f%% "
                         "of the centre's per-trade net R, where a neighbour is a change of "
                         "setting and not the family's own control arm"
                         % (100 * SURFACE_MIN_SUPPORT, 100 * SURFACE_MIN_RETENTION)),
            "why": why}


def calibrate(bars: list[dict], cfg: alpha.Cfg) -> dict:
    """Deprecated shim: delegate to `calibration`, so there is only one definition.

    Kept only so an older caller cannot silently get the old in-sample-only
    buckets (which is exactly the bug this replaced).
    """
    from . import calibration
    return calibration.publishable(
        calibration.calibrate(bars, alpha.simulate(bars, cfg)["trade_list"]))


def dump(rows: list[dict], cal: dict, path: Path) -> None:
    path.write_text(json.dumps({"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "grid": rows, "calibration": cal}, indent=1), encoding="utf-8")
