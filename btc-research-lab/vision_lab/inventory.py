"""The inventory: what has been tested, what it measured, and what is closest to working.

The owner's complaint was fair - the chat was full of maintenance notes and never showed
which strategies were tested against the data. This module answers that directly, as a
table grouped by whether a rule is actually a scalp.

Definitions used, stated so the table cannot be misread:
  * a SCALP-shaped reading trades at least twice a day and holds under four hours
  * everything else is SLOW: it may make money, but not by scalping
  * costs% is the share of gross winnings that fees and funding removed
"""
from __future__ import annotations

import html
import json
import textwrap

from . import plain, research, wf

SCALP_MIN_TRADES_PER_DAY = 2.0
SCALP_MAX_HOLD_MIN = 240.0
MIN_TRADES = 30

# The stop distance every measurement starts from: `families.run`'s and the queue's
# own default. It matters to the report because it is part of what makes a reading
# "the rule" rather than a probe of it — see `_settled_setting`.
BASE_STOP_ATR = 3.0

"""
Below this many trades an average per-trade result is an anecdote, not a reading.

On 2026-12-03 a daily rule that placed ONE trade in six years was leading the
"rules that do make money" table at $41.89 a trade, above a 221-trade rule at
$9.26 — because that table filtered on the sign of the average and nothing else.
The floor lives here, in the base module, so the inventory and the stand-up
report (showcase) read the same number and cannot disagree.
"""

# What the random-timing control can say, and what each answer licenses. The
# three states need different actions, so they must not be collapsed: "worse
# than a dart" is a defect in the entry, "no timing skill detected" is a
# failure to find evidence at this sample size, and "real but under the toll"
# is a cost or exit problem.
NULL_READINGS = ("clears the toll", "informative but under the toll",
                 "worse than random", "no timing information",
                 "indistinguishable from random")
NULL_NO_SKILL = ("no timing information", "indistinguishable from random")
NULL_INFORMATIVE = ("clears the toll", "informative but under the toll")

# What the per-trade error bar can say. A point estimate and a measured edge are
# not the same claim, and the three states here need different actions: a losing
# rule that loses by more than its own noise is refuted, a rule inside its noise
# is not yet evidence either way, and a rule measured before the bar existed has
# no verdict at all (it must never be shown as if it had one).
EDGE_REAL = ("edge clears zero",)
EDGE_NOISE = ("indistinguishable from zero",)
EDGE_LOSES = ("measurably loses",)

# The fourth state, added 2026-12-03 when the measurement apparatus outgrew the
# column. `wf.net_edge` now stamps what the test could have SEEN (`mde_r`) beside
# the bill it had to beat (`toll_r`), and on this registry 292 of 336 barred rows
# - every single setting the lab calls a candidate among them - could only have
# detected an edge 2 to 14 times their own fee bill. Their "indistinguishable from
# zero" is therefore not a null result: it is a test that was never able to answer
# the question. Printing it as "inside its noise" told the owner a rule had been
# looked at and found lacking when it had not been examined at a usable scale.
EDGE_WEAK = ("too weak to judge",)


def _bar(row: dict) -> dict:
    """The per-trade error bar, from whichever field name the caller holds.

    The registry calls it `net_edge`; an inventory cell normalizes it to `edge`.
    One reader, so a table cannot look up one and print "not tested" while the
    row it describes has a bar.
    """
    return row.get("net_edge") or row.get("edge") or {}


def edge_word(row: dict) -> tuple[str, str]:
    """Is the per-trade money in this row distinguishable from zero? `(text, class)`.

    Every table here ranks rules on money per trade, and until the error bar
    existed that number was read as a fact: "+$0.24 a trade" and "-$0.06 a trade"
    sat side by side as though both were measured. They are point estimates.

    Four states, and they are not interchangeable because they call for different
    work:

    * "real" - the money clears the bar this lab grades winners on (the search's
      own best-of-N threshold, not a flat two sigma).
    * "measurably loses" - it loses by more than the trade-to-trade scatter, so
      no further trades change the sign; that is a refutation.
    * "too weak to judge" - the test could not have seen an edge as small as the
      fee bill in the first place, so its non-result says nothing about the rule.
      This is the state 292 of 336 barred readings were in on 2026-12-03, and it
      had been silently printed as "inside its noise" - a verdict the measurement
      never gave.
    * "inside its noise" - the test COULD have seen a fee-sized edge and did not,
      which is a genuine (if inconclusive) answer.

    An absent `powered` stamp is NOT read as weak: "we did not check" must never
    become "the test was too weak".

    Returns "not tested" - never "real" and never "inside its noise" - when the
    row predates the bar, because either of those would be a verdict this
    measurement never gave.
    """
    bar = _bar(row)
    if not bar:
        return "not tested", ""
    reading = str(bar.get("reading") or "")
    if reading in EDGE_REAL:
        return "real", "pos"
    if reading in EDGE_NOISE:
        # Only a measured "no" becomes the weak state. A budget of `None` means the
        # toll could not be priced, so the comparison never happened.
        if bar.get("powered") is False:
            return "too weak to judge", "warn"
        return "inside its noise", ""
    if reading in EDGE_LOSES:
        return "measurably loses", "neg"
    return "error bar unclear", ""


def _sibling_bars(rows: list[dict]) -> dict:
    """For each rule-and-chart cell, the reading that carries the widest error bar.

    A cell's headline reading is usually not one of them: only a handful of stored
    rows have a bar so far, and the bar lands on whichever stop distance was
    measured most recently rather than on whichever made the most money. Keeping
    the verdict beside the number (rather than swapping the number for it) is the
    point — the reader gets the money they came for AND the one fact that says
    what it is worth.
    """
    out: dict = {}
    for r in rows:
        if not r.get("net_edge"):
            continue
        if not ((r.get("scalp") or {}).get("metrics") or {}).get("trades"):
            continue
        key = (r.get("family"), str(r.get("timeframe")))
        best = out.get(key)
        if best is None or (r["net_edge"].get("n") or 0) > (best["net_edge"].get("n") or 0):
            out[key] = r
    return out


def _as_edge_alt(r: dict) -> dict:
    """The sibling reading's bar, stamped with the stop it was measured at."""
    edge = dict(r["net_edge"])
    edge["stop_atr"] = r.get("stop_atr")
    return edge


def edge_cell(row: dict) -> tuple[str, str]:
    """The verdict cell: this row's own bar, else the bar of a sibling reading.

    A cell shows the reading that made the most money, and only a handful of
    stored rows currently carry a bar — so most cells would read "not tested"
    even when the same rule on the same chart HAS been judged, at a different
    stop distance. Reporting that verdict (and naming the distance it differs
    from) is honest and useful; pretending the cell was never looked at is
    neither, and silently swapping in the worse reading would change the number
    the reader came for.

    Precedence is strict: a row's own bar always wins over a sibling's, so a
    judged number is never qualified with another variant's verdict.
    """
    if _bar(row):
        return edge_word(row)
    alt = row.get("edge_alt") or {}
    if not alt:
        return "not tested", ""
    text, cls = edge_word({"edge": alt})
    if text in ("not tested", "error bar unclear"):
        return text, cls
    return "%s (other stop)" % text, cls


def settle_text(row: dict) -> str:
    """What it would take for this test to be able to answer, in the row's own terms.

    "This makes $0.24 a trade" is unfalsifiable without knowing whether the
    sample is big enough. The bar knows: a mean of m with dispersion s needs
    (2s/m)^2 trades to clear two sigma, and the trades-per-day of the same run
    turns that into time.

    Two different sentences, because the two states are asking different things:

    * a rule whose test WAS able to see its own fee bill and found nothing is
      told how many trades would settle the question;
    * a rule whose test was never able to (mde above toll) is told how many
      trades it would take before the test could see an edge the size of the
      fees at all. That is not encouragement to keep running a loser - it is the
      reason the current reading cannot be called a loser.

    Silent for a rule already refuted: no number of trades changes the sign, and
    a count there would read as encouragement.
    """
    bar = _bar(row)
    if not bar:
        return ""
    reading = str(bar.get("reading") or "")
    have = row.get("trades") or bar.get("n") or 0
    per_day = row.get("per_day") or 0.0
    if reading in EDGE_NOISE and bar.get("powered") is False:
        # The power sentence: how many trades before this test could see a
        # fee-sized edge. Falls back to silence when the required count is
        # unknown - never to a made-up figure.
        need = bar.get("trades_for_toll")
        if not need:
            return ""
        return ("unconfirmed: with %s trades the smallest edge this test could have seen "
                "was %s times its own fee bill, so it would need about %s trades (%s) to "
                "see one that size"
                % (_count(have), _ratio(bar), _count(need),
                   _when(need, have, per_day)))
    if reading not in EDGE_NOISE:
        return ""
    need = bar.get("trades_to_show")
    if not need:
        return ""
    if need <= have:
        return "about %s trades would settle it and it has %s" % (_count(need), _count(have))
    return ("it would need about %s trades to settle the question, %s; it has %s"
            % (_count(need), _when(need, have, per_day), _count(have)))


def _ratio(bar: dict) -> str:
    """How many times its own fee bill the smallest detectable edge was, in plain words."""
    mde, toll = bar.get("mde_r"), bar.get("toll_r")
    if not mde or not toll:
        return "several"
    try:
        k = float(mde) / float(toll)
    except (TypeError, ZeroDivisionError, ValueError):
        return "several"
    if k < 10:
        return "%.1f" % k
    return "about %.0f" % k


def _spell(n: float) -> str:
    """One decimal under ten, a whole number above it: '1.2', '38'."""
    return ("%.1f" % n) if n < 10 else ("%.0f" % n)


def _plural(n: float, word: str) -> str:
    """'1 year' / '2 years' off the number that is actually printed.

    Read off the rounded figure, not the raw one, because that is what the reader
    sees: 1.04 years prints as "1.0" and must therefore read "1.0 year".
    """
    shown = float(_spell(n))
    return "%s %s" % (_spell(n), word if abs(shown - 1.0) < 1e-9 else word + "s")


def _when(need: float, have: float, per_day: float) -> str:
    """Turn a required trade count into time, at this rule's own rate of trading.

    Two defects were printed on 20 of this registry's readings (2026-12-04): the
    plural was appended unconditionally, so the column read "about 1 years at this
    rate of trading", and a rule needing more trades than a lifetime could supply
    printed "about 5,509 years", which is a number nobody can act on. Both are the
    wording of the one sentence that says a reading was never testable, so a typo
    there costs the credibility of the fact it carries.
    """
    days = (need / per_day) if per_day else 0.0
    if days >= 365 * 20:
        return "beyond 20 years at this rate of trading"
    if days >= 60:
        if days >= 365:
            return "about %s at this rate of trading" % _plural(days / 365, "year")
        return "about %s at this rate" % _plural(days / 30, "month")
    if days > 0:
        return "about %s at this rate" % _plural(days, "day")
    return "at an unstated rate of trading"


def _count(n: float | None) -> str:
    """Thousands separators and no decimal: '3,524', not '3524.0'."""
    try:
        return "{:,}".format(int(round(float(n))))
    except (TypeError, ValueError):
        return "an unknown number of"


def _spell_count(n: int) -> str:
    """A small count spelled out, for sentences. 'six', not '6'.

    The reports say 'one of the six stretches' because that is how a person says it;
    a bare numeral inside a sentence reads like a column value that leaked into
    prose. Only the small numbers that appear in these sentences are handled, and
    anything larger falls back to the digits (with thousands separators). Not
    `_spell`, which already exists above and formats a decimal.
    """
    words = {0: "no", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five",
             6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten",
             11: "eleven", 12: "twelve"}
    return words.get(int(n), _count(n))


def entry_word(row: dict) -> tuple[str, str]:
    """Did this rule's entries beat random ones? `(text, css class)`.

    The lab measured every row's entries against the same trades entered at
    arbitrary moments (wf.random_timing), but until now the only place that
    number lived was the registry. It is the one fact that changes what a loss
    means: "no better than random" says stop refining the rule, and "real but
    under the toll" says the entry works and the exit or the fee bill is the
    problem. A row measured before the control existed says so rather than
    being assumed either way.

    Accepts both the inventory's normalized `null` and the registry's raw
    `null_timing`, so the two report surfaces cannot read different fields and
    then disagree about the same measurement.
    """
    null = row.get("null") or row.get("null_timing") or {}
    if not null:
        return "not tested", ""
    reading = str(null.get("reading") or "")
    if reading == "clears the toll":
        return "beats the toll", "pos"
    if reading == "informative but under the toll":
        return "real, but the fees eat it", "neg"
    if reading == "worse than random":
        return "worse than random", "neg"
    if reading in NULL_NO_SKILL:
        return "no better than random", "neg"
    # An unrecognized reading (a control that errored, a bar version this file
    # does not know) must not be silently reported as "no better than random":
    # that is an assertion the measurement never made.
    return "timed, no verdict", ""


def reading_of(row: dict) -> str:
    """The raw verdict word the random-timing control produced, '' when it never ran.

    One reader for the field, so the inventory and the stand-up report cannot
    read `null`/`null_timing` differently and then disagree about one row.
    """
    null = row.get("null") or row.get("null_timing") or {}
    return str(null.get("reading") or "")


def luck_cut(row: dict) -> dict | None:
    """The leave-best-out re-grade this row may be quoted on, or None if it may not.

    One reader for one refusal, so the report cannot say something the gate would not.

    The stamp has two fields that matter here and only one of them used to be read:
    `shaky` (the rule's profit died when each stretch's best trades were removed) and
    `bar` (`wf.LUCK_VERSION`, the version of the test that produced it). The gate
    stopped trusting any stamp below the current version on 2026-12-05, because the
    old bar was not calibrated against a null: measured on 250 random-entry books with
    the live rule's own trade count, sides, holds, stop and toll, the old fold-count
    cut refused 30-50% of pure darts. `research.thin_record`, `crossval` and `wf`
    all refuse to read a pre-version stamp.

    The report did not. Every current sentence that quotes the cut — the caveat under
    the cleared table, the stretch column, the set-aside line — read `shaky` alone, so
    on the live registry 99 rows stored as `lucky` on a pre-v2 stamp were still printed
    as "loses money in every stretch once its best trades go", which is what a dart
    scores. On the current bar the two strongest of those cells are the supertrend
    readings at $1.36 a trade on 15-minute bars and $4.41 on hourly.

    Returns the evidence dict when the stamp is at the current bar AND says the record
    is thin, else None. An old stamp is "not checked", not "refused" — the same
    distinction the row's own grade already makes.
    """
    luck = row.get("luck")
    if not isinstance(luck, dict) or not luck.get("folds_total"):
        return None
    if luck.get("bar") != wf.LUCK_VERSION:
        return None
    if not luck.get("shaky"):
        return None
    return luck


def luck_thin(row: dict) -> bool:
    """Does this row's own current-bar re-grade say its profit is a few fills?"""
    return luck_cut(row) is not None


def _about_money(usd: float) -> str:
    """'a loss of about $2.24 a trade' — a form that reads after 'at'.

    Built here rather than through `plain.money`, whose output carries its own verb
    ("lost 25 cents") and therefore cannot follow a preposition. `plain.money` is
    now well formed below a cent too ("lost less than a cent", fixed 2026-12-05);
    this helper still exists because the verb is what it must not have, not
    because the amount's wording was broken.
    """
    if abs(usd) < 0.01:
        return "about nothing a trade"
    return "%s of about $%.2f a trade" % ("a loss" if usd < 0 else "a profit", abs(usd))


def _money_scale(row: dict) -> float | None:
    """Dollars per risk unit, from this row's own trades — never from another run.

    The leave-best-out re-grade is measured in risk units (one unit = the distance to
    the stop), while every sentence the owner reads is dollars. Both come off the same
    measurement, so dividing the two converts one into the other without borrowing a
    scale from a different rule or a different stop.

    The denominator is the rule's NET average per trade, rebuilt from its own fold
    record (net winnings over trades). Using the gross average would be the easy
    mistake and it is not small: here the fee bill is 8% of the winnings, so a dollar
    figure converted at the gross scale would overstate the loss by the same 8%.
    Returns None rather than a figure when the row cannot supply a net denominator.
    """
    m = ((row.get("scalp") or {}).get("metrics")) or {}
    npt = m.get("net_per_trade_usd")
    folds = row.get("folds") or []
    net_r = sum(float(f.get("sum_r_net") or 0.0) for f in folds)
    n = sum(float(f.get("trades") or 0.0) for f in folds)
    if npt is None or not n:
        return None
    net_avg = net_r / n
    if abs(net_avg) < 1e-9:
        return None
    return npt / net_avg


def _setting_key(row: dict) -> tuple:
    """What makes two readings "the same setting" of a rule: its knobs and its stop."""
    params = row.get("params") or {}
    return (json.dumps(params, sort_keys=True), float(row.get("stop_atr") or 0.0))


def _stamp_key(row: dict) -> str:
    """The write stamp, padded so a missing one sorts below any real date."""
    return str(row.get("ts") or "")


def _money_per_trade(row: dict) -> float:
    """What a stored reading made on a typical trade after costs, in dollars.

    Read from the row's own recorded metrics rather than re-graded, because the
    ladder in `_settled_setting` only has to ORDER readings that already cleared
    the bar; a missing figure sorts to the bottom instead of crashing the report.
    """
    m = ((row.get("scalp") or {}).get("metrics")) or {}
    got = m.get("net_per_trade_usd")
    if not isinstance(got, (int, float)) or isinstance(got, bool):
        return float("-inf")
    return float(got)


def _declared_knobs(family: str) -> set:
    """The knobs a rule is defined by, per `families.FAMILIES`; empty when unknown."""
    try:
        from . import families as families_mod
        spec = families_mod.FAMILIES.get(str(family))
    except Exception:
        return set()
    return set((spec[1] or {})) if spec else set()


def _declared_values(family: str) -> dict:
    """The VALUES a rule is defined with, per `families.FAMILIES`; empty when unknown.

    `_declared_knobs` answers which names the rule has; this answers what numbers
    they are set to. The difference is the defect this exists to close: a corridor
    of 400 bars is not the 200-bar corridor the `ema_channel` rule is declared as,
    and a supertrend at 6 times the swing is not the 3 the rule ships. Comparing
    key NAMES alone calls both of those "the rule", so the report claimed every row
    was quoted at the setting its rule is defined by while all three rows on the
    live board were quoted at a value the rule does not define. Measured 2026-12-06
    on the live registry: ema_channel 2h quoted a 400-bar corridor at $27.48 where
    the declared 200-bar corridor at the same stop made $10.85, and supertrend on
    1h and 15m were both quoted at 6x where their declared multiplier is 3.
    """
    try:
        from . import families as families_mod
        spec = families_mod.FAMILIES.get(str(family))
    except Exception:
        return {}
    return dict((spec[1] or {})) if spec else {}


def _at_rule_shape(row: dict, family: str | None = None) -> bool | None:
    """Is this reading the rule as declared, or a probe of it?

    True when the reading carries no knob the family does not declare AND every
    knob it does carry holds the value the family declares. False for a probe.
    None when the family is not in the registry — "no way to tell", never "not the
    rule", so a measured experiment that was never promoted cannot be mistaken for
    a neighbour of a rule that does not exist.
    """
    declared = _declared_values(family if family is not None else
                                str(row.get("family") or ""))
    if not declared:
        return None
    params = row.get("params") or {}
    if set(params) - set(declared):
        return False                      # a filter bolted on is not the rule
    for k, want in declared.items():
        if k not in params:
            continue
        got = params[k]
        if (isinstance(got, (int, float)) and isinstance(want, (int, float))
                and not isinstance(got, bool) and not isinstance(want, bool)):
            if abs(float(got) - float(want)) > 1e-9:
                return False
        elif got != want:
            return False
    return True


def _cell_rows(rows: list[dict]) -> dict:
    """(family, timeframe) -> the rows filed under it, built once per page.

    `_settled_setting` and `_settled_reading` both need "the rows for this cell" and both
    walked the whole registry to find them. The page renders ~1,000 cells against 11,285
    rows, so that was 11 million failed string conversions per render - measured
    2026-12-09 at 67-97s for a report that used to take 42s. The cost grew with the
    registry, which is the one thing the lab is supposed to do.
    """
    index: dict = {}
    for r in rows or []:
        index.setdefault((str(r.get("family")), str(r.get("timeframe"))), []).append(r)
    return index


def _settled_setting(rows: list[dict], key: tuple,
                     _cells: dict | None = None, _grades: dict | None = None) -> dict | None:
    """The reading of this cell that is the RULE, not one of its probes.

    A cell is not one setting. The queue measures a rule at its declared knobs and at
    the lab's base stop, then walks its stop grid, then probes its band width and ATR
    length around whatever it found, and each of those is a separate experiment stored
    as its own row. So "which reading is the rule" is a real question, and answering
    it with the newest stamp answers it wrongly (see `_anchor_reading`).

    The answer, in tiers, each tier taking the MIDDLE of the readings it holds:

      1. the rule's declared knobs AT the lab's base stop distance — a rule is its own
         shape measured the way every cell here starts out being measured;
      2. the rule's declared knobs at any stop — a stop walk is still the rule, just
         bet at a different distance;
      3. any reading at all — so a cell whose own shape has stopped clearing the bar
         keeps quoting the neighbour that does, rather than vanishing.

    The stop has to be part of the tier, and that is not cosmetic: the probe that
    caused this defect carries the SAME parameter dict as the rule and differs only in
    its stop distance, so a ranking that looks at params alone cannot tell them apart.
    Measured 2026-12-06 on the live registry — the 1-hour cell's probe at a 4x stop has
    params `{mult: 6, n: 10, arm: supertrend, max_bars: 0}`, byte-identical to the
    rule's own.

    Measured effect, replayed over the registry's own write order (2026-12-07):
    answering "which reading is the rule" with the newest stamp moved a quoted
    headline 19 times; with the best money, 7; with the middle, 6. The 19 includes
    supertrend on 1h reading $11.94, then $5.00, then $7.37 as band-width probes
    landed, with no trading change at any step. And the two neighbours this tiering
    was built to exclude are still excluded: the $4.41 reading was this rule with a
    strong-quarter entry filter bolted on, and the $7.09 reading was a 4x stop against
    $4.73 at the rule's own.

    Only rows the gate itself passes are candidates, so this can neither invent a
    qualification nor hide one; an empty set returns None, which callers read as "no
    opinion, keep the gate's row".

    Returns {"params", "stop_atr", "tier", "passing", "own", "settings", "low",
    "high"} or None. `settings`, `low` and `high` describe the ladder the middle was
    taken from — how many distinct settings of this rule clear the bar, and the worst
    and best money per trade among them — so the report can say when a quoted figure
    is the middle of a wide spread rather than the only reading that exists.
    """
    from . import grade as grade_mod

    declared = _declared_values(key[0])
    own = set(declared)
    passing = []
    _cands = (_cells.get(key) if _cells is not None else None)
    for r in (_cands if _cands is not None else (rows or [])):
        if _cands is None and (str(r.get("family")), str(r.get("timeframe"))) != key:
            continue
        if grade_mod._exit_arm_never_exercised(r) or grade_mod._registry_refuses(r):
            continue
        # grade() is the expensive part and is called once per row per cell; the same
        # row is graded again for every table on the page, so the result is memoised by
        # object identity for the life of one render.
        if _grades is not None:
            g = _grades.get(id(r))
            if g is None:
                try:
                    g = grade_mod.grade(r)
                except Exception:
                    g = {}
                _grades[id(r)] = g
        else:
            try:
                g = grade_mod.grade(r)
            except Exception:
                continue
        if g.get("passes"):
            passing.append(r)
    if not passing:
        return None

    def tier(r: dict) -> int:
        # Tiers match the rule's declared knob NAMES, not their values: a reading at a
        # 400-bar corridor and one at the declared 200 are the same "tier", so this
        # cannot tell the rule from a value-probe of it. That is deliberate and is why
        # `rule_shape_note` exists beside this: `_at_rule_shape` answers the value
        # question honestly and the report prints what the rule itself made whenever a
        # quoted row is a neighbour. Tightening THIS comparison instead was measured and
        # rejected the same day — it moved supertrend on 1h from its $8.14 reading to a
        # $6.68 session-filtered arm, i.e. it let a more decorated probe win the
        # headline, which is the very thing the tiering is here to prevent.
        declared = bool(own) and set(r.get("params") or {}) <= own
        at_base = abs(float(r.get("stop_atr") or 0.0) - BASE_STOP_ATR) < 1e-9
        if declared and at_base:
            return 0
        return 1 if declared else 2

    # Lowest tier wins; inside a tier the ladder below decides which reading speaks.
    best_tier = min(tier(r) for r in passing)
    pool = [r for r in passing if tier(r) == best_tier]

    # Which READING inside that tier speaks for the rule: the middle of it, not the
    # newest and not the best.
    #
    # Both of the obvious answers are wrong, and each was measured on this registry
    # (2026-12-07) before this line was written:
    #
    #   * the NEWEST row is arbitrary. A probe stamps later than the rule it probes,
    #     so the headline followed whatever was measured last: supertrend on 1h read
    #     $11.94 before the band-width probes landed, $5.00 after width 6.5, $7.37
    #     after width 5.5 — no trading change at any step. Replayed over the
    #     registry's own write order, "newest" moved a quoted headline 19 times;
    #   * the BEST row is the prize the search was holding out for. Choosing the
    #     top of a ladder after measuring the ladder is exactly the selection bias
    #     the deflated-Sharpe gate exists to punish, and it would print $11.94 for a
    #     rule whose fourteen measured settings range from $4.03 to $11.94.
    #
    # The middle of the ladder is neither. It is a real measured row (never an
    # average of them), it cannot be picked by a later probe, and it states what a
    # person would actually get from that rule rather than the best or the last
    # thing the queue happened to run. Same replay: 6 changes, against 19.
    #
    # Ties in money are broken by the newer stamp, so a genuine re-measurement of a
    # middle setting still refreshes its number instead of freezing it. On an EVEN
    # number of settings there are two middles and the lower one is taken, which is
    # the conservative half: with two readings the table quotes the worse of them,
    # never the better. Doctrine's reject-by-default applies to the quotation, not
    # only to the ship gate.
    by_setting = {}
    for r in pool:
        k = _setting_key(r)
        old = by_setting.get(k)
        if old is None or _stamp_key(r) > _stamp_key(old):
            by_setting[k] = r
    ladder = sorted(by_setting.values(),
                    key=lambda r: (_money_per_trade(r), _stamp_key(r)))
    best = ladder[(len(ladder) - 1) // 2] if ladder else max(pool, key=_stamp_key)
    return {"params": best.get("params"), "stop_atr": float(best.get("stop_atr") or 0.0),
            "tier": tier(best), "passing": len(passing), "own": declared,
            "settings": len(ladder), "low": _money_per_trade(ladder[0]) if ladder else None,
            "high": _money_per_trade(ladder[-1]) if ladder else None}


def _anchor_reading(cell: dict, rows: list[dict], settled: dict | None = None) -> dict | None:
    """The reading of a cleared cell that the table should quote.

    THE DEFECT THIS FIXES (measured 2026-12-06). `grade.board` keeps one row per
    rule and chart and keeps the NEWEST one. That was right when the only rows a
    cell had were re-runs of the same experiment, and it is wrong the moment the
    lab probes a neighbourhood: a neighbour at a different stop or band width is a
    different experiment, it is stamped later, and it silently becomes the headline.
    Measured on the live registry: probing the 1-hour cell's neighbourhood moved the
    board's $8.14 a trade to $7.09 taken at a 4x stop, and the stretch count from
    5 of 6 to 6 of 6, with no trading change at all. A reader cannot tell which
    setting a row was measured at, and a rule that has not changed appears to
    improve or decay every time a neighbour is measured.

    So the cell is asked which of its readings is the rule rather than a probe (see
    `_settled_setting`), and that reading is what the table quotes. A probe at a
    different stop or shape can no longer displace the rule's own number, while a
    genuine re-measurement of the rule still can, because the newest row inside the
    rule's own tier is the one chosen.

    Invariants, because a ranking that picks rows is dangerous:

    * candidates are filtered by the gate's own per-row predicate, so this can only
      choose among readings that already clear the bar — it can never put a failing
      row on the table, nor hide a passing cell;
    * an empty candidate set returns None and the caller keeps the gate's row. The
      lowest tier is a preference between readings of a cell that already clears the
      bar, never a veto on the cell.
    """
    from . import grade as grade_mod

    key = (cell.get("rule"), str(cell.get("timeframe")))
    home = settled if settled is not None else _settled_setting(rows, key)
    cands = []
    for r in rows or []:
        if (str(r.get("family")), str(r.get("timeframe"))) != key:
            continue
        if grade_mod._exit_arm_never_exercised(r) or grade_mod._registry_refuses(r):
            continue
        try:
            g = grade_mod.grade(r)
        except Exception:
            continue
        if not g.get("passes"):
            continue
        cands.append((r, g))
    if not cands:
        return None
    if home is None:
        best = max(cands, key=lambda rg: (str(rg[0].get("ts") or ""),
                                          rg[1].get("annual_return_pct") or 0.0))
    else:
        at_home = [rg for rg in cands if _setting_key(rg[0]) == (json.dumps(home["params"],
                                                                           sort_keys=True),
                                                                 home["stop_atr"])]
        if not at_home:
            # Cannot happen while `_settled_setting` picks from the same passing rows,
            # but a caller may hand in a stale setting. Keep the gate's row and mark it
            # so the report says the quoted reading is not the rule's own shape.
            return {"row": None, "home": home, "moved": True}
        best = max(at_home, key=lambda rg: (str(rg[0].get("ts") or ""),
                                            rg[1].get("annual_return_pct") or 0.0))
    r, g = best
    return {"row": r, "grade": g, "home": home, "moved": False}


def _anchored_board(passed: list[dict], rows: list[dict]) -> list[dict]:
    """The cleared cells, each quoting the reading taken at its own settled setting.

    See `_anchor_reading` for the defect this closes. Every figure the table prints
    is re-stamped from the chosen row — money per trade, per week, the total, the
    yearly return, the stretch count and the newest-stretch reading — because a row
    whose money came from one setting and whose stretch count came from another
    would be the same class of error one level down.

    A cell whose settled setting no longer clears the bar keeps the gate's own row:
    the anchor is a preference about WHICH reading is the rule, never a veto on the
    rule itself.

    Cells are left in the gate's own order (best yearly return first) unless a
    chosen reading changes the ranking, which can only happen when the quoted
    setting differs from the newest one; the list is re-sorted so the table cannot
    claim to be best-first and then not be.
    """
    settled = {}
    out = []
    for c in passed:
        key = (c.get("rule"), str(c.get("timeframe")))
        home = settled.get(key)
        if key not in settled:
            home = _settled_setting(rows, key)
            settled[key] = home
        pick = _anchor_reading(c, rows, home)
        if not pick or not pick.get("row"):
            # No opinion, or a caller handed in a setting that no longer passes: keep
            # the gate's own row rather than blanking a cell that clears the bar.
            out.append(c)
            continue
        r, g = pick["row"], pick["grade"]
        v = r.get("venue") if isinstance(r.get("venue"), dict) else {}
        out.append({**c,
                    "trades": g.get("trades"),
                    "trades_per_week": g.get("trades_per_week"),
                    "net_per_trade_usd": g.get("net_per_trade_usd"),
                    "total_return_pct": g.get("total_return_pct"),
                    "annual_return_pct": g.get("annual_return_pct"),
                    "folds": g.get("folds"),
                    "newest_stretch": g.get("newest_stretch"),
                    "params": r.get("params"),
                    "stop_atr": r.get("stop_atr"),
                    "verdict": c.get("verdict"),
                    "exit_fill": v.get("exit_fill") or c.get("exit_fill") or "taker",
                    "measured_at": r.get("ts") or "",
                    "anchored": {**pick["home"], "was_at": c.get("measured_at") or "",
                                 "was_usd": c.get("net_per_trade_usd"),
                                 "was_stop": c.get("stop_atr")}})
    out.sort(key=lambda g: -(g.get("annual_return_pct") or 0))
    return out


def rule_shape_cells(passed: list[dict]) -> set:
    """The (rule, chart) cells whose quoted reading is not the rule as declared.

    Split out so the other sentences on the page can skip them: one rule is told one
    way, and this is the stronger fact about a cell.
    """
    out = set()
    for c in passed or []:
        key = (c.get("rule"), str(c.get("timeframe")))
        declared = _declared_values(str(key[0]))
        if not declared:
            continue
        if not _at_rule_shape({"params": c.get("params"), "family": key[0]}, key[0]):
            out.add(key)
    return out


def rule_shape_note(passed: list[dict], rows: list[dict]) -> str:
    """Say when the table's number is a neighbour of the rule, not the rule itself.

    THE DEFECT THIS FIXES (measured 2026-12-06 on the live registry). The caption
    above the table read "each measured at the setting that rule is defined by" and
    that was false for ALL THREE rows on it. `_settled_setting` chose "the rule" by
    asking whether a reading's knob NAMES were a subset of the family's declared
    names — so a 400-bar corridor qualified as the 200-bar corridor rule, and a
    supertrend at 6 times the swing qualified as the 3 the family ships. Every row
    the owner reads was therefore a probe with the rule's label on it:

      * ema channel on 2h: $27.48 at a 400-bar corridor. The declared 200-bar
        corridor at the same 2x stop made $10.85;
      * supertrend on 1h: $6.68 at 6x. The declared 3x multiplier, at every stop
        this lab has measured it, made at most 43 cents a trade;
      * supertrend on 15m: $1.36 at 6x. The declared 3x multiplier LOSES money —
        19-22 cents a trade across four stops.

    That second fact is the one a reader cannot recover from the table, and it is
    the difference between "this rule works" and "a setting of this rule works".
    A number quoted from a neighbour is not wrong, but leaving the neighbour's name
    on it is, so this says which it is in dollars: what the rule as defined made,
    and whether that clears the bar.

    Silent when every quoted row IS the rule as declared, which is the state the
    caption describes and the one where a sentence would be noise. Returns '' for
    an empty board.

    "Made" here means the best per-trade reading at the declared shape across every
    stop this lab has measured it at, because a stop walk is still the rule: the
    shape is what the rule is made of, and the stop is how much is bet on it. A
    reading that loses money is reported as the loss, never suppressed — an
    absent "it lost" reads as "it works".
    """
    from . import grade as grade_mod

    moved = []
    for c in passed or []:
        key = (c.get("rule"), str(c.get("timeframe")))
        declared = _declared_values(str(key[0]))
        if not declared:
            continue                       # not a rule this lab declares; no claim
        if _at_rule_shape({"params": c.get("params"), "family": key[0]}, key[0]):
            continue                       # the row IS the rule; nothing to explain
        # Compare at the SAME stop the quoted row was measured at, so the difference the
        # sentence reports is the knob's and not a stop walk's. Falling back to every
        # stop only when the declared shape was never measured at this one.
        want_stop = c.get("stop_atr")
        best, best_any = None, None
        for r in rows or []:
            if (str(r.get("family")), str(r.get("timeframe"))) != key:
                continue
            if grade_mod._exit_arm_never_exercised(r):
                continue
            if not _at_rule_shape(r, key[0]):
                continue
            try:
                g = grade_mod.grade(r)
            except Exception:
                continue
            if not g.get("trades") or g.get("net_per_trade_usd") is None:
                continue
            same_stop = (isinstance(want_stop, (int, float))
                         and abs(float(r.get("stop_atr") or 0.0)
                                 - float(want_stop)) < 1e-9)
            if same_stop and (best is None
                              or g["net_per_trade_usd"] > best[0]):
                best = (g["net_per_trade_usd"], g, r)
            if best_any is None or g["net_per_trade_usd"] > best_any[0]:
                best_any = (g["net_per_trade_usd"], g, r)
        moved.append((c, best or best_any, declared, best is None))
    if not moved:
        return ""


    def name(c: dict) -> str:
        return "%s on %s bars" % ((c.get("rule") or "this rule").replace("_", " "),
                                  _tf(str(c.get("timeframe"))))

    def stop_words(stop) -> str:
        # `plain.money` is not the only place a half has to survive: "%.0f" turned a
        # 1.5x stop into "2 times", which names a distance this lab never measured.
        if not isinstance(stop, (int, float)):
            return "at its measured stop"
        mult = ("%.1f" % float(stop)).rstrip("0").rstrip(".")
        return "at %s times the market's typical bar-to-bar swing" % mult

    named = []
    for c, best, _declared, borrowed_stop in moved[:3]:
        now = plain.money(c.get("net_per_trade_usd"))
        if best is None:
            named.append("%s %s on a typical trade, and the rule as this lab defines it "
                         "has not been measured at enough trades to report"
                         % (name(c), now))
            continue
        usd, g, r = best
        # `plain.money` carries its own verb, so every branch below reads "<it> %s"
        # with no verb of its own — the first draft wrote "made made $27.48".
        where = stop_words(r.get("stop_atr"))
        if borrowed_stop:
            where += " (the declared setting was never measured at the stop the table's " \
                     "row used)"
        if usd <= 0:
            named.append("%s %s on a typical trade, but at the setting the rule is defined "
                         "by it %s %s: what the table shows is a better setting of this "
                         "rule, not the rule"
                         % (name(c), now, plain.money(usd), where))
            continue
        refused = False
        try:
            from . import grade as grade_mod
            refused = grade_mod._registry_refuses(r)
        except Exception:
            refused = False
        if not g.get("passes"):
            verdict_word = "which is too slow to clear the bar on its own"
        elif refused:
            # Passing the numbers is not the lab standing behind it. The registry's
            # own count is the honest claim: ema channel's declared 200-bar corridor
            # passes the numeric bar at a 1.5x stop and still won money in only five
            # of the six stretches, and "clears the bar" would hide exactly that.
            # The count is the MONEY one, the same unit the table's stretch column
            # prints, so the sentence and the row cannot disagree.
            money = _row_money_count(r)
            tot = r.get("folds_total") or 0
            verdict_word = ("but it won money in only %d of its %d stretches, so the lab "
                            "does not stand behind it" % (money, tot)
                            if isinstance(money, int) and tot else
                            "but the lab does not stand behind it on its own record")
        else:
            verdict_word = "which does clear the bar"
        named.append("%s %s on a typical trade; the rule as this lab defines it %s %s, %s"
                     % (name(c), now, plain.money(usd), where, verdict_word))

    # The lead states the TOTAL once, then names the rows; when it names fewer than
    # the total it says which part of the total it is naming. The first draft wrote
    # "4 rows ... and 1 more row the same way", which reads as five: the count was the
    # total and the tail re-counted part of it (caught in the live report, 2026-12-07).
    total = len(moved)
    shown = min(total, 3)
    lead = ("One row in that table was measured at a setting the rule is not defined by"
            if total == 1 else
            "%d rows in that table were measured at a setting the rule is not defined by"
            % total)
    if total > shown:
        lead += ". %s of them:" % ("Three" if shown == 3 else
                                  "One" if shown == 1 else str(shown))
    return ("%s %s. A setting the rule is not defined by is a different bet, so read "
            "the number as a setting's result and not as the rule's."
            % (lead, "; ".join(named)))


def setting_moved_note(passed: list[dict], already_named: set | None = None) -> str:
    """Say when a row quotes a setting other than its own — and why.

    Now that the table quotes the rule at its settled setting, a row can differ from
    the newest passing reading of the same cell in two ways, and they need different
    words because they call for different trust:

    * the row IS the rule's own setting and the newest reading was a probe at another
      stop distance — a different bet, not a newer reading of the same one;
    * the rule's own setting has stopped clearing the bar, so the row that stands is
      a neighbour. That is a real warning: the setting the rule is made of no longer
      pays, and what the table shows is the best of its neighbours.

    Silence would leave a reader who saw both numbers unable to reconcile them.

    Prints nothing when every quoted reading IS the newest one, which is the common
    case and the one where the sentence would be noise.

    Up to three rows are named, with both dollar figures, because the whole point of
    the sentence is that the reader can check the move against the numbers he was
    shown before.

    `already_named` is the set of (rule, chart) cells another sentence on the same
    page has already named. One rule is told one way: when `rule_shape_note` says a
    cell's number came from a setting the rule is not defined by, that is the
    stronger and more actionable fact, and this stop-distance note must not describe
    the same cell a second time. Measured 2026-12-06: supertrend on 1h was named in
    both, which the live one-story check caught.
    """
    moved = []
    for c in passed or []:
        if already_named and (c.get("rule"), str(c.get("timeframe"))) in already_named:
            continue
        a = c.get("anchored") or {}

        was, now = a.get("was_usd"), c.get("net_per_trade_usd")
        if was is None or now is None:
            continue
        if (abs(float(was) - float(now)) < 0.005
                and abs(float(a.get("was_stop") or 0) - float(c.get("stop_atr") or 0)) < 1e-9):
            continue
        moved.append((c, was, now, False))
    if not moved:
        return ""
    def name(c: dict) -> str:
        return "%s on %s bars" % ((c.get("rule") or "this rule").replace("_", " "),
                                  _tf(str(c.get("timeframe"))))
    def at(c: dict) -> str:
        stop = ((c.get("anchored") or {}).get("stop_atr"))
        if not isinstance(stop, (int, float)):
            return "at its own setting"
        # A half has to survive here too: "%.0f" printed a 1.5x stop as "2 times".
        mult = ("%.1f" % float(stop)).rstrip("0").rstrip(".")
        return " at %s times the market's typical bar-to-bar swing" % mult

    kept = [m for m in moved if not m[3]]
    parts = []
    if kept:
        named = []
        for c, was, now, _ in kept[:3]:
            named.append("%s %s on a typical trade%s; its newest measurement, at a "
                         "different stop distance, %s"
                         % (name(c), plain.money(now), at(c), plain.money(was)))
        more = "" if len(kept) <= 3 else (", and %d more row%s the same way"
                                          % (len(kept) - 3, "" if len(kept) - 3 == 1 else "s"))
        # This sentence used to say the quoted setting was "the setting the rule is
        # defined by", which is a claim `rule_shape_note` now makes honestly and this
        # one must not make at all: it anchors on the settled reading of the cell,
        # and that reading can itself be a setting the rule does not define.
        parts.append("%s: %s%s. A different stop distance is a different bet, not a "
                     "newer reading of the same one, so the table quotes the same setting "
                     "each time rather than letting a freshly probed neighbour rewrite "
                     "the headline."
                     % ("One row in that table carries a different stop distance from the "
                        "newest measurement of the same rule" if len(kept) == 1 else
                        "%d rows in that table carry a different stop distance from the "
                        "newest measurement of the same rule" % len(kept),
                        "; ".join(named), more))
    return " ".join(parts)


def _venue_arm(row: dict) -> tuple:
    """How this reading's trades were paid for: entry, exit, maker rule, and the exit rule.

    The exit rule is part of the arm and was missing. `loop._cost_key` already treats
    a script-computed take-profit as part of a run's identity — a target exits on a
    different bar, so its trades are not the same trades — but this tuple did not, so
    a take-profit run and a no-target run of the same setting were the same "arm"
    here. Measured 2026-12-07, on the live board: the flagship rule's "one step away"
    figure moved from **$12.82** to **$4.84** while the rule itself did not change,
    because a 30-ATR-target probe of the identical setting landed in the neighbour
    pool under the same key and then won the newest-row tie-break. The $4.84 was a
    real reading of a *different bet*, quoted as the neighbour of the bet on the
    board — exactly the "a number taken a different way is not this row's neighbour"
    that this function's caller promises not to do.
    """
    v = row.get("venue") or {}
    return (v.get("entry_fill") or "taker", v.get("exit_fill") or "taker",
            v.get("maker_fill") or "touch",
            float(v.get("take_profit_atr") or 0.0))


def _era_days(row: dict) -> float:
    """How many days of history this reading was measured over."""
    return float(((row.get("scalp") or {}).get("metrics") or {}).get("span_days") or 0.0)


def _fill_words(arm: tuple) -> str:
    """How a trade was entered, in words that say what the assumption costs."""
    entry, _exit, maker = arm
    if entry != "maker":
        return "a market entry that pays the taker fee"
    if str(maker).lower().startswith("through"):
        return ("a resting entry that fills only when the price trades through it (the "
                "strict form of the maker fill)")
    return ("a resting entry that fills as soon as the price touches it (the generous "
            "form of the maker fill)")


def _measured_neighbours(rows: list[dict], row: dict) -> dict:
    """What this row's own one-step-away settings actually made, from stored readings.

    A cleared row's figure is one point. Whether it is a rule or a landing spot is
    decided by its neighbours, and the lab already owns both halves of that
    question: `wf.neighbours` is the one-step definition drawn from the queue's own
    grid (so this cannot invent a range the search never walks), and
    `wf.SURFACE_MIN_RETENTION` is the share of the centre's edge a neighbour must
    keep for the point to count as a region.

    Only readings made the same way are comparable, so a neighbour must sit on the
    same fill arm and the same stretch of history: a "$15.03" taken on a different
    entry assumption or over a different tape is not this row's neighbour, and
    quoting it as one would be the report inventing a comparison.

    Returns {"steps": [labels], "measured": [(label, row)], "same_shape": row|None}
    where `same_shape` is the identical config on a DIFFERENT fill, when one exists
    — the honest anchor for a row whose own fill was rarely used.
    """
    fam, tf = row.get("family"), str(row.get("timeframe"))
    stop = float(row.get("stop_atr") or 0.0)
    arm, era = _venue_arm(row), _era_days(row)
    try:
        steps = [s for s in (wf.neighbours(fam, row.get("params"), stop) or [])
                 if isinstance(s, dict) and "params" in s]
    except Exception:                        # a family with no declared grid
        steps = []

    pool: dict = {}
    same_shape = None
    for x in rows or []:
        if x.get("family") != fam or str(x.get("timeframe")) != tf:
            continue
        m = ((x.get("scalp") or {}).get("metrics")) or {}
        if (m.get("trades") or 0) < MIN_TRADES or m.get("net_per_trade_usd") is None:
            continue
        if era and abs(_era_days(x) - era) > max(45.0, 0.1 * era):
            continue                       # measured over a different tape
        key = _setting_key(x)
        if _venue_arm(x) == arm:
            old = pool.get(key)
            if old is None or str(x.get("ts") or "") > str(old.get("ts") or ""):
                pool[key] = x
        elif key == _setting_key(row):
            # The identical settings, paid for a different way.
            if same_shape is None or str(x.get("ts") or "") > str(same_shape.get("ts") or ""):
                if _venue_arm(x)[2] != arm[2]:
                    same_shape = x

    measured, unmeasured = [], []
    for s in steps:
        got = pool.get(_setting_key(s))
        if got is None:
            unmeasured.append(s.get("label") or "")
        else:
            measured.append((s.get("label") or "", got))
    return {"steps": [s.get("label") or "" for s in steps], "measured": measured,
            "unmeasured": [u for u in unmeasured if u], "same_shape": same_shape}


def _knob_words(label: str) -> str:
    """A neighbour's grid label as a person would say it: 'n=7' -> 'the band width at 7'.

    The labels come from `wf.neighbours` and are programmer shorthand ('mult=5.0',
    'stop=3xATR', 'exit_n=10'). A report meant for a layman cannot print them, and
    leaving them out is not an option either — the sentence is telling the reader
    WHICH setting made the number, so the knob has to be named.
    """
    knob, _, value = str(label).partition("=")
    value = value.strip()
    try:
        if abs(float(value) - round(float(value))) < 1e-9:
            value = "%d" % round(float(value))
    except ValueError:
        pass
    names = {
        "mult": "the band width at",
        "n": "the swing lookback at",
        "stop": "the stop at",
        "stop_atr": "the stop at",
        "length": "the corridor length at",
        "exit_n": "the exit structure width at",
        "max_bars": "the time limit at",
        "touch": "the number of touches at",
        "topq": "the top-quartile cut at",
        "flips": "the flip count at",
        "flip_look": "the flip lookback at",
        "wait": "the waiting bars at",
        "loc_q": "the entry position cut at",
        "strength_min": "the strength threshold at",
        "session_from": "the session start at",
        "session_to": "the session end at",
        "gate_tf": "the trend chart at",
        "gate_pivot": "the trend swing width at",
        "htf_ema_len": "the higher-timeframe average at",
        "arm": "the trigger style at",
        "gate": "the trend filter at",
        "structure": "the structure reading at",
        "session": "the session filter at",
        "entry_loc": "the entry position at",
        "strength": "the strength gate at",
        "htf_ema": "the higher-timeframe trend at",
    }
    if knob in ("stop", "stop_atr"):
        mult = value.rstrip("xATR").replace("xATR", "")
        return "the stop at %s times the market's typical bar-to-bar swing" % mult
    if knob == "arm":
        return "the trigger style set to %s" % ("the band control" if value == "band"
                                                else "the trend line itself")
    phrase = names.get(knob, "the %s setting at" % knob.replace("_", " "))
    return "%s %s" % (phrase, value)


def _plain_share(share: float) -> str:
    """A fraction of a number, in the short words a person uses: 'half', 'a third'.

    The sentence is about how much of a headline survives a step to the next setting.
    Printing '54.7%' there invites a reader to treat a rounded ratio between two
    averages as a precise fact about money, and 55% of a dollar is not what the owner
    acts on — the dollar figure beside it is. So the share is given roughly and the
    dollars exactly. Kept short because it sits inside a table cell, where the wide
    "about four fifths of it" pushed the row past the column.
    """
    for edge, words in ((0.95, "nearly all"), (0.8, "most"), (0.65, "two thirds"),
                        (0.45, "half"), (0.3, "a third"), (0.15, "a sixth"),
                        (0.05, "a twentieth")):
        if share >= edge:
            return words
    return "almost none"


def neighbour_cell(cell: dict, rows: list[dict]) -> tuple[str, str]:
    """The one-step-away reading for a cleared table row: `(text, css class)`.

    THE DEFECT THIS FIXES (measured 2026-12-07 on the live registry). Every figure in
    that table is a single setting, and nothing on the page said whether it survives a
    step either side — the difference between a rule and the one grid step the search
    happened to land on. Two of the four live rows had never been measured next to
    anything at all:

      * supertrend on 1h bars reads $11.94 a trade — the strongest number on the page
        and the only row on it using the strict maker fill. Only 5 of 8,087 distinct
        measurements were taken that way, so no neighbouring setting of that rule
        exists at that fill;
      * ema channel on 2h reads $27.48 and the closest measured setting beside it
        makes $15.03, keeping about half;
      * swing structure on 2h reads $6.93 and its worst measured neighbour makes
        $2.43, so a third of it depends on the exact exit width.

    This is a column rather than a sentence on purpose. The page already carries five
    other caveats about these same rows, each naming them, and the suite holds a rule
    that one row is never described twice (`one-story:live-cell-told-once`). A fact
    that belongs to one number belongs beside that number.

    The absence is printed as an absence — "not measured" — never as a pass: a row
    nobody probed is not a row that held up. Returns ("not measured", "") when the row
    cannot be found at all, so a missing source is not read as a result either.
    """
    r = _source_row(cell, rows)
    made = cell.get("net_per_trade_usd")
    if not r or made is None:
        return "not measured", ""
    nb = _measured_neighbours(rows, r)
    if not nb["measured"]:
        return "not measured", "warn"
    label, worst = min(
        nb["measured"],
        key=lambda t: (((t[1].get("scalp") or {}).get("metrics") or {})
                       .get("net_per_trade_usd") or 0))
    theirs = (((worst.get("scalp") or {}).get("metrics") or {}).get("net_per_trade_usd"))
    if theirs is None:
        return "not measured", "warn"
    if theirs <= 0:
        return "loses money (%s)" % _money_amount(theirs), "neg"
    share = (theirs / made) if made else 0.0
    text = "%s, %s of it" % (_money_amount(theirs), _plain_share(share))
    return text, ("neg" if share < wf.SURFACE_MIN_RETENTION else "pos")


def neighbour_bar_note(rows: list[dict] | None = None) -> str:
    """What the 'one step away' column means, and why its blank cells matter.

    One sentence, and it names no rule: the column above already does, and the suite
    refuses a page that describes the same rule-and-chart cell twice. Read off the
    live registry so the bar it quotes is the bar the site uses rather than a number
    written into the prose.
    """
    rows = research.load() if rows is None else rows
    try:
        from . import grade as grade_mod
        board = grade_mod.board(rows)
    except Exception:                        # a broken gate must not blank the report
        return ""
    if not board:
        return ""
    how = ("the neighbouring stop distance or a one-notch turn of the rule's own dial")
    return ("\"One step away\" is the worst thing this rule made at the nearest setting "
            "beside the one quoted, on the same entry assumption and over the same years, "
            "so the two numbers are comparable: %s. About half or better means the edge "
            "is a region and the number is not a fluke of the dial; much less means the "
            "figure depends on landing on exactly that setting. \"Not measured\" means "
            "nobody has run the test, which is not a clean bill of health." % how)


def _source_row(cell: dict, rows: list[dict]) -> dict | None:
    """The stored measurement a cleared board row was computed from.

    `grade.board` collapses the registry to one row per rule and chart and stamps the
    timestamp it kept; the leave-best-out evidence lives on that exact row and is not
    copied onto the board's summary. Looking it up by stamp (and, for a caller that
    supplies no stamp, by the same stop distance) keeps the caveat attached to the
    measurement it describes rather than to whichever reading of the same cell is
    nearest in the file.
    """
    want_ts = cell.get("measured_at") or ""
    for r in rows or []:
        if (str(r.get("family")), str(r.get("timeframe"))) != (cell.get("rule"),
                                                               str(cell.get("timeframe"))):
            continue
        if want_ts:
            if (r.get("ts") or "") == want_ts:
                return r
            continue
        if abs(float(r.get("stop_atr") or 0) - float(cell.get("stop_atr") or 0)) < 1e-9:
            return r
    return None


def _wins_phrase(cell: dict, rows: list[dict] | None = None) -> str:
    """'won money in 5 of its 6 stretches', off the reading's own money count.

    The board row carries the gate's count as "5/6", and that count is in per-risk
    units. This sentence says "won money", so it must use the count in money: on
    `sma_cross` 5m at an 8x stop the two read 2 of 6 and 1 of 6 on the same fills.
    The stored measurement is looked up by its stamp (`_source_row`) and its
    `folds_positive_money` is preferred, falling back to the gate's count for rows
    that predate the money twin. An unparsable or absent count falls back to
    "clears the bar on its stretch record" rather than inventing a number.
    """
    src = _source_row(cell, rows) if rows else None
    money = (src or {}).get("folds_positive_money")
    tot = (src or {}).get("folds_total")
    if isinstance(money, int) and tot:
        return "won money in %d of its %d stretches" % (money, int(tot))
    raw = str(cell.get("folds") or "")
    if "/" in raw:
        pos, _, total = raw.partition("/")
        try:
            return "won money in %d of its %d stretches" % (int(pos), int(total))
        except ValueError:
            pass
    return "clears the bar on its stretch record"


def cleared_stretch_text(cell: dict, rows: list[dict] | None) -> str:
    """The stretch count for a strategy that cleared the bar, in money where known.

    The gate passes a row on `folds_positive`, a per-risk count, but the table it
    appears in prints dollars per trade — so the count in that table has to be the
    dollar count when the measurement carries one, or the row tells two stories at
    once. Falls back to the gate's own "n/total" for rows older than the money twin,
    which is the only record those rows have.
    """
    src = _source_row(cell, rows) if rows else None
    money = (src or {}).get("folds_positive_money")
    tot = (src or {}).get("folds_total") or cell.get("folds_total")
    if isinstance(money, int) and tot:
        return "%d/%d" % (money, int(tot))
    return str(cell.get("folds") or "")


def best_few_trades_note(passed: list[dict], rows: list[dict]) -> str:
    """Whether the cleared strategies still pay once each stretch's best trades go.

    The table of strategies that clear the bar shows "won in 5 of 6 stretches" and
    stops there. Every measurement also carries a second, harsher test — drop the top
    twentieth of each stretch's trades and re-grade — and nothing read it here, so
    the strongest claim in the report was printed without the one fact that
    qualifies it. Measured 2026-12-04 on the live registry: supertrend on 15m bars
    reads 5 of 6 stretches won, and its own stored re-grade says that once its best
    74 of 1,452 trades are removed it loses money in all 6.

    Four states, because they call for different words:

    * shaky — the profit sits in a handful of trades, and the sentence says how many
      trades and what is left per trade in dollars;
    * holds — still positive without its best trades, which is worth saying out loud
      because it is the difference between a rule and a lottery;
    * not refused, but still negative without its best trades — the calibrated bar
      asks only whether the cut hurts THIS rule more than a random book of the same
      shape, and a rule can clear that bar while its post-cut reading is a loss.
      Measured 2026-12-09 on the live registry: all five rows on the cleared table
      carry a negative post-cut reading (-0.19 to -0.38 a trade) and the page still
      said they "still made money". This state quotes the rule's own post-cut loss
      beside the random book's, which is the comparison the test actually makes;
    * no stamp — an older measurement that predates the test. Absence of the test is
      reported as untested, never as a pass.

    Returns '' for an empty board, so nothing renders a sentence about nothing.
    """
    if not passed:
        return ""
    shaky, holds, no_kept, unchecked = [], 0, [], 0
    for c in passed:
        r = _source_row(c, rows)
        raw = (r or {}).get("luck")
        current = (isinstance(raw, dict) and raw.get("folds_total")
                   and raw.get("bar") == wf.LUCK_VERSION)
        if not current:
            # No current-bar stamp: "not checked" rather than a pass, and not a
            # refusal either. This sentence used to read `shaky` alone, so a row
            # graded on the pre-null bar (99 of them on the live registry) was still
            # printed as losing money in every stretch once its best trades went —
            # a reading a pure dart also produces.
            unchecked += 1
            continue
        luck = luck_cut(r or {})
        if luck is None:
            # Not refused: the cut does not hurt this rule more than a random book of
            # the same shape. That is NOT the same as keeping its money, and the
            # sentence below used to have no separate word for the difference —
            # measured 2026-12-09 on the live registry, all five rows on the cleared
            # table carry a NEGATIVE kept_r (-0.19 to -0.38 a trade after the cut) and
            # the page still said they "still made money".
            kept_r = ((r or {}).get("luck") or {}).get("kept_r")
            if isinstance(kept_r, (int, float)) and kept_r > 0:
                holds += 1
            else:
                no_kept.append((c, r or {}, kept_r))
            continue
        name = "%s on %s bars" % ((c.get("rule") or "this rule").replace("_", " "),
                                  _tf(str(c.get("timeframe"))))
        kept = luck.get("folds_positive")
        total = luck.get("folds_total")
        removed, n = luck.get("removed"), c.get("trades")
        how_many = ("" if not removed or not n else
                    "the best %s of its %s trades away" % (_count(removed), _count(n)))
        how_many = how_many or "each stretch's best trades away"
        scale = _money_scale(r or {})
        kept_r = luck.get("kept_r")
        at = ""
        if scale is not None and isinstance(kept_r, (int, float)):
            at = ", which is %s" % _about_money(float(kept_r) * scale)
        # The raw record, in the same words the table's column uses. Read off the
        # board row's own count so the two cannot print different numbers, and
        # spelled out because "5/6" is shorthand in a sentence meant for a person.
        raw = _wins_phrase(c, rows)
        shaky.append("%s %s as measured; take %s and it loses money in every "
                     "stretch%s." % (name, raw, how_many, at))
    parts = list(shaky)
    if holds:
        parts.append("%d of these profits survived that test — take each stretch's best "
                     "trades away and %s still made money."
                     % (holds, "it" if holds == 1 else "they"))
    if no_kept:
        # Not refused by the calibrated cut, and still in the red after it. The old
        # sentence folded this into `holds` and claimed the money was still there.
        #
        # Named per row it would tell the same cell's story twice — the cleared table
        # and the cross-asset line both say "supertrend on 15m bars", and the board's
        # own invariant is that a rule on a chart is described once. So the caveat
        # quotes the range and lets the table above carry the names.
        usd = []
        for _c, r, kept_r in no_kept:
            scale = _money_scale(r)
            if scale is not None and isinstance(kept_r, (int, float)):
                usd.append(abs(float(kept_r) * scale))
        whose = "its" if len(no_kept) == 1 else "their"
        if usd:
            lo, hi = min(usd), max(usd)
            if len(no_kept) == 1:
                said = ("One of these did not keep %s money once each stretch's best "
                        "trades went: after the cut it is a loss of about $%.2f a trade."
                        % (whose, lo))
            else:
                said = ("%d of these did not keep %s money once each stretch's best "
                        "trades went: after the cut they are a loss of about $%.2f to "
                        "$%.2f a trade." % (len(no_kept), whose, lo, hi))
        else:
            said = ("%d of these did not keep %s money once each stretch's best trades "
                    "went: the cut leaves %s in the red."
                    % (len(no_kept), whose, "it" if len(no_kept) == 1 else "them"))
        ctrl = []
        for _c, r, _k in no_kept:
            cr = ((r.get("luck") or {}).get("control_kept_r"))
            scale = _money_scale(r)
            if scale is not None and isinstance(cr, (int, float)):
                ctrl.append(float(cr) * scale)
        if ctrl and max(ctrl) <= 0:
            vals = sorted(abs(v) for v in ctrl)
            span = ("$%.2f a trade" % vals[0] if len(vals) == 1
                    else "$%.2f to $%.2f a trade" % (vals[0], vals[-1]))
            tail = (" A random book of trades with the same stop and the same costs "
                    "loses %s after that same cut, so this is what "
                    "trading costs rather than a lucky rule — but the profit is not "
                    "there without %s best fills." % (span, whose))
        else:
            tail = (" A random book with the same stop and the same costs does about as "
                    "badly after the same cut, so this is what trading costs rather than "
                    "a lucky rule — but the profit is not there without %s best fills."
                    % whose)
        parts.append(said + tail)
    if unchecked:
        # The sentence used to be built as "%d of these %d has not been put through
        # that test", which printed "2 of these 2 has not been put through that test":
        # the verb never agreed with the count, and "these 2" repeated the number it
        # had just stated. Measured 2026-12-06 on the live board, where two rules
        # clear the bar and neither carries the stamp.
        if unchecked == len(passed):
            if unchecked == 1:
                said = "The one reading here has not been put through that test"
            elif unchecked == 2:
                said = "Neither of these two readings has been put through that test"
            else:
                said = ("None of these %d readings has been put through that test"
                        % len(passed))
        elif unchecked == 1:
            said = ("One of these %d readings has not been put through that test"
                    % len(passed))
        else:
            said = ("%d of these %d readings have not been put through that test"
                    % (unchecked, len(passed)))
        parts.append("%s, so for %s the question is still open — an untested record "
                     "is not the same as a robust one."
                     % (said, "it" if unchecked == 1 else "them"))
    return " ".join(parts)


def newest_stretch_money(row: dict) -> dict | None:
    """What a typical trade made in this rule's NEWEST stretch, and in its best one.

    The table of strategies that clear the bar prints one average, taken over the
    whole tested history. On this registry that average describes a rule that has
    mostly stopped paying: measured 2026-12-04 on the live rows, supertrend on 15m
    bars made $2.88 on a typical trade in its first stretch (mid-2021 to mid-2022)
    and $0.34 in the last twelve months, and ha_trend on 2h made $43.91 a trade in
    the stretch ending February 2025 and $0.28 since the start of this year. Both
    were presented to the owner as "$1.27 a trade" and "$9.26 a trade" with nothing
    saying which years that money came from — the single fact most likely to change
    what the owner does with the rule.

    Read off the stored per-stretch money (`mean_usd_net`), which every measurement
    since 2026-12-04 carries. Returns None when the row has fewer than two stretches
    with money on them, so an older row is reported as untested rather than given a
    trend it does not have.
    """
    fr = [f for f in (row.get("folds") or [])
          if (f.get("trades") or 0) > 0 and f.get("mean_usd_net") is not None]
    if len(fr) < 2:
        return None
    order = sorted(fr, key=lambda f: str(f.get("end") or ""))
    last, best = order[-1], max(order, key=lambda f: float(f["mean_usd_net"]))
    trades = sum(int(f.get("trades") or 0) for f in order)
    usd = sum(float(f.get("mean_usd_net") or 0.0) * int(f.get("trades") or 0) for f in order)
    return {
        "last_usd": float(last["mean_usd_net"]),
        "last_from": str(last.get("start") or ""), "last_to": str(last.get("end") or ""),
        "last_trades": int(last.get("trades") or 0),
        "best_usd": float(best["mean_usd_net"]),
        "best_from": str(best.get("start") or ""), "best_to": str(best.get("end") or ""),
        "best_trades": int(best.get("trades") or 0),
        "whole_usd": (usd / trades) if trades else None,
        "stretches": len(order),
    }


def _month_year(iso: str) -> str:
    """'2026-01-04' -> 'January 2026'. Falls back to the raw string."""
    try:
        y, m = str(iso).split("-")[:2]
        names = ("January", "February", "March", "April", "May", "June", "July",
                 "August", "September", "October", "November", "December")
        return "%s %s" % (names[int(m) - 1], y)
    except (ValueError, IndexError):
        return str(iso)


def _span_units(cell: dict) -> str:
    """"5.5 years" — how much history the figure beside it was measured over.

    Both refusal sentences named a rule, a chart and a dollar figure and never said
    what stretch of history that figure came from, so a reader had no way to check
    it against the rule's whole record. Measured 2026-12-05: the sentence quoted
    supertrend on 15-minute bars at $1.15 a trade, which came from a probe arm of
    that rule measured over 2,005 days, while the rule's own settings measured over
    the same 2,005 days paid $1.39 — and nothing on the page let a reader tell which
    reading he was being shown or over what span.

    Returns '' when the reading carries no span, because inventing one is the same
    defect in the other direction.
    """
    years = cell.get("years_tested")
    try:
        years = float(years)
    except (TypeError, ValueError):
        return ""
    if years <= 0:
        return ""
    return _plural(years, "year")


def _declared_params(family: str) -> set:
    """The knobs a rule is defined by, per `families.FAMILIES`.

    An empty set when the family is not in the registry (a measured experiment that
    was never promoted to a rule). Callers treat that as "no way to tell which
    reading is the rule's own", never as "no params are allowed".
    """
    try:
        from . import families as families_mod
        spec = families_mod.FAMILIES.get(str(family))
    except Exception:
        return set()
    if not spec:
        return set()
    return set((spec[1] or {}))


def _reading_rank(row: dict, defaults: set) -> tuple:
    """Order readings of one cell: the rule as declared first, then the longest record.

    The refusal sentences are about a *rule* — "supertrend on 15m bars" — so the
    reading that best answers them is the one measured at the settings the rule is
    defined by. The queue also measures experimental arms on top of those settings
    (a location filter, a strength gate), and the newest row in the registry is very
    often one of those arms: measured 2026-12-05, the newest passing reading of
    supertrend on 15 minutes was an arm with an extra entry filter at $1.15 a trade,
    while the rule itself paid $1.39. Quoting the arm is not false, but the sentence
    names the rule, so the rule's own number is the one that belongs there.

    Longest record second, because a five-year average is the claim a reader takes
    a per-trade figure to be; newest stamp only as the final tiebreak.
    """
    params = row.get("params") or {}
    pure = bool(defaults) and set(params) <= defaults
    m = ((row.get("scalp") or {}).get("metrics")) or {}
    span = float(m.get("span_days") or 0.0)
    # Same-second pairs are broken by the better annual return, the rule
    # `grade._newer_reading` already uses, so a runner that wrote two arms in one
    # second cannot hand the sentence the worse of them.
    try:
        from .grade import grade as _grade_row
        annual = float((_grade_row(row) or {}).get("annual_return_pct") or 0.0)
    except Exception:
        annual = 0.0
    return (1 if pure else 0, span, str(row.get("ts") or ""), annual)


def _preferred_reading(cell: dict, rows: list[dict], kind: str) -> dict | None:
    """The reading of this cell the refusal sentence should quote, or None.

    Candidate rows are filtered by the gate's OWN per-row predicate — the same
    function that produced the cell in the first place — so this chooses a better
    reading among readings that already qualify under that sentence; it never
    invents a new qualification and never moves a cell from one sentence to the
    other. `kind` is what keeps that invariant: a cell the gate calls "stopped
    paying" is re-chosen only from rows the same gate stops on.
    """
    from . import grade as grade_mod

    gate = (grade_mod.stopped_paying if kind == "stopped"
            else grade_mod.refused_despite_clearing)
    key = (cell.get("rule"), str(cell.get("timeframe")))
    defaults = _declared_params(key[0])
    best, best_rank = None, None
    for r in rows or []:
        if (r.get("family"), str(r.get("timeframe"))) != key:
            continue
        try:
            if not gate([r]):
                continue
        except Exception:
            continue
        rank = _reading_rank(r, defaults)
        if best_rank is None or rank > best_rank:
            best, best_rank = r, rank
    if best is None:
        return None
    try:
        g = grade_mod.grade(best)
    except Exception:
        return None
    # Every figure the sentence prints must come from the one reading it names, so
    # the money, the yearly return, the span, the newest stretch and the leave-best-
    # out record are all re-stamped from the chosen row rather than left pointing at
    # the neighbour that was just replaced.
    return {**cell,
            "net_per_trade_usd": g.get("net_per_trade_usd"),
            "annual_return_pct": g.get("annual_return_pct"),
            "years_tested": g.get("years_tested"),
            "newest_stretch": g.get("newest_stretch"),
            "measured_at": best.get("ts") or "",
            "params": best.get("params"),
            "stop_atr": best.get("stop_atr"),
            "luck": best.get("luck"),
            "verdict": best.get("verdict")}


def _refusal_readings(rows: list[dict]) -> dict[tuple, dict]:
    """The one reading per rule and chart that the refusal sentences may describe.

    Both sentences used the gate's own list — "stopped paying" and "cleared every
    number but was set aside" — and each list kept the newest row *it* happened to
    hold. Those are not the same setting: measured 2026-12-05, supertrend on
    15-minute bars was described by its 4x-stop reading in the first sentence (12
    cents a trade) and by its 5x-stop reading in the second ($1.34 a trade, 21.8% a
    year), so one page told one rule two opposite stories.

    So the two lists are merged here and collapsed once, by the rule `grade.board`
    already uses within its own list: the row with the later stamp wins, and two
    readings written in the same second are broken by the better annual return.
    Each cell then carries exactly one `kind` — "withheld" or "stopped" — and the
    sentences print only the cells whose newest qualifying reading is theirs.
    A cell whose latest reading clears the numbers is therefore never also reported
    as having stopped paying.

    Collapsing by stamp alone still let the *newest* reading win, and the newest
    reading is often an experimental arm rather than the rule (see
    `_reading_rank`). So each surviving cell is then re-asked for its own best
    reading among the rows that qualify under the same sentence — the rule as
    declared, over the longest record — and every figure in the sentence is taken
    from that one reading.

    Rows asking for a maker exit that never rested are skipped, as on the board.
    """
    from . import grade as grade_mod

    try:
        merged = ([dict(c, kind="stopped") for c in grade_mod.stopped_paying(rows)]
                  + [dict(c, kind="withheld") for c in grade_mod.refused_despite_clearing(rows)])
    except Exception:                     # a broken gate must not blank the report
        return {}
    kept: dict[tuple, dict] = {}
    for c in merged:
        key = (c.get("rule"), str(c.get("timeframe")))
        old = kept.get(key)
        if old is None:
            kept[key] = c
            continue
        a = str(c.get("measured_at") or "")
        b = str(old.get("measured_at") or "")
        if a != b:
            if a > b:
                kept[key] = c
            continue
        if (c.get("annual_return_pct") or 0) > (old.get("annual_return_pct") or 0):
            kept[key] = c
    # Which reading speaks for the cell. Falls back to the gate's own choice when no
    # row of this cell can be re-read, so a queued cell never silently disappears.
    out: dict[tuple, dict] = {}
    for key, c in kept.items():
        out[key] = _preferred_reading(c, rows, str(c.get("kind"))) or c
    return out


def withheld_lines(rows: list[dict]) -> str:
    """One sentence naming a rule that cleared the numbers and the registry refused.

    The board is the owner's answer to "what works", and until 2026-12-05 it printed
    a row the registry had already rejected. Validation then stopped printing it,
    which is correct and left a hole: trend_zones on 1-hour bars sat in that table
    with $3.69 a trade and 23% a year, and a reader who saw it last week now sees it
    gone with no word about why. A row that disappears reads as a bug; a row that
    disappears with its reason in dollars reads as a correction.

    `grade.refused_despite_clearing` is the gate's own list, so this sentence and
    the table cannot disagree about which rules came that far. Reads the stored
    leave-best-out re-grade for the reason whenever the row carries one, because
    "the lab does not stand behind it" without the number is not an explanation.

    Returns '' when nothing was withheld, so the caller prints nothing.
    """
    held = [c for c in _refusal_readings(rows).values() if c.get("kind") == "withheld"]
    if not held:
        return ""
    from . import grade as grade_mod
    parts = []
    for c in held:
        name = "%s on %s bars" % ((c.get("rule") or "a rule").replace("_", " "),
                                  _tf(str(c.get("timeframe"))))
        made = c.get("net_per_trade_usd")
        per_year = c.get("annual_return_pct")
        # `plain.money` already says "made $3.69" / "lost $1.08", so the sentence must
        # not supply a second verb: the first version read "it made made $3.69".
        span_words = _span_units(c)
        money = ("" if made is None else
                 "it %s on a typical trade%s, which is %.1f%% a year"
                 % (plain.money(made),
                    (" over %s of history" % span_words) if span_words else "",
                    per_year or 0.0))
        raw_luck = c.get("luck")
        luck = luck_cut({"luck": raw_luck}) or {}
        stretches = int((raw_luck or {}).get("folds_total") or 0)
        word = str(c.get("verdict") or "").replace("-", " ")
        if luck and stretches:
            reason = ("take each stretch's best trades away and it loses money in every "
                      "one of the %s stretches, so what is left is a handful of fills "
                      "rather than a rule" % _spell_count(stretches))
        elif word == "lucky":
            # The word `lucky` is only ever earned by the best-trades-out cut, and the
            # cut on this row predates the version the gate now trusts — the one that
            # was calibrated on random books and withdrew the refusal. Printing
            # "review came back lucky" would repeat a withdrawn verdict as if it were
            # current evidence, so say what actually happened instead.
            reason = ("the reason on file is that its profit came from a few lucky "
                      "trades, but the lab has since replaced that test with a fairer "
                      "one and has not re-run this rule, so the old reason no longer "
                      "stands")
        else:
            # "came back rejected" is not a reason, it is the verdict again. It was
            # invisible until today because this sentence only printed on an empty
            # board; now that it prints beside a populated one, the first two rules it
            # names were told the lab "rejected" them and nothing else. The reason is in
            # the row's own fold count: the registry only calls a rule a candidate when
            # EVERY stretch of history pays, which is stricter than the board's "half of
            # them". Measured 2026-12-06: ema offset on 1h wins 4 of 6 and trend zones on
            # 1h wins 5 of 6, so both clear the board's half-stretch test and neither is
            # a candidate. Say the count, not the word. A *named* refusal
            # (`in-sample-only` says a walk-forward watched it stop working) stays
            # named: it is a more specific finding than a fold count.
            pos, _, tot = str(c.get("folds") or "").partition("/")
            try:
                pos, tot = int(pos), int(tot)
            except ValueError:
                pos, tot = 0, 0
            if word in ("", "rejected") and tot and 0 < pos < tot:
                reason = ("it won money in %s of the %s stretches the years were split "
                          "into, and the lab only calls a rule a candidate when every "
                          "one of them pays" % (_spell_count(pos), _spell_count(tot)))
            else:
                reason = ("the lab's own review of that measurement came back '%s'"
                          % word if word
                          else "the lab's own review of that measurement rejected it")
        # The lead-in already says the rule cleared every number, so repeating it in
        # each clause made a three-rule sentence say the same thing four times.
        parts.append("%s — %s — but it is not on the board: %s"
                     % (name, money or "its figures clear the bar", reason))
    if len(parts) == 1:
        return ("One rule cleared every number in the bar and was still set aside. "
                + parts[0] + ".")
    return ("%d rules cleared every number in the bar and were still set aside. %s."
            % (len(parts), "; ".join(parts)))


def _stopped_paying_lines(rows: list[dict]) -> str:
    """One sentence naming the rules the bar refuses only because they stopped paying.

    The board's empty state used to read "every measurement either loses after costs,
    trades too rarely, or needs too long to double". That was true until the bar began
    grading the newest stretch, and it is now false in the way that matters most: two
    rules pass every other test and are refused for what they pay now. Telling the owner
    that everything loses would hide the one fact worth acting on.

    Reads `grade.stopped_paying`, which is the gate's own list, so the sentence and the
    verdict cannot disagree about which rules came that far. Returns '' when nothing
    reached that point, and then the caller prints the old sentence, which is true again.
    """
    sp = [c for c in _refusal_readings(rows).values() if c.get("kind") == "stopped"]
    if not sp:
        return ""
    parts = []
    for c in sp:
        ns = c.get("newest_stretch") or {}
        name = "%s on %s bars" % ((c.get("rule") or "a rule").replace("_", " "),
                                  _tf(str(c.get("timeframe"))))
        last, med = ns.get("last_usd"), ns.get("median_usd")
        if last is None or not med:
            parts.append("%s passes every other test but its newest stretch is not "
                         "recorded" % name)
            continue
        parts.append(
            "%s passes every other test, but it %s on a typical trade in its newest "
            "stretch (%s to %s, %s trades) against %s in its typical stretch%s"
            % (name, plain.money(last), _month_year(ns.get("last_from") or ""),
               _month_year(ns.get("last_to") or ""), _count(ns.get("last_trades")),
               _money_amount(med),
               (", out of %s of history in all" % _span_units(c)) if _span_units(c) else ""))
    if len(parts) == 1:
        return ("One rule got that far and stopped paying: %s. That is why it is not on "
                "the board." % parts[0])
    return ("%d rules got that far and stopped paying: %s. That is why they are not on "
            "the board." % (len(parts), "; ".join(parts)))


def decay_note(passed: list[dict], rows: list[dict]) -> str:
    """One sentence: how much of the cleared profit came from the newest stretch.

    The table's per-trade figure is the average of every trade the rule placed
    across the whole tested history, and a reader takes an average as what the rule
    does now. For the two rules that clear the owner's bar that is wrong in the
    direction that costs money: their newest stretch paid a fraction of their best
    one. The sentence names both ends in dollars so the reader can see the shape of
    the record without a chart.

    Says nothing when no cleared strategy carries per-stretch money (an older
    measurement has no trend to report, and inventing one from the average would be
    the same defect in reverse).
    """
    if not passed:
        return ""
    hits = []
    for c in passed:
        r = _source_row(c, rows)
        d = newest_stretch_money(r or {})
        if not d or not d.get("whole_usd"):
            continue
        name = "%s on %s bars" % ((c.get("rule") or "this rule").replace("_", " "),
                                  _tf(str(c.get("timeframe"))))
        # Only worth saying when the newest stretch is materially worse than the
        # record the table prints. A rule still paying its average today needs no
        # caveat, and one that never paid is refused before it reaches this table.
        if d["last_usd"] > 0.6 * d["whole_usd"]:
            continue
        hits.append(
            "%s %s on a typical trade in its best stretch (%s to %s) and %s in "
            "the newest one (%s to %s, %s trades)"
            % (name, plain.money(d["best_usd"]), _month_year(d["best_from"]),
               _month_year(d["best_to"]), plain.money(d["last_usd"]),
               _month_year(d["last_from"]), _month_year(d["last_to"]),
               _count(d["last_trades"])))
    if not hits:
        return ""
    return ("Read the per-trade figure in that table as the record of the whole six "
            "years, not as what a trade makes today: %s. Everything it earned before "
            "that is what the average is made of." % "; and ".join(hits))


def other_coin_note(passed: list[dict], rows: list[dict]) -> str:
    """Whether a cleared strategy has been shown to work on any coin but Bitcoin.

    Breadth is the one test that separates a rule from a fit to Bitcoin's own tape,
    and the board never showed it: a strategy could clear the bar on the primary
    symbol alone and be presented to the owner as though it were a property of the
    market. The cross-coin numbers are already measured and cached (same family,
    parameters, stop and fill arm, re-run on ETH and SOL); this sentence reads them.

    Says nothing when no cached row matches the exact config — an unmeasured
    comparison is reported by its absence, never as a pass.
    """
    if not passed:
        return ""
    try:
        from . import crossval
        store = crossval._cache()
    except Exception:                        # no cache: nothing measured to report
        return ""
    parts = []
    for c in passed:
        r = _source_row(c, rows)
        if not r:
            continue
        params = {**r.get("params", {})}
        venue = r.get("venue") or {}
        arm = {"entry_fill": venue.get("entry_fill") or "taker",
               "exit_fill": venue.get("exit_fill") or "taker",
               "maker_fill": venue.get("maker_fill") or "touch"}
        keep = str(r.get("timeframe"))
        rows_found = [v for v in store.values()
                      if v.get("family") == r.get("family")
                      and str(v.get("timeframe")) == keep
                      and {k: v.get("params", {}).get(k) for k in params} == params
                      and abs(float(v.get("stop_atr") or 0) - float(r.get("stop_atr") or 0)) < 1e-9]
        if not rows_found:
            continue
        # The cached row must have been graded on the same book the trades paid —
        # and it has to be SELECTED on that, not checked after selection. Choosing
        # the longest row first and then discarding it for a fill-arm mismatch
        # silently dropped the whole coin test whenever the longer measurement was
        # made on a different book. Measured 2026-12-07 against the live cache: the
        # supertrend 15m board row (a resting limit entry, strict fill) has ten
        # cached cross-coin rows for this exact config, and only ONE of them was
        # measured on its own arm (2,000 days); the longest was the 2,000-day
        # taker-entry run. The note picked that one, refused it, and printed
        # nothing — so the flagship rule, and the board's single most important
        # question ("does it work on any coin but Bitcoin?"), had no answer on the
        # page while Ether (-32 cents a trade) and Solana (+22 cents) sat cached.
        same_book = [v for v in rows_found
                     if all((v.get("arm") or {}).get(k) == arm[k] for k in arm)]
        if not same_book:
            continue
        got = max(same_book, key=lambda v: v.get("days") or 0)
        name = "%s on %s bars" % ((r.get("family") or "").replace("_", " "),
                                  _tf(str(r.get("timeframe"))))
        said, made, thin = [], 0, False
        span = ""
        for sym, d in (got.get("symbols") or {}).items():
            if sym == got.get("primary"):
                continue
            npt = _symbol_money_per_trade(d)
            if npt is None:
                continue
            span = (" over the same %s of history"
                    % _plural(int(d.get("span_days") or 0), "day"))
            if d.get("thin"):
                thin = True
                said.append("%s had too few trades to judge" % _coin(sym))
            elif npt < 0:
                said.append("it lost %s a trade on %s" % (_money_amount(npt), _coin(sym)))
            else:
                made += 1
                said.append("it made %s a trade on %s" % (_money_amount(npt), _coin(sym)))
        if not said:
            continue
        # Every coin it was tried on, its number and no verdict the numbers do not
        # support: an alt that made money is reported as making money, and the
        # sentence only says "Bitcoin only" when no other coin paid.
        body = ", and ".join(said)
        if made == 0:
            parts.append("%s has only been shown to work on Bitcoin: %s%s."
                         % (name, body, span))
        elif thin:
            parts.append("%s also travels a little — %s%s, though the rest of that "
                         "comparison is too thin to judge." % (name, body, span))
        else:
            parts.append("%s has been tried on other coins too: %s%s."
                         % (name, body, span))
    return " ".join(parts)


def _coin(symbol: str) -> str:
    """'ETHUSDT' -> 'Ether', 'SOLUSDT' -> 'Solana', anything else as itself."""
    return {"ETHUSDT": "Ether", "SOLUSDT": "Solana", "BTCUSDT": "Bitcoin"}.get(
        str(symbol).upper(), str(symbol))


def _money_amount(usd: float) -> str:
    """The size of an amount with no verb, so 'lost $0.26' does not read 'lost lost'."""
    if abs(usd) < 0.01:
        return "less than a cent"
    if abs(usd) < 1:
        return "%.0f cents" % round(abs(usd) * 100)
    return "$%.2f" % abs(usd)


def _symbol_money_per_trade(d: dict) -> float | None:
    """Dollars a typical trade made on that coin, from the cached measurement.

    The cached row stores the percentage return of its starting stake, not dollars,
    so the per-trade figure is rebuilt the same way the registry's own money column
    was: percentage points of return per trade at the same $1,000 stake the scalp
    measurement uses. Reusing that scale keeps the two numbers comparable instead of
    reporting one coin in dollars and another in percent.
    """
    pct = d.get("net_pct")
    n = d.get("trades") or 0
    if pct is None or not n:
        return None
    return round(float(pct) * 10.0 / n, 3)


def _row_money_count(row: dict) -> int | None:
    """The stretch count in dollars, for a stored measurement. `None` when unknowable.

    Prefers the stamp the measurement wrote (`folds_positive_money`). A row written
    before that stamp existed can still answer when its fold record kept each
    stretch's money, so `wf.folds_positive_money_count` is asked second — the same
    function the measurement itself used, rather than a second implementation of the
    same subtraction. A row whose folds carry no money at all returns None and is
    reported as unsplit, which is true: nobody can say how many stretches it won in
    dollars.
    """
    v = row.get("folds_positive_money")
    if isinstance(v, int):
        return v
    fr = row.get("folds") or []
    if not fr:
        return None
    from . import wf
    return wf.folds_positive_money_count(fr)


def _known_knob_tier(row: dict, own: set) -> int:
    """How close a reading is to the rule as declared: 0 best, 2 furthest.

    Tier 0 is the rule's declared knobs at the lab's base stop, tier 1 the
    declared knobs at any stop (a stop walk is still the rule, bet differently),
    tier 2 anything else. The comparison is on knob NAMES, which is deliberate —
    see `_settled_setting` for why tightening it to values was measured and
    rejected. Written once here so the cleared table and the money table cannot
    answer "which reading is the rule" differently.
    """
    declared = bool(own) and set(row.get("params") or {}) <= own
    at_base = abs(float(row.get("stop_atr") or 0.0) - BASE_STOP_ATR) < 1e-9
    if declared and at_base:
        return 0
    return 1 if declared else 2


def _setting_ladder(pool: list[dict]) -> list[dict]:
    """One reading per distinct setting of a rule, worst money first.

    Two readings at the same knobs and stop are the same experiment re-run, so
    the newer stamp speaks; ties in money are then broken by the newer stamp, so
    a genuine re-measurement of a middle setting refreshes its number instead of
    freezing it.
    """
    by_setting = {}
    for r in pool:
        k = _setting_key(r)
        old = by_setting.get(k)
        if old is None or _stamp_key(r) > _stamp_key(old):
            by_setting[k] = r
    return sorted(by_setting.values(),
                  key=lambda r: (_money_per_trade(r), _stamp_key(r)))


def _middle_of(ladder: list[dict]) -> dict | None:
    """The reading in the middle of a ladder; on an even count, the lower one."""
    if not ladder:
        return None
    return ladder[(len(ladder) - 1) // 2]


def _settled_reading(rows: list[dict], key: tuple,
                     shape: bool | None = None,
                     _cells: dict | None = None,
                     _grades: dict | None = None) -> tuple[dict | None, int]:
    """The reading of ANY cell that is the rule, not its luckiest probe.

    The cleared table got this anchor on 2026-12-07 (`_settled_setting`) and the
    money table below it did not: `_best_per_cell` quoted each slow cell at its
    highest measured reading, so one page carried two different dollar figures
    for the same rule and chart — ema channel on 2h read $12.00 a trade in the
    table above and $27.48 in the table below, supertrend on 1h $5.28 and
    $11.94. A reader has no way to reconcile that.

    Two paths, and the order is the point:

    1. a cell the gate passes is quoted at EXACTLY the reading the cleared table
       quotes, by calling the same two functions that table calls. Two tables on
       one page cannot print different money for one rule and chart;
    2. a cell the bar never passes — which is most of them — is quoted at the
       middle of everything measured for it, because there is no passed reading
       to defer to. The spot check that produced this defect: 124 cells were
       listed as "rules that make money" while 45 of them lose money at the
       middle of their own measured settings.

    A reading carrying the random-entry control still wins the cell in path 2,
    because an untimed reading cannot answer the one question the entry column
    asks. Returns `(row, settings_measured)`; `(None, 0)` when the cell has
    nothing with trades.
    """
    settled = _settled_setting(rows, key, _cells=_cells, _grades=_grades)
    if settled is not None:
        pick = _anchor_reading({"rule": key[0], "timeframe": key[1]}, rows, settled)
        if pick and pick.get("row"):
            return pick["row"], int(settled.get("settings") or 0)
    own = set(_declared_values(key[0]))
    pool = []
    _cands = (_cells.get(key) if _cells is not None else None)
    for r in (_cands if _cands is not None else (rows or [])):
        if _cands is None and (str(r.get("family")), str(r.get("timeframe"))) != key:
            continue
        m = ((r.get("scalp") or {}).get("metrics")) or {}
        if not m.get("trades") or m.get("net_per_trade_usd") is None:
            continue
        pool.append(r)
    if not pool:
        return None, 0
    # The random-entry CONTROL is what has to be present: an untimed reading cannot
    # answer the one question the entry column asks. An error bar alone does not
    # qualify — `_best_per_cell` keeps a richer untested reading over a worse tested
    # one and says "not tested" beside it, and swapping the number for the tidier
    # column is the defect that decision exists to prevent.
    timed = [r for r in pool if r.get("null_timing") or r.get("null")]
    if timed:
        pool = timed
    # The middle is taken over settings of the SAME SHAPE, so the cell stays in the
    # table it was in. Shape is a property of a setting, not of a rule — the lab's own
    # registry holds 2-hour holds and 15-minute holds of the same rule — so a middle
    # taken across both would answer a question nobody asked and would move cells
    # between the scalp and the slow table for no trading reason. `shape` is handed in
    # by the caller that already decided which table the cell is in.
    if shape is None:
        shape = _is_scalp(_cell_from_row(max(pool, key=_money_per_trade)))
    same = [r for r in pool if _is_scalp(_cell_from_row(r)) == shape]
    if same:
        pool = same
    best_tier = min(_known_knob_tier(r, own) for r in pool)
    pool = [r for r in pool if _known_knob_tier(r, own) == best_tier]
    ladder = _setting_ladder(pool)
    # Never trade a full sample for a thin one: if the rule's own shape has
    # settings that clear the table's sample floor, the middle is taken over THOSE
    # (measured 2026-12-07: the full ladder's middle for ha_trend on daily was a
    # 19-trade setting while a 69-trade setting of the same shape existed). A cell
    # whose whole tier is thin keeps its thin middle and is named in the
    # set-aside line, which is where a 19-trade average belongs.
    firm = [r for r in ladder
            if ((((r.get("scalp") or {}).get("metrics") or {}).get("trades") or 0)
                >= MIN_TRADES)]
    if firm:
        return _middle_of(firm), len(ladder)
    return _middle_of(ladder), len(ladder)


def _representative(rows: list[dict], key: tuple) -> dict | None:
    """The reading that best describes a cell, by `_best_per_cell`'s own rule.

    A reading that carries the random-entry control beats a richer one that does
    not (the controlled measurement describes today's code); among equals, the
    higher money wins. Written as its own function so the shape of a cell and the
    reading quoted for it are decided the same way — they disagreed once, and the
    stand-up report and the inventory then quoted the same rule 16 cents apart.
    """
    readings = [r for r in rows or []
                if (str(r.get("family")), str(r.get("timeframe"))) == key
                and ((r.get("scalp") or {}).get("metrics") or {}).get("trades")
                and (((r.get("scalp") or {}).get("metrics") or {})
                     .get("net_per_trade_usd") is not None)]
    if not readings:
        return None
    timed = [r for r in readings if r.get("null_timing") or r.get("null")]
    return max(timed or readings, key=_money_per_trade)


def _cell_shape(rows: list[dict], key: tuple) -> bool:
    """Is this cell a scalp shape? Read off the reading that speaks for it.

    Shape is a property of a setting, not of a rule — the registry holds 2-hour
    holds and 15-minute holds of the same rule — so the inventory's tables and the
    stand-up report have to agree on it. Taken from `_representative`, the same
    reading `_best_per_cell` would keep, so anchoring never moves a cell between
    tables.
    """
    rep = _representative(rows, key)
    if rep is None:
        return False
    return _is_scalp(_cell_from_row(rep))


def settled_row(rows: list[dict], key: tuple, shape: bool | None = None) -> dict | None:
    """The stored measurement a cell should be quoted at: the rule, not its best probe.

    Public because two report surfaces build their own cell lists and both have to
    quote the same reading (`inventory.anchored_cells`, `showcase.best_per_cell`).
    See `_settled_reading` for what it does and why.
    """
    row, _n = _settled_reading(rows, key, _cell_shape(rows, key) if shape is None else shape)
    return row


def settled_rows(rows: list[dict]) -> dict:
    """`{(rule, chart): the stored reading to quote}`, the anchor for every surface.

    One producer, so the inventory's money table and the stand-up report cannot
    print different money for one rule and chart. Returns the raw stored rows, so
    each surface can read its own fields off the same measurement.
    """
    keys = {(r.get("family"), str(r.get("timeframe"))) for r in rows or []
            if ((r.get("scalp") or {}).get("metrics") or {}).get("trades")
            and (((r.get("scalp") or {}).get("metrics") or {})
                 .get("net_per_trade_usd") is not None)}
    out = {}
    for key in keys:
        row = settled_row(rows, key)
        if row is not None:
            out[key] = row
    return out


def _cell_from_row(r: dict) -> dict:
    """The one-row-per-rule summary of a single stored measurement."""
    m = ((r.get("scalp") or {}).get("metrics")) or {}
    return {"rule": r.get("family"), "family": r.get("family"),
            "timeframe": str(r.get("timeframe")),
            "trades": m.get("trades") or 0,
            "per_day": m.get("trades_per_day") or 0.0,
            "hold": m.get("median_hold_minutes") or 0.0,
            "net_per_trade_usd": m.get("net_per_trade_usd"),
            "gross_per_trade_usd": m.get("gross_per_trade_usd"),
            "cost_ratio": m.get("cost_ratio"),
            "win_rate": r.get("win_rate"),
            "edge": r.get("net_edge"),
            "stop_atr": r.get("stop_atr"),
            "params": r.get("params"),
            "venue": r.get("venue"),
            "measured_at": r.get("ts") or "",
            # How this reading's profit held up through history. The money table
            # printed a dollar figure for 60 slow cells while 52 of them had been
            # refused by their own fold record, and nothing in the row said so: a
            # reading that won in two of six stretches read exactly like one that
            # won in all six. The grade travels with the row it was computed on —
            # never borrowed from a sibling at another stop, because a different
            # stop is a different experiment.
            "verdict": r.get("verdict"),
            "folds_positive": r.get("folds_positive"),
            # The same stretches counted in dollars rather than in risk. The table
            # prints money per trade, so the count beside it has to be money too:
            # measured 2026-12-04 on the live registry, sma_cross on 5m at an 8x
            # stop prints 2 of 6 stretches won in risk units and 1 of 6 in dollars,
            # and across 96 comparable rows the two counts disagree 33 times.
            # `folds_positive` stays because the gate grades on per-risk money;
            # this is what a reader of the money column is told.
            "folds_positive_money": _row_money_count(r),
            "folds_total": r.get("folds_total"),
            "luck": r.get("luck"),
            "null": r.get("null_timing") or r.get("null")}


def _measured_settings(rows: list[dict], key: tuple,
                       _index: dict | None = None) -> int:
    """How many distinct settings of this rule and chart have ever been measured.

    Read off the whole registry for the cell — every stop, every knob value, every
    fill arm — because that is what "has this rule ever been compared with a
    neighbour" means. The ladder the middle is taken from is a narrower pool (one
    shape, the rule's own knob names), so counting THAT would tell a reader a rule
    with 28 measured settings had only one; measured 2026-12-07 on session_sweep
    2h, whose ladder collapses to a single setting while 28 exist.

    THE INDEX IS THE POINT. This walked all 11,285 rows once per cell and the page
    renders 988 cells, so a report took 11.2 million row comparisons - measured
    2026-12-09 at **67-97 seconds**, up from 42s when the registry was 10,900 rows.
    It is superlinear in registry size, so no fixed time budget could keep up with it:
    the render grew past the gate that was meant to protect it and reports were
    skipped on every fire. `_settings_index` is built once per page and answers the
    same question in O(1), so the report no longer gets slower as the lab learns.
    """
    if _index is not None:
        return len(_index.get(key) or ())
    settings = set()
    for r in rows or []:
        if (str(r.get("family")), str(r.get("timeframe"))) != key:
            continue
        if not (((r.get("scalp") or {}).get("metrics") or {}).get("trades")):
            continue
        settings.add(_setting_key(r))
    return len(settings)


def _settings_index(rows: list[dict]) -> dict:
    """(family, timeframe) -> the distinct setting keys measured for it.

    One pass over the registry instead of one per cell. The predicate is identical to
    the loop above - a setting counts when the row recorded trades - so the counts are
    the same numbers, reached in a single sweep.
    """
    index: dict = {}
    for r in rows or []:
        if not (((r.get("scalp") or {}).get("metrics") or {}).get("trades")):
            continue
        key = (str(r.get("family")), str(r.get("timeframe")))
        index.setdefault(key, set()).add(_setting_key(r))
    return index


def _anchor_cells(cells: dict, rows: list[dict],
                  shapes: dict | None = None) -> dict:
    """Re-quote every cell at its settled setting, keeping its borrowed verdict.

    `_best_per_cell` answers "which reading made the most money", which is the
    right answer to "what is this cell capable of" and the wrong answer to "what
    does this rule make" — the second question is the one the money table asks,
    and it was being answered with the top of a search. The anchor does not
    change WHICH cells are listed, only the reading each one speaks with.

    `shapes` pins each cell to the trading shape (a scalp, or a slow rule) it was
    already filed under, so anchoring cannot move a cell between tables.
    """
    out = {}
    index = _settings_index(rows)     # one pass instead of 988; see _measured_settings
    cells_idx = _cell_rows(rows)      # one pass instead of one per cell
    grades = {}                       # grade() memo, shared across every table
    for key, cell in cells.items():
        want = None if shapes is None else shapes.get(key)
        r, n = _settled_reading(rows, key, want, _cells=cells_idx, _grades=grades)
        if r is None:
            out[key] = cell
            continue
        fresh = _cell_from_row(r)
        fresh["edge_alt"] = cell.get("edge_alt")     # a verdict from another stop
        fresh["settings"] = n
        fresh["measured_settings"] = _measured_settings(rows, key, _index=index)
        fresh["luckiest"] = cell.get("net_per_trade_usd")
        out[key] = fresh
    return out


def anchored_cells(rows: list[dict]) -> list[dict]:
    """One row per rule and chart, each quoted at its settled setting.

    The single producer both report surfaces read, so the inventory's money table
    and the stand-up report cannot print different money for one rule and chart.
    Measured 2026-12-07: built independently, they differed on every cleared cell
    and on ha_trend on 15m by 16 cents a trade — the same rule, two answers, one page.

    The trading shape each cell is filed under is taken from the cell's best-money
    reading, so anchoring never moves a rule between the scalp and the slow tables.
    """
    best = _best_per_cell(rows)
    cells = _anchor_cells(best, rows, {k: _is_scalp(v) for k, v in best.items()})
    return list(cells.values())


def _best_per_cell(rows: list[dict]) -> dict:
    """One representative reading per (rule, timeframe), preferring a timed one.

    "Best" is otherwise the highest money per trade, which is what the owner
    wants to see first. But a cell whose best-ever number predates the
    random-entry test reports a loss with no way to tell "uninformative" from
    "informative but expensive" — and the newer, controlled measurement of the
    same rule is the one describing today's code. So a reading that carries the
    control wins over a slightly better one that does not; among equals the
    best money still wins.

    The per-trade error bar deliberately does NOT outrank money here. It would
    look tidier (the column would then never read "not tested"), but it changes
    which number the owner reads: a rule measured at 7 cents a trade would be
    replaced by the same rule at 19 cents because only the worse reading carries
    a bar. Qualifying a number and silently replacing it are different acts, and
    the column's job is the first one.
    """
    best: dict = {}
    for r in rows:
        m = ((r.get("scalp") or {}).get("metrics")) or {}
        npt = m.get("net_per_trade_usd")
        if not m.get("trades") or npt is None:
            continue
        key = (r.get("family"), str(r.get("timeframe")))
        cand = {"rule": r.get("family"), "timeframe": str(r.get("timeframe")),
                "trades": m.get("trades") or 0,
                "per_day": m.get("trades_per_day") or 0.0,
                "hold": m.get("median_hold_minutes") or 0.0,
                "net_per_trade_usd": npt,
                "gross_per_trade_usd": m.get("gross_per_trade_usd"),
                "cost_ratio": m.get("cost_ratio"),
                "win_rate": r.get("win_rate"),
                "edge": r.get("net_edge"),
                "stop_atr": r.get("stop_atr"),
                # How this reading's profit held up through history. The money table
                # printed a dollar figure for 60 slow cells while 52 of them had been
                # refused by their own fold record, and nothing in the row said so: a
                # reading that won in two of six stretches read exactly like one that
                # won in all six. The grade travels with the row it was computed on —
                # never borrowed from a sibling at another stop, because a different
                # stop is a different experiment.
                "verdict": r.get("verdict"),
                "folds_positive": r.get("folds_positive"),
                # The same stretches counted in dollars rather than in risk. The table
                # prints money per trade, so the count beside it has to be money too:
                # measured 2026-12-04 on the live registry, sma_cross on 5m at an 8x
                # stop prints 2 of 6 stretches won in risk units and 1 of 6 in dollars,
                # and across 96 comparable rows the two counts disagree 33 times.
                # `folds_positive` stays because the gate grades on per-risk money;
                # this is what a reader of the money column is told.
                "folds_positive_money": _row_money_count(r),
                "folds_total": r.get("folds_total"),
                "luck": r.get("luck"),
                "null": r.get("null_timing")}
        if key not in best:
            best[key] = cand
            continue
        old = best[key]
        if bool(cand["null"]) != bool(old["null"]):
            if cand["null"]:
                best[key] = cand      # a timed reading beats an untimed one
        elif cand["net_per_trade_usd"] > old["net_per_trade_usd"]:
            best[key] = cand
    # Each cell may also carry a reading with the error bar even when that reading
    # is not the one shown. `edge_alt` keeps that verdict beside the money figure,
    # with the stop it was measured at so the report can say which variant was
    # judged.
    siblings = _sibling_bars(rows)
    for key, cell in best.items():
        if cell.get("edge"):
            continue
        alt = siblings.get(key)
        if alt is not None:
            cell["edge_alt"] = _as_edge_alt(alt)
    return best


def _is_scalp(row: dict) -> bool:
    return (row["per_day"] >= SCALP_MIN_TRADES_PER_DAY
            and row["hold"] <= SCALP_MAX_HOLD_MIN)


def _enough_trades(row: dict, floor: int = MIN_TRADES) -> bool:
    """Is this average made of enough trades to be a reading rather than luck?"""
    return (row.get("trades") or 0) >= floor


def inventory(rows: list[dict] | None = None) -> dict:
    """Every tested rule/timeframe, split into scalp-shaped and slow.

    Each group carries BOTH halves of one decision: the readings with enough
    trades to be judged, and the thin ones that are listed so nothing is hidden
    but are never presented as candidates. A caller that reads only the first
    half cannot accidentally headline a one-trade average, because the thin
    readings are simply not in it.
    """
    rows = research.load() if rows is None else rows
    readings = sorted(anchored_cells(rows),
                      key=lambda r: -(r["net_per_trade_usd"] or 0.0))
    scalps = [r for r in readings if _is_scalp(r)]
    slow = [r for r in readings if not _is_scalp(r)]

    def split(group: list[dict]) -> tuple[list[dict], list[dict]]:
        firm = [r for r in group if _enough_trades(r)]
        thin = [r for r in group if not _enough_trades(r)]
        return firm, thin

    scalp_firm, scalp_thin = split(scalps)
    slow_firm, slow_thin = split(slow)
    # Cells whose luckiest reading paid but whose middle setting does not. They
    # were listed as "rules that make money" until the money table was anchored
    # (2026-12-07) and they must not simply disappear: a row that vanishes reads
    # as a bug, a row that vanishes with its reason reads as a correction.
    middled_away = sorted(
        [r for r in readings
         if (r.get("luckiest") or 0) > 0 and (r["net_per_trade_usd"] or 0) <= 0
         and (r["trades"] or 0) >= MIN_TRADES],
        key=lambda r: -(r.get("luckiest") or 0))
    return {
        "distinct_measurements": len(rows),
        "rules": sorted({r["rule"] for r in readings}),
        "cells": len(readings),
        "min_trades": MIN_TRADES,
        "scalps": scalps,
        "slow": slow,
        "scalps_firm": scalp_firm,
        "scalps_thin": scalp_thin,
        "slow_firm": slow_firm,
        "slow_thin": slow_thin,
        "middled_away": middled_away,
        # Money-making tables are read by the owner as "these work", so they
        # carry the same floor as every other table here. Kept as the firm-only
        # lists, with the thin profits counted separately rather than mixed in.
        "profitable_scalps": [r for r in scalp_firm if r["net_per_trade_usd"] > 0],
        "profitable_slow": [r for r in slow_firm if r["net_per_trade_usd"] > 0],
        "thin_profitables": ([r for r in scalp_thin if r["net_per_trade_usd"] > 0]
                             + [r for r in slow_thin if r["net_per_trade_usd"] > 0]),
    }


CSS = """
.inv { font-family: inherit; font-size: 13px; color: var(--foreground); }
.inv h3 { font-size: 13px; font-weight: 600; margin: 18px 0 6px; }
.inv .lead { font-size: 12px; color: var(--muted-foreground); margin-bottom: 10px; }
.inv .kpis { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0; }
.inv .kpi { border: 1px solid var(--border); border-radius: 9px; padding: 6px 11px; }
.inv .kpi .k { display: block; font-size: 10px; text-transform: uppercase;
              letter-spacing: .06em; color: var(--muted-foreground); }
.inv .kpi .v { display: block; font-size: 17px; font-weight: 600;
              font-variant-numeric: tabular-nums; }
.inv table { width: 100%; border-collapse: collapse; font-size: 12px;
             font-variant-numeric: tabular-nums; margin-top: 6px; }
.inv th { text-align: right; font-size: 10px; text-transform: uppercase;
          letter-spacing: .05em; color: var(--muted-foreground); font-weight: 600;
          padding: 6px 6px; border-bottom: 1px solid var(--border); }
.inv th:first-child, .inv td:first-child { text-align: left; }
.inv td { padding: 4px 6px; border-bottom: 1px solid
          color-mix(in srgb, var(--border) 50%, transparent); }
.inv .pos { color: #26a69a; font-weight: 600; }
.inv .neg { color: #ef5350; }
.inv .warn { color: #ffb74d; font-weight: 600; }
.inv .verdict { border-left: 3px solid var(--accent); padding: 9px 12px; margin: 12px 0;
                background: color-mix(in srgb, var(--accent) 8%, transparent);
                border-radius: 0 8px 8px 0; line-height: 1.55; }
"""


def _band(row: dict) -> str:
    """The 95% range of the per-trade money, in dollars, when it is computable.

    The bar is measured in risk units; the table prints dollars. Both come from
    the same row, so the conversion is the row's own average — no other run's
    scale is borrowed. Returns '' rather than a made-up band when the row has no
    bar or the arithmetic does not reconcile.
    """
    band = _bar(row)
    npt = row.get("net_per_trade_usd")
    mean = band.get("mean_r")
    lo, hi = band.get("lo95_r"), band.get("hi95_r")
    if not band or npt is None or not mean or lo is None or hi is None:
        return ""
    scale = npt / mean
    a, b = lo * scale, hi * scale
    if not (a <= npt <= b):          # the point estimate must sit inside its own band
        return ""
    return "somewhere between %s and %s a trade" % (_signed(a), _signed(b))


def _signed(usd: float) -> str:
    if abs(usd) < 0.005:
        return "even"
    return ("+$%.2f" % usd) if usd > 0 else ("-$%.2f" % abs(usd))


def edge_note(row: dict) -> str:
    """The small print under an error-bar verdict: the range, plus how long the
    test must run when the answer is 'noise'.

    Both are stated because they answer different questions — the range says how
    uncertain the money figure is, and the sample size says what it would take for
    the uncertainty to stop spanning zero. A rule that is already refuted gets
    neither: no extra trades change its sign, so a count there reads as
    encouragement.
    """
    band = _band(row)
    settle = settle_text(row)
    if band and settle:
        return "%s; %s" % (band, settle)
    return band or settle


def _edge_bars(rows: list[dict]) -> tuple[float, int]:
    """The bar a WIN is graded on, and how many rules that bar counts. `(bar, trials)`.

    Read from the rows rather than written into the sentence: the bar moves as the
    lab tries more rules, and a footnote that names a number the measurements no
    longer use would be the same defect it is describing. Falls back to the plain
    two sigma (and says it counted nothing) when no row carries a bar, so an empty
    registry renders an honest sentence instead of a crash or a made-up figure.
    """
    for r in rows:
        bar = _bar(r)
        if bar.get("bar"):
            return float(bar["bar"]), int(bar.get("trials") or 0)
    return 2.0, 0


def _null_bars(rows: list[dict]) -> tuple[float, int]:
    """The bar the random-entry column is graded on, and how many rules it counts.

    `(bar, trials)`, read from the measurements rather than written into the
    sentence. The dart comparison was a flat two sigma until 2026-12-03, when the
    lab's own timing search was counted: entries are not one hypothesis, they are
    the best of 629 rules whose entries were timed, and the best of that many
    darts is expected to land 3.12 sigma out by chance alone. A footnote that
    still promised two sigma would contradict the verdicts printed above it, and
    one that named a number the rows no longer carry would be the same defect.

    Falls back to plain two sigma for a registry with no timed row, so an older
    or empty registry renders an honest sentence instead of a made-up bar.
    """
    for r in rows or []:
        nt = r.get("null") or r.get("null_timing") or {}
        if nt.get("t_bar"):
            return float(nt["t_bar"]), int(nt.get("trials") or 0)
    return 2.0, 0


def _null_demoted(rows: list[dict], bar: float) -> tuple[int, int]:
    """How the timing bar moved the verdicts: `(called informative at 2 sigma, still are)`.

    The owner was told 97 readings had entry information until the search was
    counted; printing the surviving count without the demoted one hides the size
    of the correction, which is the thing that makes the column credible.
    """
    at_two, now = 0, 0
    for r in rows or []:
        nt = r.get("null") or r.get("null_timing") or {}
        t = nt.get("edge_t")
        if not isinstance(t, (int, float)):
            continue
        if float(t) >= 2.0:
            at_two += 1
        if float(t) >= bar:
            now += 1
    return at_two, now


def null_bar_note(rows: list[dict]) -> str:
    """What the random-entry column is graded against, in one sentence both surfaces print.

    One owner for the wording because the two report surfaces shipped the same
    column with different footnotes: the money column's bar was explained and the
    dart column's was not, so "no better than random" read as a flat two-sigma
    verdict when it is a 3.12-sigma one. A per-surface sentence drifted into a
    number mismatch within minutes of being written; this returns plain text and
    each surface wraps it its own way.

    '' when no measurement carries a bar (an older or empty registry), so nothing
    invents a test size it never measured.
    """
    bar, trials = _null_bars(rows)
    if trials <= 1:
        return ""
    at_two, still = _null_demoted(rows, bar)
    return ('The dart test is graded against this lab\'s own timing search, not a flat two '
            'sigma: %s rules have had their entries timed, so the best of that many darts '
            'is expected to beat %.2f sigma out by luck alone, and that is the bar. %d of '
            'those %s clear it; %d would have on a flat two sigma. A rule whose entries are '
            'worse than a dart still only has to lose by two sigma, because a bad entry is '
            'a defect in the rule rather than a lucky draw.'
            % (_count(trials), bar, still, _count(trials), at_two))


def cost_word(row: dict) -> tuple[str, str]:
    """What the fee bill did to this rule, in words that cannot overstate it.

    `(text, css class)`. The stored ratio is the whole bill divided by the money
    the WINNING trades made, so it is unbounded above: on this registry 45 stored
    readings exceed 100% and the worst is 4,540% (ha_trend on 5 minutes, where the
    average trade loses $5.91 before costs are counted). Printed as a percentage
    that is arithmetic, not information — nobody reads "4,540%" as a fact about
    money. Worse, on a rule that loses money BEFORE the bill the ratio still
    prints a modest share (drift_trend on 30m: 31.3%) because the winners' pool is
    positive even though the rule is not, which reads as "costs take a third of
    its profit" about a rule that has no profit.

    So the share is only quoted when it is a share of something: a rule already
    behind before fees says so, and a bill bigger than every winning trade says
    that instead of a number.
    """
    ratio = row.get("cost_ratio")
    gross = row.get("gross_per_trade_usd")
    if ratio is None and gross is None:
        return "not measured", ""
    if gross is not None and gross <= 0:
        return "already behind before fees", "neg"
    if ratio is None:
        return "not measured", ""
    if ratio >= 1:
        return "more than all the winnings", "neg"
    return plain.percent(ratio * 100), ("warn" if ratio > 0.5 else "")


def stretch_count(row: dict) -> int | None:
    """How many stretches of history this reading won, in the unit the row prints.

    Two counts are stored on every current measurement: `folds_positive`, graded on
    per-risk R because that is the unit that survives position sizing and is what the
    ship gate reads, and `folds_positive_money`, the same six stretches counted in
    dollars after fees, funding and spread. The money table prints dollars, so the
    count beside its dollar figure has to be the dollar one: measured 2026-12-04 on
    the live registry, `sma_cross` on 5m at an 8x stop reads "won in 2 of 6" in risk
    units and "won in 1 of 6" in money on identical fills, and across 96 rows that
    carry both counts the two disagree 33 times. A reader shown "made $-0.04 a trade"
    beside "won in 4 of 6 stretches" is being told two different stories.

    Falls back to the risk count for older rows, which predate the money twin — that
    count is what those rows have, and refusing to print one would hide the record
    entirely. Returns None when the row carries neither, so "not split" never reads
    as "won none".
    """
    money = row.get("folds_positive_money")
    if isinstance(money, int):
        return money
    r = row.get("folds_positive")
    return r if isinstance(r, int) else None


def history_cell(row: dict) -> tuple[str, str]:
    """How this reading's profit held up when the years were cut into stretches.

    The money table ranked cells by money per trade and said nothing else, so a
    reading that won in two of six stretches printed exactly like one that won in
    all six. On this registry 52 of the 60 slow cells in that table had been
    refused by their own record for precisely that reason. The number is not
    wrong — it is the average of every trade the rule placed — but a reader who is
    shown only the average will take "makes $5.69 a trade" as a property of the
    rule, and the stretch count is the one fact that says whether it is.

    Plain words and a count, never the internal label. A row with no split is
    reported as not split, not as a pass.
    """
    total = row.get("folds_total") or 0
    pos = stretch_count(row)
    grade = str(row.get("verdict") or "")
    if not total or pos is None:
        return "not split through time", ""
    n = "%d of %d stretches" % (pos, total)
    # The leave-best-out cut is only quoted when it was graded on the bar the gate
    # now trusts. A row stored `lucky` by the pre-null test was refused for being
    # skewed, not for being lucky — measured 2026-12-05 on the live registry, 99 rows
    # carry that word on an old stamp and the strongest supertrend cells print as
    # "loses money without its best trades" when a dart scores the same. Those rows
    # fall through to the ordinary stretch count, which is what they actually showed.
    cut = luck_cut(row)
    if cut is not None:
        # The leave-best-out re-grade is the harsher fact about this row, so it is
        # said first; the count it is attached to is the money one, in the same
        # unit as the dollar figure the table prints.
        kept, was = cut.get("folds_positive"), cut.get("folds_total")
        won = ("won in all %d stretches" % total if pos >= total
               else "won in %s" % n)
        if kept is not None and was:
            return ("%s, and %d of %d without its best trades"
                    % (won, kept, was)), "warn"
        return "%s, but only on a few trades" % won, "warn"
    if pos < total:
        # A partial record says so even when the gate called the row a candidate —
        # that label was earned in risk units and does not license "won in all".
        if grade == "in-sample-only":
            return "won in %s, then stopped working" % n, "warn"
        return "won in %s" % n, "neg"
    if grade == "in-sample-only":
        return "won in %s, then stopped working" % n, "warn"
    return "won in all %d" % total, "pos"


def history_note(rows: list[dict]) -> str:
    """One sentence: how many of these profits survived the cut through time.

    The table now prints a stretch count in every row, and this is the sentence
    that says what the column means before the reader meets it. It counts only
    three things, all read off the rows: won in every stretch, won in some and
    lost in others, and won everywhere but went backwards once each stretch's best
    few trades were removed. Returns '' for an empty list rather than a sentence
    about nothing.
    """
    if not rows:
        return ""
    split = [r for r in rows if (r.get("folds_total") or 0) and stretch_count(r) is not None]
    if not split:
        return ("None of these has been cut into stretches of history yet, so a profit "
                "here is an average over the whole record and not a result that repeated.")
    every, some = [], []
    for r in split:
        pos, tot = int(stretch_count(r) or 0), int(r.get("folds_total") or 0)
        (every if pos >= tot else some).append(r)
    # "Handful of trades" is the same refusal the table's stretch column quotes, read
    # from the same reader: a stamp from the old, uncalibrated cut is not evidence
    # that a profit is a few fills, so it must not be counted as one here either.
    gone = [r for r in every if luck_thin(r)]
    said = ["%d of these %d profits won in every stretch of history tested"
            % (len(every), len(split))]
    if some:
        said.append("%d won in some stretches and lost in others, which is a good few "
                    "months rather than a rule" % len(some))
    if gone:
        said.append("%d of those %d won every stretch only because of a handful of trades, "
                    "and lose money once each stretch's best fills are removed"
                    % (len(gone), len(every)))
    return ". ".join(said) + "."


def middled_away_note(rows: list[dict]) -> str:
    """Name the cells whose profit exists only at their luckiest measured setting.

    THE DEFECT THIS DISCLOSES (measured 2026-12-07 on the live registry). The money
    table quoted each cell at its highest measured reading, and 124 cells were
    listed as "rules that make money" on that basis. Anchoring the table to the
    middle of each rule's own settings — the same anchor the cleared table above it
    has used since this morning — took 54 of them out of the profit list, because
    their middle setting does not pay. ema channel on 2h read $27.48 and now reads
    $12.00; supertrend on 1h read $11.94 and now reads $5.28.

    Those cells are not deleted from the record and must not vanish from the page:
    a row that disappears with no word reads as a bug. This says how many there
    are, names the three biggest, and states what they are — a rule that pays at one
    measured setting and not at the middle of them, which is a lottery ticket rather
    than a rule.

    Silent when nothing changed, so the sentence never describes an absence of
    absences.
    """
    if not rows:
        return ""
    named = ", ".join(
        "%s on %s bars (%s at its best measured setting)"
        % ((r.get("rule") or "a rule").replace("_", " "), _tf(str(r.get("timeframe"))),
           plain.money(r.get("luckiest")))
        for r in rows[:3])
    one_setting = sum(1 for r in rows if (r.get("measured_settings") or 0) <= 1)
    how = ""
    if one_setting == len(rows):
        how = (" Each of them has exactly one measured setting, so its number has never "
               "been tested against a neighbour and changing any one of its dials is an "
               "open question rather than a known one.")
    elif one_setting:
        how = (" %d of them have only one measured setting, so their numbers have never "
               "been tested against a neighbour." % one_setting)
    return ("%d rule-and-chart cells that this table used to list as making money no "
            "longer are, because the figure beside a rule is now the middle of the "
            "settings this lab measured it at rather than the luckiest one: %s%s. Each "
            "of them still pays at one setting — that is what the search found — but "
            "not at the middle of the range, so what they show is a lucky landing spot "
            "and not a rule.%s"
            % (len(rows), named, ", and %d more" % (len(rows) - 3) if len(rows) > 3 else "",
               how))


def _table(rows: list[dict], limit: int = 14, explain: bool = True) -> str:
    out = ['<table><tr><th>rule</th><th>chart</th><th>trades</th><th>per day</th>'
           '<th>hold</th><th>per trade</th><th>held up through time</th>'
           '<th>is that real?</th><th>costs vs winnings</th>'
           '<th>entries vs a dart</th></tr>']
    for r in rows[:limit]:
        entry_txt, entry_cls = entry_word(r)
        edge_txt, edge_cls = edge_cell(r)
        cost_txt, cost_cls = cost_word(r)
        hist_txt, hist_cls = history_cell(r)
        band = edge_note(r) if explain else _band(r)
        out.append(
            '<tr><td>%s</td><td>%s</td><td>%d</td><td>%.1f</td><td>%s</td>'
            '<td class="%s">%s</td><td class="%s">%s</td>'
            '<td class="%s">%s%s</td><td class="%s">%s</td>'
            '<td class="%s">%s</td></tr>'
            % (html.escape((r["rule"] or "").replace("_", " ")),
               html.escape(_tf(r["timeframe"])), r["trades"], r["per_day"],
               html.escape(plain.holding(r["hold"])),
               "pos" if r["net_per_trade_usd"] > 0 else "neg",
               html.escape(plain.per_trade(r["net_per_trade_usd"])),
               hist_cls, html.escape(hist_txt),
               edge_cls, html.escape(edge_txt),
               ('<br><span style="font-size:10px;opacity:.75">%s</span>'
                % html.escape(band)) if band else "",
               cost_cls, html.escape(cost_txt),
               entry_cls, html.escape(entry_txt)))
    out.append("</table>")
    if len(rows) > limit:
        out.append('<div class="lead">…and %d more</div>' % (len(rows) - limit))
    return "".join(out)


def _thin_note(rows: list[dict], floor: int) -> str:
    """Name what was set aside for want of trades, so nothing looks hidden."""
    if not rows:
        return ""
    named = ", ".join("%s on %s (%d trade%s)"
                      % ((r["rule"] or "").replace("_", " "), _tf(r["timeframe"]),
                         r["trades"], "" if r["trades"] == 1 else "s")
                      for r in rows[:4])
    more = "" if len(rows) <= 4 else ", and %d more" % (len(rows) - 4)
    return ('<div class="lead">Set aside here for having fewer than %d trades, so '
            'nothing is hidden: %s%s. One or two trades is an event, not an average.'
            '</div>' % (floor, html.escape(named), more))


def _tf(tf: str) -> str:
    if tf.isdigit():
        n = int(tf)
        return "%dm" % n if n < 60 else "%dh" % (n // 60)
    return {"D": "daily", "W": "weekly", "M": "monthly"}.get(tf, tf)


def rule_index(rows: list[dict] | None = None,
               cells: list[dict] | None = None,
               cleared: list[dict] | None = None) -> list[dict]:
    """One entry per rule the registry holds, winner or loser, for the page's index.

    THE DEFECT THIS CLOSES (measured 2026-12-08 on runs/inventory.html). The page
    named 18 of the 50 rules in the registry. A rule that was measured and LOST
    money appeared nowhere at all - `harmonic`, the 50th rule, has 48 rows on file
    and 15-minute bars lose $1.04 a trade, and the word did not occur once on the
    delivered page. The doctrine says the owner must always be able to see which
    strategies were tested and what each measured; a rejection that cannot be seen
    is indistinguishable from work that was never done.

    What each entry quotes: the reading the rest of the page would quote for that
    rule - the middle of the settings this lab has measured it at (see
    `_settled_setting`) - on the chart that rule did best on, and only where that
    reading is built from at least `MIN_TRADES` trades. A rule measured only thinly
    is named with its trade count and no dollar figure, because one or two trades
    is an event, not an average.

    `cells` and `cleared` are the two expensive things the caller has usually
    already built - `anchored_cells(rows)` and the anchored gate board - and they
    are threaded in rather than recomputed: this page is rendered on every tick,
    and asking for the anchor twice costs 8 seconds a write on a 9,000-row
    registry.

    Families whose name begins with an underscore are test fixtures the regression
    suite injects (`_s_long` is a scripted two-state tape written into the registry
    by a stop-check test), not rules, and are left out: naming one would tell the
    owner about a strategy that does not exist.
    """
    rows = research.load() if rows is None else rows
    cells = [c for c in (anchored_cells(rows) if cells is None else cells)
             if not str(c.get("rule") or "").startswith("_")]
    if cleared is None:
        cleared = _cleared_cells(rows)
    passing = {(c.get("rule"), str(c.get("timeframe"))) for c in cleared}
    firm = [c for c in cells if (c.get("trades") or 0) >= MIN_TRADES]
    thin = [c for c in cells if (c.get("trades") or 0) < MIN_TRADES]
    out: list[dict] = []
    for rule in sorted({str(c.get("rule")) for c in cells}):
        every = [c for c in cells if str(c.get("rule")) == rule]
        mine = [c for c in firm if str(c.get("rule")) == rule]
        if not mine:
            # Measured, never with enough trades to average. Say which chart and how
            # many trades, and do not print a per-trade figure the sample cannot carry.
            worst = max((c for c in thin if str(c.get("rule")) == rule),
                        key=lambda c: (c.get("trades") or 0), default=None)
            out.append({"rule": rule, "timeframe": (worst or {}).get("timeframe") or "",
                        "trades": (worst or {}).get("trades") or 0,
                        "net_per_trade_usd": None, "stretches": None,
                        "cleared": False, "thin": True,
                        "charts": len({str(c.get("timeframe")) for c in every})})
            continue
        best = max(mine, key=lambda c: c.get("net_per_trade_usd") or 0.0)
        charts = len({str(c.get("timeframe")) for c in every})
        cleared_charts = sum(1 for c in mine if (rule, str(c.get("timeframe"))) in passing)
        pos, tot = stretch_count(best), best.get("folds_total") or 0
        out.append({"rule": rule, "timeframe": best.get("timeframe"),
                    "trades": best.get("trades") or 0,
                    "net_per_trade_usd": best.get("net_per_trade_usd"),
                    "stretches": ("%d/%d" % (pos, tot)) if (pos is not None and tot) else "",
                    # Cleared on ANY chart it was measured on, not only on the one this
                    # row quotes: the table lists a rule once at its best chart, and a
                    # rule that clears the bar at a worse-paying chart still clears it.
                    "cleared": cleared_charts > 0,
                    "cleared_charts": cleared_charts,
                    "thin": False, "charts": charts})
    out.sort(key=lambda r: (-(r.get("net_per_trade_usd") if r.get("net_per_trade_usd")
                              is not None else -1e9)))
    return out


def _cleared_cells(rows: list[dict]) -> list[dict]:
    """The gate's own cleared rows, anchored the way the table above quotes them."""
    from . import grade as grade_mod
    try:
        return _anchored_board(grade_mod.board(rows), rows)
    except Exception:                     # a broken gate must not blank the index
        return []


def rule_index_note(index: list[dict], cleared_cells: list[dict] | None = None) -> str:
    """The sentence above the index: how many rules were tested and what it holds.

    It counts what the reader is about to see - how many rules made money on their
    best chart, how many lost, and how many never traded enough to average - so the
    table is not read as a list of failures or as a list of winners, whichever half
    happens to be longer today. Returns '' for an empty index rather than a sentence
    about nothing.

    The cleared count is given both ways when they differ: `supertrend` clears the bar
    on two charts (15m and 1h) and is one rule in this table, so "4 clear the bar"
    beside a table of five cleared rows would read as a missing row. The cell count
    is passed in from the gate's own list, never rebuilt here.
    """
    if not index:
        return ""
    won = [r for r in index if not r["thin"] and (r["net_per_trade_usd"] or 0) > 0]
    lost = [r for r in index if not r["thin"] and (r["net_per_trade_usd"] or 0) <= 0]
    thin = [r for r in index if r["thin"]]
    cleared = [r for r in index if r["cleared"]]
    cells = len(cleared_cells or [])
    parts = ["Every rule this lab has implemented is named here: %d of them"
             % len(index)]
    if won:
        parts.append(("%d made money on their best chart and %d lost money"
                      % (len(won), len(lost))) if lost else
                     "%d made money on their best chart" % len(won))
    elif lost:
        parts.append("Not one of them made money on its best chart")
    if thin:
        parts.append("%d %s a reading, just never enough trades to average"
                     % (len(thin), "has" if len(thin) == 1 else "have"))
    if cleared:
        bar = ("%d of them %s the bar the owner set - a few trades a week, money in "
               "the hand after fees, and at least a fifth of the stake a year"
               % (len(cleared), "clears" if len(cleared) == 1 else "clear"))
        if cells and cells != len(cleared):
            # One rule can clear it on two charts, so the rule count and the row
            # count on the cleared table above can honestly differ. Say both.
            bar += (", on %d rule-and-chart %s in all" %
                    (cells, "pair" if cells == 1 else "pairs"))
        parts.append(bar)
    return ". ".join(parts) + "."


def _index_rows_html(index: list[dict]) -> str:
    """The index as a table, one row per rule, losses included and marked red."""
    out = ['<table><tr><th>rule</th><th>best chart</th><th>trades</th>'
           '<th>per trade</th><th>stretches won</th><th>charts measured</th>'
           '<th>the owner\'s bar</th></tr>']
    for r in index:
        if r["thin"]:
            money, cls = ("too few trades to average", "warn")
        else:
            usd = r["net_per_trade_usd"] or 0.0
            money, cls = (plain.money(usd), "pos" if usd > 0 else "neg")
        if r["cleared"]:
            bar, bar_cls = ("clears it on %d chart%s" % (
                r["cleared_charts"], "" if r["cleared_charts"] == 1 else "s"), "pos")
        else:
            bar, bar_cls = "does not clear it", ""
        out.append('<tr><td>%s</td><td>%s</td><td>%d</td><td class="%s">%s</td>'
                   '<td>%s</td><td>%d</td><td class="%s">%s</td></tr>'
                   % (html.escape(str(r["rule"]).replace("_", " ")),
                      html.escape(_tf(str(r["timeframe"]))), r["trades"],
                      cls, html.escape(money),
                      html.escape(r["stretches"] or "not split through time"),
                      r["charts"], bar_cls, html.escape(bar)))
    out.append("</table>")
    return "".join(out)


def _index_rows_text(index: list[dict]) -> list[str]:
    """The same index as plain text, so the CLI and the page cannot disagree."""
    lines = []
    for r in index:
        if r["thin"]:
            money = "too few trades to average"
        else:
            money = plain.money(r["net_per_trade_usd"] or 0.0)
        bar = ("clears the bar" if r["cleared"] else "does not clear it")
        lines.append("  %-16s %-6s %6d trades  %-30s %-26s %s"
                     % (r["rule"].replace("_", " "), _tf(str(r["timeframe"])),
                        r["trades"], money,
                        r["stretches"] or "not split through time", bar))
    return lines


def _headline_line(inv: dict) -> str:
    """The one sentence under 'No scalp-shaped rule makes money yet.'

    It said "costs take 31.3% of what it wins" about drift_trend on 30m, which
    loses money BEFORE the bill — there is no profit for a third of it to be taken
    from, and the percentage was a share of the WINNING trades' pool only. A rule
    already behind before fees has to be described that way, and the fact that
    decides whether this is a cost problem or an entry problem is whether ANY of
    these rules earned more per trade than its bill — so say that, counted from
    the rows rather than asserted.
    """
    firm = inv["scalps_firm"]
    pick = firm[0] if firm else None
    if pick is None:
        return ("%d rule/timeframe combinations meet that shape, and none of them "
                "has placed enough trades to be judged yet." % len(inv["scalps"]))
    made = [r for r in firm if (r.get("gross_per_trade_usd") or 0) > 0]
    said = ("%d rule/timeframe combinations meet that shape and every one of them with "
            "at least %d trades loses on the average trade after fees."
            % (len(inv["scalps"]), inv["min_trades"]))
    if made:
        best = max(made, key=lambda r: r["gross_per_trade_usd"])
        said += (" %d of them made money before fees, but not one kept it: the best of "
                 "them %s a trade before fees, less than the bill that followed."
                 % (len(made), plain.money(best["gross_per_trade_usd"])))
    gp = pick.get("gross_per_trade_usd")
    if gp is not None and gp <= 0:
        # `plain.money` now carries its own verb and its own sign at every size,
        # including below a cent ("lost less than a cent"), so the sentence reads
        # straight from it: a rule a hair ahead and one a hair behind no longer
        # print the same words. Before 2026-12-05 this branch had to build the
        # phrase locally to avoid "a typical trade less than a cent".
        said += (" The closest after costs is %s on %s: a typical trade %s, and before "
                 "any fee was charged the average trade %s."
                 % ((pick["rule"] or "").replace("_", " "), _tf(pick["timeframe"]),
                    plain.money(pick["net_per_trade_usd"]), plain.money(gp)))
    else:
        cost_txt, _cls = cost_word(pick)
        said += (" The closest after costs is %s on %s: a typical trade %s, with costs "
                 "%s." % ((pick["rule"] or "").replace("_", " "),
                          _tf(pick["timeframe"]),
                          plain.money(pick["net_per_trade_usd"]), cost_txt))
    return said


def frontier_html(cells: dict | None = None) -> str:
    """How big each rule can be before the worst loss reaches the owner's 30% limit.

    The tables above quote every rule at the position size it was measured at,
    which is a fraction of the account: one percent of equity risked per trade
    against the owner's bet of half to four-fifths of equity as margin. So a rule
    that reads "13% drawdown" above can be a 60% drawdown at the smallest bet the
    owner is allowed to make — the same trades, a different size. This section
    answers the sizing question directly: the rule's own trades replayed at
    several multiples of the account, the multiple whose worst peak-to-trough
    loss reaches 30%, and what the rule paid per month there.

    `cells` maps each (rule, chart) pair the page is showing to the setting the
    page quotes for it. A reading is used only for the cell AND the setting it
    was measured at. That matters because the board quotes the newest passing
    reading of a cell, and a cell is re-measured at other settings by the queue:
    two sizing readings of ema_channel 2h (a 200-bar channel and a 400-bar one)
    were both on file within minutes of each other, and a cell-only match would
    print the rule twice, one of them at a setting the table above does not
    quote. None means "no filter", which is what a standalone caller wants.

    It prints nothing when no reading has been taken (a fresh checkout, or before
    the frontier pass has run), so an absent section means "not measured yet"
    rather than "everything fits".
    """
    book = research.frontier_book()
    rows = []
    for r in book:
        key = (r.get("family"), str(r.get("timeframe")))
        if cells is not None:
            want = cells.get(key)
            if want is None:
                continue
            if ((r.get("params") or {}) != (want.get("params") or {})
                    or abs(float(r.get("stop_atr") or 0)
                           - float(want.get("stop_atr") or 0)) > 1e-9):
                continue
        f = r.get("frontier") or {}
        if f.get("notional_x") is None or f.get("monthly_pct") is None:
            continue
        if not f.get("trades"):
            continue          # an empty history is not a size that fits
        arms = [a for a in (r.get("arms") or []) if a.get("notional_x") is not None]
        smallest = min(arms, key=lambda a: a.get("notional_x") or 99.0) if arms else {}
        rows.append((r, f, smallest))
    if not rows:
        return ""
    rows.sort(key=lambda t: -(t[1].get("monthly_pct") or -999.0))
    have = {(r.get("family"), str(r.get("timeframe"))) for r, _f, _s in rows}
    unmatched = ([k for k in cells if k not in have] if cells is not None else [])

    out = ['<h3>How big each rule can be inside your 30% drawdown limit</h3>',
           '<div class="lead">The tables above quote each rule at the size it was '
           'measured at, which is a fraction of the account. Your sizes are bigger: '
           'half to four-fifths of your equity posted as margin at five to ten times '
           'leverage, which is two and a half to eight times the account on every '
           'trade. These are the same trades replayed at different sizes — no rule '
           'setting was changed — and each row gives the largest position whose worst '
           'loss stayed at 30%, what it paid a month there, and what it did at your '
           'smallest allowed bet.</div>',
           '<table><tr><th>rule</th><th>chart</th>'
           '<th>biggest position at a 30% worst loss</th><th>a month there</th>'
           '<th>worst loss there</th><th>worst loss at your smallest bet</th></tr>']
    for r, f, smallest in rows[:8]:
        worst_small = smallest.get("max_dd_pct")
        out.append('<tr><td>%s</td><td>%s</td><td>%.1fx your account</td>'
                   '<td class="pos">%+.1f%%</td><td>%.0f%%</td><td class="%s">%s</td></tr>'
                   % (html.escape((r.get("family") or "").replace("_", " ")),
                      html.escape(_tf(str(r.get("timeframe")))),
                      f.get("notional_x") or 0.0, f.get("monthly_pct") or 0.0,
                      f.get("max_dd_pct") or 0.0,
                      "neg" if (worst_small or 0.0) > 30.0 else "",
                      ("%.0f%%" % worst_small) if worst_small is not None else "not measured"))
    out.append("</table>")

    best_r, best_f, best_small = rows[0]
    best_name = "%s on %s" % ((best_r.get("family") or "").replace("_", " "),
                              _tf(str(best_r.get("timeframe"))))
    inside = [t for t in rows if t[0].get("inside_band")]
    said = ("The best of them keeps the worst loss at 30%% only at about %.1fx the account, "
            "where it paid about %.1f%% a month." % (best_f.get("notional_x") or 0.0,
                                                     best_f.get("monthly_pct") or 0.0))
    if inside:
        said += (" %d of these rules can carry a bet inside your band; the widest of them "
                 "is %s." % (len(inside), best_name))
    else:
        # Name the rule closest to fitting at the smallest allowed bet, not the
        # one that pays best: the reader's question is "how far off am I", and the
        # answer is the smallest breach, which is a different rule.
        closest = min(rows, key=lambda t: (t[2].get("max_dd_pct")
                                           if t[2].get("max_dd_pct") is not None else 999.0))
        closest_r, _cf, closest_small = closest
        closest_name = "%s on %s" % ((closest_r.get("family") or "").replace("_", " "),
                                     _tf(str(closest_r.get("timeframe"))))
        smallest_dd = closest_small.get("max_dd_pct")
        if smallest_dd is not None:
            gap = smallest_dd - 30.0
            over = ("%.0f points over your limit" % gap) if gap >= 1.0 else "just over your limit"
            said += (" At your smallest allowed bet the closest is %s: it lost %.0f%% at its "
                     "worst, %s. No rule in this table can be traded at your minimum size "
                     "without breaking it." % (closest_name, smallest_dd, over))
        else:
            said += " No rule here can carry a bet inside your band."
    out.append('<div class="lead">%s</div>' % html.escape(said))
    if unmatched:
        out.append('<div class="lead">%s left out of this table: no sizing reading has been '
                   'taken at the setting quoted above.</div>'
                   % ("One rule is" if len(unmatched) == 1
                      else "%d rules are" % len(unmatched)))
    return "".join(out)


def board(rows: list[dict] | None = None) -> str:
    """The report: what was tested, and which ones are closest to usable."""
    inv = inventory(rows)
    n_scalp = len(inv["scalps"])
    n_pos_scalp = len(inv["profitable_scalps"])
    firm_scalps = inv["scalps_firm"]
    from . import grade as grade_mod
    rows = rows if rows is not None else research.load()
    passed = _anchored_board(grade_mod.board(rows), rows)
    kpis = [
        ("clear the bar", str(len(passed))),
        ("best per year", ("%.0f%%" % (passed[0]["annual_return_pct"] or 0))
         if passed else "none"),
        ("distinct tests", str(inv["distinct_measurements"])),
        ("rules implemented", str(len(inv["rules"]))),
        ("rule × timeframe cells", str(inv["cells"])),
        ("slow rules that make money", str(len(inv["profitable_slow"]))),
    ]
    head = ['<div class="inv"><style>%s</style>' % CSS,
            '<div class="lead">Every rule this lab has implemented, measured on Binance '
            'history with Pionex fees and funding. One row per rule and timeframe, each '
            'quoted at the middle of the settings this lab has measured that rule at — '
            'the same reading on every table in this report. A reading needs at least %d '
            'trades to be listed as a candidate; thinner ones are named at the bottom so '
            'nothing is hidden.'
            % inv["min_trades"],
            '<div class="kpis">%s</div>' % "".join(
                '<div class="kpi"><span class="k">%s</span><span class="v">%s</span></div>'
                % (html.escape(k), html.escape(v)) for k, v in kpis)]

    if passed:
        head.append('<h3>Strategies that trade a few times a week and make money</h3>')
        head.append('<table><tr><th>rule</th><th>chart</th><th>trades</th>'
                    '<th>per week</th><th>per trade</th>'
                    '<th>one step away</th><th>total</th><th>per year</th>'
                    '<th>stretches won</th></tr>')
        for g in passed[:10]:
            _nb_txt, _nb_cls = neighbour_cell(g, rows if rows is not None
                                              else research.load())
            head.append('<tr><td>%s</td><td>%s</td><td>%d</td><td>%.1f</td>'
                        '<td class="pos">%s</td><td class="%s">%s</td>'
                        '<td>%.0f%%</td><td class="pos">%.1f%%</td>'
                        '<td>%s</td></tr>'
                        % (html.escape((g["rule"] or "").replace("_", " ")),
                           html.escape(_tf(g["timeframe"])), g["trades"],
                           g["trades_per_week"],
                           html.escape(plain.money(g["net_per_trade_usd"])),
                           _nb_cls, html.escape(_nb_txt),
                           g["total_return_pct"] or 0, g["annual_return_pct"] or 0,
                           html.escape(cleared_stretch_text(
                               g, rows if rows is not None else research.load()))))
        head.append("</table>")
        # What that column means, because a dollar figure under a heading alone reads
        # as a comparison the reader has to guess at.
        _nbnote = neighbour_bar_note(rows if rows is not None else research.load())
        if _nbnote:
            head.append('<div class="lead">%s</div>' % html.escape(_nbnote))
        # Which reading each row quotes, said once above the caveats. The caption here
        # used to claim every row was quoted at the setting its rule is defined by, and
        # that was false for all three rows on the live board (2026-12-06): the rows are
        # the best passing reading of each cell, and a probe can be that. So the caption
        # states the rule actually applied, and `rule_shape_note` prints the dollar
        # difference whenever a row is a neighbour rather than the rule.
        head.append('<div class="lead">One row per rule and chart, each quoting the '
                    'middle of the settings this lab has measured that rule at — not '
                    'the luckiest one and not whichever was measured last — and each '
                    'saying in dollars what the rule made at the setting it is '
                    'defined by whenever those differ.</div>')
        # The table's stretch count is the rule's raw record; this is the same record
        # with each stretch's best few trades removed, which is the test that separates
        # a rule from a lottery. Measured 2026-12-04: supertrend on 15m clears the bar
        # on 5 of 6 stretches and loses in all 6 once its best 74 of 1,452 trades go,
        # and the table had no way to say so.
        _few = best_few_trades_note(passed, rows if rows is not None else research.load())
        if _few:
            head.append('<div class="lead">%s</div>' % html.escape(_few))
        # A quoted row may be a setting of the rule rather than the rule as defined.
        # That used to be stated the other way round; now it is said in dollars.
        _shape = rule_shape_note(passed, rows if rows is not None else research.load())
        if _shape:
            head.append('<div class="lead">%s</div>' % html.escape(_shape))
        # And whether the number survives a step either side, which is the difference
        # between a rule and the one grid step the search landed on. It is a COLUMN in
        # the table above, not a sentence here: five caveats already name these rows
        # and the suite refuses a page that tells one cell's story twice.
        # A row may quote a setting other than the newest passing reading (see
        # `setting_moved_note`). Say so where the row is, not in a footnote.
        _moved = setting_moved_note(passed, rule_shape_cells(passed))
        if _moved:
            head.append('<div class="lead">%s</div>' % html.escape(_moved))
        # The per-trade figure above is a six-year average. Say where the money
        # came from, because for both cleared rules it did not come from this year.
        _decay = decay_note(passed, rows if rows is not None else research.load())
        if _decay:
            head.append('<div class="lead">%s</div>' % html.escape(_decay))
        # And whether the rule has been shown to work on any coin but Bitcoin.
        _coins = other_coin_note(passed, rows if rows is not None else research.load())
        if _coins:
            head.append('<div class="lead">%s</div>' % html.escape(_coins))
        _aside = grade_mod.set_aside(rows if rows is not None else research.load())
        if _aside:
            # These readings are not "other" readings: measured 2026-12-06, both are the
            # very cells the table above lists (supertrend on 15m and 1h), because the
            # limit-exit arm they asked for never rested and the table fell back to the
            # taker arm. Called "2 other readings" the sentence reads as two extra
            # strategies the reader is not being shown, when it is describing the two
            # rows they just read. Say which it is.
            _names = ", ".join(
                "%s on %s" % ((r.get("family") or "").replace("_", " "),
                              _tf(str(r.get("timeframe"))))
                for r in _aside[:4])
            on_board = {(g.get("rule"), str(g.get("timeframe"))) for g in passed}
            _also_shown = all(
                ((r.get("family"), str(r.get("timeframe"))) in on_board) for r in _aside)
            _one = len(_aside) == 1
            if _also_shown:
                head.append(
                    '<div class="lead">A caveat on %s: %s asked for a resting limit exit '
                    'and never once got one — %s only ever exit%s when the trend flips, '
                    'and this lab does not rest a limit on a reversal. So the numbers in '
                    'the table are the taker arm\'s numbers, not the cheaper exit that '
                    'arm was meant to test.</div>'
                    % ("that row" if _one else "those rows", html.escape(_names),
                       "it" if _one else "they", "s" if _one else ""))
            else:
                head.append(
                    '<div class="lead">%d other reading%s would have cleared this bar but '
                    '%s set aside: %s asked for a resting limit exit and never once got '
                    'one — the rule only ever exits when the trend flips, and this lab '
                    'does not rest a limit on a reversal. %s numbers are the taker arm\'s '
                    'numbers with a different label, so %s not counted as %s.</div>'
                    % (len(_aside), "" if _one else "s",
                       "was" if _one else "were", html.escape(_names),
                       "Its" if _one else "Their", "it is" if _one else "they are",
                       "a second strategy" if _one else "second strategies"))
    else:
        # "Every measurement loses or is too slow" is only true when it is true. Once the
        # bar grades the newest stretch, a rule can pass everything else and be refused
        # for what it pays now — and then the honest sentence is the opposite: something
        # came all the way, and here is what it pays today. Measured 2026-12-04: both
        # rules the owner used to be shown (supertrend on 15m, ha_trend on 2h) are
        # refused on this test alone.
        _stopped = _stopped_paying_lines(rows if rows is not None else research.load())
        head.append('<div class="verdict"><strong>Nothing clears the bar yet.</strong>'
                    '<br>%s</div>' % html.escape(_stopped or
                    "Every measurement either loses after costs, trades too rarely, "
                    "or needs too long to double."))

    # A rule the registry refuses no longer appears in the table above, which is
    # correct and would otherwise be silent: the reader who saw it there last week
    # needs the reason it left, in dollars. This used to print only when the board
    # was empty, which is exactly backwards: measured 2026-12-06, the board holds two
    # passing rows (supertrend on 15m and 1h) and squeezebox 1h — $2.15 a trade, 22.3%
    # a year — was named nowhere, neither in the table nor in the sentence that exists
    # to explain an absence. The sentence is needed most when the table is not empty.
    _withheld = withheld_lines(rows if rows is not None else research.load())
    if _withheld:
        head.append('<div class="lead">%s</div>' % html.escape(_withheld))

    if inv["profitable_scalps"]:
        head.append('<h3>Scalps that make money</h3>')
        head.append(_table(inv["profitable_scalps"]))
    else:
        # The headline rule is the best reading that is actually made of trades,
        # never the top of a raw sort: a six-trade cell at -$9.04 must not be
        # described as "the closest" just because everything firm is worse.
        body = _headline_line(inv)
        head.append(
            '<div class="verdict"><strong>No scalp-shaped rule makes money yet.</strong>'
            '<br>%s</div>' % html.escape(body))

    head.append('<h3>Closest scalp-shaped readings</h3>')
    head.append(_table(firm_scalps[:12]))
    if not firm_scalps:
        head.append('<div class="lead">No scalp-shaped reading has reached %d trades yet.'
                    '</div>' % inv["min_trades"])
    # The money column is a point estimate, and this is the sentence that says so.
    # Without it the owner read "$0.24 a trade" as a fact and "$0.06 a trade" as a
    # fact, when one of them is inside its own noise and the other is a refutation.
    shown = firm_scalps[:12]
    measured = [r for r in shown if edge_cell(r)[0] != "not tested"]
    noise = [r for r in measured if (edge_cell(r)[0].startswith("inside its noise"))]
    weak = [r for r in measured if (edge_cell(r)[0].startswith("too weak to judge"))]
    real = [r for r in measured if (edge_cell(r)[0].startswith("real"))]
    loses = [r for r in measured if (edge_cell(r)[0].startswith("measurably loses"))]
    parts = []
    untested = len(shown) - len(measured)
    # Lead with coverage when it is the story. A column reading "not tested" all
    # the way down is easy to misread as "nothing here is measured"; what it means
    # is that these particular readings predate the bar, and that is the first
    # thing the reader needs to know about the column, not the last.
    if untested and untested >= len(shown) / 2:
        parts.append("%d of these %d readings predate the error bar, so the column reads "
                     "'not tested' for them — that is a gap in the evidence, not a clean bill "
                     "of health." % (untested, len(shown)))
        untested = 0
    if real:
        n = len(real)
        parts.append("%d %s a real edge: money per trade is bigger than the trade-to-trade "
                     "scatter by enough to rule out luck at this sample size."
                     % (n, "has" if n == 1 else "have"))
    if weak:
        # Worded as the absence of a test, not as a result. The old sentence said
        # these were "inside their noise", which reads as "we looked and found
        # nothing" — the honest reading is that the sample could never have seen
        # an edge as small as the fees, so this cell is still an open question.
        n = len(weak)
        parts.append("%d %s too thinly traded to judge: at that many trades the test could "
                     "only have caught an edge several times the size of their own fee bill, "
                     "so it never had a chance to answer the question. The row says how many "
                     "trades it would take to ask it properly."
                     % (n, "is" if n == 1 else "are"))
    if noise:
        n = len(noise)
        parts.append("%d %s inside %s own noise — the test could have seen an edge the size "
                     "of the fees and did not, so the money per trade cannot be told apart "
                     "from luck. That is not a result either way."
                     % (n, "is" if n == 1 else "are", "its" if n == 1 else "their"))
    if loses:
        n = len(loses)
        parts.append("%d %s measurably losing — for %s, no number of further trades "
                     "changes the sign."
                     % (n, "is" if n == 1 else "are", "it" if n == 1 else "them"))
    if loses and any("other stop" in edge_cell(r)[0] for r in loses):
        parts.append("Where the verdict came from a different stop distance than the one "
                     "shown, the column says so — the money in that row is the shown "
                     "setting's, and the verdict is the tested one's.")
    if untested > 0:
        parts.append("%d other%s measured before this lab put an error bar on the "
                     "per-trade figure, so the column reads 'not tested' rather than "
                     "being assumed either way."
                     % (untested, "" if untested == 1 else "s were"))
    if parts:
        head.append('<div class="lead">%s</div>' % html.escape(" ".join(parts)))
    # What the bar under that column actually is. It used to be a flat two sigma,
    # and the sentence said so. A flat bar is the right test for one idea tried in
    # advance; this lab has tried more than a thousand, so the best of them is
    # expected to sit several sigma out on its own. A win now has to clear that
    # best-of-thousands threshold; a loss only has to beat its own scatter,
    # because a loss here is mostly the fee bill rather than a lucky extreme, and
    # calling a genuine refutation "no evidence" would understate it.
    bar = _edge_bars(research.load() if rows is None else rows)
    if bar[1] > 1:
        how = ('the bar is not two sigma but <strong>%.2f</strong>: this lab has tried '
               '%s different rules, and the best of that many coin flips is expected to '
               'land that far out on its own, so anything smaller is the search looking '
               'at itself' % (bar[0], _count(bar[1])))
    else:
        how = ('the bar is two sigma: no measurement here records how many rules were '
               'tried, so the smaller, single-idea threshold is the only one that can be '
               'claimed')
    head.append('<div class="note">"Is that real?" asks whether the money per trade is '
                'bigger than the trade-to-trade scatter. For a rule that makes money %s. '
                'For a rule that loses money the bar stays at two sigma, because that '
                'loss is the fee bill rather than a lucky draw. Before any of that, the '
                'column asks whether the sample could have seen an edge the size of the '
                'fees at all — and that question is asked at the same bar the verdict '
                'uses: two sigma on a rule that loses, the search bar on a rule that '
                'makes money. "Too weak to judge" means the test could not have seen an '
                'edge that size, so its non-result is a shortage of trades rather than '
                'a verdict, and the row prints the count it would need. A row measured '
                'before the test existed says "not tested"; it is not the same claim as '
                '"holds up".</div>' % how)
    # The one distinction the table cannot make on its own: a rule whose entries
    # are measurably worse than a dart is a broken entry, a rule whose entries
    # show no timing skill at this sample size is unfinished evidence rather than
    # a verdict, and a rule with a real edge smaller than the toll is a cost
    # problem. Collapsing the middle case into the first is what let this report
    # tell the owner to stop searching when the honest answer was "not measured
    # well enough to say".
    tested = [r for r in firm_scalps if reading_of(r)]
    worse = [r for r in tested if reading_of(r) == "worse than random"]
    no_skill = [r for r in tested if reading_of(r) in NULL_NO_SKILL]
    live = [r for r in tested if reading_of(r) in NULL_INFORMATIVE]
    null_bar, null_trials = _null_bars(rows if rows is not None else research.load())
    if tested:
        parts = ["%d of these %d scalp rules have had their entries timed against random "
                 "entries with the same stop and hold." % (len(tested), len(firm_scalps))]
        if worse:
            parts.append("%d are measurably worse than a dart — that is a defect in the "
                         "entry itself, and no exit change will repair it." % len(worse))
        if no_skill:
            parts.append("%d show no timing skill the data can distinguish from a dart at "
                         "this sample size. That is not proof the entry is worthless; it "
                         "means a dart is the honest benchmark until a test with more "
                         "power separates them." % len(no_skill))
        weak_timed = [r for r in tested if edge_cell(r)[0].startswith("too weak to judge")]
        if weak_timed:
            parts.append("%d of those could not have detected an edge as small as their own "
                         "fee bill, so even the dart comparison is weak evidence for them."
                         % len(weak_timed))
        if live:
            parts.append("%d do carry entry information — they beat darts by more than the "
                         "%d-rule timing search would produce on its own — but it is smaller "
                         "than the round trip they pay, so those are worth fixing on the "
                         "exit or the fee side." % (len(live), null_trials or 2))
        head.append('<div class="lead">%s</div>' % html.escape(" ".join(parts)))
    # What the dart column is graded against, in one sentence both report surfaces
    # print. It was a flat two sigma for one hypothesis; the lab has since timed the
    # entries of hundreds of rules, and the best of that many darts clears two sigma
    # on its own — so the column was handing out "carries entry information" for the
    # search looking at itself. Measured 2026-12-03: 97 readings read "informative"
    # at two sigma, 2 survive the bar their own search sets.
    _note = null_bar_note(rows if rows is not None else research.load())
    if _note:
        head.append('<div class="note">%s</div>' % html.escape(_note))

    if inv["profitable_slow"]:
        head.append('<h3>Rules that do make money — but too slowly to scalp</h3>')
        head.append('<div class="lead">These trade less than twice a day or hold longer '
                    'than four hours, so they are a different business, not a scalp. '
                    'Listed only where the average is made of at least %d trades, and '
                    'each quoted at the middle of the settings this lab has measured '
                    'that rule at — the same reading the table above quotes for any '
                    'rule that reaches it — not the luckiest one and not whichever was '
                    'measured last.</div>' % inv["min_trades"])
        slow = inv["profitable_slow"][:10]
        # What the stretch column says, before the reader meets it. Until now the
        # table's only field was money per trade, so a rule that won in two of six
        # stretches read like one that won in all six.
        _hist = history_note(slow)
        if _hist:
            head.append('<div class="lead">%s</div>' % html.escape(_hist))
        # The long power sentence belongs in the closest-readings table, where a
        # reader is asking "can I trust this number"; here the lead sentence counts
        # the unconfirmed rows and the band prints the uncertainty, so the table
        # stays readable.
        head.append(_table(slow, explain=False))
        # A row that left this table because its middle setting does not pay must be
        # named, or its disappearance reads as a bug rather than as a correction.
        _middled = middled_away_note(inv.get("middled_away") or [])
        if _middled:
            head.append('<div class="lead">%s</div>' % html.escape(_middled))
        # This is the section the owner reads as "these work". Most of the profits in
        # it are smaller than the noise around them, and until 2026-12-03 the count
        # was invisible here: the table said "makes $5.60 a trade" and nothing beside
        # it said whether that was a measurement or a rounding of luck.
        slow_weak = [r for r in slow if edge_cell(r)[0].startswith("too weak to judge")]
        slow_noise = [r for r in slow if edge_cell(r)[0].startswith("inside its noise")]
        slow_real = [r for r in slow if edge_cell(r)[0].startswith("real")]
        if slow_weak or slow_noise:
            said = []
            if slow_weak:
                said.append("%d of these %d profits are unconfirmed: their test could only "
                            "have detected a profit several times larger than their fee "
                            "bill, so one this size would have gone unseen"
                            % (len(slow_weak), len(slow)))
            if slow_noise:
                said.append("%d are inside their own noise" % len(slow_noise))
            if slow_real:
                said.append("%d have been told apart from luck" % len(slow_real))
            head.append('<div class="lead">%s. A profit is only a result once the test could '
                        'have seen one this small.</div>'
                        % html.escape(", and ".join(said)))
        head.append(_thin_note([r for r in inv["thin_profitables"]
                                if not _is_scalp(r)], inv["min_trades"]))

    # The sizing frontier, when it has been measured. It sits before the index
    # because it answers the question a reader has after the tables above: the
    # quoted drawdowns are at a fraction of the account, and the owner's bets are
    # 2.5-8x it. Only cells this page is already showing are included, and an
    # unmeasured frontier prints nothing (see `frontier_html`).
    head.append(frontier_html({(g["rule"], str(g["timeframe"])):
                               {"params": g.get("params") or {},
                                "stop_atr": g.get("stop_atr")} for g in passed}))

    # THE INDEX. Every rule the registry holds, winner or loser. Until 2026-12-08 the
    # page named 18 of 50 rules and a measured rejection (`harmonic`, 15m, minus
    # $1.04 a trade) appeared nowhere on it, so "tested and lost" was indistinguishable
    # from "never tested" - which is the one thing the doctrine says this page must
    # never allow. It sits last because it is a reference list, and it is a table
    # rather than a footnote because a rejection is as much a result as a win.
    idx = rule_index(rows, cells=inv["scalps"] + inv["slow"], cleared=passed)
    if idx:
        head.append('<h3>Every rule that was tested, and what it measured</h3>')
        head.append('<div class="lead">%s</div>'
                    % html.escape(rule_index_note(idx, passed)))
        head.append('<div class="lead">Each row quotes the middle of the settings this '
                    'lab has measured that rule at, on the chart where it did best — '
                    'the same anchor the tables above use — so a rule that lost money '
                    'here lost it at a typical setting, not at its worst one.'
                    '</div>')
        head.append(_index_rows_html(idx))

    head.append("</div>")
    return "".join(head)


def _money_word(edge_txt: str) -> str:
    """The plain-text column heading for the money verdict, one phrase per state.

    "money too weak to judge" reads as an unfinished sentence; the CLI prints a
    column, so each state gets a phrase that stands on its own - and the
    underpowered one has to say what it means, not merely that the test failed.
    """
    if edge_txt == "not tested":
        return "money not tested for noise"
    if edge_txt.startswith("too weak to judge"):
        return "money unjudged (too few trades to see the fees)"
    if edge_txt.startswith("inside its noise"):
        return "money inside its noise"
    return "money " + edge_txt


def text_report(rows: list[dict] | None = None) -> str:
    """Same content as plain text, for the CLI."""
    inv = inventory(rows)
    from . import grade as grade_mod
    rows = rows if rows is not None else research.load()
    passed = _anchored_board(grade_mod.board(rows), rows)
    lines = [
        "TESTED: %d distinct measurements across %d rules and %d rule/timeframe cells"
        % (inv["distinct_measurements"], len(inv["rules"]), inv["cells"]),
        "",
        "THE BAR: 0.5-20 trades a week, positive after costs, at least %.0f%% a year."
        % grade_mod.MIN_ANNUAL_RETURN_PCT,
    ]
    if passed:
        lines.append("")
        lines.append("STRATEGIES THAT CLEAR IT (%d)" % len(passed))
        lines.append("  %-14s %-4s %6s %7s %10s %-13s %9s %9s %s"
                     % ("rule", "chart", "trades", "/week", "per trade",
                        "one step away", "total", "per year", "stretches"))
        for g in passed[:10]:
            _nb_txt, _nb_cls = neighbour_cell(g, rows if rows is not None
                                              else research.load())
            lines.append("  %-14s %-4s %6d %7.2f %10s %-13s %8.0f%% %8.1f%% %s"
                         % (g["rule"], _tf(g["timeframe"]), g["trades"],
                            g["trades_per_week"],
                            plain.money(g["net_per_trade_usd"]),
                            ("not measured" if _nb_cls == "warn" else _nb_txt),
                            g["total_return_pct"] or 0, g["annual_return_pct"] or 0,
                            cleared_stretch_text(
                                g, rows if rows is not None else research.load())))
        # What the column means, on both surfaces, from one owner.
        _nbnote = neighbour_bar_note(rows if rows is not None else research.load())
        if _nbnote:
            lines.append(textwrap.fill(_nbnote, 96, initial_indent="  ",
                                       subsequent_indent="  "))
        # One row per rule and chart, so the count above is a count of strategies.
        # Which reading each row quotes is stated in the rule actually applied: the best
        # reading clearing the bar at any setting, with the rule's own setting quoted
        # beside it when they differ. The caption used to claim every row was at the
        # rule's defined setting, which was false for all three live rows (2026-12-06).
        lines.append("  (one row per rule and chart, each the middle of the settings this "
                     "lab has measured that rule at - not the luckiest, not the last one "
                     "measured)")
        _few = best_few_trades_note(passed, rows if rows is not None else research.load())
        if _few:
            lines.append(textwrap.fill(_few, 96, initial_indent="  ",
                                       subsequent_indent="  "))
        _shape = rule_shape_note(passed, rows if rows is not None else research.load())
        if _shape:
            lines.append(textwrap.fill(_shape, 96, initial_indent="  ",
                                       subsequent_indent="  "))
        _moved = setting_moved_note(passed, rule_shape_cells(passed))
        if _moved:
            lines.append(textwrap.fill(_moved, 96, initial_indent="  ",
                                       subsequent_indent="  "))
        _decay = decay_note(passed, rows if rows is not None else research.load())
        if _decay:
            lines.append(textwrap.fill(_decay, 96, initial_indent="  ",
                                       subsequent_indent="  "))
        _coins = other_coin_note(passed, rows if rows is not None else research.load())
        if _coins:
            lines.append(textwrap.fill(_coins, 96, initial_indent="  ",
                                       subsequent_indent="  "))
        _aside = grade_mod.set_aside(rows if rows is not None else research.load())
        if _aside:
            _one = len(_aside) == 1
            _names = ", ".join(
                "%s on %s" % ((r.get("family") or "").replace("_", " "),
                              _tf(str(r.get("timeframe")))) for r in _aside[:4])
            # Same distinction the html board draws: when the set-aside readings are the
            # very cells the table above lists, "N other readings" is a false count.
            on_board = {(g.get("rule"), str(g.get("timeframe"))) for g in passed}
            _also_shown = all(
                ((r.get("family"), str(r.get("timeframe"))) in on_board) for r in _aside)
            if _also_shown:
                lines.append(textwrap.fill(
                    "  caveat: %s asked for a resting limit exit and never got one — %s "
                    "only exit%s when the trend flips, and a limit is not rested on a "
                    "reversal, so those numbers are the taker arm's."
                    % (_names, "it" if _one else "they", "s" if _one else ""),
                    96, subsequent_indent="  "))
            else:
                lines.append(textwrap.fill(
                    "  set aside: %d reading%s (%s) asked for a resting limit exit and "
                    "never got one — the rule only exits when the trend flips, and a limit "
                    "is not rested on a reversal, so those numbers are the taker arm's "
                    "with a different label."
                    % (len(_aside), "" if _one else "s", _names),
                    96, subsequent_indent="  "))
    else:
        lines.append("")
        _stopped = _stopped_paying_lines(rows if rows is not None else research.load())
        lines.append(textwrap.fill(
            _stopped or ("Nothing clears it yet: every measurement either loses after "
                         "costs, trades too rarely, or needs too long to double."),
            96, subsequent_indent="  "))
    # Same reason as the html board: a refused row leaves the table silently, and the
    # sentence exists to explain that absence — which is needed most on the runs where
    # the table is NOT empty. Printed for both branches so the two surfaces agree.
    _withheld = withheld_lines(rows if rows is not None else research.load())
    if _withheld:
        lines.append(textwrap.fill(_withheld, 96, subsequent_indent="  "))
    lines.append("")
    lines.append("CLOSEST SCALP-SHAPED READINGS (no longer the goal, kept for comparison)")
    for r in inv["scalps_firm"][:12]:
        entry_txt, _cls = entry_word(r)
        edge_txt, _ecls = edge_cell(r)
        cost_txt, _ccls = cost_word(r)
        lines.append("  %-14s %-4s %5d trades  %.1f/day  %-9s %-22s %-18s costs %-24s %s"
                     % (r["rule"], _tf(r["timeframe"]), r["trades"], r["per_day"],
                        plain.holding(r["hold"]), plain.per_trade(r["net_per_trade_usd"]),
                        (("entries " + entry_txt) if entry_txt != "not tested"
                         else "entries not timed vs random"),
                        cost_txt, _money_word(edge_txt)))
        settle = settle_text(r)
        if settle:
            lines.append("  %-14s %s" % ("", settle))
    # The dart column is graded against the timing search, and the text report has
    # to say so for the same reason the html board does: "no better than random"
    # is a verdict only if the reader knows the bar it was measured against. Same
    # sentence, one owner, so the two surfaces cannot drift apart.
    _note = null_bar_note(rows if rows is not None else research.load())
    if _note:
        lines += ["", textwrap.fill("entries vs a dart: " + _note, 96,
                                    subsequent_indent="  ")]
    if inv["profitable_slow"]:
        lines += ["", "PROFITABLE BUT NOT A SCALP (at least %d trades)" % inv["min_trades"]]
        _hist = history_note(inv["profitable_slow"][:8])
        if _hist:
            lines.append(textwrap.fill(_hist, 96, subsequent_indent="  "))
        for r in inv["profitable_slow"][:8]:
            hist_txt, _hcls = history_cell(r)
            lines.append("  %-14s %-4s %5d trades  %.1f/day  %-9s %s  %s"
                         % (r["rule"], _tf(r["timeframe"]), r["trades"], r["per_day"],
                            plain.holding(r["hold"]), plain.per_trade(r["net_per_trade_usd"]),
                            hist_txt))
        # The same count the html board prints: a table headed "profitable" with no
        # word about how many of those profits were never testable is the strongest
        # claim in the report and the least supported. Counted over the rows this
        # section actually printed: it used to slice ten while listing eight, so the
        # sentence said "of these 10 profits" above a table of eight.
        slow = inv["profitable_slow"][:8]
        _middled = middled_away_note(inv.get("middled_away") or [])
        if _middled:
            lines.append(textwrap.fill(_middled, 96, initial_indent="  ",
                                       subsequent_indent="  "))
        unconfirmed = [r for r in slow if edge_cell(r)[0].startswith("too weak to judge")]
        if unconfirmed:
            lines.append("  of these %d profits, %d are unconfirmed: their test could only "
                         "have detected one several times larger than their fee bill"
                         % (len(slow), len(unconfirmed)))
        thin = [r for r in inv["thin_profitables"] if not _is_scalp(r)]
        if thin:
            lines.append("  set aside for too few trades: %s"
                         % ", ".join("%s on %s (%d)"
                                     % (r["rule"], _tf(r["timeframe"]), r["trades"])
                                     for r in thin[:6]))
    # Same index as the page, from the same producer, so the two surfaces cannot
    # disagree about what was tested or which rules lost.
    idx = rule_index(rows, cells=inv["scalps"] + inv["slow"], cleared=passed)
    if idx:
        lines += ["", "EVERY RULE THAT WAS TESTED (%d)" % len(idx),
                  textwrap.fill(rule_index_note(idx, passed), 96,
                                subsequent_indent="  ")]
        lines += _index_rows_text(idx)
    return "\n".join(lines)


def epochs(rows: list[dict] | None = None) -> dict:
    """How many distinct measurements sit in each cost-model epoch.

    Rows written before the model was versioned carry no stamp. They are reported as
    "unversioned" rather than being assumed to match the current definition.
    """
    from . import costmodel
    rows = research.load() if rows is None else rows
    counts: dict[str, int] = {}
    for r in rows:
        v = ((r.get("venue") or {}).get("cost_model")) or "unversioned"
        counts[v] = counts.get(v, 0) + 1
    current = costmodel.version()
    in_current = counts.get(current, 0)
    total = sum(counts.values()) or 1
    return {"current": current, "by_epoch": counts, "in_current": in_current,
            "total": sum(counts.values()),
            "share_current": round(in_current / total, 3),
            "mixed": len(counts) > 1}


def epoch_note(rows: list[dict] | None = None) -> str:
    """One plain sentence about comparability, for the top of a report."""
    e = epochs(rows)
    if not e["mixed"]:
        return ("Every measurement uses cost model %s, so the numbers in this report are "
                "directly comparable with each other." % e["current"])
    parts = ", ".join("%s: %d" % (k, v) for k, v in sorted(e["by_epoch"].items()))
    return ("Measurements span more than one cost definition (%s). Only the %d rows on "
            "%s are directly comparable with each other; the rest were measured before "
            "the model changed." % (parts, e["in_current"], e["current"]))


def weekday_grade_note(rows: list[dict] | None = None) -> str:
    """The owner's bar, in one sentence, with the count that clears it."""
    from . import grade
    rows = research.load() if rows is None else rows
    ok = grade.board(rows)
    if not ok:
        return ("No measurement trades a few times a week and makes money after costs. "
                "The bar: 0.5-20 trades a week, positive after fees, funding and spread, "
                "and at least %.0f%% a year so it does not take years to double."
                % grade.MIN_ANNUAL_RETURN_PCT)
    best = ok[0]
    return ("%d measurement(s) clear the bar. Best: %s on %s bars, %.1f trades a week, "
            "%.1f%% a year. The bar: 0.5-20 trades a week, positive after costs, at "
            "least %.0f%% a year."
            % (len(ok), (best["rule"] or "").replace("_", " "), _tf(best["timeframe"]),
               best["trades_per_week"], best["annual_return_pct"] or 0,
               grade.MIN_ANNUAL_RETURN_PCT))
