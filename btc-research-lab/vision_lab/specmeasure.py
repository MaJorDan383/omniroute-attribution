"""Measure a generated strategy spec with the family harness, not PineForge.

Why this exists. PineForge's fill gate silently refuses positions it cannot fund, so a
generated script's backtest is not trustworthy: the same script produced 2,716 trades
in one run and 0 in the next, at leverage 1, 3 and 10. `families.run` has none of that
- it sizes, fills and charges costs explicitly in Python, and every trustworthy number
this plugin has produced came from it.

So a hypothesis is measured here, and Pine is used for what it is genuinely better at:
compiling on TradingView's real compiler, so a human can open the rule on a chart.

The mapping is deliberately narrow and honest: a condition set is measured only when it
can be expressed as one of the harness's existing family behaviours. Anything else
returns a clear reason rather than a fabricated number.
"""
from __future__ import annotations

import json

from . import families, research, scalp

# condition name -> (family, param overrides). Only conditions whose logic the harness
# already implements are listed; inventing a translation would produce a number that
# is not the strategy.
CONDITION_FAMILY = {
    "ema_cross_up": ("sma_cross", {}),
    "ema_cross_dn": ("sma_cross", {}),
    "price_above_ema": ("sma_cross", {}),
    "price_below_ema": ("sma_cross", {}),
    "supertrend_up": ("ha_trend", {}),
    "supertrend_dn": ("ha_trend", {}),
    "bb_break_up": ("bb_walk", {}),
    "bb_break_dn": ("bb_walk", {}),
    "rsi_oversold": ("rsi_reversion", {}),
    "rsi_overbought": ("rsi_reversion", {}),
    "donchian_break_up": ("psar", {"n": 20}),
    "donchian_break_dn": ("psar", {"n": 20}),
    "vwap_reclaim_up": ("vwap_reclaim", {}),
    "vwap_lost_dn": ("vwap_reclaim", {}),
}

# Conditions that filter rather than trigger: the harness has no per-bar filter hook,
# so a spec containing one is measured only if the trigger itself maps.
FILTERS = {"session_london", "session_asia", "session_ny", "volume_spike",
           "atr_expanding", "atr_contracting"}


def measure(spec: dict, timeframe: str | None = None, days: int | None = None) -> dict:
    """Backtest a spec through families.run and return the family metrics block."""
    entries = [c for c in (spec.get("entry") or []) if c not in FILTERS]
    filters = [c for c in (spec.get("entry") or []) if c in FILTERS]
    if not entries:
        return {"ok": False,
                "why": "this spec contains only filters (%s); it needs a trigger condition"
                       % ", ".join(filters or ["none"])}
    mapped = [(c, CONDITION_FAMILY[c]) for c in entries if c in CONDITION_FAMILY]
    if not mapped:
        return {"ok": False,
                "why": "none of these conditions is expressible as a harness family: %s"
                       % ", ".join(entries)}

    name, (family, params) = mapped[0]
    tf = str(timeframe or spec.get("timeframe") or "15")
    bars, _folds = research._bars(tf, days or research.TIMEFRAMES.get(tf, 2000))
    stats = families.run(bars, family, params=params or None,
                         stop_atr=float(spec.get("stop_atr") or 3.0))
    m = ((stats.get("scalp") or {}).get("metrics")) or {}
    out = {"ok": True, "measured_by": "families.run",
           "trigger": name, "family": family, "timeframe": tf,
           "trades": stats.get("trades"), "win_rate": round(stats.get("win_rate") or 0, 1),
           "net_per_trade_usd": m.get("net_per_trade_usd"),
           "trades_per_day": m.get("trades_per_day"),
           "median_hold_minutes": m.get("median_hold_minutes"),
           "cost_ratio": m.get("cost_ratio"),
           "net_usd": m.get("net_usd"),
           "verdict": (stats.get("scalp") or {}).get("verdict")}
    if filters:
        out["filters_not_applied"] = filters
        out["note"] = ("the harness measures the trigger only; these filters are not "
                       "applied, so treat this as an upper bound: %s" % ", ".join(filters))
    if len(mapped) > 1:
        out["extra_conditions_ignored"] = [c for c, _ in mapped[1:]]
        out["note"] = (out.get("note") or "") + (
            " Only the first trigger (%s) is measured." % name)
    return out


def status() -> dict:
    return {"mappable_triggers": sorted(CONDITION_FAMILY),
            "filters": sorted(FILTERS)}
