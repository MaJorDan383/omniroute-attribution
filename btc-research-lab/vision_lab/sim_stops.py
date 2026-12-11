"""What a stop actually fills at, read from the tape instead of assumed.

Every measurement in this lab charged the exit at the stop price exactly, which
is the most generous possible reading of a stop order: it assumes the bar that
breached the level handed back a fill at that level. A real stop-market order
triggers the moment the level trades and is filled from the book *after* the
trigger, so it fills at or beyond the level — never better, and on a fast move
meaningfully beyond.

The 1-minute feed is already cached for the venue, so the fill is measurable
instead of guessed: inside the bar that breached the stop, the trigger minute is
the first one whose low (long) or high (short) reaches the level, and the fill is
the worse of that minute's close and the stop price. Worse-of, not closest-to:
a minute that breaches and closes back is filled at the level (realistic), a
minute that breaches and keeps going is filled at its close (honest about the
continuation the stop could not outrun). Recovery is never credited.

Coverage is explicit, because it is the honest limit of this module: only bars
whose timestamp falls inside the cached 1-minute window can be sampled. A stop
that falls outside it keeps the old assumption and is counted in
`stops_unsampled`, so a run never claims sub-bar fidelity it did not have.
`stats["venue"]` carries `stop_fill`, `stops_sampled`, `stops_unsampled` and
`stop_slip_r` (R given up to the real fill), and `audit()` appends the delta per
(family, interval) to `data/stop_fill.jsonl` so it shows up as a series. Each row
also carries `sampled_share` and a `verdict` (`measured` / `thin` / `unmeasured`
/ `no-stops`), because a zero delta from a cell the tape never reached is not
evidence that stops fill at the level — it is the absence of a measurement.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from . import config

LEDGER = config.DATA / "stop_fill.jsonl"
MINUTE_MS = 60_000
# How much tape to hold. 90 days priced only 149 of 361 stops on the 300-day 5m
# cache (23%) and 0 of 238 on `psar`, whose last trade predates the old window —
# so most of the audit's population fell back to the optimistic level fill and the
# per-trade delta it reports averaged a mostly-unmeasured set. 300 days covers the
# 5m cache whole and the newest 300 days of every slower frame; the fetch is one
# ~90 s page-through a day, and the file is ~23 MB.
DEFAULT_DAYS = 300
# How much 5-minute history the coarse tape keeps. The 15-minute research cache is
# 2,000 days, and this is what makes those stops verifiable at all: the minute
# tape covers 15% of that frame, this covers all of it. 2,100 days of 5-minute
# bars is ~36 MB, one file, extended in place.
COARSE_DAYS = 2100
MAX_AGE_H = 26.0          # refresh at most once a day; staleness is declared, not fatal

_CACHE: dict[tuple, "Index"] = {}
# Small SMR cache: a tape index is ~480 bytes per bar, so the minute tape is
# ~200 MB and the 5-minute tape ~40 MB. Keeping both is worth it now that two
# grains can be live at once, but a stale entry must be evicted against its own
# key rather than by clearing the whole dict (which dropped the other grain).
_CACHE_MAX = 6


def _remember(key: tuple, idx: "Index") -> "Index":
    _CACHE[key] = idx
    while len(_CACHE) > _CACHE_MAX:
        oldest = next(iter(_CACHE))
        if oldest == key:
            break
        _CACHE.pop(oldest, None)
    return idx


class Index:
    """Sub-bar bars, addressable by timestamp, honest about what it covers.

    The tape is normally the 1-minute feed, but nothing about the read needs a
    *minute*: what a stop can be shown to have paid depends on the finest grain
    available inside the exit bar. On BTC that matters because the minute tape
    only reaches the newest ~300 days — 99.7% of the 300-day 5-minute cache, but
    **15%** of the 2,000-day 15-minute cache, which is the frame the owner's
    policy puts first. Every 15-minute stop was therefore stamped `unmeasured`
    and its level fill stayed an assumption.

    A coarser grain fixes that for the frames it can reach, and it is honest as
    long as the rule it produces is a *lower bound* on the minute read. The only
    thing a coarse grain can miss is a jump that opens and recovers inside one of
    its own bars: a 5-minute bar prints o=96 h=96.2 l=88 c=96 whether the fall was
    a gap or a smooth slide, so a stop at 95 books its level there while the
    minute read books the 88 the order actually paid. That is a real blind spot,
    and its measured size on BTC is small: inside-bar minute jumps are a median
    0.0001% of price and at most 0.047% in the 300 days where both tapes exist,
    against a 0.70% stop distance for a 2-ATR 15-minute trade — so it can
    understate one stop by at most ~7% of its risk. On the 3,685 stops where both
    tapes were read side by side it changed nothing at all: same 3,685 sampled,
    zero gaps on either, $0.00000 a trade.

    So a coarse tape may *verify* a cell — a level fill it agrees with is a
    weaker but real measurement — and it is never allowed to *contradict* one
    cheaply. The verdict word says which grain did the pricing, and the wording of
    a coarse verification calls itself a floor on the cost.

    The cache file is named for an interval but is not guaranteed to *hold* one:
    `data.fetch("...", "1m", 3000)` can fall back to a monthly series when the
    minute range is refused, and `venue.ensure` then extends that same file with
    90 days of real minutes. The result is one file whose rows are 84 monthly
    bars plus a contiguous minute run, and a naive `min()`/`max()` over its
    timestamps reports 2648 days of 1-minute coverage that never existed.

    Two consequences are fixed here rather than in the caller:

    * `covers()` requires **every** bar of the grain inside the exit bar, not its
      two endpoints. A bar whose interior is missing used to be counted as
      sampled while `minutes()` silently returned a partial list — a stop "priced
      from the tape" from two of five minutes.
    * `doc()` reports coverage as the longest contiguous run, with the span and
      the out-of-run row count beside it, so a mixed-interval cache is visible
      instead of flattering.
    """

    def __init__(self, bars: list[dict], source: str = "none", grain_ms: int = MINUTE_MS):
        self.by_t = {int(b["t"]): b for b in bars}
        self.first = min(self.by_t) if self.by_t else None
        self.last = max(self.by_t) if self.by_t else None
        self.source = source
        # The spacing between two consecutive rows of THIS tape. 1 minute for the
        # minute feed; 5 minutes for the coarse tape; larger on a deliberately
        # coarse stand-in. Every coverage and interior read divides by it, so a
        # grain-aware tape never asks for a minute row it does not have.
        self.grain = max(MINUTE_MS, int(grain_ms or MINUTE_MS))
        self._runs: list[tuple[int, int]] | None = None

    @property
    def label(self) -> str:
        """The grain in a word a report can print: '1-minute', '5-minute'."""
        return "%d-minute" % (self.grain // MINUTE_MS)

    def _contiguous(self) -> list[tuple[int, int]]:
        """Every maximal run of grain-spaced timestamps, (start, end)."""
        if self._runs is not None:
            return self._runs
        ks = sorted(self.by_t)
        runs: list[tuple[int, int]] = []
        if not ks:
            self._runs = runs
            return runs
        start = prev = ks[0]
        for k in ks[1:]:
            if k - prev != self.grain:
                runs.append((start, prev))
                start = k
            prev = k
        runs.append((start, prev))
        self._runs = runs
        return runs

    def __len__(self) -> int:
        return len(self.by_t)

    def __bool__(self) -> bool:
        return bool(self.by_t)

    def covers(self, t: int, step_ms: int) -> bool:
        """True only when *every* grain-bar of the exit bar starting at `t` is present.

        Endpoints are not enough: a bar with its first and last sub-bar stored
        and the interior missing is a bar the tape does not describe, and
        sampling it would price a stop from a partial set.
        """
        if not self.by_t:
            return False
        need = max(1, step_ms // self.grain)
        return all((t + k * self.grain) in self.by_t for k in range(need))

    def minutes(self, t: int, step_ms: int) -> list[dict]:
        """The sub-bar rows inside the exit bar that starts at `t`, in order."""
        return [self.by_t[t + k * self.grain]
                for k in range(max(1, step_ms // self.grain))
                if (t + k * self.grain) in self.by_t]

    def stop_trace(self, stop: float, direction: int, t: int, step_ms: int) -> dict:
        """Every reading the tape supports for one stop, from a single pass.

        Two readings, and they answer different questions:

        * ``fill`` — **gap-aware**. If the trigger minute *opened* already beyond
          the level, the order was gapped and fills at that open; that is
          irreducible and measurable. If the minute traded the level from the
          inside, the order met the book at its level, so the level is the fill.
        * ``bound`` — **pessimistic**. The worse of the trigger minute's open and
          close. This bounds the *worst print* of the minute, which is not where
          a stop-market order fills: the order triggers when the level first
          trades, milliseconds into that minute, and cannot wait for the rest of
          it. Charging the minute's close as "what the stop paid" overstated the
          cost by an order of magnitude on BTC (mean 11.3% of the stop distance
          against a median of 1.1%), so it is kept as a declared stress figure,
          never as the booked fill.

        One pass over the minutes, so a run can carry both without paying twice.
        """
        empty = {"sampled": False, "fill": stop, "bound": stop, "gapped": False,
                 "minute_open": None, "minute_close": None}
        subs = self.minutes(t, step_ms) if self.covers(t, step_ms) else []
        if not subs:
            return empty
        for s in subs:
            hit = s["l"] <= stop if direction > 0 else s["h"] >= stop
            if not hit:
                continue
            if direction > 0:
                return {"sampled": True, "gapped": s["o"] < stop,
                        "fill": min(s["o"], stop),
                        "bound": min(s["o"], s["c"], stop),
                        "minute_open": s["o"], "minute_close": s["c"]}
            return {"sampled": True, "gapped": s["o"] > stop,
                    "fill": max(s["o"], stop),
                    "bound": max(s["o"], s["c"], stop),
                    "minute_open": s["o"], "minute_close": s["c"]}
        return empty

    def stop_fill(self, stop: float, direction: int, t: int, step_ms: int,
                  mode: str = "bound"):
        """(fill_price, sampled) for a stop hit inside the bar starting at `t`.

        Returns (stop, False) when the bar is not covered: the caller keeps the
        old assumption and books it as unsampled rather than pretending.

        ``mode`` decides which of the two readings `stop_trace` returns:

        * ``"bound"`` (default, the historical arm) — the worse of the trigger
          minute's open and close. Reproducible, deliberately pessimistic, and
          what every `subbar` row in the registry was measured with.
        * ``"gap"`` — the gap-aware fill. The level unless the minute opened
          through it, in which case that open. This is what a stop-market order
          can actually be shown to have paid.
        """
        trace = self.stop_trace(stop, direction, t, step_ms)
        if not trace["sampled"]:
            return stop, False
        return (trace["bound"] if str(mode).lower().startswith("bo") else trace["fill"]), True

    def gap_minutes(self, stop: float, direction: int, t: int, step_ms: int) -> bool:
        """True when the trigger minute opened already beyond the level."""
        subs = self.minutes(t, step_ms) if self.covers(t, step_ms) else []
        for s in subs:
            hit = s["l"] <= stop if direction > 0 else s["h"] >= stop
            if hit:
                return (s["o"] < stop) if direction > 0 else (s["o"] > stop)
        return False

    def doc(self) -> dict:
        """What this tape actually covers, in the terms a reader needs.

        `covers_days` used to be `(last - first)` — the *span* of the file, not
        its coverage. On a mixed cache that overstated the minute tape by 29x
        (2648 days claimed, 90 contiguous), and every `stop_fill.jsonl` row
        inherited the number. The honest figure is the longest contiguous run of
        grain-spaced bars; `span_days` and `out_of_run` keep the gap visible
        instead of hiding it behind one flattering field.
        """
        runs = self._contiguous()
        longest = max(((b - a) // self.grain + 1) for a, b in runs) if runs else 0
        run_a, run_b = max(runs, key=lambda r: r[1] - r[0]) if runs else (None, None)
        return {"source": self.source, "minutes": len(self),
                "grain_minutes": self.grain // MINUTE_MS, "grain": self.label,
                "first": self.first, "last": self.last,
                "covers_days": round(longest * self.grain / 86_400_000, 2) if runs else None,
                "coverage_from": run_a, "coverage_to": run_b,
                "span_days": (round((self.last - self.first) / 86_400_000, 2)
                              if self.first and self.last else None),
                "runs": len(runs),
                "out_of_run": len(self) - longest}


EMPTY = Index([], "none")

# Which cached series can stand in as a tape, finest first. The minute feed is
# always preferred when it reaches the frame. The coarse tape is a dedicated
# 5-minute file (`TAPE_<symbol>_5m.csv`), NOT the 5-minute research cache: that
# cache holds 300 days because every 5-minute row in the registry was measured on
# it, and extending it to the 15-minute frame's 2,000 days would silently change
# what those rows describe. Nothing coarser than 5 minutes is offered — a grain
# approaching the frame being graded stops being a sub-bar read (it *is* the bar).
TAPE_GRAINS = (("1m", 1, False), ("5m", 5, True))
# The grain must be at least this many times finer than the frame it grades, or
# the read is not sub-bar at all.
MIN_FRAME_TO_GRAIN = 3


def _cache_path(symbol: str, interval: str = "1m", dedicated: bool = False) -> Path:
    """Path of a tape file. `dedicated` names the coarse tape, not a research cache."""
    stem = "TAPE" if dedicated else config.PROXY_VENUE
    return config.DATA / f"{stem}_{symbol.upper()}_{interval}.csv"


def _read_tape(path: Path, grain_ms: int) -> Index:
    """Load `path` as a tape of `grain_ms`-spaced bars, or an empty index."""
    from . import data as data_mod
    try:
        bars = data_mod.load_csv(path)
    except Exception:
        bars = []
    # The cache is named for an interval but is not guaranteed to hold one: on a
    # case-insensitive filesystem `1m` and `1M` are the same filename, and a
    # request for 3000 days of minutes once landed a MONTHLY series here. 84
    # monthly bars read as a tape is worse than no tape at all — every stop in the
    # run would be declared unsampled, or worse, a monthly bar's "minutes" would
    # price a fill. Refuse the file and say so in the source name.
    if bars:
        gaps = [b["t"] for b in bars]
        median_step = sorted(gaps[i] - gaps[i - 1] for i in range(1, len(gaps)))
        step = median_step[len(median_step) // 2] if median_step else 0
        if step and abs(step - grain_ms) > MINUTE_MS:
            return Index([], source=f"{path.name} (not a {grain_ms // 60_000}m "
                                    f"series: step {step // 60_000}m)")
    return Index(bars, source=path.name, grain_ms=grain_ms)


def index_for(symbol: str = "BTCUSDT", allow_fetch: bool = True,
              days: int = DEFAULT_DAYS, max_age_h: float = MAX_AGE_H) -> Index:
    """The cached 1-minute tape for `symbol`, fetched at most once a day.

    Deliberately cheap: the research loop calls this on every measurement, so an
    existing cache is reused from memory, and a network fetch only happens when
    the cache is missing or older than `max_age_h`. A failed fetch is not an
    error — the empty index makes every stop unsampled, which the run declares.
    """
    path = _cache_path(symbol, "1m")
    key = (str(path), path.stat().st_mtime if path.exists() else 0)
    hit = _CACHE.get(key)
    if hit is not None:
        return hit

    stale = (not path.exists()
             or (time.time() - path.stat().st_mtime) > max_age_h * 3600)
    if stale and allow_fetch:
        try:
            from . import venue
            venue.ensure(symbol.upper(), "1m", days=days, max_age_h=max_age_h)
        except Exception:                   # network trouble must not kill a measurement
            pass
    if not path.exists():
        _CACHE[key] = EMPTY
        return EMPTY

    idx = _read_tape(path, MINUTE_MS)
    _remember((str(path), path.stat().st_mtime), idx)
    return idx


def tape_for(bars: list[dict], symbol: str = "BTCUSDT", allow_fetch: bool = False) -> Index:
    """The finest tape that actually reaches the stops in THIS run.

    `index_for` answers "what minute data do we hold"; this answers the question
    the recorder is really asking — *which tape can verify these bars*. Grain is
    not the whole answer: the minute feed is the finest tape we hold and still
    covers only 15% of a 2,000-day 15-minute frame, so preferring it on grain
    alone would leave the owner's lead scalp frame permanently unverified while a
    5-minute tape that reaches 99% of it sits on disk.

    Selection is by measured coverage of these bars, with the finer grain
    breaking ties, and `why` says which tape won and how much of the frame it
    reached — a row that was checked on a coarser grain must be able to print it.

    A frame the tapes do not reach is not a failure: the caller keeps the level
    fill and declares the cell unmeasured, which is the honest reading.

    `allow_fetch` is off by default: the coarse tape is already on disk and the
    5-minute cache is the frame this lab measures most, so a "cheap" stop check
    does not quietly become a network call. It is only ever offered for frames at
    least three times coarser than its grain — a 5-minute tape cannot be a sub-bar
    read of a 5-minute bar.
    """
    if len(bars) < 2:
        return EMPTY
    step = bars[1]["t"] - bars[0]["t"]
    stride = max(1, len(bars) // 4000)
    probes = bars[::stride]
    best, best_cover = None, -1.0
    for iv, mult, dedicated in TAPE_GRAINS:
        grain = MINUTE_MS * mult
        if step < grain * MIN_FRAME_TO_GRAIN:
            continue
        if iv == "1m" and allow_fetch:
            idx = index_for(symbol, allow_fetch=True)
        elif dedicated:
            # Only refreshed when the caller allowed a fetch: the file is already
            # on disk, and extending it is a short daily request, not a rebuild.
            if allow_fetch:
                try:
                    refresh_coarse(symbol)
                except Exception:            # a failed refresh keeps what we hold
                    pass
            idx = _memo_or_load(coarse_path(symbol), grain)
        else:
            idx = _memo_or_load(_cache_path(symbol, iv), grain)
        if not idx:
            continue
        cover = sum(1 for b in probes if idx.covers(b["t"], step)) / len(probes)
        # Strictly greater: the minute tape wins a tie, because it is the grain
        # every existing row was checked against.
        if cover > best_cover:
            best, best_cover = idx, cover
        if cover >= 0.5:
            return idx
    return best if best is not None else EMPTY


def coarse_path(symbol: str = "BTCUSDT") -> Path:
    """The dedicated 5-minute tape file (full history, not a research cache)."""
    return _cache_path(symbol, "5m", dedicated=True)


def refresh_coarse(symbol: str = "BTCUSDT", days: int = COARSE_DAYS,
                   max_age_h: float = MAX_AGE_H) -> Path:
    """Extend the dedicated 5-minute tape, downloading only what is new.

    The tape exists because the minute feed covers 15% of the owner's lead scalp
    frame. It lives in its own file for a reason: the 5-minute *research* cache
    holds 300 days because every stored 5-minute row was measured on exactly that
    span, so extending it to satisfy a stop check would quietly change what those
    rows describe. This file is only ever read to price a stop.

    Incremental, like every other fetch here: the head is only asked for when the
    caller wants older history than is held, and the tail only for bars that do not
    exist yet, so a daily refresh is one short request rather than a rebuild. A
    failed fetch is not fatal — the existing file stays and the coverage it can
    prove is what the run declares.
    """
    import os

    from . import venue
    path = coarse_path(symbol)
    grain = 5 * MINUTE_MS
    fresh = (path.exists()
             and (time.time() - path.stat().st_mtime) <= max_age_h * 3600)
    if fresh:
        return path
    now = int(time.time() * 1000)
    want = now - int(days) * 86_400_000
    bars = []
    if path.exists():
        try:
            from . import data as data_mod
            bars = data_mod.load_csv(path)
        except Exception:
            bars = []
    added = 0
    if not bars:
        bars = venue._decode(venue._binance_page(symbol.upper(), "5m", want, now))
    else:
        if want < bars[0]["t"] - grain:
            head = venue._decode(venue._binance_page(symbol.upper(), "5m",
                                                     want, bars[0]["t"] - 1))
            added += len(head)
            bars = head + bars
        tail_from = bars[-1]["t"] + grain
        if tail_from + grain <= now:
            tail = venue._decode(venue._binance_page(symbol.upper(), "5m",
                                                     tail_from, now))
            added += len(tail)
            bars = bars + tail
    if path.exists() and not added:
        # Nothing new: touch the file so the daily check is remembered, but do not
        # rewrite 36 MB to say so.
        os.utime(path, None)
        return path
    seen: dict[int, dict] = {}
    for b in bars:
        seen[b["t"]] = b
    bars = [seen[t] for t in sorted(seen)]
    # Write through a sibling file and swap: a reader can catch a half-written
    # tape otherwise, and a torn tape reads as missing bars rather than an error.
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        import csv as csv_mod
        w = csv_mod.writer(fh)
        w.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for b in bars:
            w.writerow([b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]])
    os.replace(tmp, path)
    return path


def _memo_or_load(path: Path, grain_ms: int) -> Index:
    """Cached tape for `path`, read from disk only once per mtime."""
    if not path.exists():
        return EMPTY
    key = (str(path), path.stat().st_mtime)
    hit = _CACHE.get(key)
    if hit is not None:
        return hit
    idx = _read_tape(path, grain_ms)
    return _remember(key, idx)


def tape_verdict(stops: int, sampled: int) -> str:
    """What a row's stop-fill population is actually worth, in one word.

    A zero delta from an unsampled cell and a zero delta from a measured one are
    different claims, and the ledger could not tell them apart: `psar` 5m reported
    `sampled=0, net_delta=0.0` for months, which reads as "stops fill at the level"
    when it means "no stop in this cell was ever priced from the tape".
    """
    stops, sampled = int(stops or 0), int(sampled or 0)
    if not stops:
        return "no-stops"
    if not sampled:
        return "unmeasured"
    return "thin" if sampled / stops < 0.5 else "measured"


def audit(bars: list[dict], names=None, stop_atr: float = 3.0,
          symbol: str = "BTCUSDT", funding="off", record_row: bool = True,
          index=None) -> list[dict]:
    """Measure the stop-fill question per family on one series and append it.

    Three arms on identical bars, all from the same tape read:

    * ``stop``  — the level, the assumption every pre-2026-12-02 row carries;
    * ``gap``   — the level unless the trigger minute *opened* through it, which
      is what a stop-market order can be shown to have paid;
    * ``subbar``— the pessimistic worse-of(open, close) bound, kept as a stress
      figure.

    ``gap_delta_r`` is the number that decides whether the lab's stop assumption
    was optimistic (negative) or merely unmeasured (zero). ``bound_delta_r`` is
    what the stress arm would have charged on the same stops — and the two are
    reported side by side because the difference between them is model, not data.
    Pass `index` to use an already-loaded tape (tests, or a caller holding one).
    """
    from . import families

    idx = index if index is not None else index_for(symbol, allow_fetch=True)
    step = (bars[1]["t"] - bars[0]["t"]) if len(bars) > 1 else 0
    rows = []
    for name in (names or list(families.FAMILIES)):
        legacy = families.run(bars, name, stop_atr=stop_atr, funding=funding,
                              symbol=symbol, stop_fill="stop")
        taped = families.run(bars, name, stop_atr=stop_atr, funding=funding,
                             symbol=symbol, stop_fill="gap", stop_index=idx)
        bound = families.run(bars, name, stop_atr=stop_atr, funding=funding,
                             symbol=symbol, stop_fill="subbar", stop_index=idx)
        hv = taped.get("venue") or {}
        bv = bound.get("venue") or {}
        stops = hv.get("stops_exited") or 0
        sampled = hv.get("stops_sampled") or 0
        # A row where nothing could be sampled carries a zero delta that looks
        # exactly like a measured "no effect". `sampled_share` and `verdict` keep
        # the two apart, so an uncovered cell cannot be read as evidence.
        share = (sampled / stops) if stops else None
        rows.append({
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "symbol": symbol, "family": name, "step_minutes": round(step / 60_000, 1),
            "bars": len(bars),
            "coverage": idx.doc(),
            "stops": stops, "sampled": sampled,
            "unsampled": hv.get("stops_unsampled"),
            # How many sampled stops were gapped. Zero means the level fill and
            # the tape agree on every stop in this cell, which is a measurement,
            # not an absence of one.
            "gapped": hv.get("stops_gapped"),
            "sampled_share": round(share, 3) if share is not None else None,
            "verdict": tape_verdict(stops, sampled),
            "slip_r": hv.get("stop_slip_r"),
            "slip_bound_r": hv.get("stop_slip_bound_r"),
            "net_pct_legacy": round(legacy.get("net_pct") or 0.0, 3),
            "net_pct_gap": round(taped.get("net_pct") or 0.0, 3),
            "net_pct_subbar": round(bound.get("net_pct") or 0.0, 3),
            "net_delta_pct": round((taped.get("net_pct") or 0.0)
                                   - (legacy.get("net_pct") or 0.0), 3),
            "avg_r_delta": round((taped.get("avg_r") or 0.0)
                                 - (legacy.get("avg_r") or 0.0), 4),
            "gap_delta_r": round((taped.get("avg_r") or 0.0)
                                 - (legacy.get("avg_r") or 0.0), 4),
            "bound_delta_r": round((bound.get("avg_r") or 0.0)
                                   - (legacy.get("avg_r") or 0.0), 4),
            "bound_extra_r": (round((bound.get("avg_r") or 0.0)
                                    - (taped.get("avg_r") or 0.0), 4)
                              if bv.get("stops_sampled") else None),
        })
    if record_row and rows:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with LEDGER.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
    return rows


def history(symbol: str | None = None, family: str | None = None) -> list[dict]:
    if not LEDGER.exists():
        return []
    out = []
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
        out.append(row)
    return out
