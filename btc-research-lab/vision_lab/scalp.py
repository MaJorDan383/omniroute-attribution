"""Scalping objective: frequency and cost drag, not a decade of net return.

The target changed: this lab is being pointed at intraday scalping, so the
question a measurement has to answer is no longer "how much did it make over four
years" but

* does it earn **per trade**, after both cost legs;
* **often enough** to matter (trades per day);
* with a **short enough hold** to be a scalp and not a swing;
* and does the fee + funding bill leave anything of the gross edge.

Every number is derived from the trade list, which already carries entry/exit bar
indices, `fee` and `funding` — nothing here is estimated or assumed.
"""
from __future__ import annotations

DAY_MS = 86_400_000

# A scalp by default: several chances a day, held minutes-to-hours, and the cost
# bill has to stay a minority of the gross profit.
MIN_TRADES_PER_DAY = 2.0
MAX_HOLD_MINUTES = 240.0
MAX_COST_RATIO = 0.5


def metrics(stats: dict, step_ms: int, start_equity: float | None = None) -> dict:
    """Frequency, hold, cost drag and per-trade expectancy from a finished run."""
    trades = stats.get("trade_list") or []
    curve = stats.get("curve") or []
    start = start_equity if start_equity is not None else (curve[0] if curve else None)

    if not trades:
        return {"trades": 0, "trades_per_day": 0.0, "median_hold_bars": 0,
                "median_hold_minutes": 0.0, "mean_hold_minutes": 0.0,
                "gross_usd": 0.0, "fees_usd": 0.0, "funding_usd": 0.0,
                "costs_usd": 0.0, "cost_ratio": 0.0, "net_usd": 0.0,
                "net_per_trade_usd": 0.0, "net_per_day_usd": 0.0,
                "gross_per_trade_usd": 0.0, "span_days": 0.0}

    span_ms = max(trades[-1]["exit_t"] - trades[0]["entry_t"], 1)
    span_days = max(span_ms / DAY_MS, 1e-9)

    holds = sorted(int(t.get("bars") or 0) for t in trades)
    median_bars = holds[len(holds) // 2]
    mean_bars = sum(holds) / len(holds)

    fees = sum(t.get("fee") or 0.0 for t in trades)
    funding = sum(t.get("funding") or 0.0 for t in trades)
    gross = sum(t.get("pnl") or 0.0 for t in trades)
    gross_win = sum(t["pnl"] for t in trades if (t.get("pnl") or 0) > 0)
    costs = fees + funding

    net_usd = (curve[-1] - start) if (curve and start) else (gross - costs)

    return {
        "trades": len(trades),
        "trades_per_day": round(len(trades) / span_days, 3),
        "median_hold_bars": median_bars,
        "median_hold_minutes": round(median_bars * step_ms / 60_000, 1),
        "mean_hold_minutes": round(mean_bars * step_ms / 60_000, 1),
        "span_days": round(span_days, 1),
        "gross_usd": round(gross, 2),
        "gross_per_trade_usd": round(gross / len(trades), 4),
        "fees_usd": round(fees, 2),
        "funding_usd": round(funding, 2),
        "costs_usd": round(costs, 2),
        # how much of the money the winners made gets eaten by fees + funding
        "cost_ratio": round(costs / gross_win, 4) if gross_win > 0 else None,
        "net_usd": round(net_usd, 2),
        "net_per_trade_usd": round(net_usd / len(trades), 4),
        "net_per_day_usd": round(net_usd / span_days, 4),
    }


def verdict(m: dict, min_trades_per_day: float = MIN_TRADES_PER_DAY,
            max_hold_minutes: float = MAX_HOLD_MINUTES,
            max_cost_ratio: float = MAX_COST_RATIO) -> dict:
    """Is this a scalp? Kept for the scalar question, but no longer the ship gate.

    The owner's objective changed on 2026-12-02: a rule is now judged on whether it makes
    money trading a few times a week, not on whether it trades twice a day. `grade.grade`
    is that judgement; this function still answers "would a scalper like it", which the
    cost study still needs.
    """

    reasons = []
    if not m.get("trades"):
        return {"scalp": False, "reasons": ["no trades"], **{"grade": "none"}}

    if (m.get("net_per_trade_usd") or 0) <= 0:
        reasons.append("loses per trade after costs (%.4f USD)" % m["net_per_trade_usd"])
    if (m.get("trades_per_day") or 0) < min_trades_per_day:
        reasons.append("too infrequent for a scalp (%.2f trades/day < %.1f)"
                       % (m["trades_per_day"], min_trades_per_day))
    if (m.get("median_hold_minutes") or 0) > max_hold_minutes:
        reasons.append("holds too long (%.0f min > %.0f)" % (m["median_hold_minutes"],
                                                            max_hold_minutes))
    ratio = m.get("cost_ratio")
    if ratio is None:
        reasons.append("no gross profit to pay costs from")
    elif ratio > max_cost_ratio:
        reasons.append("costs eat %.0f%% of gross (limit %.0f%%)"
                       % (ratio * 100, max_cost_ratio * 100))

    return {"scalp": not reasons, "grade": "scalp" if not reasons else "not-a-scalp",
            "reasons": reasons,
            "trades_per_day": m.get("trades_per_day"),
            "median_hold_minutes": m.get("median_hold_minutes"),
            "cost_ratio": ratio,
            "net_per_day_usd": m.get("net_per_day_usd")}


def assess(stats: dict, step_ms: int, equity: float | None = None, **limits) -> dict:
    """Metrics + verdict in one block, ready to store on a measurement."""
    m = metrics(stats, step_ms, equity)
    return {"metrics": m, "verdict": verdict(m, **limits)}
