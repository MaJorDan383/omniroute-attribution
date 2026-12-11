"""User-editable settings, shared by the loop, the watcher and the replay/report.

Kept in ``data/settings.json`` so the desktop chip and the agent read the same
values with no restart: every consumer calls ``get()`` per use, never at import.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import config

PATH = config.DATA / "settings.json"

DEFAULTS = {
    # Sizing. `size_mode="margin"` posts `margin_pct` of equity as margin at `leverage`,
    # so the notional is margin% x leverage x equity regardless of how wide the stop is.
    # The owner's account is 50-80% of equity at 5x-10x (2026-12-09), and those bounds are
    # enforced below so no surface - chip, API or CLI - can offer anything outside them.
    # `size_mode="risk"` is the older lever: it fixes the dollars lost per stop and lets
    # the notional fall out of the stop distance. Kept because every stored row uses it.
    "size_mode": "margin",
    "margin_pct": 80.0,       # % of equity posted as margin (owner band 50-80)
    "max_leverage": 10.0,     # owner band 5-10
    "risk_pct": 1.0,          # only meaningful when size_mode == "risk"
    "autoship": True,         # let the loop switch the live rule when a rule clears the gate
    "watcher_enabled": True,  # evaluate the live rule on each tick
    "tick_units": 4,          # work units per tick
    "tick_budget_s": 210,     # stop optional work past this; the
                              # cron wrapper kills at 280
    "research_model": "",     # "" = follow the main agent model
    "deliver_alerts": True,
    "failover_enabled": True,   # the tick script prints alerts at all
    "youtube_enabled": True,     # mine trading-channel subtitles for leads
    "youtube_interval_h": 6.0,   # at most one digest wave per this many hours
    "youtube_max_queued": 8,     # stop mining leads while this many are unmeasured
    "sources_enabled": True,     # sweep GitHub / TradingView / papers for strategies
    "sources_max_new": 4,        # new candidates queued per sweep
    # How often a full sweep may run. GitHub's unauthenticated search allows 10 requests a
    # minute and a sweep can spend all of them, so a floor matters - but 6h (the old
    # hardcoded value) meant 1 fire in 180 could sweep while the tick fires every 2 minutes.
    # 2h keeps the rate limit safe and still looks for something new on a human timescale.
    "sources_interval_h": 2.0,
    # Copy trading: wallets whose trades could be mirrored. Off by default in the sense
    # that it only runs every 12h, because each scan probes wallets one at a time and is
    # the most expensive optional step in the tick. A finding is a CANDIDATE address that
    # passed the screen on its own fills - never an instruction to trade.
    "copytrade_enabled": True,
    "copytrade_interval_h": 12.0,
    "copytrade_top": 12,          # leaderboard wallets probed per scan
    "copytrade_want": 3,          # stop after this many pass
}

_BOUNDS = {
    "risk_pct": (0.1, 5.0),
    "sources_interval_h": (0.5, 24.0),
    "tick_units": (1, 10),
    # The owner's band, enforced at the store rather than trusted at each surface.
    "margin_pct": (50.0, 80.0),
    "max_leverage": (5.0, 10.0),
}

MODES = ("margin", "risk")


def get() -> dict:
    data = dict(DEFAULTS)
    if PATH.exists():
        try:
            data.update(json.loads(PATH.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            pass
    return data


def update(changes: dict) -> dict:
    data = get()
    for key, value in (changes or {}).items():
        if key not in DEFAULTS:
            continue
        if key in _BOUNDS:
            lo, hi = _BOUNDS[key]
            try:
                value = max(lo, min(hi, float(value)))
            except (TypeError, ValueError):
                continue
        if key == "size_mode":
            value = str(value).strip().lower()
            if value not in MODES:
                continue
        if isinstance(DEFAULTS[key], bool):
            value = bool(value)
        data[key] = value
    data["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    PATH.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data
