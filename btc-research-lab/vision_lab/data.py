"""OHLCV acquisition + cache (Binance USDM perp, the deep proxy for Pionex)."""
from __future__ import annotations

import csv
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config

FAPI = "https://fapi.binance.com/fapi/v1/klines"
INTERVALS = {"1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m",
             "1h": "1h", "2h": "2h", "4h": "4h", "6h": "6h", "8h": "8h",
             "12h": "12h", "1d": "1d", "3d": "3d", "1w": "1w", "1M": "1M"}

# chart interval codes (TradingView) -> Binance interval
TV_TO_BINANCE = {"1": "1m", "3": "3m", "5": "5m", "15": "15m", "30": "30m",
                 "60": "1h", "120": "2h", "240": "4h", "360": "6h",
                 "480": "8h", "720": "12h", "D": "1d", "3D": "3d",
                 "W": "1w", "M": "1M"}


def perp_symbol(symbol: str) -> str:
    """PIONEX:BTCUSDT.P -> BTCUSDT (perp-to-perp proxy, same index)."""
    s = symbol.split(":")[-1].replace(".P", "").replace("-", "").replace("/", "").upper()
    return s


def normalise_interval(interval: str) -> str:
    iv = TV_TO_BINANCE.get(str(interval), str(interval))
    if iv not in INTERVALS:
        raise ValueError(f"unsupported interval {interval!r}; use one of {sorted(INTERVALS)}")
    return iv


def _get(params: dict) -> list:
    url = FAPI + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "vision-lab/1.0"})
    with urllib.request.urlopen(req, timeout=30) as fh:
        return json.load(fh)


def fetch(symbol: str, interval: str, days: int = 720, max_age_h: float = 6.0,
          full: bool = False, splice: bool = True) -> Path:
    """Path to a cached CSV covering `days`, extending the cache instead of refetching.

    Binance supplies the history, Pionex replaces the newest ~500 bars with the
    venue's own feed (see venue.py). `full=True` rebuilds only when asked.
    """
    from . import venue
    return venue.ensure(perp_symbol(symbol), normalise_interval(interval),
                        days=days, max_age_h=max_age_h, full=full, splice=splice)


# A reader can catch a file mid-append. Above this share of unparseable rows the file is
# not "mostly fine with a torn last line", it is a different, broken file.
MAX_BAD_ROW_SHARE = 0.05
MAX_BAD_ROWS_FLOOR = 20


def load_csv(path: Path) -> list[dict]:
    """Load OHLCV, skipping - never guessing at - a row that is partial or malformed.

    The tick used to die with `float() argument must be ... not 'NoneType'` when it read
    a file another process was still appending to. A skipped row is one bar; a crashed
    tick is every measurement on the schedule.
    """
    bars: list[dict] = []
    bad = 0
    total = 0
    with Path(path).open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            total += 1
            try:
                bars.append({"t": int(row["timestamp"]), "o": float(row["open"]),
                             "h": float(row["high"]), "l": float(row["low"]),
                             "c": float(row["close"]), "v": float(row["volume"])})
            except (KeyError, TypeError, ValueError):
                bad += 1
    if bad > MAX_BAD_ROWS_FLOOR and bad / total > MAX_BAD_ROW_SHARE:
        raise ValueError("%s: %d of %d rows unparseable - refusing to load a broken file"
                         % (Path(path).name, bad, total))
    bars.sort(key=lambda b: b["t"])
    return bars


def atr_series(bars: list[dict], length: int = 14) -> list[float]:
    """Wilder ATR, same recursion the engine uses; index-aligned with bars."""
    trs = [bars[0]["h"] - bars[0]["l"]]
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    out, a = [], sum(trs[:length]) / length
    for i, tr in enumerate(trs):
        if i < length:
            out.append(sum(trs[:i + 1]) / (i + 1))
        else:
            a = (a * (length - 1) + tr) / length
            out.append(a)
    return out


def ema_series(vals: list[float], length: int) -> list[float]:
    k = 2 / (length + 1)
    out, e = [], vals[0]
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def rsi_series(vals: list[float], length: int = 14) -> list[float]:
    out = [50.0]
    gains, losses = [], []
    for i in range(1, len(vals)):
        d = vals[i] - vals[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
        if len(gains) < length:
            out.append(50.0)
            continue
        if len(gains) == length:
            ag, al = sum(gains) / length, sum(losses) / length
        else:
            ag = (ag * (length - 1) + gains[-1]) / length
            al = (al * (length - 1) + losses[-1]) / length
        out.append(100.0 if al == 0 else 100 - 100 / (1 + ag / al))
    return out
