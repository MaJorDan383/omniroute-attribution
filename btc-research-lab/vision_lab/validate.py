"""Validate generated Pine with TradingView's real compiler.

Speaks MCP JSON-RPC over stdio to the local tradingview-bridge server:
`pine_analyze` (offline heuristics) then `pine_check` (server-side compile).
A negative control runs first, so a clean verdict is only trusted when the
same path demonstrably reports errors on known-bad input.
"""
from __future__ import annotations

import json
import re

from . import config
from .mcp_client import StdioMCP, text_of

BAD_SNIPPETS = ["//@version=6\nplot(close", "//@version=6\nplot(thisVarDoesNotExist)"]


class Bridge(StdioMCP):
    """MCP client for the local tradingview-bridge (pine tools)."""

    def __init__(self, timeout: float = 90.0):
        super().__init__(config.NODE, [str(config.BRIDGE_SERVER)], timeout=timeout)


def _text(result: dict) -> str:
    return text_of(result)


def _parse_check(text: str) -> dict:
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {"compiled": bool(data.get("compiled")),
                    "error_count": data.get("error_count", len(data.get("errors") or [])),
                    "errors": data.get("errors") or [],
                    "warnings": data.get("warnings") or []}
    except json.JSONDecodeError:
        pass
    compiled = re.search(r'"compiled"\s*:\s*(true|false)', text)
    count = re.search(r'"error_count"\s*:\s*(\d+)', text)
    return {"compiled": compiled.group(1) == "true" if compiled else False,
            "error_count": int(count.group(1)) if count else None,
            "errors": [], "warnings": [], "raw": text[:1200]}


def negative_control(bridge: Bridge) -> dict:
    out = []
    for snippet in BAD_SNIPPETS:
        res = _parse_check(_text(bridge.call("pine_check", {"source": snippet})))
        out.append({"snippet": snippet.splitlines()[-1], "compiled": res["compiled"],
                    "error_count": res["error_count"]})
    ok = all(not r["compiled"] for r in out)
    return {"ok": ok, "results": out}


def validate_source(source: str, with_control: bool = True) -> dict:
    bridge = Bridge()
    try:
        bridge.initialize()
        report: dict = {}
        if with_control:
            report["negative_control"] = negative_control(bridge)
        analyze = bridge.call("pine_analyze", {"source": source})
        check = bridge.call("pine_check", {"source": source})
        txt = _text(check)
        report["check"] = _parse_check(txt)
        report["analyze_raw"] = _text(analyze)[:1500]
        report["ok"] = (report["check"]["compiled"]
                        and report.get("negative_control", {"ok": True})["ok"])
        return report
    finally:
        bridge.close()
