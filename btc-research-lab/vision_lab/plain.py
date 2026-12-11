"""Plain English: one place that turns the lab's shorthand into sentences.

The lab's own vocabulary is precise but unreadable to anyone who is not sitting in
the code: "R", "PF", "folds", "8xATR", "DSR", "cost_ratio". Those are fine inside a
diff and useless in a report meant for a person. Every human-facing string goes
through this module, so the wording is translated once rather than improvised at
each call site.

Rules of the house:
  * a sentence, not a token column
  * say what happened to real money ("$0.38 of every trade")
  * name the comparison, never a bare ratio ("6 times bigger than the profit")
  * no abbreviation that needs a glossary
"""
from __future__ import annotations


def money(usd: float | None) -> str:
    """A dollar amount a person can picture, with its sign spelled out.

    Every branch carries its own verb, including the sub-cent one. It used to
    return a bare "less than a cent" below a cent, which is a clause with no verb:
    dropped into a sentence it read "a typical trade less than a cent", and it was
    the only branch that lost the sign, so a rule one cent behind and a rule one
    cent ahead printed identically. Callers had to work around it locally
    (`inventory._headline_line` did, in 2026-12-04); now they do not.
    """
    if usd is None:
        return "an unknown amount of money"
    if abs(usd) < 1e-12:
        return "made nothing"
    if abs(usd) < 0.01:
        return "made less than a cent" if usd > 0 else "lost less than a cent"
    cents = round(abs(usd), 2)
    if cents < 1:
        return "%s %.0f cents" % ("made" if usd > 0 else "lost", cents * 100)
    return "%s $%.2f" % ("made" if usd > 0 else "lost", cents)


def per_trade(usd: float | None) -> str:
    """What one trade did, on average.

    Delegates the amount to `money`, so the sign survives at every size. The old
    sub-cent branch said "each trade came out even, before rounding" for -0.004,
    which is not true: the trade lost a little.
    """
    if usd is None:
        return "we do not know what a trade made"
    if abs(usd) < 1e-12:
        return "each trade came out exactly level"
    return "each trade %s" % money(usd)


def percent(value: float | None, of: str = "") -> str:
    if value is None:
        return "an unknown share"
    return "%.1f%%%s" % (value, (" " + of) if of else "")


def times(a: float | None, b: float | None) -> str:
    """'six times bigger than' — a ratio only ever stated as a comparison."""
    if a is None or b in (None, 0):
        return "an unknown multiple of"
    ratio = a / b
    if ratio >= 10:
        return "%.0f times bigger than" % ratio
    if ratio >= 1:
        return "%.1f times bigger than" % ratio
    return "smaller than"


def frequency(per_day: float | None) -> str:
    if per_day is None:
        return "an unknown number of trades"
    if per_day < 1:
        weeks = 7 / per_day if per_day > 0 else 0
        return ("about one trade every %.0f weeks" % weeks if weeks >= 2
                else "about one trade a week")
    if per_day < 2:
        return "about one trade a day"
    return "about %.1f trades a day" % per_day


def holding(minutes: float | None) -> str:
    if minutes is None:
        return "an unknown time"
    if minutes < 60:
        return "%.0f minutes" % minutes
    if minutes < 60 * 36:
        return "%.1f hours" % (minutes / 60)
    days = minutes / 1440
    if days < 14:
        return "%.1f days" % days
    return "%.1f weeks" % (days / 7)


def stop_distance(atr_multiple: float | None) -> str:
    """What a stop multiple actually means in price movement."""
    if not atr_multiple:
        return "at an unstated distance from the price"
    return ("%.0f times the market's typical bar-to-bar swing away from the entry"
            % float(atr_multiple))


def edge_word(value: float | None) -> str:
    """Judge a per-trade number without quoting 'R'."""
    if value is None:
        return "unknown"
    if value <= -0.15:
        return "a loser"
    if value <= 0:
        return "roughly a wash"
    if value < 0.15:
        return "too thin to survive the costs"
    return "a real edge"


def verdict(entry: dict) -> str:
    """Turn one measured rule into the sentence a person would actually say.

    Reads only fields the registry always has, and degrades to "unclear" rather
    than inventing a number.
    """
    name = (entry.get("family") or "this rule").replace("_", " ")
    timeframe = str(entry.get("timeframe") or "?")
    tf_txt = ("every %s minutes" % timeframe if timeframe.isdigit() and int(timeframe) < 60
              else ("every %s hours" % (int(timeframe) // 60) if timeframe.isdigit()
                    else "on %s bars" % timeframe))
    scalp = entry.get("scalp") or {}
    m = scalp.get("metrics") or {}
    trades = m.get("trades") or entry.get("trades")
    if not trades:
        return "%s looked at %s never placed a trade." % (name.capitalize(), tf_txt)

    bits = ["%s, looking at the chart %s, placed %d trades."
            % (name.capitalize(), tf_txt, trades)]
    if m.get("gross_per_trade_usd") is not None:
        bits.append("Before fees, %s." % per_trade(m["gross_per_trade_usd"]))
    fees = m.get("fees_usd")
    if fees:
        bits.append("Fees and funding took $%.0f." % abs(fees))
    if m.get("net_per_trade_usd") is not None:
        bits.append("After all of that, %s." % per_trade(m["net_per_trade_usd"]))
    if m.get("median_hold_minutes"):
        bits.append("It held a position for about %s."
                    % holding(m["median_hold_minutes"]))
    if m.get("trades_per_day"):
        bits.append("That is %s." % frequency(m["trades_per_day"]))
    return " ".join(bits)


def refusal(entry: dict) -> str:
    """Why a measured rule was not accepted, without the internal vocabulary."""
    why = (entry.get("scalp") or {}).get("verdict", {}).get("reasons") or []
    said = []
    for r in why:
        low = r.lower()
        if "loses per trade" in low:
            said.append("it loses money on the average trade once costs are paid")
        elif "costs eat" in low:
            said.append("trading costs swallow most of what it wins")
        elif "too infrequent" in low:
            said.append("it trades too rarely to be worth watching all day")
        elif "holds too long" in low:
            said.append("it holds positions far too long for short-term trading")
        else:
            said.append(r)
    return "; ".join(said) or "it did not clear the bar"
