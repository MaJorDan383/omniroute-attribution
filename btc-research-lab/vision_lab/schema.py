"""Vision hypothesis schema: load, validate, and derive ATR-normalised geometry."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import data

REQUIRED = ("id", "symbol", "interval", "as_of", "plans")
PLAN_REQUIRED = ("name", "direction", "entry_zone", "stop", "targets")


def _parse_ts(text: str) -> int:
    t = str(text).strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def load(path: str | Path) -> dict:
    hyp = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in REQUIRED:
        if key not in hyp:
            raise ValueError(f"hypothesis missing required key {key!r}")
    if not hyp["plans"]:
        raise ValueError("hypothesis has no plans")
    for plan in hyp["plans"]:
        for key in PLAN_REQUIRED:
            if key not in plan:
                raise ValueError(f"plan {plan.get('name')!r} missing {key!r}")
        if plan["direction"].lower() not in ("long", "short"):
            raise ValueError(f"plan {plan['name']!r}: direction must be long/short")
        if len(plan["entry_zone"]) != 2:
            raise ValueError(f"plan {plan['name']!r}: entry_zone must be [low, high]")
    hyp["_path"] = str(path)
    return hyp


def fingerprint(hyp: dict) -> str:
    blob = json.dumps({k: v for k, v in hyp.items() if not k.startswith("_")},
                      sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()[:12]


def signal_context(hyp: dict, bars: list[dict]) -> dict:
    """Market state at the hypothesis bar: price, ATR, RSI, EMAs, range position."""
    ts = _parse_ts(hyp["as_of"])
    idx = max(i for i, b in enumerate(bars) if b["t"] <= ts)
    bar = bars[idx]
    closes = [b["c"] for b in bars]
    atr = data.atr_series(bars, 14)[idx]
    rsi = data.rsi_series(closes, 14)[idx]
    ema20 = data.ema_series(closes, 20)[idx]
    ema50 = data.ema_series(closes, 50)[idx]
    ema200 = data.ema_series(closes, 200)[idx]
    n = 24
    window = bars[max(0, idx - n + 1): idx + 1]
    hi, lo = max(b["h"] for b in window), min(b["l"] for b in window)
    pos = (bar["c"] - lo) / (hi - lo) if hi > lo else 0.5
    return {"bar_index": idx, "bar_time": bar["t"], "close": bar["c"], "atr": atr,
            "rsi": rsi, "ema20": ema20, "ema50": ema50, "ema200": ema200,
            "range_hi": hi, "range_lo": lo, "range_pos": pos,
            "dist_slow_pct": abs(bar["c"] - ema200) / ema200 * 100}


def premise_of(hyp: dict, plan: dict, ctx: dict) -> dict:
    """Premise filters: explicit from the hypothesis, else derived from context."""
    prem = dict(plan.get("premise") or {})
    prem.setdefault("rsi", [max(35.0, ctx["rsi"] - 12), min(75.0, ctx["rsi"] + 12)])
    side = {}
    side.setdefault("fast", "above" if ctx["close"] > ctx["ema20"] else "below")
    side.setdefault("mid", "above" if ctx["close"] > ctx["ema50"] else "below")
    side.setdefault("slow", "below" if ctx["close"] < ctx["ema200"] else "above")
    prem.setdefault("close_vs_ema", side)
    prem.setdefault("max_dist_slow_pct", round(min(6.0, ctx["dist_slow_pct"] + 1.5), 2))
    prem.setdefault("range", {"n": 24, "position": [round(max(0.0, ctx["range_pos"] - 0.12), 2),
                                                   round(min(1.0, ctx["range_pos"] + 0.12), 2)]})
    return prem


def geometry(plan: dict, ctx: dict) -> dict:
    """Convert absolute levels into ATR multiples so history can be scanned."""
    atr = ctx["atr"]
    lo, hi = plan["entry_zone"]
    mid = (lo + hi) / 2
    direction = 1 if plan["direction"].lower() == "long" else -1
    entry_atr = abs(ctx["close"] - mid) / atr
    stop_atr = abs(mid - plan["stop"]) / atr
    tp_atrs = [abs(t - mid) / atr for t in plan["targets"]]
    while len(tp_atrs) < 3:
        tp_atrs.append(tp_atrs[-1] * 1.5)
    weights = plan.get("target_weights") or [50, 30, 20]
    return {"direction": direction, "entry_mid": mid, "entry_atr": entry_atr,
            "stop_atr": stop_atr, "tp_atrs": tp_atrs[:3], "weights": (list(weights) + [50, 30, 20])[:3],
            "stop_px": plan["stop"], "tp_px": plan["targets"]}
