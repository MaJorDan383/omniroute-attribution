"""Trend-continuation rule for BTC perp + a bar-by-bar simulator.

Family choice is deliberate: measured evidence on this host says intraday
mean-reversion and VWAP/order-block setups lose to costs on BTC, while
volatility-targeted Donchian trend following on 4H is the one family that stayed
positive across folds. So: Donchian breakout entry, ATR (Chandelier) trail exit,
optional long-horizon regime filter, optional volatility targeting.

All arrays are causal: the channel for bar i uses bars [i-n, i-1] only, and an
entry decided on a bar's close fills at the NEXT bar's open.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Cfg:
    donchian: int = 100          # breakout lookback (prior bars only)
    atr_len: int = 22            # ATR length for the trail
    atr_mult: float = 5.0        # trail distance in ATR
    regime_len: int = 200        # EMA length for the regime filter (0 = off)
    regime: bool = True          # only trade with the higher-timeframe slope
    vol_target: float = 0.0      # 0 = fixed risk; else target annualised vol
    allow_short: bool = True     # long-only when False


def _ema(vals: list[float], n: int) -> list[float]:
    k = 2 / (n + 1)
    out, e = [], vals[0]
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def _atr(bars: list[dict], n: int) -> list[float]:
    trs = [bars[0]["h"] - bars[0]["l"]]
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    out, a = [], sum(trs[:n]) / n
    for i, tr in enumerate(trs):
        if i < n:
            out.append(sum(trs[:i + 1]) / (i + 1))
        else:
            a = (a * (n - 1) + tr) / n
            out.append(a)
    return out


def prepare(bars: list[dict], cfg: Cfg) -> dict:
    n = len(bars)
    close = [b["c"] for b in bars]
    atr = _atr(bars, cfg.atr_len)
    upper, lower = [None] * n, [None] * n
    for i in range(cfg.donchian, n):
        window = bars[i - cfg.donchian:i]
        upper[i] = max(b["h"] for b in window)
        lower[i] = min(b["l"] for b in window)
    regime = _ema(close, cfg.regime_len) if cfg.regime and cfg.regime_len else [0.0] * n
    # realised vol (per bar, annualised to a 4H grid) for optional vol targeting
    rets = [0.0] + [(close[i] / close[i - 1] - 1) for i in range(1, n)]
    vol, win = [0.0] * n, 30
    for i in range(win, n):
        mu = sum(rets[i - win + 1:i + 1]) / win
        var = sum((r - mu) ** 2 for r in rets[i - win + 1:i + 1]) / (win - 1)
        vol[i] = math.sqrt(var) * math.sqrt(6 * 365)     # 4H bars -> annualised
    return {"close": close, "atr": atr, "upper": upper, "lower": lower,
            "regime": regime, "vol": vol}


def simulate(bars: list[dict], cfg: Cfg, start_equity: float = 1000.0,
             risk_pct: float = 1.0, fee_pct: float = 0.05,
             target_vol: float = 0.35) -> dict:
    """Bar-by-bar simulation with next-open fills, taker fees and an ATR trail."""
    p = prepare(bars, cfg)
    close, atr, upper, lower = p["close"], p["atr"], p["upper"], p["lower"]
    regime, vol = p["regime"], p["vol"]
    n = len(bars)

    equity = start_equity
    pos = None          # dict(dir, entry_i, entry_px, stop, extreme, qty, risk_usd)
    trades: list[dict] = []
    curve: list[float] = []
    pending = None      # ('long'|'short', stop_ref) decided on the previous close

    for i in range(1, n):
        bar = bars[i]

        # --- fill a decision made on the previous bar's close, at this open
        if pending and pos is None:
            direction, stop_px, sig_i, feats = pending
            entry_px = bar["o"]
            risk_unit = abs(entry_px - stop_px)
            if risk_unit > 0:
                risk_frac = risk_pct / 100.0
                if cfg.vol_target and vol[sig_i] > 0:
                    risk_frac *= min(2.0, max(0.25, target_vol / vol[sig_i]))
                qty = equity * risk_frac / risk_unit
                notional = qty * entry_px
                if notional <= equity * 5:            # keep exposure sane
                    entry_fee = notional * fee_pct / 100
                    equity -= entry_fee
                    pos = {"dir": direction, "entry_i": i, "entry_px": entry_px,
                           "stop": stop_px, "extreme": entry_px, "qty": qty,
                           "risk_usd": risk_unit * qty, "feats": feats,
                           "fee": entry_fee}
            pending = None

        # --- manage an open position: trail, then check the stop intrabar
        if pos:
            long = pos["dir"] == "long"
            if long:
                pos["extreme"] = max(pos["extreme"], bar["h"])
                trail = pos["extreme"] - cfg.atr_mult * atr[i]
                pos["stop"] = max(pos["stop"], trail)
                hit = bar["l"] <= pos["stop"]
            else:
                pos["extreme"] = min(pos["extreme"], bar["l"])
                trail = pos["extreme"] + cfg.atr_mult * atr[i]
                pos["stop"] = min(pos["stop"], trail)
                hit = bar["h"] >= pos["stop"]
            if hit:
                exit_px = pos["stop"]
                move = (exit_px - pos["entry_px"]) * (1 if long else -1)
                pnl = move * pos["qty"]
                exit_fee = abs(exit_px * pos["qty"]) * fee_pct / 100
                equity -= exit_fee
                equity += pnl
                trades.append({"entry_i": pos["entry_i"], "entry_t": bars[pos["entry_i"]]["t"],
                               "entry_px": pos["entry_px"], "exit_i": i, "exit_t": bar["t"],
                               "exit_px": exit_px, "dir": 1 if long else -1,
                               "r": pnl / pos["risk_usd"] if pos["risk_usd"] else 0.0,
                               "pnl": pnl, "fee": pos.get("fee", 0.0) + exit_fee,
                               "bars": i - pos["entry_i"],
                               # same two fields `families.run` now carries, so a
                               # cost can be stated in R whichever simulator made
                               # the trade
                               "risk_usd": pos["risk_usd"],
                               "notional_per_risk": (pos["qty"] * pos["entry_px"]
                                                     / pos["risk_usd"] if pos["risk_usd"] else 0.0),
                               "feats": pos.get("feats") or {}})
                pos = None

        # --- decide on this bar's close (evaluated at the next open)
        if pos is None and pending is None and upper[i] is not None:
            long_ok = close[i] > upper[i] and (not cfg.regime or close[i] > regime[i])
            short_ok = cfg.allow_short and close[i] < lower[i] and (not cfg.regime or close[i] < regime[i])
            if long_ok or short_ok:
                direction = "long" if long_ok else "short"
                edge = (close[i] - upper[i]) if long_ok else (lower[i] - close[i])
                v_win = vol[max(0, i - 90):i + 1]
                v_pct = 100 * sum(1 for v in v_win if v < vol[i]) / len(v_win) if v_win else 50
                feats = {"atr_pct": 100 * atr[i] / close[i],
                         "breakout_atr": edge / atr[i] if atr[i] else 0.0,
                         "regime_dist_pct": 100 * (close[i] - regime[i]) / regime[i] if regime[i] else 0.0,
                         "vol_pct": v_pct}
                stop_ref = (close[i] - cfg.atr_mult * atr[i]) if long_ok \
                    else (close[i] + cfg.atr_mult * atr[i])
                pending = (direction, stop_ref, i, feats)

        curve.append(equity)

    stats = _stats(trades, curve, start_equity)
    stats["cfg"] = cfg
    stats["pending"] = ({"dir": pending[0], "stop": pending[1], "sig_i": pending[2],
                         "feats": pending[3]} if pending else None)
    stats["open_pos"] = ({"dir": pos["dir"], "entry_px": pos["entry_px"],
                          "stop": pos["stop"], "entry_i": pos["entry_i"]} if pos else None)
    return stats


def _stats(trades: list[dict], curve: list[float], start_equity: float) -> dict:
    if not trades:
        return {"trades": 0, "net_pct": 0.0, "max_dd_pct": 0.0, "sharpe": 0.0,
                "win_rate": 0.0, "avg_r": 0.0, "profit_factor": None, "curve": curve,
                "trade_list": trades}
    rs = [t["r"] for t in trades]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    peak, dd = start_equity, 0.0
    for v in curve:
        peak = max(peak, v)
        dd = max(dd, (peak - v) / peak)
    # per-bar Sharpe from the equity curve
    rets = [(curve[i] / curve[i - 1] - 1) for i in range(1, len(curve)) if curve[i - 1] > 0]
    if rets:
        mu = sum(rets) / len(rets)
        var = sum((r - mu) ** 2 for r in rets) / max(1, len(rets) - 1)
        sharpe = (mu / math.sqrt(var) * math.sqrt(6 * 365)) if var > 0 else 0.0
    else:
        sharpe = 0.0
    gross_win = sum(t["pnl"] for t in trades if t["pnl"] > 0)
    gross_loss = -sum(t["pnl"] for t in trades if t["pnl"] < 0)
    return {"trades": len(trades),
            "net_pct": (curve[-1] / start_equity - 1) * 100 if curve else 0.0,
            "max_dd_pct": dd * 100, "sharpe": sharpe,
            "win_rate": 100 * len(wins) / len(trades),
            "avg_r": sum(rs) / len(rs),
            "profit_factor": gross_win / gross_loss if gross_loss else None,
            "curve": curve, "trade_list": trades}
