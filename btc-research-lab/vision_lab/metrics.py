"""Trade-list statistics: realised R, folds, drawdown, cost split, baselines."""
from __future__ import annotations

import json
import math
from statistics import NormalDist

from . import config, data

# Deflated Sharpe (Bailey & Lopez de Prado 2014): the Sharpe of the *best* of N
# tried configurations is inflated by the selection itself, so a candidate has to
# beat the maximum a pure-noise search of the same size would be expected to
# produce before its edge counts as evidence. This lab had measured 964
# configurations when the gate was added: the best cell (ha_trend 120, 6/6 folds,
# +0.49R) carries a deflated probability of 0.08 against 964 trials and 0.90
# against its own 8-config cell — i.e. not yet distinguishable from noise.
_ND = NormalDist()
_EULER = 0.5772156649015329      # gamma, from the E[max] approximation
DSR_MIN = 0.95                   # probability a candidate must clear to be graded



def _atr_lookup(bars: list[dict], length: int = 14) -> tuple[dict, list[dict]]:
    atr = data.atr_series(bars, length)
    return {b["t"]: atr[i] for i, b in enumerate(bars)}, bars


def annotate_r(trades: list[dict], bars: list[dict], plan: dict, mode: str) -> list[dict]:
    """Attach per-trade risk and R multiple.

    mode 'premise': risk = stop_atr * ATR(entry bar)
    mode 'absolute': risk = |entry_px - stop_px|
    """
    atr_map, _ = _atr_lookup(bars)
    out = []
    for t in trades:
        atr = atr_map.get(t["entry_t"])
        if mode == "premise":
            risk_unit = float(plan["stop_atr"]) * (atr or 0.0)
        else:
            risk_unit = abs(t["entry_px"] - float(plan["stop_px"]))
            if risk_unit == 0:
                risk_unit = abs(t["entry_px"] - float(plan["stop_px"])) or 1e-9
        if not risk_unit or risk_unit <= 0:
            continue
        rec = dict(t)
        rec["risk_unit"] = risk_unit
        rec["risk_usd"] = risk_unit * t["qty"]
        rec["r"] = t["pnl"] / rec["risk_usd"] if rec["risk_usd"] else 0.0
        rec["r_price"] = (t["exit_px"] - t["entry_px"]) * t["dir"] / risk_unit
        rec["bars"] = max(0, round((t["exit_t"] - t["entry_t"]) / 3_600_000))
        out.append(rec)
    return out


def _folds(trades: list[dict], k: int = 3) -> list[dict]:
    if not trades:
        return []
    ordered = sorted(trades, key=lambda t: t["entry_t"])
    base, extra = divmod(len(ordered), k)
    folds, cursor = [], 0
    for i in range(k):
        take = base + (1 if i < extra else 0)
        chunk = ordered[cursor:cursor + take]
        cursor += take
        if not chunk:
            continue
        rs = [t["r"] for t in chunk]
        wins = sum(1 for r in rs if r > 0)
        folds.append({"fold": i + 1, "trades": len(chunk), "sum_r": round(sum(rs), 2),
                      "mean_r": round(sum(rs) / len(rs), 3),
                      "avg_r": round(sum(rs) / len(rs), 3),
                      "win_rate": round(100 * wins / len(chunk), 1),
                      "start": chunk[0]["entry_t"], "end": chunk[-1]["entry_t"]})
    return folds


def stats(trades: list[dict], capital: float = config.INITIAL_CAPITAL) -> dict:
    if not trades:
        return {"trades": 0, "note": "no trades produced"}
    rs = [t["r"] for t in trades]
    pnls = [t["pnl"] for t in trades]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    gross_win = sum(p for p in pnls if p > 0)
    gross_loss = -sum(p for p in pnls if p < 0)
    equity, peak, maxdd = capital, capital, 0.0
    curve = []
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        maxdd = max(maxdd, peak - equity)
        curve.append(round(equity, 2))
    be_wr = (-(sum(losses) / len(losses)) /
             ((sum(wins) / len(wins)) - (sum(losses) / len(losses)))) if wins and losses else None
    return {
        "trades": len(trades),
        "win_rate": round(100 * len(wins) / len(trades), 1),
        "avg_win_r": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss_r": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "expectancy_r": round(sum(rs) / len(rs), 3),
        "sum_r": round(sum(rs), 2),
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "net_pnl": round(sum(pnls), 2),
        "return_pct": round(100 * sum(pnls) / capital, 2),
        "max_dd_pct": round(100 * maxdd / capital, 2),
        "breakeven_wr": round(100 * be_wr, 1) if be_wr is not None else None,
        "avg_bars": round(sum(t.get("bars", 0) for t in trades) / len(trades), 1),
        "equity": curve,
        "folds": _folds(trades),
    }


def buy_and_hold(bars: list[dict], start_t: int, end_t: int, capital: float = config.INITIAL_CAPITAL) -> dict:
    seg = [b for b in bars if start_t <= b["t"] <= end_t]
    if len(seg) < 2:
        return {"return_pct": None}
    return {"return_pct": round(100 * (seg[-1]["c"] / seg[0]["c"] - 1), 2),
            "peak_to_trough_pct": round(100 * (min(b["l"] for b in seg) / max(b["h"] for b in seg) - 1), 2),
            "bars": len(seg)}


def compare(variant: dict, baseline: dict | None) -> str:
    """One-line verdict comparing a plan against its unfiltered geometry."""
    if not variant.get("trades"):
        return "no trades — premise never fires on this history"
    if not baseline or not baseline.get("trades"):
        return "no baseline available"
    e_v, e_b = variant["expectancy_r"], baseline["expectancy_r"]
    folds = variant.get("folds", [])
    positive = sum(1 for f in folds if f["sum_r"] > 0)
    return (f"expectancy {e_v:+.3f}R vs {e_b:+.3f}R unfiltered "
            f"(edge {e_v - e_b:+.3f}R), {positive}/{len(folds)} folds positive")


# ------------------------------------------------------- selection correction
def sharpe_per_trade(rs: list[float]) -> float:
    """Sharpe measured per trade: mean R over the standard deviation of R.

    Per trade, not per bar, because that is the unit the selection was made in —
    the winner is the cell whose *trades* paid, and a per-bar Sharpe computed off
    an equity curve cannot say how many trials bought it.
    """
    rs = [r for r in rs if math.isfinite(r)]
    if len(rs) < 2:
        return 0.0
    mu = sum(rs) / len(rs)
    var = sum((r - mu) ** 2 for r in rs) / (len(rs) - 1)
    return mu / math.sqrt(var) if var > 0 else 0.0


def expected_max_sharpe(trials: int) -> float:
    """E[max] of `trials` i.i.d. zero-mean Sharpe estimates (Bailey/LdP).

    The best of many coins flipped in noise is not a coin with an edge, and this
    is the value it is expected to beat. Uses the standard Gumbel approximation
    with the Euler-Mascheroni correction; `trials <= 1` expects nothing.
    """
    trials = max(int(trials), 1)
    if trials <= 1:
        return 0.0
    hi = _ND.inv_cdf(1.0 - 1.0 / trials)
    lo = _ND.inv_cdf(1.0 - 1.0 / (trials * math.e))
    return (1.0 - _EULER) * hi + _EULER * lo


def _moments(rs: list[float]) -> tuple[float, float]:
    n = len(rs)
    mu = sum(rs) / n
    var = sum((r - mu) ** 2 for r in rs) / n
    sd = math.sqrt(var)
    if sd <= 0:
        return 0.0, 3.0
    skew = (sum((r - mu) ** 3 for r in rs) / n) / sd ** 3
    kurt = (sum((r - mu) ** 4 for r in rs) / n) / sd ** 4
    return skew, kurt


def deflate(rs: list[float], trials: int, min_prob: float = DSR_MIN) -> dict:
    """Probability the candidate's Sharpe is not the best of `trials` in noise.

    Returns the deflated Sharpes (probabilistic and ratio form), the selection
    threshold it had to beat, and a grade. `passes` is the only field a gate
    should read. Skew and kurtosis enter because a payoff with fat right tails
    (every trend-following cell here has kurtosis 26-41) makes the same Sharpe
    far less certain than a normal one — the un-deflated t-stat overstates it.
    """
    rs = [r for r in rs if math.isfinite(r)]
    n = len(rs)
    sr = sharpe_per_trade(rs)
    if n < 2:
        return {"n": n, "sharpe": 0.0, "trials": int(trials), "threshold": None,
                "dsr": 0.0, "passes": False, "grade": "insufficient",
                "why": "fewer than 2 trades"}
    skew, kurt = _moments(rs)
    trials = max(int(trials), 1)
    sr0 = expected_max_sharpe(trials) / math.sqrt(n)
    denom_sq = 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * sr * sr
    denom = math.sqrt(denom_sq) if denom_sq > 0 else 0.0
    if denom <= 0:
        dsr, ratio = 0.0, None
    else:
        dsr = _ND.cdf((sr - sr0) * math.sqrt(n - 1) / denom)
        ratio = (sr - sr0) / sr0 if sr0 > 0 else None
    return {"n": n, "sharpe": round(sr, 4), "trials": trials,
            "threshold": round(sr0, 4), "dsr": round(dsr, 4),
            "sharpe_ratio_vs_threshold": round(ratio, 3) if ratio is not None else None,
            "skew": round(skew, 2), "kurtosis": round(kurt, 1),
            "passes": bool(dsr >= min_prob),
            "grade": ("survives-selection" if dsr >= min_prob else
                      "selection-explains-it" if dsr < 0.5 else "weak"),
            "why": ("beats the best-of-%d threshold with probability %.2f (needs %.2f)"
                    % (trials, dsr, min_prob))}


def _hypothesis(row: dict) -> tuple:
    """What makes two registry rows the same *experiment*.

    A configuration is identified by family, timeframe, parameters, stop, the
    lookback it was graded over, **and how its trades were paid for**. Re-measuring
    one of those (a re-run, a `review` refresh, a unit the loop re-proposed by
    mistake) produces another row of the *same* hypothesis; it did not compete with
    anything and must not inflate the search.

    The cost arm is part of the identity and used not to be. The registry's own
    reader (`research._identity`, deferring to `loop._cost_key`) has counted it
    since the maker arm was added, because a resting entry and a crossed entry are
    different experiments; this counter did not, so the selection correction was
    deflated by a search smaller than the one that actually happened. Measured
    2026-12-04 on the live registry: 2,308 hypotheses by this key against 3,568 by
    the registry's, a bar of 3.49 standard errors against 3.60, and the cells the
    board leads with are the ones it hit hardest — bb_walk 120m has 144 configs
    counted inside its own cell against 237 real ones, bb_walk 15m 142 against 236.

    Nothing on the board moved the day this landed (the strongest reading in the
    registry is 3.06 sigma, below both bars), so this is a correctness fix: the
    machine was grading every future candidate against a search it had not run.
    """
    return (row.get("family"), str(row.get("timeframe")),
            json.dumps(row.get("params") or {}, sort_keys=True),
            row.get("stop_atr"), row.get("days"),
            (row.get("venue") or {}).get("entry_fill") or "taker",
            (row.get("venue") or {}).get("exit_fill") or "taker",
            (row.get("venue") or {}).get("maker_fill") or "touch")


def trials_of(rows: list[dict], family: str | None = None,
              timeframe: str | None = None,
              candidate: dict | None = None) -> tuple[int, int]:
    """(overall, within) — how many distinct hypotheses the search contains.

    Two counts, because they answer different questions. `within` is the honest
    count for a cell (only the configs of that family/timeframe competed with each
    other), `overall` is the count for the whole lab (every measured cell competed
    to be the leader).

    `candidate` is the row being graded, if it is not in `rows` yet. Because
    configurations are deduped, the caller can no longer just add one: a re-run of
    an existing config IS in the registry, and adding it again is exactly the
    double-count this fixes. Pass the candidate and it joins the set by its own
    identity — counted if it is new, absorbed if it is a repeat.

    Counted **per distinct configuration, not per row**. The registry is an
    append-only log of everything the loop did, so the same cell can appear a
    thousand times: `rsi_reversion 5m` sat at 1003 identical rows on 2026-12-01,
    and 1478 rows then represented 225 real hypotheses. Deflating by the row count
    made the correction a function of how often the loop re-proposed a unit (a
    duplicate bug in the queue, since fixed) rather than of how many rules were
    actually tried — the same candidate's DSR moved every tick while its evidence
    did not. Counting hypotheses is the number the Bailey/LdP formula is about.

    A refused row (a bad series, never graded) is not a trial either: nothing was
    learned about that config, so it cannot have bought the winner's Sharpe.
    """
    seen: set[tuple] = set()
    seen_within: set[tuple] = set()
    for row in rows:
        if row.get("verdict") == "refused":
            continue
        key = _hypothesis(row)
        seen.add(key)
        if ((family is None or row.get("family") == family)
                and (timeframe is None or str(row.get("timeframe")) == str(timeframe))):
            seen_within.add(key)
    if candidate:
        key = _hypothesis(candidate)
        seen.add(key)
        if ((family is None or candidate.get("family") == family)
                and (timeframe is None or str(candidate.get("timeframe")) == str(timeframe))):
            seen_within.add(key)
    return len(seen), len(seen_within)


# ------------------------------------------------------------ portfolio maths
# Two rules are not two edges. Running both means both lots of fees, both
# exposures, and — if they fire on the same move — one idea counted twice. The
# arithmetic below answers the only question that decides whether a second rule
# earns a place: does the pair make more money per *day* than the better rule
# alone, and does it make the ride smoother, without pretending either rule's
# per-trade edge improved?
#
# That last part is a theorem, not a preference: with the same size on each leg,
# the combined book's per-trade expectancy is a trade-count-weighted average of
# the legs' expectancies, so it can never exceed the best leg's. Diversification
# buys frequency and smoothness; it never buys a better trade. Any report that
# shows a portfolio beating its best member per trade is reporting an artefact.
DAY_MS = 86_400_000
PORT_MIN_TRADES = 40        # below this a leg has no expectancy to combine
PORT_DUP_CORR = 0.5         # at or above this the two rules are one idea twice
PORT_MIN_GAIN = 0.10        # share of risk-adjusted gain a second leg must add


def settle(trades: list[dict] | None, bucket_ms: int = DAY_MS) -> dict:
    """Net R booked into calendar buckets by the time each trade *closed*.

    Bucketing by exit, not entry, is the only honest choice: a trade's outcome is
    unknown until it exits, so attributing it to its entry day would let the book
    appear to have earned money it did not know about yet. One bucket per day
    keeps two rules comparable without needing their trades to line up.
    """
    by_bucket: dict[int, float] = {}
    counts: dict[int, int] = {}
    # Local import: `wf` is the one reader of what a trade kept after both cost
    # legs, and this module must not grow a second definition of it.
    from .wf import net_r
    for t in (trades or []):
        ts = t.get("exit_t")
        if ts is None:
            continue
        k = int(ts) // int(bucket_ms)
        by_bucket[k] = by_bucket.get(k, 0.0) + net_r(t)
        counts[k] = counts.get(k, 0) + 1
    return {"bucket": int(bucket_ms),
            "r": {k: round(v, 6) for k, v in by_bucket.items()},
            "trades": counts,
            "total_r": round(sum(by_bucket.values()), 6),
            "trade_count": sum(counts.values())}


def _bucket_stats(series: dict) -> dict:
    """Mean, spread and smoothness of a per-bucket net-R series."""
    return _aligned_stats(list((series or {}).get("r", {}).values()),
                          int((series or {}).get("trade_count") or 0))


def _aligned_stats(vals: list[float], trade_count: int) -> dict:
    """Same statistics over an explicit per-bucket vector (one entry per day).

    Two rules measured on their own *active* days are not comparable: a rule that
    trades twice a week concentrates its whole result into 100 days, so its mean
    per active day is inflated against a rule that trades every day. Every leg in
    a portfolio is therefore read on the same calendar, with a day it sat out
    counted as the zero it earned. That shared denominator is what makes "more
    per day" mean more money and not more exposure.
    """
    vals = list(vals or [])
    n = len(vals)
    if not n:
        return {"buckets": 0, "trade_count": int(trade_count), "total_r": 0.0,
                "mean_r": None, "sd_r": None, "sharpe": None, "worst_r": None,
                "best_r": None, "positive_share": None, "trades_per_bucket": None,
                "r_per_trade": None}
    mu = sum(vals) / n
    var = sum((v - mu) ** 2 for v in vals) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    return {"buckets": n, "trade_count": int(trade_count),
            "total_r": round(sum(vals), 6),
            "mean_r": round(mu, 6), "sd_r": round(sd, 6),
            "sharpe": round(mu / sd, 4) if sd > 0 else None,
            "worst_r": round(min(vals), 6), "best_r": round(max(vals), 6),
            "positive_share": round(sum(1 for v in vals if v > 0) / n, 4),
            "trades_per_bucket": round(trade_count / n, 4),
            # The number a layman reads: what one trade earned, net.
            "r_per_trade": (round(sum(vals) / trade_count, 6) if trade_count else None)}


def align(*series: dict, window: tuple[int, int] | None = None) -> list[list[float]]:
    """The same buckets for every series, zero where that rule did not trade.

    A day a rule sat out is a day it carried no risk and earned nothing — zero,
    not absent. Dropping those days would correlate the two rules only on the
    days they both happened to trade, which is exactly the sub-population in
    which they look most alike.

    `window` is the (first, last) bucket both rules were measured over. Without
    it a rule with a long cache and a rule with a short one would each be read
    over the union of their histories, and the short-history rule would be
    credited with months of zeros it was never asked about — so the pair would
    look calmer and poorer than it can be. Only the shared window is graded.

    The grid is *contiguous over that window*, not just the days something
    traded. A day with no position earned exactly zero, and leaving those days
    out reads the book's smoothness and its daily average off its busiest days
    only — measured here, that inflates the daily average by 2.6x on a 60-minute
    book that trades roughly once a day.
    """
    if window:
        lo, hi = int(window[0]), int(window[1])
        grid = list(range(lo, hi + 1))
    else:
        grid = sorted({k for s in series for k in (s or {}).get("r", {})})
    return [[float((s or {}).get("r", {}).get(k, 0.0)) for k in grid] for s in series]


def corr(a: list[float], b: list[float]) -> float | None:
    """Pearson correlation of two aligned per-bucket series.

    Returns None when either side has no variation, because a flat series has no
    correlation to report — that is a *no data* answer, not a zero. Reporting 0.0
    there would advertise independence the measurement never saw.
    """
    n = min(len(a), len(b))
    if n < 3:
        return None
    a, b = a[:n], b[:n]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        # A flat series has no *statistical* correlation to report, so the answer
        # is None and not 0.0 — except in the one case where the data settles the
        # question without statistics: two books with identical results are the
        # same rule, and calling that "unmeasured" would let a duplicate through
        # as diversity.
        if a == b:
            return 1.0
        return None
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    return round(cov / math.sqrt(va * vb), 4)


def _usd_per_day(stats: dict) -> float | None:
    """What this leg earned per calendar day, in dollars, from its own measurement.

    None (not zero) when the leg carries no dollar figure: "we did not price it"
    and "it made nothing" are different facts and must not print the same.
    """
    usd, freq = stats.get("usd_per_trade"), stats.get("trades_per_bucket")
    if usd is None or freq is None:
        return None
    return round(float(usd) * float(freq), 4)


def portfolio(legs: list[dict], bucket_ms: int = DAY_MS,
              window: tuple[int, int] | None = None) -> dict:
    """Measure what two (or more) rules together do that neither does alone.

    `legs` is a list of ``{"label": str, "trades": [...]}``. Each leg is charged
    the fees and funding already on its own trade rows, so nothing here is a
    model — it is the same money the single-rule measurements booked.

    Every rule is sized at the same risk per trade, which makes the combined
    book's daily R the plain sum of the legs' daily R. That is the honest reading
    of "trade both": same stake each, so a leg that fires three times as often
    carries three times the exposure — and pays three times the fees. A
    combination that only looks better because the busier leg was down-weighted
    is not a finding, it is leverage.
    """
    prepared, refused = [], []
    for leg in (legs or []):
        label = str(leg.get("label") or "leg")
        s = settle(leg.get("trades"), bucket_ms)
        st = _bucket_stats(s)
        # Dollars, because "0.06 of a risk unit a day" is not a sentence anyone
        # can act on. The per-trade dollar figure comes from the leg's own scalp
        # block, so the day total is that figure times its trade frequency —
        # measured, not a new estimate.
        st["usd_per_trade"] = leg.get("usd_per_trade")
        prepared.append({"label": label, "series": s, "stats": st})
        if st["trade_count"] == 0:
            refused.append({"label": label, "why": "no trades settled in this window"})
        elif st["trade_count"] < PORT_MIN_TRADES:
            refused.append({"label": label,
                            "why": "%d trades is below the %d-trade bar"
                                   % (st["trade_count"], PORT_MIN_TRADES)})
    out = {"legs": [{"label": p["label"], **p["stats"]} for p in prepared],
           "refused": refused, "bucket_minutes": int(bucket_ms // 60_000),
           "criteria": ("per-trade expectancy of the pair is a trade-count-weighted "
                        "average of the legs, so it can never beat the best leg; a "
                        "second rule earns its place only by more money per day and a "
                        "smoother ride (bucket Sharpe up >= %.0f%%)"
                        % (100 * PORT_MIN_GAIN))}
    if refused:
        out.update({"verdict": "unmeasurable", "why": "; ".join(
            "%s: %s" % (r["label"], r["why"]) for r in refused),
            "combined": None, "pairs": [], "best_single": None})
        return out
    if len(prepared) < 2:
        out.update({"verdict": "unmeasurable", "why": "a portfolio needs at least two legs",
                    "combined": None, "pairs": [], "best_single": None})
        return out

    # The shared calendar: the span both rules were asked about. Defaulting to
    # the intersection of what they *traded* would quietly credit the busier rule
    # with the other one's quiet months, so the caller's own measurement window
    # wins when it supplies one.
    span = window
    if span is None:
        lows = [min(p["series"]["r"]) for p in prepared if p["series"]["r"]]
        highs = [max(p["series"]["r"]) for p in prepared if p["series"]["r"]]
        span = (max(lows), min(highs)) if lows and highs else None
    aligned = align(*[p["series"] for p in prepared], window=span)
    # Re-read every leg on the shared calendar. Without this, each leg's "per day"
    # was its mean over its own active days only, so the rule that traded least
    # often looked the busiest — and the pair inherited every skipped day as a
    # zero, which made the single rule look better than it could possibly be.
    counts = [p["stats"]["trade_count"] for p in prepared]
    # `usd_per_trade` rides along: it is priced by the simulator, not by this
    # re-read, and a stats rebuild that dropped it would silently turn a measured
    # dollar figure into "unpriced" — the exact no-data/pass confusion this lab
    # refuses everywhere else.
    usds = [p["stats"].get("usd_per_trade") for p in prepared]
    on_grid = [_aligned_stats(vec, cnt) for vec, cnt in zip(aligned, counts)]
    for p, st, usd in zip(prepared, on_grid, usds):
        st["usd_per_trade"] = usd
        p["stats"] = st
    pairs = []
    for i in range(len(prepared)):
        for j in range(i + 1, len(prepared)):
            pairs.append({"a": prepared[i]["label"], "b": prepared[j]["label"],
                          "corr": corr(aligned[i], aligned[j])})

    total = [sum(col) for col in zip(*aligned)]
    combined_series = {"r": {idx: round(v, 6) for idx, v in enumerate(total)},
                       "trade_count": sum(p["stats"]["trade_count"] for p in prepared),
                       "bucket": int(bucket_ms)}
    cstats = _bucket_stats(combined_series)

    best = max(prepared, key=lambda p: (p["stats"]["r_per_trade"] or -9e9))
    best_stats = best["stats"]
    gain_day = ((cstats["mean_r"] or 0.0) - (best_stats["mean_r"] or 0.0)
                if cstats["mean_r"] is not None and best_stats["mean_r"] is not None
                else None)
    gain_sharpe = ((cstats["sharpe"] or 0.0) - (best_stats["sharpe"] or 0.0)
                   if cstats["sharpe"] is not None and best_stats["sharpe"] else None)
    rel = (gain_sharpe / abs(best_stats["sharpe"])
           if gain_sharpe is not None and best_stats["sharpe"] else None)
    max_corr = max((p["corr"] for p in pairs if p["corr"] is not None), default=None)
    losers = [p["label"] for p in prepared if (p["stats"]["r_per_trade"] or 0) <= 0]

    # The scalp bar, applied to the *pair* rather than to a leg: an "adds" verdict
    # on a book that fires once a day is a portfolio of swing trades, and this lab
    # does not ship those. Every number here comes from the leg trade rows.
    from . import scalp as scalp_mod
    hold_min = []
    for leg in (legs or []):
        for r in (leg.get("trades") or []):
            if r.get("entry_t") and r.get("exit_t"):
                hold_min.append((int(r["exit_t"]) - int(r["entry_t"])) / 60_000.0)
    hold_min.sort()
    median_hold = hold_min[len(hold_min) // 2] if hold_min else None
    tpd = (cstats["trade_count"] / cstats["buckets"]) if cstats["buckets"] else None
    legs_out = [{"label": p["label"], **p["stats"],
                 "usd_per_day": _usd_per_day(p["stats"])} for p in prepared]
    usd_pt = _avg_usd(legs_out, cstats)
    scalp_reasons = []
    if usd_pt is None or usd_pt <= 0:
        scalp_reasons.append("it does not make money per trade after costs")
    if tpd is None or tpd < scalp_mod.MIN_TRADES_PER_DAY:
        scalp_reasons.append("it fires %.2f times a day, and a scalp needs %.1f"
                             % (tpd or 0.0, scalp_mod.MIN_TRADES_PER_DAY))
    if median_hold is not None and median_hold > scalp_mod.MAX_HOLD_MINUTES:
        scalp_reasons.append("it holds %.0f minutes on average, and a scalp stops at %.0f"
                             % (median_hold, scalp_mod.MAX_HOLD_MINUTES))

    # A losing leg can never be rescued by a partner: at equal size the pair's
    # daily R is the sum of the legs' daily R, and its per-trade expectancy is
    # their trade-weighted average. Two negatives have no positive combination,
    # so the verdict is settled before any correlation is looked at.
    if losers:
        verdict = "drags"
        why = ("%s %s money per trade after costs, and adding a losing leg can only "
               "pull the pair toward it — a second rule cannot repair a losing first one"
               % (" and ".join(losers), "loses" if len(losers) == 1 else "lose"))
    elif max_corr is None:
        verdict = "unproven"
        why = "the legs never varied together often enough to measure their correlation"
    elif rel is not None and rel >= PORT_MIN_GAIN and (gain_day or 0) > 0:
        # Diversification is real here, but it is not yet a scalp. Saying "adds"
        # without saying "and still not a scalp" would let a once-a-day book ride
        # a positive verdict into the report, which is the one thing this lab has
        # spent the most effort refusing.
        verdict = "adds-but-not-a-scalp" if scalp_reasons else "adds"
        why = ("the pair earns more per day than the better leg alone and rides "
               "smoother doing it (bucket Sharpe %+.0f%%), with a correlation of %.2f"
               % (100 * rel, max_corr))
        if scalp_reasons:
            why += "; but " + "; ".join(scalp_reasons)
    elif max_corr >= PORT_DUP_CORR:
        verdict = "duplicates"
        why = ("the legs move together (correlation %.2f): the second rule is the "
               "first one again, with a second fee bill" % max_corr)
    else:
        verdict = "drags"
        why = ("the second leg's extra frequency does not pay for the extra "
               "exposure: bucket Sharpe moves %s versus the better leg alone"
               % (("%+.0f%%" % (100 * rel)) if rel is not None else "in an unmeasured way"))

    # Rebuilt here, not at the top: the first snapshot was taken before the legs
    # were re-read on the shared calendar, so it carried each rule's own active-day
    # denominator — the exact mismatch this function exists to avoid.
    out["legs"] = legs_out
    out.update({"scalp": {"ok": not scalp_reasons, "reasons": scalp_reasons,
                          "trades_per_day": (round(tpd, 3) if tpd is not None else None),
                          "median_hold_minutes": (round(median_hold, 1)
                                                  if median_hold is not None else None),
                          "usd_per_trade": usd_pt},
                "combined": cstats, "pairs": pairs,
                "best_single": {"label": best["label"], **best_stats},
                "gain_per_day_r": (round(gain_day, 6) if gain_day is not None else None),
                "gain_sharpe": (round(gain_sharpe, 4) if gain_sharpe is not None else None),
                "relative_sharpe": (round(rel, 4) if rel is not None else None),
                "max_corr": max_corr, "verdict": verdict, "why": why,
                "usd_per_trade": usd_pt,
                "usd_per_day": _sum_or_none([leg["usd_per_day"] for leg in legs_out]),
                "best_usd_per_day": _usd_per_day(best_stats)})
    return out


def _sum_or_none(vals: list) -> float | None:
    """Sum, or None if any part is unmeasured (a partial total would understate)."""
    if not vals or any(v is None for v in vals):
        return None
    return round(sum(float(v) for v in vals), 4)


def portfolio_text(book: dict) -> str:
    """One plain-English line about a portfolio: dollars per trade and per day.

    Written for someone who will not read an R. The per-trade figure is the one
    that must never look improved — at equal size the pair's per-trade result is
    an average of its legs, so it always lands between them and can only match
    the better leg from below.
    """
    if not book or book.get("verdict") in (None, "unmeasurable"):
        return "not measurable: %s" % ((book or {}).get("why") or "no legs")
    best = book.get("best_single") or {}
    comb = book.get("combined") or {}
    legs = book.get("legs") or []
    labels = {leg["label"]: leg for leg in legs}
    best_leg = labels.get(best.get("label"), {})

    def money(v):
        return "unpriced" if v is None else ("$%.2f" % v if abs(v) >= 0.01 else "$%.3f" % v)

    head = "%s" % book["verdict"].upper()
    per_trade = ("Together they earn %s a trade against %s for the better rule on "
                 "its own" % (money(book.get("usd_per_trade")),
                              money(best_leg.get("usd_per_trade"))))
    per_day = (" and %s a day against %s." % (money(book.get("usd_per_day")),
                                             money(book.get("best_usd_per_day")))
               if book.get("usd_per_day") is not None else ".")
    corr = book.get("max_corr")
    tail = (" The two rules' daily results moved together %.2f of the way." % corr
            if corr is not None else " Their daily results did not vary enough to compare.")
    return "%s: %s%s%s" % (head, per_trade, per_day, tail)


def _avg_usd(legs: list[dict], comb: dict) -> float | None:
    """Trade-weighted dollar expectancy of the pair, from the legs' own prices."""
    total, weight = 0.0, 0
    for leg in legs:
        usd, n = leg.get("usd_per_trade"), leg.get("trade_count") or 0
        if usd is None or not n:
            return None
        total += float(usd) * n
        weight += n
    return round(total / weight, 4) if weight else None



