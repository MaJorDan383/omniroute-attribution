"""Higher-timeframe confirmation: trade the 5m/15m signal only when the larger trend agrees.

The owner's design: every strategy lives at 5 minutes or slower, scalps mostly on 15
minutes, and takes direction from a higher timeframe (4h, daily, weekly, monthly) where
appropriate. That is a real structural change, not a parameter, because it makes the
entry conditional on information the entry bar alone does not contain.

How it is done, causally:
  * the confirmation series is resampled from the SAME bar list - no second download, so
    the two frames cannot disagree about what the price did;
  * a higher-timeframe bar is used only once it has CLOSED. A 4h bar stamped 12:00 is
    knowable from 16:00 onward, so a 15m bar at 13:00 sees the 4h bar that closed at
    12:00, never the one in progress. That rule is the whole reason this is written
    carefully rather than joined with a simple merge.

The direction filter is deliberately simple and stated: a signal may only trade with the
higher-timeframe trend, measured as close versus an EMA of that frame. Anything more
elaborate would need its own validation, and inventing it here would be exactly the kind
of unmeasured cleverness the doctrine forbids.
"""
from __future__ import annotations

from . import families

# timeframe string -> milliseconds. Mirrors research.TIMEFRAMES semantics.
FRAME_MS = {
    "1": 60_000, "5": 300_000, "15": 900_000, "30": 1_800_000,
    "60": 3_600_000, "120": 7_200_000, "240": 14_400_000,
    "D": 86_400_000, "W": 604_800_000, "M": 2_592_000_000,
}

# What may act as confirmation for a given trading frame. The owner's list: 4h, daily,
# weekly, monthly, "where appropriate" - so the confirmation must be strictly slower.
CONFIRM_CHOICES = ("240", "D", "W", "M")


def allowed_confirmations(timeframe: str) -> tuple[str, ...]:
    """Higher frames available for a given trading timeframe."""
    step = FRAME_MS.get(str(timeframe))
    if not step:
        return ()
    return tuple(f for f in CONFIRM_CHOICES if FRAME_MS[f] > step)


def resample(bars: list[dict], src_tf: str, dst_tf: str) -> list[dict]:
    """Aggregate `src_tf` bars into `dst_tf` bars, aligned to the epoch.

    Each output bar carries `t` = the bucket start and `close_t` = the moment the bar is
    complete. Nothing reads a bar before its `close_t`, which is what keeps the
    confirmation causal.
    """
    src_ms = FRAME_MS[str(src_tf)]
    dst_ms = FRAME_MS[str(dst_tf)]
    if dst_ms <= src_ms:
        raise ValueError("confirmation frame %s is not slower than %s" % (dst_tf, src_tf))
    out: list[dict] = []
    cur = None
    for b in bars:
        bucket = (int(b["t"]) // dst_ms) * dst_ms
        if cur is None or cur["t"] != bucket:
            if cur is not None:
                cur["close_t"] = cur["t"] + dst_ms
                out.append(cur)
            cur = {"t": bucket, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"],
                   "v": b.get("v") or 0.0, "close_t": None}
        else:
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
            cur["v"] = (cur.get("v") or 0.0) + (b.get("v") or 0.0)
    if cur is not None:
        cur["close_t"] = cur["t"] + dst_ms
        out.append(cur)
    return out


def trend_series(htf_bars: list[dict], ema_len: int = 50) -> list[int]:
    """+1 when the higher frame closed above its EMA, -1 below, 0 while unknown."""
    closes = [b["c"] for b in htf_bars]
    out, alpha, ema = [], 2.0 / (ema_len + 1), None
    for i, c in enumerate(closes):
        ema = c if ema is None else ema + alpha * (c - ema)
        out.append(0 if i < ema_len else (1 if c >= ema else -1))
    return out


def confirm_mask(bars: list[dict], htf: list[dict], htf_trend: list[int]) -> list[int]:
    """For each trading bar, the higher-frame trend it was ALLOWED to know.

    A bar may only see higher-frame bars that closed at or before its own open. This is
    the causal join: build it by walking both series forward, never by merging on time.
    """
    out = []
    j = -1
    for b in bars:
        t = int(b["t"])
        # advance to the newest higher-frame bar that has COMPLETED by this bar's open
        while j + 1 < len(htf) and htf[j + 1]["close_t"] <= t:
            j += 1
        out.append(htf_trend[j] if j >= 0 else 0)
    return out


def align(bars: list[dict], timeframe: str, confirm_tf: str,
          ema_len: int = 50) -> dict:
    """The aligned confirmation mask, or a clear reason it cannot be built."""
    if not confirm_tf:
        return {"ok": False, "why": "no confirmation timeframe requested"}
    if confirm_tf not in allowed_confirmations(timeframe):
        return {"ok": False,
                "why": "%s cannot confirm %s: it must be slower (allowed: %s)"
                       % (confirm_tf, timeframe,
                          ", ".join(allowed_confirmations(timeframe)) or "none")}
    htf = resample(bars, timeframe, confirm_tf)
    if len(htf) < ema_len + 2:
        return {"ok": False,
                "why": "not enough %s history to confirm (only %d bars)"
                       % (confirm_tf, len(htf))}
    return {"ok": True, "mask": confirm_mask(bars, htf, trend_series(htf, ema_len)),
            "confirm_tf": confirm_tf, "htf_bars": len(htf), "ema_len": ema_len}


def measure(family: str, timeframe: str, confirm_tf: str, params: dict | None = None,
            ema_len: int = 50, **run_kwargs) -> dict:
    """Run a family with higher-timeframe confirmation, compared against without it.

    Both halves are measured on the same bars, so the difference is the confirmation and
    nothing else. `families.run` stays the only place that charges costs.
    """
    from . import research
    bars, _folds = research._bars(str(timeframe),
                                  research.TIMEFRAMES.get(str(timeframe), 300))
    base = families.run(bars, family, params=params, **run_kwargs)

    aligned = align(bars, str(timeframe), str(confirm_tf), ema_len)
    if not aligned["ok"]:
        return {"ok": False, "why": aligned["why"], "unfiltered": _summ(base)}

    mask = aligned["mask"]
    fn, defaults = families.FAMILIES[family]
    target = fn(bars, **{**defaults, **(params or {})})
    # only keep a position whose direction agrees with the higher-frame trend
    filtered = [0 if (d == 0 or (d > 0) != (m > 0)) else d
                for d, m in zip(target, mask)]
    import types
    shadow = families.FAMILIES[family]
    families.FAMILIES[family] = (lambda _bars, **_kw: filtered, shadow[1])
    try:
        conf = families.run(bars, family, params=params, **run_kwargs)
    finally:
        families.FAMILIES[family] = shadow
    return {"ok": True, "confirm_tf": confirm_tf, "ema_len": ema_len,
            "htf_bars": aligned["htf_bars"],
            "unfiltered": _summ(base), "confirmed": _summ(conf),
            "traded_share": round(
                (sum(1 for d in filtered if d) /
                 max(1, sum(1 for d in target if d))) if any(target) else 0.0, 3)}


def _summ(stats: dict) -> dict:
    m = ((stats.get("scalp") or {}).get("metrics")) or {}
    return {"trades": stats.get("trades"),
            "net_per_trade_usd": m.get("net_per_trade_usd"),
            "trades_per_day": m.get("trades_per_day"),
            "median_hold_minutes": m.get("median_hold_minutes"),
            "cost_ratio": m.get("cost_ratio"),
            "win_rate": round(stats.get("win_rate") or 0, 1)}
