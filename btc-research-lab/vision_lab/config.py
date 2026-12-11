"""Paths, engines and cost constants.

Self-contained: everything resolves inside the plugin directory, and the optional
external engines (PineForge runtime, TradingView chart scraper, Pine compiler
bridge) are located by env var so the trading loop runs without them.
"""
from __future__ import annotations

import os
from pathlib import Path

LAB = Path(__file__).resolve().parent.parent          # .../plugins/btc-research-lab
ENGINE = Path(os.environ.get("VISION_LAB_ENGINE", r"C:\Users\MaJor\pineforge-engine"))
VENV_PY = Path(os.environ.get("VISION_LAB_PY", str(ENGINE / ".venv" / "Scripts" / "python.exe")))
TEMPLATES = LAB / "templates"
DATA = LAB / "data"
BUILDS = LAB / "build"
RUNS = LAB / "runs"
SCOREBOARD = LAB / "scoreboard.jsonl"

# Optional external pieces (only the Pine/vision backtest path needs these)
CHART_MCP = Path(os.environ.get("VISION_LAB_CHART_MCP", r"C:\Users\MaJor\Github\tradingview-chart-mcp"))
CHART_PY = CHART_MCP / ".venv" / "Scripts" / "python.exe"
CHART_MAIN = CHART_MCP / "main.py"
BRIDGE_SERVER = Path(os.environ.get("VISION_LAB_BRIDGE",
                                    r"C:\Users\MaJor\Github\tradingview-mcp-bridge\src\server.js"))
NODE = "node"

TAKER_FEE_PCT = 0.05
INITIAL_CAPITAL = 1000.0
MARGIN_PCT = 1  # Pine margin_long/margin_short: 1 == 1x
PROXY_VENUE = "BINANCE_USDM"

# How often an empty queue may ask for a discovery sweep. Two numbers governed this
# and they disagreed: `monitor` asked every 30 minutes while `sources.digest` refuses
# a sweep more often than every 6 hours, so the gate named discovery as the work order
# 12 times for every sweep that could exist and eleven of those agent wakes were spent
# on an order the sweep itself refused. Measured 2026-12-07: this run opened with
# `throttled 1.7h since the last sweep` and performed no sweep.
#
# `monitor` reads this value. `sources.digest`'s own default must equal it, and a
# regression test pins the two together, so the cadences cannot drift apart again.
DISCOVER_SWEEP_INTERVAL_H = 6.0

for _d in (DATA, BUILDS, RUNS):
    _d.mkdir(parents=True, exist_ok=True)


def write_json_atomic(path, obj) -> None:
    """Write via a temp file in the same directory, then replace.

    The 2-minute tick and the agent both persist state; a half-written
    loop_state.json or backlog would make the next reader (either process) see a
    truncated file. Cheap insurance, one line at the call site.
    """
    import json as _json
    import os as _os
    from pathlib import Path as _Path

    target = _Path(path)
    # A unique temp name: two writers (the tick and the agent) must never share one, or
    # each can delete the other's pending rename.
    import threading
    tmp = target.with_name("%s.%d.%d.%d.tmp" % (
        target.name, _os.getpid(), threading.get_ident(), id(obj)))
    payload = _json.dumps(obj, indent=1)
    tmp.write_text(payload, encoding="utf-8")
    for attempt in range(6):
        try:
            _os.replace(tmp, target)
            return
        except (PermissionError, FileNotFoundError):
            # PermissionError: Windows has a handle open on one side of the rename.
            # FileNotFoundError: another writer already consumed this temp name.
            if not tmp.exists():
                break
            import random
            import time as _t
            _t.sleep(0.05 + random.random() * 0.15 * (attempt + 1))
    # The rename never won. Write in place rather than kill the caller: state that is
    # momentarily unreadable by a concurrent reader is recoverable; a crashed tick that
    # threw away its measurements is not.
    try:
        target.write_text(payload, encoding="utf-8")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
