"""Perpetual funding: a real cost of holding a perp, charged like a real cost.

A perp position pays (or receives) the funding rate every 8 hours it is held.
The simulator used to charge only taker fees, so a rule that holds for days was
measured as if leverage were free: on BTCUSDT the mean funding rate since 2021
is +0.0097% per 8h, i.e. ~0.03% per day paid by the long side, which is ~1.7% of
equity per month at a 2x-notional position and dwarfs nothing.

Contract here:

* the funding series is the venue's own published history (Binance fundingRate,
  cached under data/), never a constant assumption;
* a settlement is charged only to a position that was already open at that
  timestamp, so the cost is causal (no future funding for a future position);
* the notional is the venue's mark price at settlement, not a guess;
* the charge lands in the equity curve as it accrues and is booked on the trade
  as `funding`, so the trade list still explains the curve exactly.

Known limit: the book is fetched for one symbol per run. Cross-asset
measurements (`crossval`) do not pass a symbol, so alt bars are charged BTC
funding. Funding across majors is highly correlated and the drag is second
order next to the ATR stop, but it is an approximation and it is declared, not
hidden: `stats["funding"]["symbol"]` names the series that was charged.
"""
from __future__ import annotations

import bisect
import csv
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import config

FUNDING_URL = "https://fapi.binance.com/fapi/v1/fundingRate"
DEFAULT_SYMBOL = "BTCUSDT"
MAX_AGE_H = 12.0          # refresh the cache at most twice a day
INTERVAL_MS = 8 * 3_600_000
USER_AGENT = "vision-lab/1.0"
# How far a funding settlement's mark may sit from the price the position was
# entered at before it is treated as another instrument's tape. Six hours of
# holding cannot move a major 3x, so anything beyond that is a different asset
# (BTC's $60,000 mark against a $72 SOL position), not a fast market. The band is
# deliberately loose so a genuine 2021-style spike is still priced from the tape.
MARK_BAND = 3.0


class Book:
    """Sorted funding settlements, queryable by [t0, t1) window."""

    def __init__(self, events: list[tuple[int, float, float]]):
        rows = sorted((int(ts), float(rate), float(mark) if mark else 0.0)
                      for ts, rate, mark in events)
        self.ts = [r[0] for r in rows]
        self.rate = [r[1] for r in rows]
        self.mark = [r[2] for r in rows]
        self.symbol = DEFAULT_SYMBOL
        self.source = "injected"
        # Which settlements came from the venue we actually trade, as opposed to
        # the proxy series used for older history. A book that is a merge cannot
        # answer "was this cost measured or assumed" from its `source` string: the
        # merge is attempted on every run, so the label says `binance+pionex` even
        # for a 2020 window where no venue settlement can exist, and even when the
        # venue request failed and silently fell back to the proxy. The set is what
        # `charge` counts against, so the run can state the true split.
        self.venue_ts: set[int] = set()

    def __len__(self) -> int:
        return len(self.ts)

    def __bool__(self) -> bool:
        return bool(self.ts)

    def between(self, t0: int, t1: int, include_start: bool = False) -> list[tuple[int, float, float]]:
        """Settlements with t0 < ts <= t1 (t0 inclusive if include_start)."""
        lo = (bisect.bisect_left(self.ts, t0) if include_start
              else bisect.bisect_right(self.ts, t0))
        hi = bisect.bisect_right(self.ts, t1)
        return [(self.ts[i], self.rate[i], self.mark[i]) for i in range(lo, hi)]

    def total_rate(self, t0: int, t1: int) -> float:
        return sum(r for _, r, _ in self.between(t0, t1))

    def mean_rate(self) -> float:
        return sum(self.rate) / len(self.rate) if self.rate else 0.0

    def doc(self) -> dict:
        return {"symbol": self.symbol, "source": self.source, "settlements": len(self),
                "first": self.ts[0] if self.ts else None,
                "last": self.ts[-1] if self.ts else None,
                "mean_rate_pct": round(100 * self.mean_rate(), 5)}


EMPTY = Book([])

# ------------------------------------------------------------------- versioning
# Bump this whenever a cost CHANGES: a fee, a funding basis, a spread rule, or which
# gross basis a grade reads. Rows carry the value, so a comparison across epochs is
# visible instead of silent. Adding a field that does not change any number does not
# need a bump.
COST_MODEL_VERSION = "2026-12-02.2"


def version() -> str:
    """The cost model's identity, stamped on every measurement."""
    return COST_MODEL_VERSION



def _venues(symbol: str) -> str:
    s = symbol.split(":")[-1].replace(".P", "").replace("-", "").replace("/", "").upper()
    return s


def cache_path(symbol: str) -> Path:
    return config.DATA / f"FUNDING_{_venues(symbol)}.csv"


def _read(path: Path) -> list[tuple[int, float, float]]:
    if not path.exists():
        return []
    rows = []
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            try:
                rows.append((int(row["fundingTime"]), float(row["fundingRate"]),
                             float(row.get("markPrice") or 0.0)))
            except (KeyError, TypeError, ValueError):
                continue
    return rows


def _download(symbol: str, start_ms: int, end_ms: int) -> list[tuple[int, float, float]]:
    sym = _venues(symbol)
    out: list[tuple[int, float, float]] = []
    cursor = start_ms
    while cursor < end_ms:
        q = urllib.parse.urlencode({"symbol": sym, "startTime": cursor,
                                    "endTime": end_ms, "limit": 1000})
        req = urllib.request.Request(FUNDING_URL + "?" + q, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as fh:
            batch = json.load(fh)
        if not batch:
            break
        out.extend((int(r["fundingTime"]), float(r["fundingRate"]),
                    float(r.get("markPrice") or 0.0)) for r in batch)
        nxt = int(batch[-1]["fundingTime"]) + 1
        if nxt <= cursor:
            break
        cursor = nxt
        if len(batch) < 1000:
            break
        time.sleep(0.12)                       # stay under the weight limit
    return out


def refresh(symbol: str = DEFAULT_SYMBOL, start_ms: int = 0,
            end_ms: int | None = None) -> Path:
    """Fetch (and merge into the cache) the venue's funding history."""
    end_ms = end_ms or int(time.time() * 1000)
    path = cache_path(symbol)
    rows = {r[0]: r for r in _read(path)}
    fresh = _download(symbol, start_ms, end_ms)
    rows.update({r[0]: r for r in fresh})
    ordered = [rows[k] for k in sorted(rows)]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["fundingTime", "fundingRate", "markPrice"])
        for ts, rate, mark in ordered:
            w.writerow([ts, f"{rate:.10f}", f"{mark:.4f}" if mark else ""])
    return path


def book(symbol: str = DEFAULT_SYMBOL, t0: int | None = None, t1: int | None = None,
         allow_fetch: bool = True, max_age_h: float = MAX_AGE_H) -> Book:
    """The funding series covering [t0, t1]; empty (never an exception) offline."""
    t0 = int(t0 or 0)
    t1 = int(t1 or time.time() * 1000)
    path = cache_path(symbol)
    rows = _read(path)
    covered = bool(rows) and rows[0][0] <= t0 + 2 * INTERVAL_MS and rows[-1][0] >= t1 - 3 * INTERVAL_MS
    stale = (not path.exists()) or (time.time() - path.stat().st_mtime) > max_age_h * 3600
    if allow_fetch and (not covered or stale):
        try:
            refresh(symbol, start_ms=max(0, t0 - INTERVAL_MS), end_ms=t1)
            rows = _read(path)
        except Exception:                       # a network hiccup must not kill a measurement
            pass
    b = Book([r for r in rows if t0 - INTERVAL_MS <= r[0] <= t1 + INTERVAL_MS])
    b.symbol = _venues(symbol)
    b.source = str(path.name) if path.exists() else "none"
    return b


def pionex_funding(symbol: str = DEFAULT_SYMBOL, limit: int = 500) -> Book | None:
    """The venue's own funding settlements, when they are available.

    Pionex publishes its rate history; using it removes a proxy assumption from
    every measurement. It covers ~166 days at an 8-hour cadence, so it *supplements*
    the Binance series rather than replacing it: see `resolve`.
    """
    try:
        from . import venue
        rows = venue.funding_rate_history(symbol, limit)
    except Exception:
        return None
    if len(rows) < 20:
        return None
    b = Book([(r["t"], r["rate"], 0.0) for r in rows])
    b.symbol = _venues(symbol)
    b.source = "pionex"
    b.venue_ts = {r["t"] for r in rows}
    return b


def resolve(symbol: str = DEFAULT_SYMBOL, t0: int | None = None, t1: int | None = None,
            funding=None, allow_fetch: bool = True) -> Book:
    """Normalise the `funding` argument of a simulation into a Book.

    "off"/False -> empty book; an injected Book/list of events -> that book;
    "auto"/None -> the cached venue series for `symbol` (fetching if allowed).
    """
    if funding in ("off", False, "none"):
        return Book([])
    if isinstance(funding, Book):
        return funding
    if funding in ("auto", None, True):
        base = book(symbol, t0, t1, allow_fetch=allow_fetch)
        venue_book = pionex_funding(symbol) if allow_fetch else None
        if not venue_book:
            return base
        # Merge: Binance settles before Pionex's window starts, Pionex takes over
        # inside it. Both are real venue series; the seam is declared in `source`.
        first = venue_book.ts[0]
        older = [(ts, rate, mark) for ts, rate, mark in zip(base.ts, base.rate, base.mark)
                 if ts < first]
        merged = Book(older + list(zip(venue_book.ts, venue_book.rate, venue_book.mark)))
        # Book() defaults to BTCUSDT, so a merge that omits the symbol makes an alt
        # run declare its own venue series as a BTC proxy (`proxy_rates`) and throw
        # away every settlement mark. Inherit it from the series that was charged.
        merged.symbol = venue_book.symbol or getattr(base, "symbol", None) or _venues(symbol)
        merged.source = "binance+pionex" if older else "pionex"
        # Carry the venue's own settlement stamps so a run can tell how much of the
        # bill it actually paid came from the venue it trades and how much from the
        # proxy series. `source` cannot answer that: the merge is attempted on every
        # call, so it names both series even when not one venue settlement is in the
        # window — a 2020 window read `binance+pionex` while charging 347 proxy rows.
        merged.venue_ts = set(venue_book.ts)
        returned = merged.between(t0 or 0, t1 or time.time() * 1000)
        merged.ts = [r[0] for r in returned]
        merged.rate = [r[1] for r in returned]
        merged.mark = [r[2] for r in returned]
        return merged
    if isinstance(funding, (list, tuple)):
        return Book([tuple(e) for e in funding])
    raise ValueError(f"unsupported funding spec {funding!r}")


def charge(book_obj: Book, t0: int, t1: int, *, direction: int, qty: float,
           fallback_price: float, asset: str | None = None,
           detail: dict | None = None) -> tuple[float, float, int]:
    """Funding cost (USD, paid positive) for a position held over (t0, t1].

    Longs pay a positive rate, shorts receive it, so the sign flips with the
    position. Returns (cost_usd, rate_sum, settlements).

    The notional is the mark price of **the asset being held**, and the book's
    mark can only speak for the asset it was fetched for. A SOL position priced
    at BTC's mark of $60,000 instead of $72 pays 800x its real funding. That was
    not hypothetical: measured 2026-12-02, a cross-asset SOL run was charged
    $1,349 of funding where its own price owed $3.21 — turning a +106% cell into
    -102% and stripping its label — and ETH was moved 66 points of net the same
    way. The caller that sweeps alts (`crossval`) runs the simulator without a
    symbol, so the mismatch arrives with no name attached and cannot be caught by
    an argument check.

    It can be caught by arithmetic. Funding settles every 8 hours on a 24/7
    perp; the mark cannot legitimately sit at a different order of magnitude
    from the price the position was entered at. A mark outside a factor of
    `MARK_BAND` of that price is another instrument's tape, so the position's own
    price is used instead and the substitution is counted (`detail["foreign_marks"]`).
    The rate side is a separate, declared approximation and is left alone.
    """
    if not book_obj or not qty:
        return 0.0, 0.0, 0
    book_asset = getattr(book_obj, "symbol", None)
    named_mismatch = bool(asset) and bool(book_asset) and \
        str(asset).upper() != str(book_asset).upper()
    foreign = 0
    markless = 0
    from_venue = 0
    cost, rate_sum, hits = 0.0, 0.0, 0
    venue_ts = getattr(book_obj, "venue_ts", None) or ()
    for _ts, rate, mark in book_obj.between(t0, t1):
        use_mark = mark > 0
        if not use_mark:
            markless += 1                   # no venue mark at all: own price charged
        if use_mark and named_mismatch:
            use_mark = False                  # the caller named a different asset
        elif use_mark and fallback_price > 0:
            ratio = mark / fallback_price
            if ratio < (1.0 / MARK_BAND) or ratio > MARK_BAND:
                use_mark = False              # another asset's mark, unnamed
        if mark > 0 and not use_mark:
            foreign += 1
        if _ts in venue_ts:
            from_venue += 1
        px = mark if use_mark else fallback_price
        cost += direction * qty * px * rate
        rate_sum += rate
        hits += 1
    if detail is not None:
        detail["foreign_marks"] = foreign
        detail["markless"] = markless
        detail["settlements"] = hits
        # How many of the settlements charged were the traded venue's own rate, as
        # opposed to the proxy series carrying older history. Without this the run
        # cannot say whether its funding bill was measured or assumed, and said
        # `venue+cache` in both cases.
        detail["venue_settlements"] = from_venue
    return cost, rate_sum, hits


def r_units(trades: list[dict], round_trip_pct: float = 0.1,
            fee_pct: float | None = None, maker_fee_pct: float = 0.02) -> dict:
    """What the costs cost in **R**, the unit the rule is graded in.

    A fee bill in USD cannot be compared to an expectancy in R, and comparing the
    two is what let 13 of 21 gross-positive STP cells read as "positive" while
    losing money: a 5m trade risks ~0.23R of notional per round trip at 3xATR,
    a 2h trade ~0.03R, so the *same* fee is eight times the drag on the faster
    frame. Two numbers follow from that, and both are derived, not assumed:

    * ``cost_r`` — (fee + funding) / risk, per trade, averaged; and
    * ``hurdle_r`` — what a rule *must* earn before it trades at all: the
      round-trip fee on one notional-turn, i.e.
      ``round_trip_pct/100 * mean(notional_per_risk)``. It is computable from
      the interval, the stop distance and the price, so a timeframe can be ruled
      out *before* a family is measured on it. `round_trip_pct` is the *sum* of
      the two legs actually paid (taker+taker 0.10, maker+taker 0.07,
      maker+maker 0.04), so a passive arm's lower hurdle is measured, not credited.

    The **mean**, not the median: the fee a trade pays is proportional to its own
    notional-per-risk, and expectancy is an average over trades, so the average
    fee per trade is the figure the account actually pays. Reading the median of
    a right-skewed spread (quiet bars have a large npr) advertised 0.3944R while
    the account paid 0.5672R on BTC 5m — a 30% understatement that let a frame
    clear the floor and still lose money. `hurdle_r_median` keeps the typical-trade
    reading beside it, and `hurdle_understated_pct` states the gap.

    ``net_r`` is gross expectancy minus ``cost_r``; ``survives`` is the honest
    gate the leaderboard should read. Older trade rows carry no `risk_usd`
    (alpha.py's simulator), so it is recovered from `pnl / r` where possible and
    the row is skipped, not guessed, when `r` is zero.
    """
    rows = []
    for t in trades or []:
        risk = t.get("risk_usd")
        if not risk:
            r = t.get("r") or 0.0
            if abs(r) > 1e-12:
                risk = (t.get("pnl") or 0.0) / r
        if not risk or risk <= 0:
            continue
        fee = t.get("fee") or 0.0
        funding = t.get("funding") or 0.0
        npr = t.get("notional_per_risk")
        if not npr:
            npr = (t.get("qty") or 0.0) * (t.get("entry_px") or 0.0) / risk
        rows.append({"risk": risk, "fee_r": fee / risk, "funding_r": funding / risk,
                     "npr": npr, "r": t.get("r") or 0.0})
    n = len(rows)
    if not n:
        return {"trades": 0, "basis": None, "cost_r": None, "net_r": None,
                "hurdle_r": None, "survives": False,
                "why": "no trade carries a risk unit; cost in R is not computable"}
    span = sorted(r["npr"] for r in rows)
    npr_med = span[len(span) // 2]
    npr_mean = sum(span) / n
    fee_r = sum(r["fee_r"] for r in rows) / n
    fund_r = sum(r["funding_r"] for r in rows) / n
    gross_r = sum(r["r"] for r in rows) / n
    # The round trip the arm actually pays, derived from the fees it paid — not
    # from a constant, so a maker entry or a maker exit lowers the floor honestly.
    if round_trip_pct is None:
        round_trip_pct = 2 * (fee_pct if fee_pct is not None else maker_fee_pct)
    # Two central readings of the same book, and only one of them is the floor a
    # rule has to clear. `npr` is price / (stop_atr * ATR), so the fee in R is
    # proportional to it *per trade*, and expectancy is an average — which means
    # the number that predicts the fee bill is the **mean**, not the median of a
    # right-skewed spread (quiet bars make npr large). Reporting the median as
    # "the floor" understated the fee actually charged by 29-32% on BTC 5m/15m
    # (5m ha_trend s2.0: 0.3944R advertised, 0.5672R paid). A rule could clear
    # the advertised floor and still be losing 0.17R a trade to fees.
    hurdle_med_r = round_trip_pct / 100 * npr_med
    hurdle_mean_r = round_trip_pct / 100 * npr_mean
    # `hurdle_r` is the decision figure in both call sites — the average fee a
    # trade pays. `hurdle()` computes the same thing, so a pre-measurement ruling
    # and a measured run cannot disagree about the same frame's fee floor.
    hurdle_r = hurdle_mean_r
    cost_r = fee_r + fund_r
    net_r = gross_r - cost_r
    # Round the two published components first and derive the third from them, so
    # `net_r == gross_r - cost_r` holds on the values a reader can see. It used to
    # hold only by luck: each was rounded independently and the rounding error
    # (up to 1e-4 in the difference) showed up as an identity failure the moment a
    # cost leg changed the numbers — the spread charge did exactly that. A
    # published arithmetic identity has to be true in the published units.
    gross_out = round(gross_r, 4)
    cost_out = round(cost_r, 4)
    net_out = round(gross_out - cost_out, 4)
    return {"trades": n, "basis": "r", "gross_r": gross_out,
            "fee_r": round(fee_r, 4), "funding_r": round(fund_r, 4),
            "cost_r": cost_out, "net_r": net_out,
            "cost_share_of_gross_r": (round(cost_r / gross_r, 4) if gross_r > 0 else None),
            # The floor a rule on this interval has to clear before its own signal
            # matters at all — measured from this run's own position sizes.
            "hurdle_r": round(hurdle_r, 4),
            # The typical-trade reading, beside the average one. When the two are
            # far apart the position sizes are skewed and the median understates
            # the bill; `fee_r` above is the truth for this run.
            "hurdle_r_median": round(hurdle_med_r, 4),
            "hurdle_r_mean": round(hurdle_mean_r, 4),
            "hurdle_r_decision": round(hurdle_mean_r, 4),
            # How far the median reading sits below the money: 0 means the spread
            # of position sizes is narrow and either figure will do.
            "hurdle_understated_pct": (round(100 * (1 - hurdle_med_r / hurdle_mean_r), 1)
                                       if hurdle_mean_r > 0 else None),
            "hurdle_basis": {"round_trip_pct": round_trip_pct,
                             "median_notional_per_risk": round(npr_med, 1),
                             "mean_notional_per_risk": round(npr_mean, 1)},
            "survives": bool(net_r > 0),
            "why": ("earns %+.4fR per trade after %0.4fR of costs" % (net_r, cost_r))}


def hurdle(bars: list[dict], stop_atr: float = 3.0, round_trip_pct: float = 0.1,
           atr_len: int = 14) -> dict:
    """The per-trade R a rule *must* earn on this interval, before any family runs.

    Every fill decision this lab makes costs the same in price terms — two taker
    legs of 5bp — but a trade's risk is `stop_atr * ATR`, so the same fee is a
    different fraction of an R on every interval:

        hurdle_r = round_trip_pct/100 * price / (stop_atr * ATR)

    On BTC that is ~0.23R at 5m, ~0.10R at 15m, ~0.055R at 1h, ~0.033R at 2h, so
    the fee floor is seven times higher on the fastest frame. A family that earns
    +0.06R a trade is *profitable* on 2h and hopeless on 5m with the same code and
    the same signal. This is why the objective has to be net-of-cost and why a
    5-minute cell cannot be read from its gross expectancy.

    Returned with the inputs it was derived from, because a hurdle is only as good
    as the tape it was measured on: a low-volatility month raises `price/ATR` and
    with it the bar a rule has to clear.
    """
    if not bars:
        return {"ok": False, "why": "no bars"}
    from . import alpha
    atr = alpha._atr(bars, atr_len)
    ratios = sorted(bars[i]["c"] / atr[i] for i in range(len(bars)) if atr[i] > 0)
    if not ratios:
        return {"ok": False, "why": "ATR is zero over the whole series"}
    ratio = ratios[len(ratios) // 2]
    ratio_mean = sum(ratios) / len(ratios)
    # Same defect as `r_units`: the fee in R is proportional to price/ATR *per
    # trade*, and an expectancy is an average, so the mean is what the account
    # pays. The median is reported beside it because it describes a typical bar,
    # and the gap between the two is itself the finding: on BTC 5m it is 30% of
    # the fee bill, which was enough to clear a frame that could not pay.
    hurdle_med_r = round_trip_pct / 100 * ratio / stop_atr
    hurdle_mean_r = round_trip_pct / 100 * ratio_mean / stop_atr
    out = {"ok": True, "round_trip_pct": round_trip_pct, "stop_atr": stop_atr,
           "median_price_per_atr": round(ratio, 1),
           "mean_price_per_atr": round(ratio_mean, 1),
           "median_notional_per_risk": round(ratio / stop_atr, 1),
           "mean_notional_per_risk": round(ratio_mean / stop_atr, 1),
           # The decision figure: what a rule on this frame actually pays per
           # trade on average. Use this to rule a timeframe out.
           "hurdle_r": round(hurdle_mean_r, 4),
           "hurdle_r_median": round(hurdle_med_r, 4),
           "hurdle_r_mean": round(hurdle_mean_r, 4),
           "hurdle_understated_pct": (round(100 * (1 - hurdle_med_r / hurdle_mean_r), 1)
                                      if hurdle_mean_r > 0 else None),
           "bars": len(bars)}
    if bars:
        out["first"], out["last"] = bars[0]["t"], bars[-1]["t"]
    return out


def proxy_check(symbol: str = DEFAULT_SYMBOL, max_age_h: float = 12.0,
                allow_fetch: bool = True, record_row: bool = True) -> dict:
    """How wrong is the stand-in funding series? measured against the venue.

    ``resolve`` bills the newest window at the venue's own rate and everything
    older at the cached proxy's. On the live 2-hour rule that split is 7% venue /
    93% proxy (2026-12-02), so most of this lab's funding bill rests on a series
    from another exchange — and nothing anywhere said how far that series sits
    from the one that will charge the position. "It is a proxy" is a disclosure,
    not a measurement; a proxy that is 0.5% off and one that is 300% off were
    reading as the same caveat.

    Both series exist at the same timestamps for the last ~166 days, so the error
    is measurable where they overlap: for each settlement both publish, compare
    the rates. Returns the typical **absolute** error (what the bill can be wrong
    by, regardless of sign), the **signed** bias (a systematic difference, which
    is the dangerous one because it never averages out), how often the two agree
    on sign, and the relative size of the bias against the proxy's own mean rate.

    Interpretation is fixed by the sign: the funds rate is charged to the side
    that pays it, so a positive signed difference means the venue charges **longs
    more** than the proxy assumed, i.e. the proxy understates a long's cost and
    overstates a short's.

    Cached on disk for `max_age_h` because it needs a venue request, and every
    fresh reading is appended to `data/funding_proxy_check.jsonl` so venue drift
    shows up as a series rather than a one-off check.
    """
    cached = _proxy_cache_read().get(symbol.upper())
    if cached:
        # A successful reading is good for `max_age_h`; a *failed* one only for an
        # hour, so an exchange outage is not frozen into the cache for half a day
        # but also does not make every measurement in the next few minutes retry.
        ttl = max_age_h if cached.get("ok") else min(max_age_h or 1.0, 1.0)
        if ttl:
            try:
                age_h = (datetime.now(timezone.utc)
                         - datetime.fromisoformat(cached.get("at") or "")).total_seconds() / 3600
                if age_h < ttl:
                    return cached
            except ValueError:
                pass
    if not allow_fetch:
        return {"ok": False, "symbol": symbol.upper(),
                "why": "no cached comparison and venue requests are disabled"}

    proxy = book(symbol, allow_fetch=False)          # the stand-in series, cached
    venue = pionex_funding(symbol)
    if not proxy:
        return _proxy_fail(symbol, "no proxy series cached")
    if not venue:
        return _proxy_fail(symbol, "the venue published no rate history to compare against")

    proxy_rate = {ts: rate for ts, rate, _m in zip(proxy.ts, proxy.rate, proxy.mark)}
    common = [(proxy_rate[t], r) for t, r in zip(venue.ts, venue.rate) if t in proxy_rate]
    if len(common) < 20:
        return _proxy_fail(symbol, f"only {len(common)} settlements are published by both venues",
                           {"overlap": len(common)})

    diffs = [v - p for p, v in common]
    absdiffs = [abs(d) for d in diffs]
    proxy_mean = sum(p for p, _v in common) / len(common)
    venue_mean = sum(v for _p, v in common) / len(common)
    signed = sum(diffs) / len(diffs)
    same_sign = sum(1 for p, v in common if (p > 0) == (v > 0))
    worst = max(range(len(common)), key=lambda i: absdiffs[i])
    out = {
        "ok": True, "symbol": symbol.upper(), "at": _now(),
        "overlap": len(common), "venue_rows": len(venue), "proxy_rows": len(proxy),
        # Per settlement, as a fraction of notional. `mean_abs_diff` is the size
        # of the error whatever its direction; `mean_signed_diff` is the part that
        # does NOT cancel over a book, and is the one a long actually pays.
        "mean_abs_diff_pct": round(100 * sum(absdiffs) / len(absdiffs), 6),
        "mean_signed_diff_pct": round(100 * signed, 6),
        "max_abs_diff_pct": round(100 * absdiffs[worst], 6),
        "sign_agreement": round(same_sign / len(common), 4),
        "proxy_mean_rate_pct": round(100 * proxy_mean, 6),
        "venue_mean_rate_pct": round(100 * venue_mean, 6),
        # How far the stand-in sits from the venue, as a share of the rate itself.
        "relative_bias_pct": (round(100 * signed / proxy_mean, 2) if proxy_mean else None),
        # The single worst settlement as a share of the typical rate: how wrong
        # the stand-in can be on one settlement, which is what a fast move meets.
        "worst_pct_of_typical_rate": (round(100 * absdiffs[worst] / abs(venue_mean), 1)
                                      if venue_mean else None),
        "long_pays_more_at_venue": bool(signed > 0),
        "why": (f"over {len(common)} settlements both venues publish, the stand-in is off by "
                f"{100 * sum(absdiffs) / len(absdiffs):.5f}% a settlement typically and "
                f"{100 * signed:+.5f}% on average"),
    }
    _proxy_cache_write(symbol, out)
    if record_row:
        LEDGER_PROXY.parent.mkdir(parents=True, exist_ok=True)
        with LEDGER_PROXY.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({k: v for k, v in out.items() if k != "at"} | {"row_at": out["at"]}) + "\n")
    return out


def proxy_error_usd(proxy_settlements: int, trades: int, notional_usd: float,
                    symbol: str = DEFAULT_SYMBOL, allow_fetch: bool = False,
                    signed: bool = False) -> dict:
    """What the measured proxy error is worth per trade, in dollars.

    A per-settlement rate error is not a dollar figure anyone can act on. The bill
    it corrupts is ``qty * price * rate`` per settlement, so the same measured
    error becomes money once it is multiplied by the notional the run actually
    held and by how many settlements of a trade were billed at the proxy's rate.

    ``signed=False`` (the default) reports the magnitude the bill can be wrong by;
    ``signed=True`` reports the systematic part, which adds up over a book instead
    of cancelling.
    """
    if not proxy_settlements or not trades or not notional_usd:
        return {"ok": False, "why": "no proxy-billed settlements to price"}
    chk = proxy_check(symbol, allow_fetch=allow_fetch)
    if not chk.get("ok"):
        return {"ok": False, "why": chk.get("why") or "proxy error could not be measured"}
    rate_pct = chk["mean_signed_diff_pct"] if signed else chk["mean_abs_diff_pct"]
    per_trade = proxy_settlements / trades
    usd = notional_usd * (rate_pct / 100.0) * per_trade
    return {"ok": True, "basis": "signed" if signed else "absolute",
            "error_usd_per_trade": round(usd, 6),
            "proxy_settlements_per_trade": round(per_trade, 3),
            "notional_usd": round(notional_usd, 2),
            "rate_error_pct_per_settlement": rate_pct,
            "overlap": chk["overlap"]}


LEDGER_PROXY = config.DATA / "funding_proxy_check.jsonl"
PROXY_CACHE = config.DATA / "funding_proxy_check.json"


def _proxy_fail(symbol: str, why: str, extra: dict | None = None) -> dict:
    """A refusal that is cached: a failed comparison is a claim worth remembering.

    Without this, every measurement re-asked the venue for a series it had just
    failed to return, and the only trace of the failure was an absence of numbers
    — which reads exactly like a proxy that is perfectly accurate.
    """
    out = {"ok": False, "symbol": symbol.upper(), "at": _now(), "why": why}
    if extra:
        out.update(extra)
    _proxy_cache_write(symbol, out)
    return out


_PROXY_MEMO: dict[tuple, dict] = {}


def _proxy_cache_read() -> dict:
    # Memoised on the file's mtime: the loop calls this once per measurement — one
    # per family per frame, thousands a day — and re-parsing a JSON file each time
    # added 0.16 s to a 0.63 s run for a number that changes twice a day.
    try:
        stamp = PROXY_CACHE.stat().st_mtime
    except OSError:
        return {}
    key = (str(PROXY_CACHE), stamp)
    hit = _PROXY_MEMO.get(key)
    if hit is not None:
        return hit
    try:
        state = json.loads(PROXY_CACHE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        state = {}
    _PROXY_MEMO.clear()                     # one cached file is enough
    _PROXY_MEMO[key] = state
    return state


def _proxy_cache_write(symbol: str, row: dict) -> None:
    state = _proxy_cache_read()
    state[symbol.upper()] = row
    try:
        PROXY_CACHE.parent.mkdir(parents=True, exist_ok=True)
        PROXY_CACHE.write_text(json.dumps(state, indent=1), encoding="utf-8")
    except OSError:
        pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


LEDGER = config.DATA / "cost_r.jsonl"


def audit(bars: list[dict], names=None, stop_atr: float = 3.0, symbol: str = "BTCUSDT",
          funding: str = "off", record_row: bool = True, fee_pct: float = 0.05,
          round_trip_pct: float | None = None) -> list[dict]:
    """Measure gross-vs-net in R for every family on one series, and append a row.

    This is the turnover objective as a *series* rather than a one-off claim: the
    row carries the interval's fee hurdle (`hurdle`), the family's gross
    expectancy, what the fees and funding actually took, and the net. A cell whose
    gross is positive and whose net is not is the shape this lab keeps finding, and
    one row per (family, interval) makes the pattern visible instead of anecdotal.

    `round_trip_pct` defaults to both legs at `fee_pct` — the honest default while
    every entry in this lab is a taker. Pass it explicitly for a passive arm.
    """
    from . import families

    if round_trip_pct is None:
        round_trip_pct = 2 * fee_pct
    step = (bars[1]["t"] - bars[0]["t"]) if len(bars) > 1 else 0
    floor = hurdle(bars, stop_atr=stop_atr, round_trip_pct=round_trip_pct) if bars \
        else {"ok": False}
    rows = []
    for name in (names or list(families.FAMILIES)):
        stats = families.run(bars, name, stop_atr=stop_atr, funding=funding,
                             symbol=symbol, fee_pct=fee_pct)
        c = stats.get("cost_r") or {}
        m = (stats.get("scalp") or {}).get("metrics") or {}
        # The floor is derived from the bars *before* any family trades; the fee
        # is what the trades actually paid. The gap between them is a measured
        # selection effect, not noise: a rule only fires on bars it chose, and on
        # BTC 5m those bars carry a larger fee-in-R than average (ha_trend s2.0
        # pays 0.5672R against a 0.4269R floor, +33%). So the floor is a *screen*,
        # never a claim about what the run costs — and `floor_lift_pct` states by
        # how much a rule has to beat it before it is really paying for itself.
        floor_r = floor.get("hurdle_r") if floor.get("ok") else None
        fee_paid = c.get("fee_r")
        lift = (round(100 * (fee_paid / floor_r - 1), 1)
                if (floor_r and fee_paid is not None) else None)
        bounded = (None if lift is None else bool(lift <= 2.0))
        rows.append({
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "symbol": symbol, "family": name,
            "step_minutes": round(step / 60_000, 1) if step else None,
            "bars": len(bars),
            "cover": ([bars[0]["t"], bars[-1]["t"]] if bars else None),
            "trades": stats.get("trades"),
            "trades_per_day": m.get("trades_per_day"),
            "hurdle_r": floor_r,
            "hurdle_r_median": floor.get("hurdle_r_median"),
            # How far the fee this run paid sits above the bar-derived floor.
            "floor_lift_pct": lift,
            # False when the floor was optimistic for this book by more than 2%.
            "hurdle_bounded": bounded,
            "gross_r": c.get("gross_r"), "fee_r": fee_paid,
            "funding_r": c.get("funding_r"), "cost_r": c.get("cost_r"),
            "net_r": c.get("net_r"),
            "survives": c.get("survives"),
            # a cell that *looks* positive on the headline and is not, after cost
            "gross_positive_net_negative": bool((c.get("gross_r") or 0) > 0
                                                and not c.get("survives")),
        })
    if record_row and rows:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with LEDGER.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
    return rows
