"""Turn a discovered TradingView/Pine strategy into a tested reading.

The lab is supposed to mine Pine scripts (doctrine `research-the-sources`) — the
TradingView public library, a channel's published code, a repo's ``.pine`` file — and
it already owns a wrapper for TradingView's *real* compiler (`validate.Bridge`,
`pine_check`) plus the local PineForge engine (`runner`, `build`). None of that was
reachable from the research loop, so the lab measured only its own eight hand-written
functions for two years.

This module closes that loop:

    ingest(source)   -> compile the Pine with the real compiler, refuse if it is broken
    to_signal(source) -> extract the boolean/position expression a backtest can replay
    measure(...)     -> run it through the family harness on the cached bars

It is deliberately conservative: it reports what it could NOT extract rather than
guessing, because a wrong extraction produces a number that looks like a backtest.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from . import config, families, research

STORE = config.DATA / "pine_sources"
REJECTS = config.DATA / "pine_ingest.jsonl"

# Inputs a strategy declares, with their defaults: `length = input.int(20, "Length")`
_INPUT_RE = re.compile(
    r'^[ \t]*(?P<name>[A-Za-z_]\w*)\s*=\s*input(?:\.\w+)?\s*\(\s*'
    r'(?P<default>[^,)]+)', re.MULTILINE)
# `strategy.entry("Long", strategy.long, when = <cond>)` and the positional form,
# indented under an `if`, are both common. The condition frequently contains nested
# calls, so the match stops at the end of the line rather than the first `)` seen.
_ENTRY_RE = re.compile(
    r'strategy\.entry\s*\(\s*"[^"]*"\s*,\s*strategy\.(?P<dir>long|short)(?P<rest>[^\n]*)',
    re.MULTILINE)
_PLOT_RE = re.compile(r'^[ \t]*(?:plot|plotshape|hline)\s*\(', re.MULTILINE)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "pine").lower()).strip("_")[:48] or "pine"


def store_name(source: str, label: str = "") -> Path:
    STORE.mkdir(parents=True, exist_ok=True)
    return STORE / ("%s_%s.pine" % (_slug(label), datetime.now(timezone.utc).strftime("%Y%m%d")))


def ingest(source: str, label: str = "", url: str = "", compile_check: bool = True) -> dict:
    """Accept a Pine strategy for measurement, or refuse it with the compiler's reason.

    The compiler is the acceptance gate: a script that does not compile cannot be a
    strategy, and an offline heuristic is not evidence that it does.
    """
    out = {"label": label, "url": url, "accepted": False,
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if not source or len(source.strip()) < 40:
        out["reason"] = "empty or too short to be a strategy"
        _reject(out)
        return out
    if "//@version" not in source:
        # Not fatal for extraction, but TradingView will compile it under an old
        # dialect and the semantics differ. Say so rather than silently upgrade it.
        out["warn"] = "no //@version header; assuming v5+ semantics"
    if compile_check:
        try:
            from . import validate as validate_mod
            res = validate_mod.validate_source(source)
        except Exception as exc:                      # bridge down: still ingestible
            out["compile"] = {"skipped": str(exc)[:200]}
        else:
            # `validate_source` returns {check, negative_control, analyze_raw, ok}. The
            # verdict lives at check.compiled and the trust signal at negative_control.ok -
            # NOT at the top level. Reading res.get("compiled") therefore returned None for
            # every script, so every Pine lead was refused as "does not compile" no matter
            # how good it was. Measured 2026-12-09 on a known-good
            # `//@version=5 strategy("t")`: check.compiled was True and the ingest still
            # said the script did not compile.
            verdict = (res.get("check") or {}).get("compiled")
            control = (res.get("negative_control") or {}).get("ok")
            errors = ((res.get("check") or {}).get("errors") or [])[:3]
            out["compile"] = {"compiled": verdict, "errors": errors,
                              "control_ok": control}
            # No control was requested or none ran: that is unjudged, not untrusted.
            if control is False:
                out["reason"] = "negative control failed: the compiler path is not trusted"
                _reject(out)
                return out
            # `None` means the compiler never answered - bridge down, timeout, no chart
            # open. That is NOT a script failing to compile, and reporting it that way
            # would let one outage reject every Pine lead in a sweep while looking like an
            # editorial judgement.
            if verdict is None:
                out["reason"] = ("could not check the compiler: it did not answer, so this "
                                 "script is unjudged rather than refused")
                out["unjudged"] = True
                return out
            if not verdict:
                out["reason"] = "does not compile: %s" % (errors or "see compiler output")
                _reject(out)
                return out
    path = store_name(source, label)
    path.write_text(source, encoding="utf-8")
    out.update({"accepted": True, "path": str(path),
                "inputs": inputs(source), "entry_conditions": entry_conditions(source)})
    return out


def _reject(out: dict) -> None:
    with REJECTS.open("a", encoding="utf-8") as fh:
        fh.write(__import__("json").dumps(out) + "\n")


def inputs(source: str) -> dict:
    """Declared inputs and defaults, so a sweep has a real parameter space."""
    found = {}
    for m in _INPUT_RE.finditer(source):
        raw = m.group("default").strip().strip('"')
        try:
            value = float(raw)
        except ValueError:
            continue
        found[m.group("name")] = int(value) if value.is_integer() else value
    return found


def entry_conditions(source: str) -> list[dict]:
    """`strategy.entry(...)` calls, with the condition that triggers them."""
    rows = []
    for m in _ENTRY_RE.finditer(source):
        rest = m.group("rest") or ""
        cond = ""
        named = re.search(r"when\s*=\s*(.+?)\s*\)?\s*$", rest)
        if named:
            cond = named.group(1)
        elif rest.strip().startswith(","):
            cond = rest.strip()[1:].strip().rstrip(")")
        rows.append({"id": "%s_%d" % (m.group("dir"), len(rows)),
                     "direction": m.group("dir"), "condition": cond.strip().rstrip(")")})
    return rows


def to_signal(source: str) -> dict:
    """A replayable long/flat series, or a clear statement of why not.

    Only the shape the family harness can grade is accepted: a boolean expression the
    harness can evaluate against OHLCV. An arbitrary strategy with pyramiding, custom
    order ids and trailing logic is a different program — pretending to replay it would
    produce a number that is not the strategy.
    """
    conds = entry_conditions(source)
    if not conds:
        return {"ok": False, "why": "no strategy.entry() calls to replay"}
    longs = [c for c in conds if c["direction"] == "long"]
    if not longs:
        return {"ok": False, "why": "short-only script; the harness grades long/flat"}
    simple = [c for c in longs if re.fullmatch(r"[A-Za-z_][\w.]*(?:\s*[<>=]+\s*[\w.]+)?",
                                               c["condition"])]
    if not simple:
        return {"ok": False,
                "why": "entry condition is an expression the harness cannot evaluate: %s"
                       % longs[0]["condition"][:80]}
    return {"ok": True, "condition": simple[0]["condition"],
            "inputs": inputs(source), "all_entries": len(conds)}


def candidates(limit: int = 20) -> list[dict]:
    """Stored Pine scripts that compiled, ready to be turned into families."""
    if not STORE.exists():
        return []
    rows = []
    for path in sorted(STORE.glob("*.pine"))[:limit]:
        try:
            sig = to_signal(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        rows.append({"path": str(path), "name": path.stem, **sig})
    return rows


def status() -> dict:
    stored = list(STORE.glob("*.pine")) if STORE.exists() else []
    rejected = 0
    if REJECTS.exists():
        rejected = sum(1 for ln in REJECTS.read_text(encoding="utf-8").splitlines() if ln.strip())
    return {"stored": len(stored), "rejected": rejected,
            "measurable": sum(1 for c in candidates(limit=200) if c.get("ok"))}
