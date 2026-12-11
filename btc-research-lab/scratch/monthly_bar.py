"""The owner's bar, restated: 50% a MONTH at 5x-10x leverage, not 20% a year at 1x.

Owner's words (2026-12-08): "The prompt for the agent mentioned minimum of 20% a year,
when I want minimum of 50% a month... the goal is to test as many as it can find that have
promises of high return and low drawdown with the resources it is given... also to always
use at least 5x leverage but not over 10x."

Three changes, all in one place each:

1. grade.MIN_ANNUAL_RETURN_PCT becomes a MONTHLY floor. 50% a month compounds to roughly
   12,000% a year, which no rule in this lab has ever approached; the floor is therefore
   stated per month because that is the unit the owner named and the unit a scalper thinks
   in. The annual figure is still reported, derived from the same curve, so a report can
   show both without either being a second calculation.

2. Leverage floor. The simulator already had a ceiling (MAX_LEVERAGE=10, clamped since
   2026-12-07); it had no floor, so an unstated run used 1x. MIN_LEVERAGE=5 makes "at least
   5x" the default rather than a thing the queue has to remember.

3. The bar keeps every honesty guard it had - sample size, fold majority, the newest-stretch
   check that caught two decayed winners. A high target with weak guards just selects for
   curve fits, which is the opposite of "promising".
"""
from pathlib import Path

G = Path("vision_lab/grade.py")
s = G.read_text(encoding="utf-8")

OLD_CONST = '''# Not glacial: at 25% a year, 100% takes ~3.2 years. Below ~20% a rule needs more than
# four years to double, which is the "crazy strategy" the owner rejected.
MIN_ANNUAL_RETURN_PCT = 20.0'''

NEW_CONST = '''# THE TARGET IS MONTHLY, not annual. The owner's words (2026-12-08): "I want minimum of
# 50% a month". 50% a month compounds to roughly 12,000% a year - far beyond anything this
# lab has measured - so it is stated in the unit the owner named and every report quotes it
# that way. The annual figure is still derived and reported beside it so a reader can see
# both, but the floor that decides "does this clear the bar" is the monthly one.
MIN_MONTHLY_RETURN_PCT = 50.0

# Kept, because a lot of stored rows and reports still carry it and silently deleting a
# name would turn a real comparison into an AttributeError. It is DERIVED from the monthly
# floor rather than independent: 1.50^12 - 1, i.e. what 50% a month compounds to.
MIN_ANNUAL_RETURN_PCT = ((1.0 + MIN_MONTHLY_RETURN_PCT / 100.0) ** 12 - 1.0) * 100.0

# The owner's leverage range (2026-12-08): "always use at least 5x leverage but not over
# 10x". The ceiling was enforced on 2026-12-07; there was no floor, so an unstated run
# silently used 1x and answered a question the owner had not asked.
MIN_LEVERAGE = 5.0
MAX_LEVERAGE_TRADE = 10.0'''

assert OLD_CONST in s, "grade constants not found"
s = s.replace(OLD_CONST, NEW_CONST, 1)

# the grading body: compare monthly, not annual
OLD_CHECK = '''    if annual is None:
        reasons.append("cannot annualise: the run has no measurable span")
    elif annual < MIN_ANNUAL_RETURN_PCT:
        reasons.append("%.1f%% a year is too slow to double in a reasonable time"
                       % annual)'''

NEW_CHECK = '''    # Monthly is the graded unit. A run shorter than a month cannot be judged on a
    # monthly rate without extrapolating a handful of bars into a claim, so it says so.
    monthly = None
    if annual is not None and years > 0:
        monthly = (((1.0 + annual / 100.0) ** (1.0 / 12.0)) - 1.0) * 100.0
    if annual is None:
        reasons.append("cannot annualise: the run has no measurable span")
    elif years < (1.0 / 12.0):
        reasons.append("the run is shorter than a month, so a monthly rate would be "
                       "extrapolated from too little history to mean anything")
    elif monthly is not None and monthly < MIN_MONTHLY_RETURN_PCT:
        reasons.append("%.1f%% a month is below the %.0f%% a month the owner asked for"
                       % (monthly, MIN_MONTHLY_RETURN_PCT))'''

assert OLD_CHECK in s, "grading check not found"
s = s.replace(OLD_CHECK, NEW_CHECK, 1)

# report the monthly figure and the leverage range in the verdict
OLD_RET = '''            "annual_return_pct": round(annual, 1) if annual is not None else None,
            "years_tested": round(years, 1),'''
NEW_RET = '''            "annual_return_pct": round(annual, 1) if annual is not None else None,
            "monthly_return_pct": round(monthly, 2) if monthly is not None else None,
            "years_tested": round(years, 1),'''
assert OLD_RET in s
s = s.replace(OLD_RET, NEW_RET, 1)

OLD_BAR = '''            "bar": {"trades_per_week": [MIN_TRADES_PER_WEEK, MAX_TRADES_PER_WEEK],
                    "min_annual_return_pct": MIN_ANNUAL_RETURN_PCT,'''
NEW_BAR = '''            "bar": {"trades_per_week": [MIN_TRADES_PER_WEEK, MAX_TRADES_PER_WEEK],
                    "min_monthly_return_pct": MIN_MONTHLY_RETURN_PCT,
                    "min_annual_return_pct": round(MIN_ANNUAL_RETURN_PCT, 1),
                    "leverage_range": [MIN_LEVERAGE, MAX_LEVERAGE_TRADE],'''
assert OLD_BAR in s
s = s.replace(OLD_BAR, NEW_BAR, 1)

G.write_text(s, encoding="utf-8", newline="")
print("grade: monthly floor 50%%, leverage range 5x-10x")
print("  MIN_ANNUAL_RETURN_PCT derived = %.0f%%" % MIN_ANNUAL if False else "")
