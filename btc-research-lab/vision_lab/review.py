"""Build / refresh the live config: pick the rule by worst fold, ship its calibration."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import alpha, calibration, config, data, wf


def build(interval: str = "240", days: int = 2000, equity: float = 1000.0,
          risk_pct: float = 1.0) -> dict:
    path = data.fetch("PIONEX:BTCUSDT.P", interval, days)
    bars = data.load_csv(path)
    folds = wf.folds_by_time(bars, 6)
    rows = wf.rank(wf.grid(bars, folds) + wf.grid(bars, folds, long_only=True))

    # prefer a config that made money in every fold; else the least-bad worst fold
    survivors = [r for r in rows if r["folds_positive"] == len(folds) and r["trades"] >= 40]
    pool = survivors or rows
    best = max(pool, key=lambda r: (r["avg_r"] if survivors else r["worst_fold_r"]))
    cfg = alpha.Cfg(donchian=best["donchian"], atr_mult=best["atr_mult"],
                    regime=best["regime"], vol_target=0.0,
                    allow_short=best["allow_short"])
    cal = calibration.publishable(
        calibration.calibrate(bars, alpha.simulate(bars, cfg)["trade_list"]))

    return {
        "symbol": "PIONEX:BTCUSDT.P",
        "interval": interval,
        "history_days": days,
        "equity_usdt": equity,
        "risk_pct": risk_pct,
        "cfg": {"donchian": cfg.donchian, "atr_len": cfg.atr_len, "atr_mult": cfg.atr_mult,
                "regime": cfg.regime, "regime_len": cfg.regime_len, "vol_target": 0.0,
                "allow_short": cfg.allow_short},
        "chosen_because": ("positive in every fold" if survivors
                           else f"best worst-fold ({best['worst_fold_r']:+.2f}R)"),
        "backtest": {"trades": best["trades"], "win_rate": best["win_rate"],
                     "avg_r": best["avg_r"], "profit_factor": best["profit_factor"],
                     "net_pct": best["net_pct"], "max_dd_pct": best["max_dd_pct"],
                     "folds_positive": best["folds_positive"], "folds_total": len(folds),
                     "worst_fold_r": best["worst_fold_r"], "folds": best["folds"]},
        "grid": {"configs": len(rows), "all_fold_positive":
                 sum(1 for r in rows if r["folds_positive"] == len(folds)),
                 "median_avg_r": sorted(r["avg_r"] for r in rows)[len(rows) // 2]},
        "calibration": cal,
        "data": {"bars": len(bars),
                 "start": datetime.fromtimestamp(bars[0]["t"] / 1000, timezone.utc).strftime("%Y-%m-%d"),
                 "end": datetime.fromtimestamp(bars[-1]["t"] / 1000, timezone.utc).strftime("%Y-%m-%d")},
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def write(cfg: dict, path: Path | None = None) -> Path:
    path = path or (config.DATA / "live_config.json")
    path.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return path


def _selected_size() -> dict:
    """The sizing the watcher will actually post, as `families.run` kwargs.

    Read from settings rather than hard-coded, because the whole defect this function
    exists for was a published record measured at a stake nobody trades: until
    2026-12-10 `build_family` called `families.run` with no sizing arguments (1% risk a
    trade) while `watch.py` posts `margin_pct x lev_cap x equity`, so the live card said
    "16.3% worst drop" for a rule whose own ledger at the shipped 80%/10x draws 99.5%.

    Returns `{}` under risk sizing, which is what `families.run` already does by
    default — the caller then knows not to compute a second reading that would be
    identical.
    """
    from . import settings as _settings
    sz = _settings.get()
    if str(sz.get("size_mode") or "risk").lower() != "margin":
        return {}
    return {"size_mode": "margin",
            "margin_pct": float(sz.get("margin_pct") or 80.0),
            "max_leverage": float(sz.get("max_leverage") or 10.0)}


def build_family(family: str, timeframe: str = "120", params: dict | None = None,
                 stop_atr: float = 3.0, equity: float = 1000.0,
                 risk_pct: float = 1.0, days: int | None = None,
                 cross_validate: bool = True) -> dict:
    """Ship a ported family (families.py) as the live rule, with its fold record.

    The confidence label is graded on *breadth* (crossval), not on how large the
    BTC backtest looks: a rule that is 6/6 on BTC but 2/6 on ETH/SOL is a BTC
    fit and is labelled BTC-ONLY, not HIGH.
    """
    from . import crossval, families
    from .research import TIMEFRAMES
    days = days or TIMEFRAMES.get(str(timeframe), 2000)
    path = data.fetch("PIONEX:BTCUSDT.P", timeframe, days)
    bars = data.load_csv(path)
    # The published record must describe the stake the watcher posts. Until
    # 2026-12-10 it did not: `stats` was a 1%-risk run while watch.py sizes
    # margin_pct x leverage x equity, so the live card said "16.3% worst drop"
    # for a rule whose own ledger at the shipped 80%/10x draws down 99.5%. Both
    # readings are measured here; the card prints the one attached to the size.
    _size_kw = _selected_size()
    stats = families.run(bars, family, params=params, stop_atr=stop_atr, **_size_kw)
    risk_stats = (families.run(bars, family, params=params, stop_atr=stop_atr)
                  if _size_kw else None)

    # One grader for both artefacts. Reading the canonical cut's `sum_r` here made
    # live_config disagree with the registry about the same rule (3.25 vs 0.08 on
    # ha_trend 120) and skipped the boundary sweep entirely, so a config could be
    # shipped on a 6/6 that was a property of the cut.
    g = wf.grade(bars, stats["trade_list"], 6)
    bt = {"trades": stats["trades"], "win_rate": round(stats["win_rate"], 1),
          "avg_r": round(stats["avg_r"], 3),
          "profit_factor": round(stats["profit_factor"], 2) if stats["profit_factor"] else None,
          "net_pct": round(stats["net_pct"], 1), "max_dd_pct": round(stats["max_dd_pct"], 1),
          "folds_positive": g["folds_positive"], "folds_total": g["folds_total"],
          "folds_positive_canonical": g["folds_positive_canonical"],
          "worst_fold_r": g["worst_fold_r"], "worst_fold_r_canonical": g["worst_fold_r_canonical"],
          "fold_unit": g["fold_unit"], "robustness": g["boundary"], "folds": g["folds"],
          "scalp": stats.get("scalp")}
    if risk_stats is not None:
        # Kept so the number every earlier report quoted stays visible next to
        # the one attached to the actual stake: risk-sized DD vs shipped DD.
        bt["at_risk_1pct"] = {"net_pct": round(risk_stats["net_pct"], 1),
                              "max_dd_pct": round(risk_stats["max_dd_pct"], 1),
                              "trades": risk_stats["trades"]}

    pos = g["folds_positive"]
    used = {**families.FAMILIES[family][1], **(params or {})}

    if cross_validate:
        # cost: 2 extra symbol downloads (cached); cached per config afterwards
        cross = crossval.validate(family, timeframe, used, stop_atr, days=days)
        label, cross_doc = cross["label"], cross
    else:
        n_folds = g["folds_total"] or 6
        label = ("HIGH" if pos == n_folds and stats["avg_r"] >= 0.35 and stats["trades"] >= 60
                 else "MODERATE" if pos >= n_folds - 1 and stats["avg_r"] > 0
                 else "UNPROVEN")
        cross_doc = {"skipped": "cross-validation disabled"}
    # Per-bucket calibration travels with the rule: the card and the alert print
    # the setup's own hit rate, and only print it as a rate (not a base rate) when
    # conditioning on that bucket beat the base rate out of sample.
    cal = calibration.publishable(calibration.calibrate(bars, stats["trade_list"]))
    # Carry the sizing the owner selected (settings, 2026-12-09) into the live config, or
    # the watcher falls back to risk sizing and the alert describes a size nobody chose.
    from . import settings as _settings
    _sz = _settings.get()
    return {
        "symbol": "PIONEX:BTCUSDT.P", "interval": timeframe, "history_days": days,
        "equity_usdt": equity, "risk_pct": risk_pct, "strategy": "family",
        "size_mode": _sz.get("size_mode", "margin"),
        "margin_pct": _sz.get("margin_pct", 80.0),
        "max_leverage": _sz.get("max_leverage", 10.0),
        "family": family, "params": used, "stop_atr": stop_atr,
        "rule_text": (f"{family.replace('_', ' ')} on {timeframe}m, "
                      f"{stop_atr:g}xATR stop, long+short as the family dictates"),
        "confidence": {"label": label, "basis": cross_doc.get("basis"),
                       "calibrated": bool((cal.get("oos") or {}).get("beats_base")),
                       "setup_hit_rate": (cal.get("setup") or {}).get("history", {}).get("win_rate")
                       if (cal.get("setup") or {}).get("usable") else None,
                       "base_hit_rate": (cal.get("base") or {}).get("win_rate"),
                       "calibration_withheld": cal.get("withheld"),
                       "cross_asset": {s: {k: r.get(k) for k in
                                           ("trades", "avg_r", "folds_positive", "folds_total")}
                                       for s, r in (cross_doc.get("symbols") or {}).items()}},
        "backtest": bt,
        "calibration": cal,
        "data": {"bars": len(bars),
                 "start": datetime.fromtimestamp(bars[0]["t"] / 1000, timezone.utc).strftime("%Y-%m-%d"),
                 "end": datetime.fromtimestamp(bars[-1]["t"] / 1000, timezone.utc).strftime("%Y-%m-%d")},
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
