"""Wire the discovery, Pine-generation and reporting organs into the agent's tool surface.

These five tools are the difference between "the plugin has the capability" and "the
agent can use it". Before them, the agent's ten tools could measure a family and edit
code, but could not reach sources.py, genstrategy.py, validate.py or showcase.py at
all - every discovery and Pine feature was unreachable from a run.

Kept in its own module so lab_tools.py stays readable; imported and merged there.
"""
from __future__ import annotations

from pathlib import Path


def _json(payload):
    from tools.registry import tool_result  # noqa: F401 - resolved by lab_tools at call
    return None


HANDLERS_BODY = '''
def discover(args: dict, **_) -> str:
    """Sweep the real sources for strategies and queue what is found."""
    try:
        out = sources.digest(max_new=int(args.get("max_new") or 4),
                             hours=(0 if args.get("force") else None))
        return _json({"ok": True, "queued": out.get("queued") or [],
                      "skipped": out.get("skipped") or [],
                      "unavailable": out.get("unavailable") or {},
                      "throttled": out.get("throttled"),
                      "status": sources.status()})
    except Exception as exc:
        return tool_error("discover failed: %s" % exc)


def make_pine(args: dict, **_) -> str:
    """Generate a Pine strategy from a spec, validate it, then build and backtest it."""
    try:
        spec = {k: v for k, v in (args or {}).items() if k != "run"}
        if not spec.get("entry"):
            return tool_error("spec needs 'entry': a list of condition names; "
                              "call btc_condition_list for the vocabulary")
        source = genstrategy.pine_source(spec)
        validation = genstrategy.validate_stages(source)
        if not validation.get("trustworthy"):
            return tool_error("the compiler path failed its negative control, so a "
                              "'compiled' verdict cannot be trusted; check the bridge")
        if not validation.get("compiled"):
            errs = (validation.get("check") or {}).get("errors") or []
            return _json({"ok": False, "compiled": False,
                          "errors": [e.get("message") for e in errs[:5]],
                          "source": source})
        path = genstrategy.save(spec, source, validation)
        payload = {"ok": True, "compiled": True, "source": source, "saved": str(path)}
        if args.get("run", True):
            payload["backtest"] = genstrategy.build_and_run(
                spec, source, timeframe=str(spec.get("timeframe") or "15"))
        return _json(payload)
    except Exception as exc:
        return tool_error("make_pine failed: %s" % exc)


def condition_list(args: dict, **_) -> str:
    """The condition vocabulary a spec can name."""
    return _json({"conditions": sorted(genstrategy.CONDITIONS),
                  "leverage_cap": genstrategy.LEVERAGE_MAX,
                  "spec_fields": ["name", "why", "entry", "exit", "direction",
                                  "leverage", "stop_atr", "target_rr", "max_bars",
                                  "timeframe", "capital"]})


def ingests_pine(args: dict, **_) -> str:
    """Accept a Pine script (found, pasted or generated) for measurement."""
    try:
        res = pine_ingest.ingest(args.get("source") or "",
                                 label=args.get("label") or "pasted",
                                 url=args.get("url") or "")
        return _json(res)
    except Exception as exc:
        return tool_error("pine ingest failed: %s" % exc)


def report(args: dict, **_) -> str:
    """Write the research report, plus a TradingView-shaped report for the best rule."""
    try:
        whole = showcase.board(research.load(), sources.status())
        path = config.RUNS / "board.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(whole, encoding="utf-8")
        out = {"ok": True, "board": str(path)}
        rows = sorted([r for r in research.load() if (r.get("scalp") or {}).get("metrics")],
                      key=lambda r: -(((r["scalp"]["metrics"]).get("net_per_trade_usd")
                                       or -99)))
        if rows:
            best = config.RUNS / "best.html"
            best.write_text(showcase.render(rows[0]), encoding="utf-8")
            out["closest"] = str(best)
            out["closest_summary"] = (rows[0].get("scalp") or {}).get("metrics")
        return _json(out)
    except Exception as exc:
        return tool_error("report failed: %s" % exc)
'''

SCHEMAS_BODY = '''
    "btc_discover": _schema(
        "btc_discover",
        "Walk the real sources for new strategy ideas: GitHub repo search, the TradingView "
        "script library, arXiv, and the three YouTube channels. Queues what it finds as "
        "work orders. A source that refuses is reported with its reason, never as empty.",
        {"max_new": {"type": "integer", "minimum": 1, "maximum": 12},
         "force": {"type": "boolean", "description": "Ignore the 6h sweep interval."}}),
    "btc_make_pine": _schema(
        "btc_make_pine",
        "Write a complete Pine strategy from a spec, validate it with TradingView's real "
        "compiler (two stages plus a negative control), then compile it with PineForge and "
        "backtest it on the cached binance/pionex bars. Leverage is capped at 10x in code. "
        "Returns the Pine source, the compiler verdict and the backtest numbers.",
        {"name": {"type": "string"},
         "why": {"type": "string", "description": "One sentence on the hypothesis."},
         "entry": {"type": "array", "items": {"type": "string"},
                   "description": "Condition names, ANDed. See btc_condition_list."},
         "exit": {"type": "array", "items": {"type": "string"}},
         "direction": {"type": "string", "enum": ["long", "short", "both"]},
         "leverage": {"type": "number", "minimum": 1, "maximum": 10},
         "stop_atr": {"type": "number", "description": "Stop distance in ATR multiples."},
         "target_rr": {"type": "number", "description": "Target as a multiple of risk."},
         "max_bars": {"type": "integer"},
         "timeframe": {"type": "string", "enum": ["1", "5", "15", "30", "60", "240"]},
         "run": {"type": "boolean", "description": "Backtest it (default true)."}}),
    "btc_condition_list": _schema(
        "btc_condition_list",
        "The condition vocabulary btc_make_pine accepts, the leverage cap, and the spec "
        "fields. Read this before proposing a spec."),
    "btc_ingest_pine": _schema(
        "btc_ingest_pine",
        "Accept a Pine script found in the wild (a repo, a video, or your own writing) for "
        "measurement. Compiles it first and refuses anything that does not build.",
        {"source": {"type": "string"}, "label": {"type": "string"},
         "url": {"type": "string"}}),
    "btc_report": _schema(
        "btc_report",
        "Write the research report to HTML: the source landscape, the closest-to-working "
        "rules, and a TradingView-shaped report for the best one. Returns file paths."),
'''

HANDLER_MAP = '''
    "btc_discover": discover,
    "btc_make_pine": make_pine,
    "btc_condition_list": condition_list,
    "btc_ingest_pine": ingests_pine,
    "btc_report": report,
'''


def apply_to(lab_tools_path: Path) -> dict:
    """Merge the five tools into lab_tools.py. Idempotent."""
    text = lab_tools_path.read_text(encoding="utf-8")
    already = "btc_make_pine" in text
    if not already:
        text = text.replace(
            "from vision_lab import (areas, config, doctrine, families, loop, research,\n"
            "                        review, selfdev as selfdev_mod, watch)  # noqa: E402",
            "from vision_lab import (areas, config, doctrine, families, genstrategy, loop,\n"
            "                        pine_ingest, research, review,\n"
            "                        selfdev as selfdev_mod, showcase, sources, watch)  "
            "# noqa: E402")
        text = text.replace("SCHEMAS = {", HANDLERS_BODY + "\n\nSCHEMAS = {", 1)
        text = text.replace('\nHANDLERS = {', SCHEMAS_BODY + "}\n\nHANDLERS = {", 1)
        text = text.replace("    \"btc_doctrine\": doctrine_tool,\n}",
                            "    \"btc_doctrine\": doctrine_tool," + HANDLER_MAP + "}")
        lab_tools_path.write_text(text, encoding="utf-8", newline="")
    return {"applied": not already,
            "tools": text.count('"btc_make_pine"') + text.count('"btc_discover"')}
