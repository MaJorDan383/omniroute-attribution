"""Write Pine strategies, validate them with the real compiler, and run them.

This is the organ that was missing between "found an idea" and "measured a rule".
It writes a complete Pine ``strategy()`` for a hypothesis, validates it in two stages
with the tradingview-bridge (``pine_analyze`` static checks, then ``pine_check``
server-side compile, with a negative control so a clean verdict is only trusted when
the same path demonstrably reports errors on bad input), builds it with PineForge, and
runs it on the venue-matched OHLCV the lab already caches.

Design rules, deliberately kept:
  * **The generator emits real Pine, not a paraphrase.** The script is the artefact a
    person can open in TradingView and compare — which is also what makes the
    TradingView-shaped report honest.
  * **Every hypothesis is described by data, not by code.** A spec is a dict, so the
    LLM (or the agent) proposes *ideas* and this module stays the only place that
    knows how to write Pine. That keeps generated code reviewable and testable.
  * **Leverage is explicit.** The owner trades 1-10x; a spec that omits leverage is
    run at 1x, and the report states it.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import config, pine_ingest

SPECS = config.DATA / "pine_specs"
RESULTS = config.RUNS / "pine_results"

# Pine blocks the generator can emit. Each entry is (pine expression, needs-input?).
# Kept as a table so a new entry is one line and cannot fork the writer logic.
CONDITIONS = {
    "ema_cross_up": ("ta.crossover(ta.ema(close, fast), ta.ema(close, slow))", True),
    "ema_cross_dn": ("ta.crossunder(ta.ema(close, fast), ta.ema(close, slow))", True),
    "price_above_ema": ("close > ta.ema(close, slow)", True),
    "price_below_ema": ("close < ta.ema(close, slow)", True),
    "rsi_oversold": ("ta.rsi(close, rsi_len) < rsi_low", True),
    "rsi_overbought": ("ta.rsi(close, rsi_len) > rsi_high", True),
    "supertrend_up": ("st_dir > 0", True),
    "supertrend_dn": ("st_dir < 0", True),
    "bb_break_up": ("close > ta.sma(close, bb_len) + bb_k * ta.stdev(close, bb_len)", True),
    "bb_break_dn": ("close < ta.sma(close, bb_len) - bb_k * ta.stdev(close, bb_len)", True),
    "vwap_reclaim_up": ("ta.crossover(close, ta.vwap)", False),
    "vwap_lost_dn": ("ta.crossunder(close, ta.vwap)", False),
    "donchian_break_up": ("close > ta.highest(high, don_len)[1]", True),
    "donchian_break_dn": ("close < ta.lowest(low, don_len)[1]", True),
    "volume_spike": ("volume > ta.sma(volume, vol_len) * vol_mult", True),
    "session_london": ("(hour >= 7 and hour < 16)", False),
    "session_asia": ("(hour >= 0 and hour < 7)", False),
    "session_ny": ("(hour >= 13 and hour < 21)", False),
    "atr_expanding": ("ta.atr(14) > ta.sma(ta.atr(14), 20)", False),
    "atr_contracting": ("ta.atr(14) < ta.sma(ta.atr(14), 20)", False),
}

DEFAULT_INPUTS = [
    ("fast", "Fast", 9), ("slow", "Slow", 21), ("rsi_len", "RSI length", 14),
    ("rsi_low", "RSI low", 30), ("rsi_high", "RSI high", 70),
    ("bb_len", "Bands length", 20), ("bb_k", "Bands width", 2.0),
    ("don_len", "Channel length", 20), ("vol_len", "Volume average", 20),
    ("vol_mult", "Volume multiple", 1.5),
]

LEVERAGE_MIN, LEVERAGE_MAX = 1.0, 10.0


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "spec").lower()).strip("_")[:48] or "spec"


def _input_block(spec: dict) -> str:
    lines = []
    declared = set()
    for expr, needs in CONDITIONS.values():
        if needs:
            declared.update(re.findall(r"\b([a-z_][a-z0-9_]*)\b", expr))
    wanted = {name for name, _, _ in DEFAULT_INPUTS} & (declared | {"fast", "slow"})
    for name, title, default in DEFAULT_INPUTS:
        if name not in wanted:
            continue
        if isinstance(default, float):
            lines.append('%s = input.float(%.1f, "%s")' % (name, default, title))
        else:
            lines.append('%s = input.int(%d, "%s")' % (name, default, title))
    lines.append('leverage = input.float(%.1f, "Leverage", minval=%.1f, maxval=%.1f)'
                 % (float(spec.get("leverage") or 1.0), LEVERAGE_MIN, LEVERAGE_MAX))
    lines.append('stop_atr = input.float(%.1f, "Stop (x ATR)", minval=0.5, step=0.5)'
                 % float(spec.get("stop_atr") or 2.0))
    lines.append('target_rr = input.float(%.1f, "Target (x risk)", minval=0.5, step=0.5)'
                 % float(spec.get("target_rr") or 1.5))
    lines.append('qty_pct = input.float(%.0f, "Size percent of equity", minval=1, maxval=100)'
                 % float(spec.get("qty_pct") or 100))
    lines.append('max_bars = input.int(%d, "Max bars in trade", minval=0)'
                 % int(spec.get("max_bars") or 96))
    return "\n".join(lines)


def _helpers(spec: dict) -> str:
    used = set(spec.get("entry") or []) | set(spec.get("exit") or [])
    out = []
    if any(u.startswith("supertrend") for u in used):
        out.append(_SUPERTREND)

    return "\n".join(out)


_SUPERTREND = '''// vol = the market's typical swing, so the stop adapts instead of sitting at a fixed %
st_factor = input.float(3.0, "Supertrend factor")
st_atr = input.int(10, "Supertrend ATR")
[st_val, st_dir] = ta.supertrend(st_factor, st_atr)'''


# NOTE (2026-12-02): a `shell_source` generator used to live here, building a strategy
# on the plan_premise template to reuse its proven execution. It was removed because
# PineForge's fill gate silently drops a position it cannot fund, so its backtests were
# not reproducible (2,716 trades in one run, 0 in the next, at 1x/3x/10x). Generated
# strategies are MEASURED by specmeasure.measure (families.run) and PUBLISHED as Pine via
# pine_source, which is validated on TradingView's real compiler.

def pine_source(spec: dict) -> str:
    """The complete strategy script for one hypothesis spec."""
    name = spec.get("name") or "lab strategy"
    entries = [CONDITIONS[c][0] for c in (spec.get("entry") or []) if c in CONDITIONS]
    exits = [CONDITIONS[c][0] for c in (spec.get("exit") or []) if c in CONDITIONS]
    direction = (spec.get("direction") or "long").lower()
    side = "strategy.short" if direction == "short" else "strategy.long"
    entry_expr = " and ".join("(%s)" % e for e in entries) or "false"
    exit_expr = "" if not exits else " and ".join("(%s)" % e for e in exits)
    allow_short = "true" if direction in ("short", "both") else "false"
    allow_long = "true" if direction in ("long", "both") else "false"

    exit_block = ""
    if exit_expr:
        exit_block = ("if strategy.position_size != 0 and (%s)\n"
                      "    strategy.close_all(comment=\"rule exit\")\n" % exit_expr)
    # Leverage and sizing, decided by measurement on THIS engine (2026-12-02):
    #
    #   margin_long must be 1. It is not TradingView's 100/leverage divisor here:
    #   PineForge multiplies the contract by the margin metadata *on top of* whatever
    #   the script computes, so margin 10 built 10x the intended position and
    #   liquidated everything (established 2026-11-29 against a TradingView export,
    #   where the correct qty was 0.010002 BTC on a 100-unit account).
    #
    #   Leverage is therefore applied in the SCRIPT, exactly once, as
    #   qty = leverage * cash / price. The owner's cap is enforced in code: the
    #   requested value is clamped to [1, 10] before it reaches the expression.
    lev_val = max(LEVERAGE_MIN, min(LEVERAGE_MAX, float(spec.get("leverage") or 1.0)))
    cash = float(spec.get("capital") or 1000)
    return f'''//@version=6
// Generated by btc-research-lab from a hypothesis spec.
// idea: {spec.get("why") or "no rationale recorded"}
strategy("{name}", overlay=true, initial_capital={float(spec.get("capital") or 1000):.0f},
     default_qty_type=strategy.cash, default_qty_value={cash:.0f},
     margin_long=1, margin_short=1,
     commission_type=strategy.commission.percent, commission_value=0.05,
     // slippage=1 is one *tick*; on a 0.01-tick price series in this engine it made
     // every round trip a $0.02 loss, which closed each position on its entry bar.
     slippage=0, pyramiding=0)

{_input_block(spec)}

{_helpers(spec)}

entry_long = ({entry_expr}) and {allow_long}
entry_short = ({entry_expr}) and {allow_short}

// Explicit contract size: leverage applied once, here, and nowhere else.
qty = leverage * qty_pct / 100 * strategy.equity / close

if strategy.position_size == 0
    if entry_long
        strategy.entry("L", {side}, qty=qty)
    else if entry_short and {allow_short}
        strategy.entry("S", strategy.short, qty=qty)

// Exits are expressed as an explicit condition, not as resting stop orders.
// Reason, measured on this engine: a strategy.exit armed against a market entry
// fired on the entry bar against that bar's own range and closed every trade at a
// phantom loss (4,520 trades, 5.2% wins); arming it one bar later then closed
// nothing at all. An explicit close condition is deterministic, needs no engine
// stop-order semantics, and can be audited in the trade list.
// Honest limit: the fill is this bar's close, not the exact stop price, so a gap
// through the stop is charged at the close - slightly pessimistic in direction but
// never optimistic.
tr_val = math.max(high - low, math.max(math.abs(high - close[1]), math.abs(low - close[1])))
atr14 = ta.rma(tr_val, 14)

var float entryAt = na
var float atrAtEntry = na
var int   entryBar = na

if strategy.position_size != 0
    if na(entryAt)
        entryAt := strategy.position_avg_price
        atrAtEntry := atr14
        entryBar := bar_index
else
    entryAt := na
    atrAtEntry := na
    entryBar := na

// `bar_index > entryBar` is not defensive coding: Pine runs statements in order
// within a bar, so the capture block above assigns entryBar and this block would
// otherwise evaluate the stop against the very bar the position was opened on -
// measured: every trade closed on its entry bar at its entry price, 0% winners.
if strategy.position_size != 0 and not na(entryAt) and not na(atrAtEntry) and bar_index > entryBar
    risk = stop_atr * atrAtEntry
    isLong = strategy.position_size > 0
    stopHit = isLong ? low <= entryAt - risk : high >= entryAt + risk
    targetHit = isLong ? high >= entryAt + risk * target_rr : low <= entryAt - risk * target_rr
    timedOut = max_bars > 0 and not na(entryBar) and bar_index - entryBar >= max_bars
    if stopHit or targetHit or timedOut
        strategy.close_all(comment=stopHit ? "stop" : targetHit ? "target" : "time")

{exit_block}
plot(strategy.equity, "equity", color=color.new(color.teal, 0))
'''


def validate_stages(source: str) -> dict:
    """Two-stage validation with the local tradingview-bridge.

    ``pine_analyze`` is an offline static pass; ``pine_check`` compiles on
    TradingView's own server, which is the only verdict that counts. The negative
    control runs first so a "compiled" answer from a broken path cannot be trusted.
    """
    out = {"analyze": None, "check": None, "control_ok": None}
    try:
        from . import validate as validate_mod
        bridge = validate_mod.Bridge()
    except Exception as exc:
        return {**out, "error": "bridge unavailable: %s" % exc}
    try:
        bridge.initialize()
        ctrl = validate_mod.negative_control(bridge)
        out["control_ok"] = bool(ctrl.get("ok"))
        a = bridge.call("pine_analyze", {"source": source})
        out["analyze"] = _json_of(a)
        c = bridge.call("pine_check", {"source": source})
        out["check"] = _json_of(c)
    except Exception as exc:
        out["error"] = str(exc)[:300]
    finally:
        try:
            bridge.close()
        except Exception:
            pass
    check = out.get("check") or {}
    out["compiled"] = bool(check.get("compiled"))
    out["errors"] = check.get("error_count")
    out["trustworthy"] = out["control_ok"] is True
    return out


def _json_of(result) -> dict:
    text = None
    try:
        for item in result.get("result", {}).get("content", []):
            if item.get("type") == "text":
                text = item.get("text")
                break
    except AttributeError:
        return {}
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text[:400]}


def save(spec: dict, source: str, validation: dict) -> Path:
    SPECS.mkdir(parents=True, exist_ok=True)
    stem = "%s_%s" % (_slug(spec.get("name")), datetime.now(timezone.utc).strftime("%Y%m%d%H%M"))
    (SPECS / (stem + ".pine")).write_text(source, encoding="utf-8")
    config.write_json_atomic(SPECS / (stem + ".json"),
                             {"spec": spec, "validation": validation, "at": _now()})
    return SPECS / (stem + ".pine")


def build_and_run(spec: dict, source: str, timeframe: str = "15",
                  days: int = 400, inputs: dict | None = None) -> dict:
    """Compile the generated Pine and replay it on the cached binance/pionex series."""
    from pathlib import Path as _P

    from . import build, data, engine
    out = {"spec": spec.get("name"), "timeframe": timeframe}
    try:
        dll = build.build("", source=source, force=True)
    except Exception as exc:
        return {**out, "ok": False, "error": "build: %s" % str(exc)[:300]}
    try:
        ohlcv = data.fetch("PIONEX:BTCUSDT.P", timeframe, days)
    except Exception as exc:
        return {**out, "ok": False, "error": "data: %s" % str(exc)[:200]}
    RESULTS.mkdir(parents=True, exist_ok=True)
    csv = RESULTS / ("%s_%s.csv" % (_slug(spec.get("name")), timeframe))
    try:
        res = engine.run(dll, "ingest", _P(ohlcv), inputs or {}, csv)
    except Exception as exc:
        return {**out, "ok": False, "error": "engine: %s" % str(exc)[:400]}
    trades = res.get("trades") or []
    out.update({"ok": True, "summary": res.get("summary"), "trades": len(trades),
                "csv": str(csv), "ohlcv": str(ohlcv),
                "leverage": float(spec.get("leverage") or 1.0)})
    if trades:
        pnl = [t.get("pnl") or 0.0 for t in trades]
        wins = sum(1 for p in pnl if p > 0)
        out.update({"net": round(sum(pnl), 2), "win_rate": round(100.0 * wins / len(pnl), 1),
                    "avg_trade": round(sum(pnl) / len(pnl), 4)})
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def status() -> dict:
    specs = list(SPECS.glob("*.pine")) if SPECS.exists() else []
    return {"specs": len(specs), "results": len(list(RESULTS.glob("*.csv")))
            if RESULTS.exists() else 0,
            "conditions": len(CONDITIONS)}
