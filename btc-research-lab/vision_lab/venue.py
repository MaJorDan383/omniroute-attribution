"""Venue-faithful OHLCV: Binance history, Pionex tail, incremental only.

Three rules this module exists to enforce:

* **Never re-download.** A cache is extended, never replaced: the tail is fetched
  from the last stored bar, and the head only when a request reaches further back
  than what is cached. One file per (symbol, interval), not per lookback.
* **Measure the venue you trade.** The newest bars come from Pionex itself. Its
  kline endpoint caps a request at 500 bars and offers no cursor, so the splice
  covers whatever 500 bars is for the interval — ~20.8 days at 1h, 5.2 at 15m,
  8.3 hours at 1m — and the coverage is written to a sidecar so no result can
  silently claim more venue data than exists.
* **Refuse a disagreement.** Overlapping bars are compared between venues; if the
  median close differs by more than `MAX_SPLICE_DIFF_PCT` the splice is refused
  and recorded, because a price step like that would fabricate a scalp signal.

Binance USDM remains the history (years), so a strategy can still be tested over
long spans; Pionex replaces the last window with the exact feed the orders see.
"""
from __future__ import annotations

import csv
import json
import statistics
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import config

BINANCE_FAPI = "https://fapi.binance.com/fapi/v1/klines"
PIONEX_KLINES = "https://api.pionex.com/api/v1/market/klines"
PIONEX_SYMBOLS = "https://api.pionex.com/api/v1/common/symbols?type=PERP"
PIONEX_FUNDING = "https://api.pionex.com/api/v1/market/fundingRates"
PIONEX_LIMIT = 500                      # documented/hard cap; 600+ is rejected
MAX_SPLICE_DIFF_PCT = 0.5               # median close disagreement we tolerate
# Fewer overlapping bars than this and the venue comparison means nothing: the
# median is taken over a handful of bars, so the only evidence left is that the
# price continues across the junction (checked against MAX_SPLICE_DIFF_PCT).
MIN_SPLICE_OVERLAP = 5
USER_AGENT = "btc-research-lab/1.0"

INTERVAL_MS = {"1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000,
               "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000,
               "6h": 21_600_000, "8h": 28_800_000, "12h": 43_200_000,
               "1d": 86_400_000, "3d": 259_200_000, "1w": 604_800_000,
               "1M": 2_592_000_000}

# Pionex spells its intervals differently and supports fewer of them.
PIONEX_INTERVAL = {"1m": "1M", "5m": "5M", "15m": "15M", "30m": "30M",
                   "1h": "60M", "4h": "4H", "1d": "1D"}
# Intervals the venue does not serve but that its own feed can be folded into.
# This is not a convenience: the LIVE rule runs on 2h, and Pionex answers
# `interval param error` for 2H, so every bar of the rule currently being traded
# came from Binance -- the one series in the lab with zero venue-verified bars.
# Its 1h feed is served, and folding two of those hours reproduces Binance's 2h
# bars to a median 0.00016% (max 0.08% over 249 bars, measured 2026-12-02), so the
# newest 20.8 days can come from the venue after all. Same for weekly (7 x daily).
# Only COMPLETE slots are emitted: a partially formed fold has a high/low that is
# still growing, and a forming bar on the tape is what the tail filter exists to
# keep out.
PIONEX_AGGREGATE = {"2h": ("1h", 2), "6h": ("1h", 6), "12h": ("1h", 12),
                    "1w": ("1d", 7)}

# Where the start of each coarser slot sits on the clock. Hours divide the epoch
# evenly so the grid is offset 0 and needs nothing; a WEEK does not -- the epoch
# began on a Thursday, while Binance's weekly bars open on Monday, so a naive
# `t - t % 7d` builds Thursday-to-Thursday weeks that never line up with the
# cached series. Four days of offset is what makes the two grids the same grid.
INTERVAL_ANCHOR_MS = {"1w": 4 * 86_400_000}


def slot_start(t: int, interval: str) -> int:
    """The start of the coarser bar `t` falls in, on the venue's own grid."""
    step = step_ms(interval)
    off = INTERVAL_ANCHOR_MS.get(interval, 0)
    return ((t - off) // step) * step + off


# Pionex futures, VIP 0, list price. The 50% rebate tier (0.01/0.025) is a
# promotion, not a plan, so the conservative numbers are the ones that gate a rule.
FEES = {"maker_pct": 0.02, "taker_pct": 0.05}

# The bid-ask spread a taker pays is not a percentage, it is a number of ticks:
# the venue quotes on a fixed price grid (`quoteStep`), and the *count* of ticks
# between the best bid and best ask is what stays put while the dollar value of a
# tick moves with price. Measured from Pionex's own book on 2026-12-02 (8 samples
# per symbol, scratch/probe_spread_ticks.py): BTC_USDT_PERP 1 tick on all but one
# sample (2 on the other), ETH_USDT_PERP 1 tick on all 8, SOL_USDT_PERP 9-10 ticks
# on all 8. That is why a fixed *percentage* model would be wrong: BTC's 1 tick is
# 0.000168% at $59,500 while SOL's 10 ticks are 0.0138% at $72, forty times wider
# on an instrument a scalp trades just as often.
SPREAD_TICKS_MEASURED = {"BTC_USDT_PERP": 1.0, "ETH_USDT_PERP": 1.0, "SOL_USDT_PERP": 10.0}
SPREAD_TICKS_ASSUMED = 1.0              # an unmeasured symbol: one tick, and say so
SPREAD_TICKS_ON = "2026-12-02"

# Used only when the venue's own symbol table cannot be read.
DEFAULT_SPECS = {"base_step": 0.0001, "min_notional": 1.0, "min_size": 0.0001,
                 "max_size": 500.0, "liquidation_fee": 0.0115,
                 "quote_step": 0.1, "spec_rev": 2}
# Bumped when a field the fill model needs was added after the cache was written:
# a cached row without `quote_step` cannot price a spread, and silently returning
# 0.0% for it is the same defect as a missing funding series read as free.
SPEC_REV = 2



def _http_json(url: str, timeout: int = 30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        return json.load(fh)


def step_ms(interval: str) -> int:
    if interval not in INTERVAL_MS:
        raise ValueError(f"unsupported interval {interval!r}")
    return INTERVAL_MS[interval]


# ------------------------------------------------------------------ binance
def _binance_page(symbol: str, interval: str, start: int, end: int) -> list[list]:
    """Bars in [start, end], paging forward. Returns [ts, o, h, l, c, v]."""
    step = step_ms(interval)
    rows: list[list] = []
    cursor = start
    while cursor < end:
        params = {"symbol": symbol, "interval": interval, "limit": 1500,
                  "startTime": cursor, "endTime": end}
        try:
            batch = _http_json(BINANCE_FAPI + "?" + urllib.parse.urlencode(params))
        except Exception:
            break
        if not batch:
            break
        for r in batch:
            ts = int(r[0])
            if ts + step > end:          # not closed yet
                continue
            rows.append([ts, r[1], r[2], r[3], r[4], r[5]])
        nxt = int(batch[-1][0]) + step
        if nxt <= cursor:
            break
        cursor = nxt
        time.sleep(0.12)                 # stay well under the weight limit
    return rows


# ------------------------------------------------------------------ pionex
def pionex_tail(symbol: str = "BTCUSDT", interval: str = "1h",
                limit: int = PIONEX_LIMIT, retries: int = 2) -> list[list] | None:
    """The newest venue bars.

    ``[]`` means Pionex has no series for that interval; ``None`` means the request
    failed (rate limit, timeout) — a distinction worth keeping, because "no venue
    data" and "venue unreachable" are different claims in the sidecar.

    An interval the venue does not serve but can be folded out of one it does
    (``PIONEX_AGGREGATE``) is built from the venue's own finer bars rather than
    refused: the live 2-hour rule is the case, and without this it is the only
    series in the lab measured entirely on a proxy venue.
    """
    pin_iv = PIONEX_INTERVAL.get(interval)
    if not pin_iv:
        agg = PIONEX_AGGREGATE.get(interval)
        if not agg:
            return []
        finer, mult = agg
        return _fold(pionex_tail(symbol, finer, limit * mult, retries), interval, mult)
    # "BTCUSDT" -> "BTC_USDT_PERP"; a chained replace would mangle USDT (it
    # contains USD) and the endpoint answers success with an empty list
    base = symbol.upper()
    if base.endswith("_PERP"):
        pair = base
    elif base.endswith("USDT"):
        pair = base[:-4] + "_USDT_PERP"
    elif base.endswith("USD"):
        pair = base[:-3] + "_USD_PERP"
    else:
        pair = base + "_PERP"
    url = PIONEX_KLINES + "?" + urllib.parse.urlencode(
        {"symbol": pair, "interval": pin_iv, "limit": min(limit, PIONEX_LIMIT)})
    payload = None
    for attempt in range(max(1, retries)):
        try:
            payload = _http_json(url, timeout=20)
            if payload.get("result"):
                break
        except Exception:
            payload = None
        time.sleep(0.6 * (attempt + 1))
    if payload is None or not payload.get("result"):
        return None
    raw = ((payload.get("data") or {}).get("klines") or [])
    step = step_ms(interval)
    now = int(time.time() * 1000)
    rows = []
    for k in raw:
        ts = int(k["time"])
        if ts + step > now:              # unclosed forming bar
            continue
        rows.append([ts, k["open"], k["high"], k["low"], k["close"], k["volume"]])
    rows.sort(key=lambda r: r[0])
    return rows


def _fold(finer: list[list] | None, interval: str, mult: int) -> list[list] | None:
    """Fold venue bars into a coarser interval, complete slots only.

    The newest slot is usually still forming: its high/low will keep growing, so
    emitting it would put a half-built bar on the tape — exactly what the forming-
    bar filter in `pionex_tail` exists to keep out. A slot is kept only when it
    holds all ``mult`` finer bars, and its timestamp is the slot start, which is
    the same grid Binance uses for that interval.
    """
    if finer is None:
        return None
    if not finer:
        return []
    step = step_ms(interval)
    slots: dict[int, dict] = {}
    for r in finer:
        slot = slot_start(int(r[0]), interval)
        s = slots.get(slot)
        if s is None:
            slots[slot] = {"t": slot, "o": float(r[1]), "h": float(r[2]),
                           "l": float(r[3]), "c": float(r[4]), "v": float(r[5]), "n": 1}
            continue
        s["h"] = max(s["h"], float(r[2]))
        s["l"] = min(s["l"], float(r[3]))
        s["c"] = float(r[4])
        s["v"] += float(r[5])
        s["n"] += 1
    out = []
    for slot in sorted(slots):
        s = slots[slot]
        if s["n"] != mult:               # partial (forming or truncated) slot
            continue
        out.append([s["t"], s["o"], s["h"], s["l"], s["c"], s["v"]])
    return out


def _typical_range(bars: list[dict]) -> float | None:
    """Median high-low range in percent, the yardstick a seam step is measured in.

    A step of "0.4%" means nothing on its own; 0.4% is a fifth of a typical bar on
    1-minute data and a hundredth of one on daily bars. Quoting the step in bar
    ranges is what makes an outage visible to a reader.
    """
    rng = []
    for b in bars:
        if b.get("c"):
            rng.append((float(b["h"]) - float(b["l"])) / float(b["c"]) * 100.0)
    rng = [r for r in rng if r > 0]
    return statistics.median(rng) if rng else None


def _splice(base: list[dict], symbol: str, interval: str,
            limit: int = PIONEX_LIMIT) -> tuple[list[dict], dict]:
    """Replace the newest window with venue bars, or refuse and say why.

    Two failures are checked, and the second one used to be invisible:

    * **the venues disagree inside the window** — the median close difference over
      the overlapping bars, refused above ``MAX_SPLICE_DIFF_PCT``;
    * **the seam itself** — where the cached history stops and the venue window
      begins. That junction used to be accepted without a look: with zero
      overlapping bars ``overlap_diff_pct`` simply stayed ``None`` and the merge
      was recorded as ``spliced: true``. A synthetic 60-bar hole produced a 20%
      step across the junction at 40x a median bar range and was stamped healthy.
      The live 1-minute cache was found exactly like that: history ending 23:35
      while the venue window began 14:16, an 881-minute hole with a -0.49% step,
      i.e. three times the distance a 2-ATR stop allows, already accepted.

    So the junction is now measured every time (``seam_gap_bars``,
    ``seam_step_pct``, and how many typical bars that step is worth) and refused
    when it cannot be trusted: a gap at the junction means the history never
    reached the window and *nothing* about that seam is verifiable, and with too
    few overlapping bars to compare, the only remaining check is that the price
    actually continues across the junction.
    """
    tail = pionex_tail(symbol, interval, limit)
    if tail is None:
        return base, {"spliced": False, "healable": True,
                      "reason": "pionex request failed (kept binance)"}
    if not tail:
        return base, {"spliced": False, "reason": "no pionex series for this interval"}
    step = step_ms(interval)
    venue = [{"t": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]),
              "c": float(r[4]), "v": float(r[5])} for r in tail]
    cutoff = venue[0]["t"]
    head = [b for b in base if b["t"] < cutoff]

    by_ts = {b["t"]: b["c"] for b in base if b["t"] >= cutoff}
    common = [(by_ts[b["t"]], b["c"]) for b in venue if b["t"] in by_ts]
    diff_pct = None
    if len(common) >= 5:
        diffs = [abs(a - b) / b * 100 for a, b in common if b]
        diff_pct = round(statistics.median(diffs), 4)

    # The junction: how many bars are missing between the history and the window,
    # and how far price jumps across them. Both were unmeasured before, which is
    # what let an outage-shaped hole masquerade as a verified splice.
    gap_bars, step_pct, step_ranges = None, None, None
    if head:
        gap_bars = max(0, int((cutoff - head[-1]["t"]) // step - 1))
        last_close = head[-1]["c"]
        if last_close:
            step_pct = (venue[0]["o"] - last_close) / last_close * 100
            typ = _typical_range(head[-100:])
            if typ:
                step_ranges = abs(step_pct) / typ

    info = {"spliced": True, "rows": len(venue), "limit": limit,
            "first": venue[0]["t"], "last": venue[-1]["t"],
            "overlap_bars": len(common), "overlap_diff_pct": diff_pct,
            "covers_days": round((venue[-1]["t"] - venue[0]["t"]) / 86_400_000, 2),
            "seam_gap_bars": gap_bars,
            "seam_step_pct": None if step_pct is None else round(step_pct, 4),
            "seam_step_ranges": None if step_ranges is None else round(step_ranges, 2)}
    if diff_pct is not None and diff_pct > MAX_SPLICE_DIFF_PCT:
        info.update({"spliced": False, "healable": True,
                     "reason": f"venues disagree by {diff_pct}% (> {MAX_SPLICE_DIFF_PCT}%)"})
        return base, info
    if gap_bars:
        # The history stops short of the window: the bars between them were never
        # fetched, so there is no way to check that the two series are the same
        # tape. Refuse and keep the history rather than fabricate a continuous one.
        info.update({"spliced": False, "unverified": True, "healable": True,
                     "reason": ("venue window starts %d bar(s) after the cached history "
                                "ends; the seam across that hole cannot be verified"
                                % gap_bars)})
        return base, info
    if len(common) < MIN_SPLICE_OVERLAP:
        # Continuity is the only evidence left. A real outage shows up here as a
        # step far larger than the bars on either side of it.
        if step_pct is not None and abs(step_pct) > MAX_SPLICE_DIFF_PCT:
            info.update({"spliced": False, "unverified": True, "healable": True,
                         "reason": ("only %d bar(s) overlap the history and price jumps "
                                    "%.4f%% across the junction; not a verified splice"
                                    % (len(common), step_pct))})
            return base, info
        info["verified"] = "junction"
        info["reason"] = ("only %d bar(s) overlap; accepted on continuity alone"
                          % len(common))
        return head + venue, info
    info["verified"] = "overlap"
    return head + venue, info


_SPEC_MEMO: dict[tuple, dict] = {}


def specs(symbol: str = "BTCUSDT") -> dict:
    """Contract constraints for this venue: step, minimum notional, size limits.

    Cached in data/pionex_specs.json so a scalp grid does not re-read the table on
    every measurement; falls back to the documented BTC defaults on any failure.

    `quote_step` is the price grid, and it is a fill-model input, not decoration:
    the spread a taker crosses is a fixed number of those steps, so the same
    1-tick book costs 0.00017% on BTC and 10 ticks costs 0.0138% on SOL. The
    cache written before 2026-12-02 has no `quote_step`, so a row whose
    `spec_rev` is missing or older is re-read from the venue rather than used:
    a cached table that cannot answer the question must not answer it with zero.

    The parsed table is also held in process, keyed by the file's mtime: the
    spread charge asks for it twice per trade, and reading + parsing a 200-symbol
    JSON on every leg made a spread-priced run 17x slower than the same run
    without one (0.68s vs 0.04s on 20,000 bars). The memo is dropped whenever the
    file changes, so a refreshed table is never served stale.
    """
    cache = config.DATA / "pionex_specs.json"
    pair = symbol.upper()
    if not pair.endswith("_PERP"):
        pair = (pair[:-4] + "_USDT_PERP") if pair.endswith("USDT") else (pair + "_USDT_PERP")
    try:
        stamp = (str(cache), cache.stat().st_mtime_ns)
    except OSError:
        stamp = (str(cache), 0)
    hit = _SPEC_MEMO.get(stamp)
    if hit is not None and pair in hit:
        return dict(hit[pair])
    table = {}
    if cache.exists():
        try:
            table = json.loads(cache.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            table = {}
    stale = table and all(int((row or {}).get("spec_rev") or 0) < SPEC_REV
                          for row in table.values() if isinstance(row, dict))
    if pair not in table or stale:
        try:
            payload = _http_json(PIONEX_SYMBOLS, timeout=25)
            for row in ((payload.get("data") or {}).get("symbols") or []):
                if (row.get("type") or "") != "PERP":
                    continue
                table[row["symbol"]] = {
                    "base_step": float(row.get("baseStep") or DEFAULT_SPECS["base_step"]),
                    "quote_step": float(row.get("quoteStep") or DEFAULT_SPECS["quote_step"]),
                    "min_notional": float(row.get("minNotional") or DEFAULT_SPECS["min_notional"]),
                    "min_size": float(row.get("minSizeLimit") or DEFAULT_SPECS["min_size"]),
                    "max_size": float(row.get("maxSizeLimit") or DEFAULT_SPECS["max_size"]),
                    "liquidation_fee": float(row.get("liquidationFeeRate")
                                             or DEFAULT_SPECS["liquidation_fee"]),
                    "spec_rev": SPEC_REV,
                }
            cache.write_text(json.dumps(table, indent=1), encoding="utf-8")
        except Exception:
            table.setdefault(pair, dict(DEFAULT_SPECS))
    try:
        _SPEC_MEMO.clear()                      # one table per file version
        _SPEC_MEMO[(str(cache), cache.stat().st_mtime_ns)] = dict(table)
    except OSError:
        pass
    return dict(table.get(pair, dict(DEFAULT_SPECS)))


def spread_pct(symbol: str = "BTCUSDT", price: float | None = None) -> dict:
    """The spread a taker crosses, as a percentage of price, from the venue's grid.

    A taker buys at the ask and sells at the bid, so it pays **half** the quoted
    spread on the way in and half on the way out; the round trip is the full
    spread, which is what `pct` returns. The count of ticks is the measured
    quantity (a book that quotes 1 tick wide does so at any price), so the
    percentage is derived from the *contract* tick and the price of the trade
    rather than baked in as a constant — BTC's book at $20,000 is four times the
    percentage it is at $80,000, and a constant would be wrong for both.

    Returns `{pct, ticks, tick, basis, measured}`; `basis` names where the tick
    count came from so a proxy is never read as a measurement.
    """
    spec = specs(symbol)
    pair = symbol.upper()
    if not pair.endswith("_PERP"):
        pair = (pair[:-4] + "_USDT_PERP") if pair.endswith("USDT") else (pair + "_USDT_PERP")
    tick = float(spec.get("quote_step") or 0.0)
    known = pair in SPREAD_TICKS_MEASURED
    ticks = SPREAD_TICKS_MEASURED.get(pair, SPREAD_TICKS_ASSUMED) if spec.get("spec_rev") else None
    if not tick or not ticks or not price or price <= 0:
        return {"pct": None, "ticks": ticks, "tick": tick or None,
                "basis": "unpriced", "measured": False,
                "why": ("no quote step for this contract" if not tick
                        else "no price to express the tick in")}
    return {"pct": 100.0 * ticks * tick / float(price), "ticks": ticks, "tick": tick,
            "basis": ("venue-book" if known else "assumed-one-tick"),
            "measured": bool(known), "on": SPREAD_TICKS_ON}


def spread_charge(symbol: str, price: float, qty: float) -> tuple[float, dict]:
    """USD a taker pays to cross *half* the quoted spread at `price` for `qty`.

    Half, not all of it: the quoted bid-ask is the round trip, and crossing it
    once — one order taking liquidity — pays one side. Two taker legs (an entry
    and an exit) therefore pay the full quoted spread, which is what the venue's
    own book prices. A resting limit pays none: it is the side being crossed.

    Returns (usd, info) so a caller can stamp which grid the number came from.
    """
    info = spread_pct(symbol, price)
    if not info.get("pct"):
        return 0.0, info
    return 0.5 * info["pct"] / 100.0 * float(price) * float(qty), info


def funding_rate_history(symbol: str = "BTCUSDT", limit: int = 500) -> list[dict]:
    """The venue's own funding settlements, newest first -> oldest last."""
    pair = symbol.upper()
    if not pair.endswith("_PERP"):
        pair = (pair[:-4] + "_USDT_PERP") if pair.endswith("USDT") else (pair + "_USDT_PERP")
    url = PIONEX_FUNDING + "?" + urllib.parse.urlencode(
        {"symbol": pair, "limit": max(1, min(limit, 500))})
    try:
        payload = _http_json(url, timeout=25)
    except Exception:
        return []
    if not payload.get("result"):
        return []
    rows = ((payload.get("data") or {}).get("rates") or [])
    out = [{"t": int(r["fundingTime"]), "rate": float(r["fundingRate"])} for r in rows]
    out.sort(key=lambda r: r["t"])
    return out


# -------------------------------------------------------------------- cache
_FILE_INTERVAL = {"1M": "1Mo"}


def cache_path(symbol: str, interval: str) -> Path:
    # `1m` and `1M` are one filename on a case-insensitive filesystem (Windows,
    # macOS by default), so a monthly request (3,000 days) landed its 78 monthly
    # bars at the head of the minute tape -- and every monthly measurement after
    # that was refused as a mongrel series, while the fill model read the same
    # file as a minute tape. The monthly file gets a token that differs in more
    # than case, so the two can never be the same file again.
    token = _FILE_INTERVAL.get(interval, interval)
    return config.DATA / f"{config.PROXY_VENUE}_{symbol}_{token}.csv"


def meta_path(path: Path) -> Path:
    return path.with_suffix(".meta.json")


def _adopt_legacy(symbol: str, interval: str, target: Path) -> None:
    """Older caches were named per lookback (`_720d.csv`). Adopt the richest one."""
    if target.exists():
        return
    candidates = sorted(config.DATA.glob(f"{config.PROXY_VENUE}_{symbol}_{interval}_*d.csv"))
    best, best_rows = None, -1
    for cand in candidates:
        try:
            rows = sum(1 for _ in cand.open(encoding="utf-8")) - 1
        except OSError:
            continue
        if rows > best_rows:
            best, best_rows = cand, rows
    if best is not None:
        best.replace(target)


def _decode(rows: list[list]) -> list[dict]:
    return [{"t": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]),
             "c": float(r[4]), "v": float(r[5])} for r in rows]


def _write(path: Path, bars: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for b in bars:
            w.writerow([b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]])


def read_meta(path: Path) -> dict:
    side = meta_path(Path(path))
    if not side.exists():
        return {}
    try:
        return json.loads(side.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def ensure(symbol: str, interval: str, days: int = 720, max_age_h: float = 6.0,
           full: bool = False, splice: bool = True, reading=None) -> Path:
    """Extend the cache to cover `days` and return its path.

    `reading(path)` lets the caller hand back already-parsed bars instead of the
    caller re-reading the file; default is None.
    """
    from . import data as data_mod

    sym = data_mod.perp_symbol(symbol) if hasattr(data_mod, "perp_symbol") else symbol
    iv = interval
    path = cache_path(sym, iv)
    _adopt_legacy(sym, iv, path)
    meta = read_meta(path)

    if not full and path.exists() and max_age_h:
        try:
            stamp = datetime.fromisoformat(meta.get("updated") or "")
            fresh = (datetime.now(timezone.utc) - stamp).total_seconds() < max_age_h * 3600
            # A refusal is not freshness. `updated` used to be stamped on every
            # call, including one whose Binance tail fetch failed or whose splice
            # was refused -- so the hole that caused the refusal was then served
            # unchanged for the whole window, because the next call saw a fresh
            # stamp and made no request at all. Measured on three consecutive
            # calls: one fetch, then zero, with the refused splice still in place.
            # Only a *healable* refusal is retried: a refusal that can be fixed by
            # asking again (a hole behind a failed fetch, two venues disagreeing
            # over this window) must be re-asked, or a transient outage becomes a
            # permanent hole. A structural refusal (this venue has no 2h series) is
            # not retried on every call; it is a fact about the venue, not a fault.
            if fresh and splice:
                pix = meta.get("pionex") or {}
                if pix.get("spliced") is False and pix.get("healable"):
                    fresh = False
            # A short cache is not a covered one. Freshness says "this file was
            # written recently", never "this file holds what the caller asked
            # for", and the two got conflated: a 400-day SOL file stamped minutes
            # ago was served to a 2,000-day request, so the caller measured the
            # 403 days it happened to hold and reported a verdict over a five-year
            # era it never saw. Measured 2026-12-05 on this cache: the lab's own
            # leading rule (supertrend on 15-minute bars) graded UNPROVEN on
            # 338 BTC trades, because `shared_days` clipped all three coins to
            # SOL's 403 days; the same rule over its real 2,000 days pays
            # +$1.34 a trade and wins in 6 of 6 stretches. A file that covers less
            # than the request is extended below, head-first, exactly as an older
            # request would extend it -- never rebuilt.
            #
            # Only a cache whose newest bar is current is judged this way. An old
            # tail is a different fault that the fetch path below already fixes,
            # and it usually means a fixture or a stopped feed rather than a
            # caller being served the wrong era.
            if fresh and not full:
                held_start = int(meta.get("first") or 0)
                held_end = int(meta.get("last") or 0)
                now_ms = int(time.time() * 1000)
                current_tail = held_end >= now_ms - 86_400_000
                want_start = now_ms - int(days) * 86_400_000
                short = not held_start or held_start > want_start + step_ms(iv)
                # "I asked for this era and the venue had nothing older" is a fact
                # about the symbol, not a stale cache: re-asking on every call would
                # spend a request per measurement to learn the same thing, which is
                # exactly what "extend the cache, never rebuild it" forbids. Only a
                # request *longer* than one already answered below the same first
                # bar is worth making again.
                asked = int(meta.get("head_asked_days") or 0)
                answered = int(meta.get("head_first") or 0)
                exhausted = asked >= int(days) and answered == held_start and held_start
                if current_tail and short and not exhausted:
                    fresh = False
            if fresh:
                return path            # fresh enough: no request at all
        except ValueError:
            pass

    now = int(time.time() * 1000)
    want_start = now - int(days) * 86_400_000
    step = step_ms(iv)

    if full or not path.exists():
        bars = _decode(_binance_page(sym, iv, want_start, now))
        meta = {"rebuilt": True}
    else:
        bars = data_mod.load_csv(path)
        if not bars:
            bars = _decode(_binance_page(sym, iv, want_start, now))
        else:
            # head: only when the caller wants older history than we hold
            asked_head = want_start < bars[0]["t"] - step
            if asked_head:
                head = _decode(_binance_page(sym, iv, want_start, bars[0]["t"] - 1))
                if head:
                    bars = head + bars
                # Remember that this era was asked for, and where the file began
                # when the answer came back. A symbol whose history simply starts
                # later (SOL's 15-minute series does) would otherwise look short
                # on every call and be re-asked forever, spending a request per
                # measurement to learn the same fact.
                meta["head_asked_days"] = int(days)
                meta["head_first"] = bars[0]["t"]
            # tail: only the bars that do not exist yet
            tail_from = bars[-1]["t"] + step
            if tail_from + step <= now:
                fresh = _decode(_binance_page(sym, iv, tail_from, now))
                if fresh:
                    bars = bars + fresh

    # dedupe + sort, then let the venue own the newest window
    seen: dict[int, dict] = {}
    for b in bars:
        seen[b["t"]] = b
    bars = [seen[t] for t in sorted(seen)]

    info = {"spliced": False, "reason": "disabled"}
    if splice:
        bars, info = _splice(bars, sym, iv)

    _write(path, bars)
    meta.update({
        "symbol": sym, "interval": iv, "rows": len(bars),
        "first": bars[0]["t"] if bars else None,
        "last": bars[-1]["t"] if bars else None,
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "requested_days": int(days),
        "pionex": info,
    })
    meta_path(path).write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if reading is not None:
        reading(bars)
    return path
