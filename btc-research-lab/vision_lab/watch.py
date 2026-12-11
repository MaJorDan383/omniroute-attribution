"""Always-on watcher: prints an alert only when a NEW signal appears.

Two rule kinds are supported, chosen by the live config:
  * "family"   — a ported family from families.py (target position per bar)
  * "donchian" — the ATR-trail breakout rule in alpha.py

Designed for a Hermes cron job with no_agent=True: empty stdout sends nothing,
so silence means "no setup". Run by hand with --status, or --force to preview.

Latency is part of the signal: every evaluation measures how long ago the bar it
decided on actually closed, and a bar older than the ceiling is refused rather
than delivered as if it were live. A 2h setup handed over 40 minutes late is a
different trade, so the age is written into the status and the alert text.

    python -m vision_lab.watch --status
    python -m vision_lab.watch --force
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone

from . import alpha, config, crossval, data, families

LIVE_CFG = config.DATA / "live_config.json"
STATE = config.DATA / "watch_state.json"
STATUS = config.DATA / "watch_status.json"

INTERVAL_MS = {"15": 900_000, "30": 1_800_000, "60": 3_600_000, "120": 7_200_000,
               "240": 14_400_000, "D": 86_400_000, "W": 604_800_000, "M": 2_592_000_000}

# How late a signal may be and still be called live: a quarter of the bar, never
# less than 10 minutes. The tick runs every 2 minutes, so a healthy 2h watcher
# first evaluates a bar ~2-3 min after it closes; arriving later means the feed
# or the job stalled, and a setup that late is a different trade.
def max_lag_min(interval: str) -> float:
    step = INTERVAL_MS.get(str(interval), 3_600_000)
    return max(10.0, step / 60_000 / 4)


def load_cfg() -> dict:
    if not LIVE_CFG.exists():
        raise SystemExit(f"missing {LIVE_CFG}; run `python -m vision_lab.cli review` first")
    return json.loads(LIVE_CFG.read_text(encoding="utf-8"))


def closed_bars(symbol: str, interval: str, days: int) -> list[dict]:
    """Closed bars, with the cache forced to refresh when it cannot show the last one.

    The 12-minute cache gate was the dominant latency in the path: a bar closes at
    10:00, the last fetch wrote at 09:59, and the gate then declared the file
    fresh until 10:11 — so a 2h signal sat unseen for up to 12 minutes while the
    tick was running every 2. Correctness beats the HTTP saving here: if the
    newest closed bar is missing from the file, fetch. One request per bar at
    worst, and only when the file is actually behind.
    """
    step = INTERVAL_MS.get(str(interval), 3_600_000)
    now_ms = int(time.time() * 1000)
    newest_closed = ((now_ms // step) * step) - step       # start of the last closed bar

    path = data.fetch(symbol, interval, days, max_age_h=0.2)
    bars = data.load_csv(path)
    if not bars or bars[-1]["t"] < newest_closed:
        # the file is behind the clock: a near-zero max_age forces one refetch
        path = data.fetch(symbol, interval, days, max_age_h=0.0001)
        bars = data.load_csv(path)
    while bars and bars[-1]["t"] + step > now_ms:          # drop the forming bar
        bars.pop()
    return bars


def _family_state(live: dict, bars: list[dict]) -> dict:
    fam = live["family"]
    fn, defaults = families.FAMILIES[fam]
    apply = {**defaults, **(live.get("params") or {})}
    target = fn(bars, **apply)
    atr = alpha._atr(bars, 14)[-1]
    cur = target[-1] if target else 0
    prev = target[-2] if len(target) > 1 else 0
    stop = bars[-1]["c"] - cur * live.get("stop_atr", 3.0) * atr if cur else None
    return {"dir": cur, "prev": prev, "fresh": bool(cur and cur != prev),
            "stop": stop, "atr": atr, "params": apply}


def _donchian_state(live: dict, bars: list[dict]) -> dict:
    cfg = alpha.Cfg(**(live.get("cfg") or {}))
    window = bars[-800:]
    sim = alpha.simulate(window, cfg, start_equity=live["equity_usdt"],
                         risk_pct=live["risk_pct"])
    pend = sim.get("pending")
    return {"dir": (1 if pend["dir"] == "long" else -1) if pend else 0, "prev": 0,
            "fresh": bool(pend and pend["sig_i"] == len(window) - 1),
            "stop": pend["stop"] if pend else None,
            "atr": alpha._atr(window, 14)[-1], "params": live.get("cfg", {})}


def _seen() -> dict:
    """Delivered/refused bars, keyed by symbol|interval|family.

    Records written by older builds were a bare bar timestamp; they are read as
    "delivered, latency unknown" so an upgrade never re-fires a handed-over bar.
    """
    raw = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    out = {}
    for key, val in raw.items():
        out[key] = val if isinstance(val, dict) else {"bar": val, "lag_min": None,
                                                      "delivered": True}
    return out


def _state_key(live: dict) -> str:
    return f"{live['symbol']}|{live['interval']}|{live.get('family', 'donchian')}"


def first_sight(state: dict) -> dict:
    """Record how late we first saw this bar, and report that latency.

    Latency is measured once per bar, at the first tick that evaluates it: the
    age of the bar afterwards (2h later it is 120 minutes old) says nothing about
    whether the alert was timely. A bar first seen 3 minutes after close is a
    live setup; the same bar first seen 40 minutes after close is a missed one,
    and that verdict must not drift as the ticks go by.

    On a cold start — no prior record for this symbol|interval|family — we cannot
    know when the watcher first saw the bar, so the latency is *unknown* rather
    than fabricated from "now". Unknown is not stale: refusing every alert after
    a state-file reset would be its own outage. From the next bar on it is
    measured for real.
    """
    live = state["live"]
    key = _state_key(live)
    bar_ts = state["window"][-1]["t"]
    seen = _seen()
    row = seen.get(key) or {}

    if row.get("bar") == bar_ts:                    # this bar was measured already
        state["lag_min"] = row.get("lag_min")
        state["stale"] = bool(row.get("stale"))
        return state

    known = bool(row.get("bar"))                    # have we ever seen a bar here?
    lag = round(state["lag_min"], 1) if known else None
    state["lag_min"] = lag
    state["stale"] = lag is not None and lag > state["max_lag_min"]
    seen[key] = {"bar": bar_ts, "lag_min": lag, "stale": state["stale"],
                 "delivered": False}
    STATE.write_text(json.dumps(seen, indent=1), encoding="utf-8")
    return state


def evaluate(lookback: int = 1200) -> dict:
    live = load_cfg()
    bars = closed_bars(live["symbol"], live["interval"], live.get("history_days", 2000))
    window = bars[-lookback:] if len(bars) > lookback else bars
    st = (_family_state(live, window) if live.get("strategy") == "family"
          else _donchian_state(live, window))
    # age of the bar this decision sits on, right now
    step = INTERVAL_MS.get(str(live["interval"]), 3_600_000)
    closed_ms = window[-1]["t"] + step
    raw_age = max(0.0, (time.time() * 1000 - closed_ms) / 60_000)
    state = {"live": live, "bars": bars, "window": window, "state": st,
             "fresh": st["fresh"], "lag_min": raw_age,
             "max_lag_min": max_lag_min(live["interval"]), "stale": False}
    return first_sight(state)


def render_alert(state: dict, preview: bool = False) -> str:
    live, st, window = state["live"], state["state"], state["window"]
    last = window[-1]
    price = last["c"]
    direction = "long" if st["dir"] >= 0 else "short"
    stop = st["stop"] or price
    risk_unit = abs(price - stop)
    # Sizing follows the mode the owner selected (settings.size_mode, 2026-12-09). Under
    # margin sizing the position is margin% x leverage x equity and does NOT depend on the
    # stop; under risk sizing the stop sets the size. Printing one formula for both was
    # how the alert kept saying "risking 1%" long after the lab moved to 80% at 10x.
    equity = live["equity_usdt"]
    size_mode = str(live.get("size_mode") or "risk").lower()
    if size_mode == "margin":
        margin_pct = float(live.get("margin_pct") or 80.0)
        leverage = float(live.get("max_leverage") or 10.0)
        notional = equity * (margin_pct / 100.0) * leverage
        qty = notional / price if price else 0.0
        # What the stop actually costs at this size, which the owner still needs to see -
        # a wide stop at 8x notional can lose far more than 1% of the account.
        risk_usd = qty * risk_unit
        size_line = (f"size: {qty:.4f} BTC ≈ {notional:,.0f} USDT "
                     f"({notional / equity:.2f}x equity = {margin_pct:g}% margin at "
                     f"{leverage:g}x; stop costs {risk_usd:,.2f} USDT = "
                     f"{risk_usd / equity * 100:.1f}% of equity)")
    else:
        risk_usd = equity * live["risk_pct"] / 100
        qty = risk_usd / risk_unit if risk_unit else 0.0
        notional = qty * price
        size_line = (f"size: {qty:.4f} BTC ≈ {notional:,.0f} USDT "
                     f"({notional / equity:.2f}x equity, risking "
                     f"{live['risk_pct']:g}% = {risk_usd:.2f} USDT)")
    bt = live.get("backtest", {})
    conf = live.get("confidence") or {}
    conf_label = conf.get("label", "UNPROVEN")
    cross_line = crossval.summary({"label": conf_label,
                                   "symbols": conf.get("cross_asset") or {}}) \
        if conf.get("cross_asset") else ""
    when = datetime.fromtimestamp(last["t"] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lag = state.get("lag_min")
    age = f"({lag:.1f} min ago)" if lag is not None else "(age not measured on first sight)"

    head = "PREVIEW — no live signal on this bar\n" if preview else ""
    body = (
        f"{head}{direction.upper()} {'▲' if st['dir'] >= 0 else '▼'}  "
        f"{live['symbol']}  {live['interval']}m  —  signal on bar closed {when}  "
        f"{age}\n"
        f"entry: {price:,.1f} (next open)   stop: {stop:,.1f}   "
        f"risk: {risk_unit:,.0f} pts ({risk_unit/price*100:.2f}%)\n"
        f"rule: {live.get('rule_text', live.get('family', 'rule'))}\n"
        f"{size_line}\n"
        f"confidence: {conf_label} — {bt.get('trades', 0)} historical trades, "
        f"win {bt.get('win_rate', 0)}%, avg {bt.get('avg_r', 0):+.2f}R, "
        f"{bt.get('folds_positive', 0)}/{bt.get('folds_total', 0)} periods positive\n"
    )
    if cross_line:
        body += f"breadth: {cross_line}\n"
    return body + ("not a recommendation — the rule is mechanical and these are its own "
                   "historical numbers")


def alert_once(state: dict) -> str:
    """Print the alert, unless the bar it decided on arrived too late to act on.

    The bar is marked handled either way: a refused setup is never delivered by a
    later tick, because by then it is even older. `first_sight` already decided
    the latency, so this only reads it.
    """
    key = _state_key(state["live"])
    bar_ts = state["window"][-1]["t"]
    seen = _seen()
    row = seen.get(key) or {}
    if row.get("bar") == bar_ts and row.get("delivered"):
        return ""
    row = {"bar": bar_ts, "lag_min": state.get("lag_min"), "delivered": True,
           "fresh": bool(state["fresh"])}
    seen[key] = row
    STATE.write_text(json.dumps(seen, indent=1), encoding="utf-8")
    if state.get("stale"):
        return ""
    return render_alert(state)


def status_payload(state: dict) -> dict:
    live, st = state["live"], state["state"]
    return {
        "checked": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "symbol": live["symbol"], "interval": live["interval"],
        "rule": live.get("rule_text") or live.get("family"),
        "last_close": state["window"][-1]["c"],
        "last_bar": datetime.fromtimestamp(state["window"][-1]["t"] / 1000,
                                           timezone.utc).isoformat(timespec="minutes"),
        "position": st["dir"],
        "fresh_signal": state["fresh"],
        "alert_lag_min": (None if state.get("lag_min") is None
                          else round(state["lag_min"], 1)),
        "max_lag_min": state.get("max_lag_min"),
        "stale": bool(state.get("stale")),
        "stop": round(st["stop"], 1) if st.get("stop") else None,
        "atr": round(st["atr"], 2) if st.get("atr") else None,
        "confidence": live.get("confidence"),
        "history": live.get("backtest"),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)

    state = evaluate()
    STATUS.write_text(json.dumps(status_payload(state), indent=1), encoding="utf-8")

    if args.status:
        print(json.dumps(status_payload(state), indent=1))
        return 0
    if args.force and not state["fresh"]:
        live = state["live"]
        stop = state["window"][-1]["c"] - live.get("stop_atr", 3.0) * state["state"]["atr"]
        state["state"].update({"dir": 1, "stop": stop})
        print(render_alert(state, preview=True))
        return 0
    if not state["fresh"]:
        return 0
    if args.force:
        print(render_alert(state))
        return 0
    text = alert_once(state)
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
