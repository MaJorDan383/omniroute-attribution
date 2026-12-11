"""Per-bucket confidence calibration: a hit rate that has to survive out of sample.

The watcher used to report one confidence label derived from the *whole* record,
which says nothing about the setup in front of you: an entry after a quiet
consolidation and an entry in a volatility cascade are not the same trade, yet
both were labelled with the same number.

This module buckets historical trades by entry-day observables (volatility
percentile, distance from the trend mean) and measures what actually happened in
each bucket. Two honesty rules make the number usable rather than decorative:

  * every feature is read from the last CLOSED bar before the fill, so the bucket
    of a trade can never depend on that trade's outcome or on future bars;
  * the reported hit rate is graded *out of sample* — each trade is scored with a
    prediction built only from trades that had already closed before it. If
    conditioning on the bucket does not beat the expanding base rate on those
    predictions, `beats_base` is False and the label is a base rate, not a
    promise.

The output keeps the shape the card and the CLI already print (`base`, `buckets`
with `reliable`), so a caller does not have to care which implementation
produced it.
"""
from __future__ import annotations

import math

from . import data

MIN_BUCKET = 20          # trades in a bucket before its hit rate is worth printing
MIN_OOS = 10             # prior trades in a bucket before it may make a prediction
T_EDGE = 1.64            # one-sided 5% paired t-test for "beats the base rate"
VOL_WIN = 90             # trailing window for the volatility percentile
STRETCH_WIN = 250        # trailing window for the trend-stretch percentile
RV_WIN = 30              # realised-vol window
WARMUP = MIN_BUCKET      # both models must have history before they are scored


def _series(bars: list[dict]) -> dict:
    """Every observable as an index-aligned, strictly causal array."""
    close = [b["c"] for b in bars]
    atr = data.atr_series(bars, 14)
    ema = data.ema_series(close, 50) if len(close) > 50 else list(close)
    rets = [0.0] + [close[i] / close[i - 1] - 1 for i in range(1, len(close))]
    rv = [0.0] * len(close)
    for i in range(RV_WIN, len(close)):
        w = rets[i - RV_WIN + 1:i + 1]
        mu = sum(w) / len(w)
        rv[i] = math.sqrt(sum((x - mu) ** 2 for x in w) / (len(w) - 1)) if len(w) > 1 else 0.0
    stretch = [abs(close[i] - ema[i]) / ema[i] * 100 if ema[i] else 0.0 for i in range(len(close))]
    return {"close": close, "atr": atr, "ema": ema, "rv": rv, "stretch": stretch}


def _rank(series: list[float], i: int, win: int) -> float:
    """Percentile of series[i] within its trailing window — 0..100, causal."""
    lo = max(0, i - win + 1)
    w = series[lo:i + 1]
    if len(w) < 2:
        return 50.0
    v = series[i]
    return 100.0 * sum(1 for x in w if x < v) / len(w)


def features(px: dict, i: int) -> dict:
    """Entry-day observables at bar `i` — the last closed bar, never the fill."""
    close = px["close"][i]
    atr = px["atr"][i]
    ema = px["ema"][i]
    return {
        "atr_pct": 100 * atr / close if close else 0.0,
        "vol_pct": _rank(px["rv"], i, VOL_WIN),
        "stretch_pct": 100 * (close - ema) / ema if ema else 0.0,
        "stretch_rank": _rank(px["stretch"], i, STRETCH_WIN),
    }


def bucket_of(f: dict) -> str:
    """Two axes, six buckets: enough to separate setups, few enough to fill."""
    v = f.get("vol_pct", 50.0)
    vol = "low" if v < 33.4 else ("mid" if v < 66.7 else "high")
    stretch = "extended" if f.get("stretch_rank", 50.0) >= 50 else "close"
    return f"{vol} vol · {stretch}"


def _rates(rs: list[float]) -> dict:
    return {"trades": len(rs),
            "win_rate": round(100 * sum(1 for r in rs if r > 0) / len(rs), 1) if rs else 0.0,
            "avg_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
            "sum_r": round(sum(rs), 2)}


def publishable(cal: dict) -> dict:
    """What may be *shown* to a user, as opposed to what may be recorded.

    In-sample buckets on this data spread from 16% to 48% win rate while the
    out-of-sample test says conditioning adds nothing (t < 0 for the live rule).
    Publishing that table would advertise a ranking that does not exist, so the
    bucket table is withheld until conditioning actually survives OOS. The full
    measurement stays in the record (`observed_buckets`) — deleting the failure
    would just invite someone to re-derive it.
    """
    if cal.get("oos", {}).get("beats_base"):
        return {**cal, "withheld": None}
    return {
        "bucket_of": cal.get("bucket_of"),
        "base": cal.get("base"),
        "buckets": [],                       # nothing trustworthy to print
        "observed_buckets": cal.get("buckets") or [],
        "oos": cal.get("oos"),
        "setup": cal.get("setup"),
        "withheld": (cal.get("oos", {}) or {}).get("verdict")
        or "bucket conditioning did not beat the base rate",
    }


def calibrate(bars: list[dict], trade_list: list[dict],
              last_index: int | None = None) -> dict:
    """Bucket trade outcomes by entry observables and grade them out of sample."""
    if not trade_list:
        return {"bucket_of": "vol_pct x stretch_rank", "base": {}, "buckets": [],
                "oos": {"trades": 0, "beats_base": False,
                        "note": "no trades to calibrate against"},
                "setup": None}

    px = _series(bars)
    rows = []
    for t in trade_list:
        i = int(t.get("entry_i", 0)) - 1          # last bar closed before the fill
        if i < 1:
            continue
        f = features(px, i)
        rows.append({"i": i, "r": float(t.get("r", 0.0)), "bucket": bucket_of(f),
                     "feats": f, "entry_t": t.get("entry_t")})
    rows.sort(key=lambda r: r["i"])
    if not rows:
        return {"bucket_of": "vol_pct x stretch_rank", "base": {}, "buckets": [],
                "oos": {"trades": 0, "beats_base": False,
                        "note": "trades too early for a closed-bar feature"},
                "setup": None}

    # --- in-sample: what each bucket actually did (this is what the card prints)
    groups: dict[str, list[float]] = {}
    for r in rows:
        groups.setdefault(r["bucket"], []).append(r["r"])
    buckets = []
    base = _rates([r["r"] for r in rows])
    # `reliable` keeps its existing meaning: enough trades to mean anything at all.
    # `trusted` is the new, stricter one: the bucket's own hit rate survived the
    # out-of-sample test below. The two are separate so no consumer can read a
    # big sample as a predictive one.
    for name, vals in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        buckets.append({"bucket": name, **_rates(vals),
                        "reliable": len(vals) >= MIN_BUCKET,
                        "trusted": False})

    # --- out of sample: each trade is predicted from strictly earlier trades
    seen_bucket: dict[str, list[int]] = {}       # bucket -> [n, wins]
    seen_all = [0, 0]                            # n, wins
    err_b, err_base, diffs, scored = 0.0, 0.0, [], 0
    for k, r in enumerate(rows):
        realised = 1.0 if r["r"] > 0 else 0.0
        nb, wb = seen_bucket.get(r["bucket"], (0, 0))
        p_bucket = (wb / nb) if nb >= MIN_OOS else None
        p_base = (seen_all[1] / seen_all[0]) if seen_all[0] else 0.5
        p = p_base if p_bucket is None else p_bucket
        if k >= WARMUP and seen_all[0] >= MIN_OOS:
            eb = (p - realised) ** 2
            e0 = (p_base - realised) ** 2
            err_b += eb
            err_base += e0
            diffs.append(e0 - eb)
            scored += 1
        cell = seen_bucket.setdefault(r["bucket"], [0, 0])
        cell[0] += 1
        cell[1] += int(realised > 0)
        seen_all[0] += 1
        seen_all[1] += int(realised > 0)

    improvement = t_stat = 0.0
    beats = False
    if scored >= 2:
        improvement = sum(diffs) / scored
        var = sum((d - improvement) ** 2 for d in diffs) / (scored - 1)
        se = math.sqrt(var / scored) if var > 0 else 0.0
        t_stat = improvement / se if se else 0.0
        beats = improvement > 0 and t_stat >= T_EDGE
    oos = {
        "trades": scored,
        "mean_brier_base": round(err_base / scored, 4) if scored else None,
        "mean_brier_bucket": round(err_b / scored, 4) if scored else None,
        "improvement": round(improvement, 4),
        "t": round(t_stat, 2),
        "beats_base": bool(beats),
        "criterion": (f"paired Brier improvement with t >= {T_EDGE} over {scored} "
                      f"trades, each predicted only from trades closed before it"),
        "verdict": ("bucket conditioning beat the base rate" if beats else
                    "bucket conditioning did NOT beat the base rate — report the base rate"),
    }
    # A hit rate is only allowed to be *trusted* when the claim it makes (this
    # bucket behaves differently) actually held out of sample.
    for b in buckets:
        b["trusted"] = bool(beats and b["reliable"])

    # --- what the *next* signal would be labelled with
    j = len(bars) - 1 if last_index is None else min(last_index, len(bars) - 1)
    setup = None
    if j >= 1:
        f = features(px, j)
        name = bucket_of(f)
        rec = next((b for b in buckets if b["bucket"] == name), None)
        setup = {"bucket": name, "features": {k: round(v, 2) for k, v in f.items()},
                 "history": rec, "usable": bool(rec and rec["trusted"]),
                 "base": base}

    return {"bucket_of": "vol_pct x stretch_rank", "base": base, "buckets": buckets,
            "oos": oos, "setup": setup,
            "min_bucket_trades": MIN_BUCKET}
