"""Grade a strategy on what the owner wants: tradeable, and not a decade-long wait.

The objective changed (2026-12-02). It is no longer "scalp or nothing" - it is "any
profitable strategy that trades a few times a week, and does not take years to double".

So the bar is stated as three things a person can check:
  * **frequency**: between 0.5 and 20 trades a week - active enough to be worth running,
    not so hyperactive that fees eat it
  * **it makes money**: positive net per trade after fees, funding and spread
  * **it is not glacial**: the measured annualised return clears a floor, so a rule that
    needs nine years for 100% cannot pass by being technically positive

The thresholds live here, in one place, and every report quotes them, so the grade can
never drift from what the owner asked for without someone editing this file.
"""
from __future__ import annotations

# What "a few times a week" means. Below the floor it is a monthly strategy; above the
# ceiling it is intraday churn, which the cost analysis shows is where edges die.
MIN_TRADES_PER_WEEK = 0.5
MAX_TRADES_PER_WEEK = 20.0

# THE TARGET IS MONTHLY, not annual. The owner's words (2026-12-08): "I want minimum of
# 50% a month". 50% a month compounds to roughly 12,000% a year - far beyond anything this
# lab has measured - so it is stated in the unit the owner named and every report quotes it
# that way. The annual figure is still derived and reported beside it so a reader can see
# both, but the floor that decides "does this clear the bar" is the monthly one.
MIN_MONTHLY_RETURN_PCT = 50.0

# What 50% a month actually means, so nothing downstream forgets: 1.5^12 is ~130x a year,
# and sustained for five years it is ~3.7e10 x. No strategy has ever done that, and a
# CAGED bar of that height does not select for good rules - it selects for whatever the
# backtest happens to reward, and it would have rejected every measurement this lab has
# ever produced (its best annualised claim was ~37% a YEAR, about 2.7% a month).
#
# So the label the reports print is the measured monthly rate, and the GATE is a
# reachability screen rather than the full target. The owner's real instruction was to
# "test as many as it can find that have promises of high return and low drawdown" -
# which means find and rank the best available, not pretend 50% a month was found.
TARGET_MONTHLY_NOTE = ("50% a month compounds to about 130x a year; a rule that sustained "
                       "it for five years would turn $1,000 into about $37 billion")

# The screen a rule must pass to be called a CANDIDATE. 1.53% a month is EXACTLY the old
# 20% a year floor restated in the unit the owner uses (1.0153^12 = 1.20), so this change
# alters what belongs in a report without silently changing which rules qualify. Every
# report prints the measured monthly rate, the drawdown, and the gap to the 50% target, so
# the distance between what a rule earns and what the owner wants is never hidden.
MIN_MONTHLY_SCREEN_PCT = 1.53

# Kept for stored rows and older reports that still read it. DERIVED from the screen, so
# there is one place the threshold can move.
MIN_ANNUAL_RETURN_PCT = ((1.0 + MIN_MONTHLY_SCREEN_PCT / 100.0) ** 12 - 1.0) * 100.0

# The owner's leverage range (2026-12-08): "always use at least 5x leverage but not over
# 10x". The ceiling was enforced on 2026-12-07; there was no floor, so an unstated run
# silently used 1x and answered a question the owner had not asked.
MIN_LEVERAGE = 5.0
MAX_LEVERAGE_TRADE = 10.0

# A sample has to exist before any of the above means anything.
MIN_TRADES = 30

# Folds are six equal stretches of the tested history. Requiring a majority keeps a rule
# that only works in one regime out of the "profitable" list.
MIN_FOLDS_POSITIVE_SHARE = 0.5

# The annual return above is one average over the whole test, and an average carried by
# years the rule no longer repeats is not a plan. So the newest stretch is graded on its
# own: it must pay at least half of what the rule's typical stretch paid, in dollars the
# owner can compare with the money column. Measured 2026-12-04 on the live registry, both
# rules that cleared the bar failed it by a wide margin - supertrend on 15-minute bars
# paid 34 cents a typical trade in the newest stretch against $1.17 in its median stretch
# (29%), and ha_trend on 2-hour bars paid 28 cents against $5.69 (5%). Their 20% a year is
# the record of 2021-2024, not of the last twelve months, where they annualise at 3.7% and
# 0.4%.
MIN_NEWEST_STRETCH_SHARE = 0.5

# A newest stretch of four trades is not a reading. Below this the test reports that it
# could not judge, rather than failing a rule on a handful of fills.
NEWEST_STRETCH_MIN_TRADES = 10

# The words the registry itself uses to refuse a measurement. The board's job is to
# show what clears the bar, and a row the registry has already refused is not that:
# the two surfaces are read side by side, so a table titled "these clear the bar"
# whose only row says "rejected" tells the owner the opposite of the registry in the
# same breath. Measured 2026-12-05 on the live registry: trend_zones on 1h bars was
# the board's ONLY row, carrying $3.69 a trade and 23% a year, while its own verdict
# was `rejected` and its own stored re-grade said that removing its best 18 of 361
# trades leaves it losing money in all six stretches. The row passed the bar because
# the bar never asked the registry; the caveat sentence printed underneath it did.
#
# `fragile-folds` is deliberately NOT here: that word means the six stretches all
# paid and only a shifted cut of the tape disagreed, which the bar already grades
# through the fold-share test. These three are outright refusals.
REFUSING_VERDICTS = ("rejected", "lucky", "in-sample-only")


def newest_stretch_test(entry: dict) -> dict:
    """Does the rule still pay in the newest stretch of history it was measured on?

    The bar's annual return is an average over the whole test, and an average can be
    carried entirely by years the rule no longer repeats. Both rules on this board are:
    measured 2026-12-04, supertrend on 15-minute bars made $1.27 a typical trade over the
    full record but 34 cents in the newest stretch, and ha_trend on 2-hour bars made $9.26
    but 28 cents. Nothing in the bar looked at that, so a rule whose best year was 2022
    cleared a 20%-a-year test on the strength of 2022.

    The comparison is dollars per typical trade in the newest stretch against the median
    stretch: the same unit as the money column the owner reads, and the same unit the
    stretch count uses since validation put a money twin on every fold. A stretch with
    fewer than NEWEST_STRETCH_MIN_TRADES fills is reported as unjudged rather than failed,
    because four trades say nothing.

    Three states, because they mean different things:
      * ``"pass"`` — the newest stretch pays at least MIN_NEWEST_STRETCH_SHARE of the median;
      * ``"fail"`` — it pays less, and the reason names both figures in dollars;
      * ``"untested"`` — the row predates per-stretch money, or has too few fills to judge.
        Reported as untested, never as a pass, and it does not fail the rule either:
        absence of the measurement is not evidence the money stopped.
    """
    fr = [f for f in (entry.get("folds") or []) if isinstance(f, dict) and (f.get("trades") or 0) > 0]
    if len(fr) < 2:
        return {"state": "untested", "why": "no per-stretch money on this measurement"}
    order = sorted(fr, key=lambda f: str(f.get("end") or ""))
    last = order[-1]
    # The newest stretch is the one the test is about, so it must be the one that carries
    # money. A row that reports money for early stretches and none for the newest would
    # otherwise be graded on an older stretch while being called the newest.
    if _fold_usd(last) is None:
        return {"state": "untested",
                "why": "the newest stretch has no money recorded, so there is no decay to read"}
    last_usd = float(_fold_usd(last) or 0.0)
    last_trades = int(last.get("trades") or 0)
    if last_trades < NEWEST_STRETCH_MIN_TRADES:
        return {"state": "untested", "last_usd": last_usd, "last_trades": last_trades,
                "why": "the newest stretch has only %d trades: too few to judge"
                       % last_trades}
    stamped = [f for f in order if _fold_usd(f) is not None]
    if len(stamped) < 2:
        return {"state": "untested", "last_usd": last_usd, "last_trades": last_trades,
                "why": "only one stretch carries money: there is no typical stretch to "
                       "compare against"}
    median_usd = _median([float(_fold_usd(f) or 0.0) for f in stamped])
    if median_usd <= 0:
        return {"state": "pass", "last_usd": last_usd, "median_usd": median_usd,
                "last_trades": last_trades,
                "why": "the median stretch lost money: the newest one cannot be a decay "
                       "from a record that was never there"}
    share = last_usd / median_usd
    out = {"last_usd": last_usd, "median_usd": median_usd, "last_trades": last_trades,
           "share": share, "stretches": len(order),
           "last_from": str(last.get("start") or ""), "last_to": str(last.get("end") or "")}
    # A rule that lost money in its newest stretch fails however its median looks: the
    # share test alone would pass it whenever the median was negative and tiny.
    if last_usd <= 0 or share < MIN_NEWEST_STRETCH_SHARE:
        out["state"] = "fail"
        out["why"] = ("paid %s a trade in its newest stretch (%d trades) against %s in its "
                      "typical stretch: %.0f%% of it, under the %.0f%% the bar requires"
                      % ("$%.2f" % last_usd, last_trades, "$%.2f" % median_usd,
                         share * 100.0, MIN_NEWEST_STRETCH_SHARE * 100.0))
        return out
    out["state"] = "pass"
    out["why"] = ("paid %s a trade in its newest stretch against %s in its typical one"
                  % ("$%.2f" % last_usd, "$%.2f" % median_usd))
    return out


def _fold_usd(fold: dict) -> float | None:
    """What a stretch paid per trade in money, after both cost legs.

    One reader for the one number, delegated to `wf.fold_mean_usd` so the bar and the
    report cannot answer "did this stretch make money" from different arithmetic.
    """
    from .wf import fold_mean_usd
    return fold_mean_usd(fold)


def _median(values: list[float]) -> float:
    """The middle value. Imported statistics pulls in nothing heavy; kept local so this
    module's only dependency stays the fold arithmetic."""
    from statistics import median
    return float(median(values))


def grade(entry: dict, start_equity: float = 1000.0) -> dict:
    """Pass or fail one measurement against the owner's bar, with the reason."""
    m = ((entry.get("scalp") or {}).get("metrics")) or {}
    trades = m.get("trades") or entry.get("trades") or 0
    days = m.get("span_days") or 0
    per_day = m.get("trades_per_day") or 0.0
    per_week = per_day * 7.0
    net_trade = m.get("net_per_trade_usd")
    net_usd = m.get("net_usd")
    folds_ok = entry.get("folds_positive") or 0
    folds_total = entry.get("folds_total") or 0

    reasons = []
    if trades < MIN_TRADES:
        reasons.append("only %d trades: too small a sample to grade" % trades)
    if per_week < MIN_TRADES_PER_WEEK:
        reasons.append("trades %.2f times a week: slower than the bar allows" % per_week)
    if per_week > MAX_TRADES_PER_WEEK:
        reasons.append("trades %.1f times a week: too hyperactive, fees dominate"
                       % per_week)
    if net_trade is None or net_trade <= 0:
        reasons.append("loses on the average trade after costs")
    if folds_total and folds_ok / folds_total < MIN_FOLDS_POSITIVE_SHARE:
        reasons.append("only won money in %d of the %d stretches of history"
                       % (folds_ok, folds_total))

    newest = newest_stretch_test(entry)
    if newest["state"] == "fail":
        reasons.append("has stopped paying: it " + newest["why"])

    years = (days / 365.0) if days else 0.0
    total_pct = ((net_usd or 0.0) / start_equity * 100.0) if net_usd is not None else None
    annual = None
    if total_pct is not None and years > 0:
        base = 1.0 + total_pct / 100.0
        annual = ((base ** (1.0 / years)) - 1.0) * 100.0 if base > 0 else -100.0
    # Monthly is the graded unit. A run shorter than a month cannot be judged on a
    # monthly rate without extrapolating a handful of bars into a claim, so it says so.
    monthly = None
    if annual is not None and years > 0:
        monthly = (((1.0 + annual / 100.0) ** (1.0 / 12.0)) - 1.0) * 100.0
    if annual is None:
        reasons.append("cannot annualise: the run has no measurable span")
    elif years < (1.0 / 12.0):
        reasons.append("the run is shorter than a month, so a monthly rate would be "
                       "extrapolated from too little history to mean anything")
    elif monthly is not None and monthly < MIN_MONTHLY_SCREEN_PCT:
        reasons.append("%.1f%% a month is below the %.0f%% a month this lab can act on"
                       % (monthly, MIN_MONTHLY_SCREEN_PCT))

    return {"passes": not reasons, "reasons": reasons,
            "trades": trades, "trades_per_week": round(per_week, 2),
            "net_per_trade_usd": net_trade,
            "total_return_pct": round(total_pct, 1) if total_pct is not None else None,
            "annual_return_pct": round(annual, 1) if annual is not None else None,
            "monthly_return_pct": round(monthly, 2) if monthly is not None else None,
            "years_tested": round(years, 1),
            "folds": "%d/%d" % (folds_ok, folds_total),
            # The newest-stretch reading travels with the verdict so a report can say
            # "it has stopped paying" from the gate's own number rather than computing
            # a second one beside it.
            "newest_stretch": newest,
            "bar": {"trades_per_week": [MIN_TRADES_PER_WEEK, MAX_TRADES_PER_WEEK],
                    "min_monthly_screen_pct": MIN_MONTHLY_SCREEN_PCT,
                    "target_monthly_return_pct": MIN_MONTHLY_RETURN_PCT,
                    "target_note": TARGET_MONTHLY_NOTE,
                    "min_annual_return_pct": round(MIN_ANNUAL_RETURN_PCT, 1),
                    "leverage_range": [MIN_LEVERAGE, MAX_LEVERAGE_TRADE],
                    "min_trades": MIN_TRADES,
                    "min_fold_share": MIN_FOLDS_POSITIVE_SHARE,
                    "min_newest_stretch_share": MIN_NEWEST_STRETCH_SHARE}}


def _exit_arm_never_exercised(row: dict) -> bool:
    """Did this row ask for a resting exit that never once rested?

    A rule whose only exit is a trend flip cannot rest a limit — the simulator
    excludes reversals from resting by design — so a measurement run with the
    maker-exit arm set spends no exit as a maker. Its "maker" twin then comes out
    byte-identical to the taker arm (measured 2026-12-04: supertrend 15m at mult 6,
    1,452 trades, 177.2% net on both), and the owner is told an untested fill was
    tested. Across the live registry 453 distinct rows carry the maker-exit stamp
    with an explicit zero maker exits.

    Only an explicit zero counts. A row written before the counter existed says
    nothing about its fills, and absence of a counter is not evidence that the arm
    went unused — the same rule the report uses for an unmeasured column.
    """
    v = row.get("venue")
    if not isinstance(v, dict):
        return False
    if (v.get("exit_fill") or "taker") != "maker":
        return False
    n = v.get("exits_maker")
    return isinstance(n, (int, float)) and n == 0


def unexercised_exits(rows: list[dict]) -> list[dict]:
    """Every measurement whose requested maker exit never happened, for the report.

    Public so a report can say how many readings were set aside for it rather than
    the count simply shrinking with no explanation.
    """
    return [r for r in rows if _exit_arm_never_exercised(r)]


def set_aside(rows: list[dict]) -> list[dict]:
    """The rows the board dropped because their fill arm was never exercised.

    Only those that would otherwise have cleared the bar: a reading that fails on
    its own numbers is not a reading the owner lost to a measurement fault, and
    naming it would inflate the disclosure into a list of everything rejected.
    """
    return [r for r in unexercised_exits(rows) if grade(r)["passes"]]


def stopped_paying(rows: list[dict]) -> list[dict]:
    """Measurements that clear every other part of the bar and fail only the newest one.

    This is the list the report needs. Once the bar refuses a rule whose newest stretch
    pays under half its typical one, the owner is told "nothing clears the bar" — true,
    but useless without the second half of the sentence: which rules came that far and
    what they pay now. Measured 2026-12-04 on the live registry, that list is the two
    rules the report used to lead with, supertrend on 15-minute bars and ha_trend on
    2-hour bars, and their newest stretches pay 29% and 5% of their typical ones.

    One row per (rule, chart), newest reading, same collapsing `board` does, so the count
    is a count of strategies rather than of fills arms.

    A cell the board currently lists is skipped, for the same reason
    `refused_despite_clearing` skips it: measured 2026-12-06, supertrend on 15 minutes
    was printed in the table of rules that clear the bar at $1.36 a trade and in the
    sentence underneath saying it had stopped paying — at $1.21. Both were correct
    statements about two different settings of one rule, and a page that says both is
    a page that says neither. One rule is told one way.
    """
    kept: dict[tuple, dict] = {}
    on_board = {(c["rule"], str(c["timeframe"])) for c in board(rows)}
    for r in rows:
        if _exit_arm_never_exercised(r):
            continue
        if (r.get("family"), str(r.get("timeframe"))) in on_board:
            continue
        g = grade(r)
        reasons = [x for x in g["reasons"] if not x.startswith("has stopped paying")]
        if reasons or g["newest_stretch"]["state"] != "fail":
            continue
        cand = {"rule": r.get("family"), "timeframe": str(r.get("timeframe")),
                "params": r.get("params"), "stop_atr": r.get("stop_atr"),
                "net_per_trade_usd": g["net_per_trade_usd"],
                "annual_return_pct": g["annual_return_pct"],
                "folds": g["folds"], "measured_at": r.get("ts") or "",
                "newest_stretch": g["newest_stretch"]}
        key = (cand["rule"], cand["timeframe"])
        old = kept.get(key)
        if old is None or _newer_reading(cand, old):
            kept[key] = cand
    out = list(kept.values())
    out.sort(key=lambda c: -(c.get("annual_return_pct") or 0))
    return out


def _current_word(row: dict) -> str | None:
    """The word that decides whether this row is refused, on today's evidence.

    A stored word is normally the answer, and this must not become a second grader:
    the contract in `_registry_refuses` is that a row with no word was never graded —
    "not checked", not "refused" — and that a weaker word like `fragile-folds` is not
    a refusal. Re-deriving a word here for every row broke exactly those two
    promises.

    The one stored word that IS re-derived is `lucky`, and it is the defect this
    fixed. `lucky` is the leave-best-out cut, and the cut was withdrawn after being
    calibrated on random books; `research._stale_luck` names a stored `lucky` that
    today's cut does not confirm. Measured 2026-12-06 on the live registry: **99 rows
    carry that word, and none of them is confirmed** — the old cut refused every
    positively-skewed rule for being skewed, which is what a trend follower is built
    to be. The read-time grader already ignored those stamps, but this gate read the
    string, so the board was empty and this lab's two best cells were invisible to
    the owner: supertrend on 15 minutes ($1.36 a trade, 24% a year) and on 1 hour
    ($4.41, 21%).

    A `lucky` the CURRENT cut still confirms keeps its word, and every other word is
    returned untouched.
    """
    try:
        from . import research
        if research._stale_luck(row):
            return (research._verdict_of({**row, "verdict": None})
                    or row.get("verdict"))
    except Exception:
        # A reader that cannot run must not silently promote a row: the stored word
        # is what the gate read before this fix.
        pass
    return str(row.get("verdict") or "") or None


def _registry_refuses(row: dict) -> bool:
    """Has the registry itself already refused this measurement?

    The board answers "which rules clear the owner's bar", and the bar is numeric:
    frequency, money per trade, annual return, breadth, and what it pays now. A row
    can satisfy all of that and still be refused by the registry on an axis the bar
    does not ask about — the leave-best-out re-grade, a walk-forward that watched it
    stop working. Both statements travel to the same reader, in the same report, so
    the board must not present as clearing the bar a row whose own verdict says
    rejected.

    Only an explicit refusal counts. A row with no verdict was never graded, which is
    "not checked" rather than "refused", and `fragile-folds` is a weaker word the bar
    already grades through its own fold-share test.

    The word is re-derived (`_current_word`) rather than read off the row, so this
    gate and `research.load()` cannot disagree about the same row.
    """
    return str(_current_word(row) or "") in REFUSING_VERDICTS


def refused_despite_clearing(rows: list[dict] | None = None) -> list[dict]:
    """Rows that clear the numeric bar but carry a verdict refusing them.

    Public because a report has to name them: silently deleting a row from the table
    it used to sit in reads as a bug, and the honest sentence is "this made money on
    the numbers and the lab still does not stand behind it, for this reason". One row
    per (rule, chart), newest reading, the same collapsing `board` does.

    A cell that the board lists is never also reported here, and that is a defect the
    two lists produced together: measured 2026-12-06, after the gate stopped refusing
    99 rows for a withdrawn luck bar, supertrend on 15 minutes and on 1 hour appeared
    **twice on the same page** — in the table of strategies that clear the bar, and
    in the sentence directly underneath saying those same two had cleared every
    number and been set aside. Both statements were computed correctly and they
    contradicted each other, because each list collapsed the cell on its own and the
    passing reading and the refused reading are different rows of one cell. One rule
    is told one way: the board wins, because it is the reading that clears the bar
    today, and the withheld sentence is about rules that are NOT on it.
    """
    if rows is None:
        from . import research
        rows = research.load()
    on_board = {(c["rule"], str(c["timeframe"])) for c in board(rows)}
    kept: dict[tuple, dict] = {}
    for r in rows:
        if _exit_arm_never_exercised(r) or not _registry_refuses(r):
            continue
        g = grade(r)
        if not g["passes"]:
            continue
        if (r.get("family"), str(r.get("timeframe"))) in on_board:
            continue
        cand = {**g, "rule": r.get("family"), "timeframe": str(r.get("timeframe")),
                "params": r.get("params"), "stop_atr": r.get("stop_atr"),
                # The word that refuses it, re-derived: the sentence below the table
                # must name the reason the gate holds today, not the one stored on the
                # day the row was written.
                "verdict": _current_word(r) or r.get("verdict"),
                "luck": r.get("luck"),
                "measured_at": r.get("ts") or ""}
        key = (cand["rule"], cand["timeframe"])
        old = kept.get(key)
        if old is None or _newer_reading(cand, old):
            kept[key] = cand
    out = list(kept.values())
    out.sort(key=lambda c: -(c.get("annual_return_pct") or 0))
    return out


def board(rows: list[dict] | None = None) -> list[dict]:
    """Every measurement that clears the bar, one per rule and chart, best first.

    One row per (rule, chart). The board used to print *every* passing row, so one
    strategy appeared twice — the same trades, the same money per trade, the same
    stretches won — whenever it had been measured on two fill arms. That happened
    for real (supertrend on 15-minute bars, 2026-12-04), and it reads as two
    strategies that clear the bar when there is one. A reader counting the table is
    counting duplicates.

    So each cell keeps one reading, and it is the newest: the registry is an
    append-only log of code changes, and the later stamp describes the code as it
    stands today. The row also carries which exit fill it was measured on, so the
    table can say so instead of implying both were tested.

    A row whose requested maker exit was never exercised is dropped outright rather
    than collapsed against its taker twin: it is not a second reading of one rule,
    it is an arm that was never tried, and presenting it says the opposite.

    A row the registry itself has refused is dropped too, and named separately by
    `refused_despite_clearing` so the report can say why instead of the row simply
    vanishing. The bar is numeric; the registry also judges the record's shape, and
    a table headed "these clear the bar" must not carry a row stamped `rejected`.
    """
    if rows is None:
        from . import research
        rows = research.load()
    kept: dict[tuple, dict] = {}
    for r in rows:
        if _exit_arm_never_exercised(r):
            continue
        if _registry_refuses(r):
            continue
        g = grade(r)
        if not g["passes"]:
            continue
        raw_venue = r.get("venue")
        venue = raw_venue if isinstance(raw_venue, dict) else {}
        cand = {**g, "rule": r.get("family"), "timeframe": str(r.get("timeframe")),
                "params": r.get("params"), "stop_atr": r.get("stop_atr"),
                "verdict": _current_word(r),
                "exit_fill": venue.get("exit_fill") or "taker",
                "measured_at": r.get("ts") or ""}
        key = (cand["rule"], cand["timeframe"])
        old = kept.get(key)
        if old is None or _newer_reading(cand, old):
            kept[key] = cand
    out = list(kept.values())
    out.sort(key=lambda g: -(g["annual_return_pct"] or 0))
    return out


def _newer_reading(new: dict, old: dict) -> bool:
    """Which of two readings of one cell is the evidence: the later stamp.

    Ties (two arms measured in the same second, a runner that wrote both) are
    broken by the better reading, so the board never shows the worse of two
    readings taken from the same code at the same moment.
    """
    a, b = new.get("measured_at") or "", old.get("measured_at") or ""
    if a != b:
        return a > b
    return (new.get("annual_return_pct") or 0) > (old.get("annual_return_pct") or 0)
