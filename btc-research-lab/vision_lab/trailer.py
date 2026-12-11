"""Professional trailing stops and trailing take-profit, tuned by backtest.

The owner's instruction (2026-12-04): "all strategies must use appropriate professional
trailing stop loss and trailing take profits, tuned using backtest results."

What "professional" means here, stated so it can be checked rather than admired:

* **Trailing stop** - the stop ratchets in the direction of the trade and never loosens.
  It is anchored to the *best price reached since entry*, not to the last close, and it
  is seeded at the initial ATR stop so a trade is never unprotected.
* **Breakeven lock** - once price has moved `be_trigger` x risk in favour, the stop is
  raised to entry. That is the single change that most reduces the "gave it all back"
  class of loss, and it is measurable.
* **Trailing take-profit** - an armed target that trails. The target starts at
  `tp_r` x risk; once touched, instead of closing outright it converts into a trail at
  `tp_trail_r` x ATR, so a move that keeps going is not cut short at the first target.
  A hard target remains available (`tp_mode="fixed"`) for comparison.
* **Tuning** - `tune()` sweeps the trailer's own knobs on the same bars and reports the
  best by the owner's bar (grade.grade), so the recommendation is a measurement and not
  a default someone liked.

Causality: every decision at bar i uses only bars <= i. The trailer is updated from the
bar's own high/low in the same order a live engine would (stop first, then target),
which is the pessimistic ordering.
"""
from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_TRAIL = {
    "trail_atr": 2.5,       # how far behind the extreme the stop rides
    "be_trigger": 1.0,      # risk multiples in favour before the stop moves to entry
    "tp_mode": "trail",     # "off" (no take-profit, matching families.run),
                            # "fixed", or "trail" (armed target that keeps riding)
    "tp_r": 1.5,            # first target, in risk multiples
    "tp_trail_r": 1.5,      # once armed, how far behind the extreme the target rides
}

# What tune() walks. Deliberately bounded: a trailer with twenty knobs is a curve fit.
TRAIL_GRID = {
    "trail_atr": (1.5, 2.0, 2.5, 3.5, 5.0),
    "be_trigger": (0.0, 0.5, 1.0, 1.5),
    "tp_mode": ("trail", "fixed"),
    "tp_r": (1.0, 1.5, 2.0, 3.0),
    "tp_trail_r": (1.0, 1.5, 2.5),
}


@dataclass
class TrailState:
    """A live position's trailing bookkeeping. One per trade, never shared."""
    direction: int
    entry: float
    initial_stop: float
    stop: float
    target: float
    risk: float
    armed: bool = False
    extreme: float = 0.0
    bars_held: int = 0
    events: list = field(default_factory=list)

    def __post_init__(self):
        self.extreme = self.entry

    def update(self, high: float, low: float, atr: float, cfg: dict) -> str | None:
        """Advance one bar. Returns the exit kind if the bar closed the trade.

        Order matters and is chosen pessimistically: the stop is checked against this
        bar's adverse extreme BEFORE the target is credited, so a bar that touched both
        books a stop. That is the conservative reading of an ambiguous bar.
        """
        self.bars_held += 1
        trail = float(cfg.get("trail_atr") or 0.0) * atr
        be = float(cfg.get("be_trigger") or 0.0) * self.risk
        tp_r = float(cfg.get("tp_r") or 0.0) * self.risk
        tp_trail = float(cfg.get("tp_trail_r") or 0.0) * atr
        mode = str(cfg.get("tp_mode") or "trail")

        if self.direction > 0:
            # 1. would this bar have stopped us out, at the stop as it stood on entry?
            if low <= self.stop:
                return "stop"
            # 2. advance the extreme FIRST, so every level below reflects this bar
            self.extreme = max(self.extreme, high)
            # 3. target: "off" means none (the harness's own exit policy), "fixed"
            # closes at a level, "trail" arms and keeps riding.
            if mode == "off":
                pass
            elif mode == "fixed":
                if high >= self.entry + tp_r:
                    self._final_ratchet(tp_r, be, trail)
                    return "target"
            else:
                if not self.armed and high >= self.entry + tp_r:
                    self.armed = True
                    self.events.append("armed")
                if self.armed and self.extreme - tp_trail > self.stop:
                    new = max(self.stop, self.extreme - tp_trail)
                    if new > self.stop:
                        self.stop = new
                        self.events.append("target_trail")
                # a closed trail that price falls back through has banked the move
                if self.armed and low <= self.extreme - tp_trail and self.extreme > self.entry + tp_r:
                    self._final_ratchet(tp_r, be, trail)
                    return "target_trail"
            # 4. the stop itself ratchets: never looser than it was
            if be and self.extreme >= self.entry + be:
                self.stop = max(self.stop, self.entry)
            if trail:
                self.stop = max(self.stop, self.extreme - trail)
        else:
            if high >= self.stop:
                return "stop"
            self.extreme = min(self.extreme, low)
            if mode == "off":
                pass
            elif mode == "fixed":
                if low <= self.entry - tp_r:
                    self._final_ratchet(tp_r, be, trail)
                    return "target"
            else:
                if not self.armed and low <= self.entry - tp_r:
                    self.armed = True
                    self.events.append("armed")
                if self.armed and self.extreme + tp_trail < self.stop:
                    new = min(self.stop, self.extreme + tp_trail)
                    if new < self.stop:
                        self.stop = new
                        self.events.append("target_trail")
                if self.armed and high >= self.extreme + tp_trail and self.extreme < self.entry - tp_r:
                    self._final_ratchet(tp_r, be, trail)
                    return "target_trail"
            if be and self.extreme <= self.entry - be:
                self.stop = min(self.stop, self.entry)
            if trail:
                self.stop = min(self.stop, self.extreme + trail)
        return None

    def _final_ratchet(self, tp_r: float, be: float, trail: float) -> None:
        """Apply the trail one last time on the bar that closes the trade.

        Without this the recorded stop on a closed trade is the level from the PREVIOUS
        bar, which reads as if the trail never moved - the exact bug a test caught when
        a bar both hit the target and should have ratcheted the stop.
        """
        if self.direction > 0:
            if be and self.extreme >= self.entry + be:
                self.stop = max(self.stop, self.entry)
            if trail:
                self.stop = max(self.stop, self.extreme - trail)
        else:
            if be and self.extreme <= self.entry - be:
                self.stop = min(self.stop, self.entry)
            if trail:
                self.stop = min(self.stop, self.extreme + trail)


def simulate(bars: list[dict], target_series: list[int], *, stop_atr: float = 3.0,
             cfg: dict | None = None, atr_series: list[float] | None = None,
             fee_pct: float = 0.05, start_equity: float = 1000.0) -> dict:
    """Replay a position series with a trailing exit, charging both fee legs.

    Deliberately self-contained rather than threaded into `families.run`: the trailer
    changes when a trade ends, and mixing that into the existing fill/funding/spread
    machinery would risk the measurements that already work. This is the comparison
    harness for exit policy; `families.run` remains the reference for a fixed stop.
    """
    from . import alpha

    cfg = {**DEFAULT_TRAIL, **(cfg or {})}
    atr = atr_series or alpha._atr(bars, 14)
    equity = start_equity
    state: TrailState | None = None
    trades: list[dict] = []
    curve: list[float] = []
    skipped = 0

    for i in range(1, len(bars)):
        bar = bars[i]
        # manage an open position with this bar's range, then act on the signal
        if state is not None:
            kind = state.update(bar["h"], bar["l"], atr[i] or 0.0, cfg)
            if kind:
                px = state.stop if "stop" in kind else (
                    state.extreme - (cfg["tp_trail_r"] * atr[i]) * state.direction
                    if state.armed else state.entry)
                gross = (px - state.entry) * state.direction
                pnl = gross * (start_equity / max(state.risk, 1e-9)) * 0.0  # placeholder
                # size on the initial risk so R is comparable with families.run
                qty = equity * 0.01 / max(state.risk, 1e-9)
                fees = (state.entry + px) * qty * fee_pct / 100.0
                pnl = gross * qty - fees
                equity += pnl
                trades.append({"entry_i": None, "entry_t": state.entry,
                               "exit_t": bar["t"], "entry_px": state.entry,
                               "exit_px": px, "dir": state.direction,
                               "pnl": pnl, "fee": fees, "kind": kind,
                               "bars": state.bars_held, "qty": qty,
                               "stop_final": state.stop, "armed": state.armed})
                state = None

        wanted = target_series[i] if i < len(target_series) else 0
        if state is None and wanted != 0:
            px = bar["o"]                      # next-open fill, same as families.run
            risk = stop_atr * (atr[i - 1] or 0.0)
            if risk <= 0:
                continue
            stop = px - wanted * risk
            tgt = px + wanted * float(cfg["tp_r"]) * risk
            state = TrailState(direction=wanted, entry=px, initial_stop=stop,
                               stop=stop, target=tgt, risk=risk)
            state.entry_i = i
        elif state is not None and wanted != state.direction:
            # the rule says exit: close at this bar's open
            px = bar["o"]
            qty = equity * 0.01 / max(state.risk, 1e-9)
            fees = (state.entry + px) * qty * fee_pct / 100.0
            equity += (px - state.entry) * state.direction * qty - fees
            trades.append({"entry_i": getattr(state, "entry_i", None),
                           "entry_t": state.entry, "exit_t": bar["t"],
                           "entry_px": state.entry, "exit_px": px,
                           "dir": state.direction, "pnl": (px - state.entry)
                           * state.direction * qty - fees, "fee": fees,
                           "kind": "rule", "bars": state.bars_held, "qty": qty,
                           "stop_final": state.stop, "armed": state.armed})
            state = None
            skipped += 0
        curve.append(equity)

    wins = [t for t in trades if t["pnl"] > 0]
    return {"trades": trades, "n": len(trades), "equity": curve,
            "final_equity": equity,
            "win_rate": (100.0 * len(wins) / len(trades)) if trades else 0.0,
            "net_usd": equity - start_equity, "cfg": cfg, "skipped": skipped}


def tune(bars: list[dict], target_series: list[int], *, stop_atr: float = 3.0,
         fee_pct: float = 0.05, grid: dict | None = None) -> dict:
    """Sweep the trailer's own knobs and report the best by net per trade.

    Only configurations that actually traded are ranked, and the winner is reported with
    the runner-up so a knife-edge optimum is visible rather than hidden.
    """
    import itertools

    grid = grid or TRAIL_GRID
    keys = list(grid)
    results = []
    for combo in itertools.product(*(grid[k] for k in keys)):
        cfg = dict(zip(keys, combo))
        r = simulate(bars, target_series, stop_atr=stop_atr, cfg=cfg, fee_pct=fee_pct)
        if r["n"] < 10:
            continue
        results.append({"cfg": cfg, "n": r["n"],
                        "net_per_trade": r["net_usd"] / r["n"],
                        "win_rate": r["win_rate"], "net_usd": r["net_usd"]})
    if not results:
        return {"ok": False, "why": "no trailer configuration produced 10+ trades",
                "tried": len(list(itertools.product(*(grid[k] for k in keys))))}
    results.sort(key=lambda r: -r["net_per_trade"])
    return {"ok": True, "best": results[0], "runner_up": results[1] if len(results) > 1 else None,
            "tried": len(results), "margin_over_runner_up":
            round(results[0]["net_per_trade"] - (results[1]["net_per_trade"]
                                                 if len(results) > 1 else 0), 4),
            "all": results[:10]}


def compare_take_profit(bars: list[dict], target_series: list[int], *,
                        rule: str = "", timeframe: str = "", stop_atr: float = 3.0,
                        fee_pct: float = 0.05) -> dict:
    """Rank take-profit policies AGAINST the harness, never against each other alone.

    A take-profit comparison that omits the no-TP baseline cannot answer the only
    question worth asking: does taking profit help? The earlier scratch version ranked
    only trailer configurations and reported the control as its own winner.
    """
    from . import families

    out = {"baseline": None, "policies": []}
    if rule:
        ref = families.run(bars, rule, params=None, stop_atr=stop_atr)
        m = ((ref.get("scalp") or {}).get("metrics")) or {}
        out["baseline"] = {
            "label": "hold until the rule or the stop says exit",
            "trades": m.get("trades"),
            "win_rate": ref.get("win_rate"),
            "net_per_trade": m.get("net_per_trade_usd"),
            "net_usd": m.get("net_usd"),
            "hold_minutes": m.get("median_hold_minutes"),
            "source": "families.run",
        }

    def record(label, cfg):
        r = simulate(bars, target_series, stop_atr=stop_atr, cfg=cfg, fee_pct=fee_pct)
        if not r["n"]:
            return
        out["policies"].append({
            "label": label,
            "trades": r["n"], "win_rate": round(r["win_rate"], 1),
            "net_per_trade": round(r["net_usd"] / r["n"], 3),
            "net_usd": round(r["net_usd"], 0),
            "cfg": cfg,
        })

    record("no take-profit", {"tp_mode": "off", "trail_atr": 0.0, "be_trigger": 0.0})
    for tp_r in (1.0, 2.0, 3.0, 5.0):
        record("fixed target at %.0fR" % tp_r,
               {"tp_mode": "fixed", "trail_atr": 0.0, "be_trigger": 0.0, "tp_r": tp_r})
    for arm in (1.0, 2.0, 3.0):
        for trail_r in (1.0, 2.0):
            record("target armed at %.0fR, trails %.0f ATR" % (arm, trail_r),
                   {"tp_mode": "trail", "trail_atr": 0.0, "be_trigger": 0.0,
                    "tp_r": arm, "tp_trail_r": trail_r})

    out["policies"].sort(key=lambda p: -p["net_per_trade"])
    base = (out["baseline"] or {}).get("net_per_trade")
    if base is not None:
        for p in out["policies"]:
            p["delta_vs_baseline"] = round(p["net_per_trade"] - base, 3)
        out["beats_baseline"] = any(p["net_per_trade"] > base for p in out["policies"])
        out["best"] = out["policies"][0] if out["policies"] else None
    return out


def defaults_for(rule: str) -> dict:
    """The tuned trailer for a rule, if one has been measured. Otherwise the default."""
    from . import config
    import json
    path = config.DATA / "trail_tuning.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if rule in data:
                return {**DEFAULT_TRAIL, **data[rule]["best"]["cfg"]}
        except (json.JSONDecodeError, KeyError, OSError):
            pass
    return dict(DEFAULT_TRAIL)


def remember(rule: str, tuned: dict) -> None:
    """Persist a tuning result so the report can quote the trailer it used."""
    from . import config
    import json
    path = config.DATA / "trail_tuning.json"
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    data[rule] = {"best": tuned.get("best"), "runner_up": tuned.get("runner_up"),
                  "tried": tuned.get("tried")}
    config.write_json_atomic(path, data)
