"""Map a hypothesis plan onto the two Pine templates via their input titles."""
from __future__ import annotations

from pathlib import Path

from . import config, schema


def template_source(name: str) -> str:
    return (config.TEMPLATES / f"{name}.pine").read_text(encoding="utf-8")


def archive_source(hyp: dict, template: str) -> str:
    header = (f"// vision-lab hypothesis {hyp['id']} ({schema.fingerprint(hyp)})\n"
              f"// symbol {hyp['symbol']} interval {hyp['interval']} as_of {hyp['as_of']}\n"
              f"// template {template}\n")
    return header + template_source(template)


def absolute_inputs(plan: dict, ctx: dict) -> dict:
    direction = 1 if plan["direction"].lower() == "long" else -1
    lo, hi = sorted(plan["entry_zone"])
    targets = list(plan["targets"]) + [plan["targets"][-1]] * (3 - len(plan["targets"]))
    weights = (plan.get("target_weights") or [50, 30, 20])[:3]
    while len(weights) < 3:
        weights.append(0)
    horizon = int(plan.get("max_bars", 96))
    bar_ms = {"1": 60_000, "5": 300_000, "15": 900_000, "30": 1_800_000, "60": 3_600_000,
              "120": 7_200_000, "240": 14_400_000, "D": 86_400_000}.get(str(plan.get("_interval", "60")), 3_600_000)
    return {
        "Direction": direction,
        "Entry zone low": lo,
        "Entry zone high": hi,
        "Stop price": plan["stop"],
        "TP1 price": targets[0],
        "TP2 price": targets[1],
        "TP3 price": targets[2],
        "TP1 exit %": int(weights[0]),
        "TP2 exit %": int(weights[1]),
        "Time stop (bars)": horizon,
        "Active from (ms)": ctx["bar_time"],
        "Active until (ms)": ctx["bar_time"] + horizon * bar_ms,
        "Allow repeated entries (1=yes, 0=no)": 0,
    }


def premise_inputs(plan: dict, ctx: dict, geo: dict, prem: dict, use_filters: bool = True) -> dict:
    """Inputs for plan_premise.pine.

    The null baseline is expressed by *opening* every band and zeroing every
    flag rather than by a boolean switch: the engine ignores a `useFilters = 0`
    value in a way that suppresses entries entirely, while vacuous thresholds
    give the intended 'same geometry, no premise' behaviour (measured: 1,380
    trades vs 184 filtered).
    """
    side = prem["close_vs_ema"]
    rng = prem["range"]
    if not use_filters:
        prem = {
            "rsi": [0.0, 100.0],
            "close_vs_ema": {"fast": "any", "mid": "any", "slow": "any"},
            "max_dist_slow_pct": 100000.0,
            "range": {"n": rng.get("n", 24), "position": [0.0, 1.0]},
        }
        side = prem["close_vs_ema"]
        rng = prem["range"]
    return {
        "Direction": geo["direction"],
        "Entry offset from close (ATR)": round(geo["entry_atr"], 4),
        "Stop distance (ATR)": round(geo["stop_atr"], 4),
        "TP1 distance (ATR)": round(geo["tp_atrs"][0], 4),
        "TP2 distance (ATR)": round(geo["tp_atrs"][1], 4),
        "TP3 distance (ATR)": round(geo["tp_atrs"][2], 4),
        "TP1 exit %": int(geo["weights"][0]),
        "TP2 exit %": int(geo["weights"][1]),
        "ATR length": 14,
        "Limit order valid bars": int(plan.get("limit_bars", 12)),
        "Time stop (bars)": int(plan.get("max_bars", 96)),
        "Apply premise filters (1=on, 0=off)": 1,
        "RSI length": 14,
        "RSI >=": float(prem["rsi"][0]),
        "RSI <=": float(prem["rsi"][1]),
        "EMA fast": 20,
        "EMA mid": 50,
        "EMA slow": 200,
        "Close above EMA fast (1=on, 0=off)": 1 if side.get("fast") == "above" else 0,
        "Close above EMA mid (1=on, 0=off)": 1 if side.get("mid") == "above" else 0,
        "Close below EMA slow (1=on, 0=off)": 1 if side.get("slow") == "below" else 0,
        "Max |distance| to EMA slow %": float(prem["max_dist_slow_pct"]),
        "Range window (bars)": int(rng.get("n", 24)),
        "Range position >=": float(rng["position"][0]),
        "Range position <=": float(rng["position"][1]),
    }
