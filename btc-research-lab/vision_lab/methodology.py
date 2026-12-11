"""The research method that improves itself.

A research loop that only varies strategy parameters will search the same shape forever.
This module holds the layer above that: a record of which *sources* and *research
methods* actually produced measurements that held up, so the loop can spend its budget
where it has historically paid, and abandon methods that never convert.

Two things are tracked, and they are different:

  * a SOURCE (Quantpedia, GitHub, TradingView scripts, YouTube, papers) - where leads
    come from. A source that yields 40 leads and zero survivors is a bad source, no
    matter how interesting the leads looked.
  * a METHOD (parameter sweep, transfer from another market, cross-market replication,
    regime split) - how a rule is obtained and judged.

The score is deliberately brutal: **yield is survivors per lead, not leads found.** A
source is credited only when a lead it produced passed walk-forward. Everything else is
recorded as spend with no return, which is the honest accounting and the thing that stops
the loop from chasing volume.

Assumptions are also first-class. When the loop decides "trend rules work better at 4h",
that is a belief; it is stored with the evidence that produced it and the confidence it
carries, so a later run can overturn it instead of inheriting it silently.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from . import config

STATE = config.DATA / "method_state.json"
LOG = config.DATA / "method_log.jsonl"

# A method is judged on a rolling window so a method that worked once and stopped cannot
# coast on an old hit.
WINDOW_DAYS = 45
MIN_LEADS_TO_JUDGE = 5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"sources": {}, "methods": {}, "assumptions": {}, "updated": None}


def _save(state: dict) -> None:
    state["updated"] = _now()
    config.write_json_atomic(STATE, state)


def record(source: str, method: str, *, leads: int = 0, tested: int = 0,
           survivors: int = 0, note: str = "", cost_seconds: float = 0.0) -> dict:
    """Log one unit of research effort and what it returned.

    Called once per batch, not per strategy: the question is whether a *way of finding
    strategies* pays, and that is only answerable in aggregate.
    """
    entry = {"ts": _now(), "source": source, "method": method, "leads": int(leads),
             "tested": int(tested), "survivors": int(survivors),
             "cost_seconds": round(float(cost_seconds), 1), "note": note}
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")

    state = _load()
    for kind, key in (("sources", source), ("methods", method)):
        if not key:
            continue
        bucket = state[kind].setdefault(key, {
            "leads": 0, "tested": 0, "survivors": 0, "batches": 0,
            "cost_seconds": 0.0, "last": None, "history": []})
        bucket["leads"] += int(leads)
        bucket["tested"] += int(tested)
        bucket["survivors"] += int(survivors)
        bucket["batches"] += 1
        bucket["cost_seconds"] = round(bucket["cost_seconds"] + float(cost_seconds), 1)
        bucket["last"] = entry["ts"]
        bucket["history"].append({"ts": entry["ts"], "leads": int(leads),
                                  "survivors": int(survivors)})
        bucket["history"] = bucket["history"][-50:]
    _save(state)
    return entry


def yield_of(bucket: dict) -> float | None:
    """Survivors per TESTED lead. None until enough have actually been run.

    Dividing by leads would score a source 0.0 for leads the loop never got around to
    testing, which blames the source for our own backlog. Only a lead that was measured
    counts as evidence about the source.
    """
    if (bucket.get("tested") or 0) < MIN_LEADS_TO_JUDGE:
        return None
    return (bucket.get("survivors") or 0) / float(bucket["tested"])


def untested_of(bucket: dict) -> int:
    """Leads found but never measured - the loop's own debt, not the source's fault."""
    return max(0, (bucket.get("leads") or 0) - (bucket.get("tested") or 0))


def ranking(kind: str = "sources") -> list[dict]:
    """Sources or methods ordered by measured yield, unjudgeable ones last."""
    state = _load()
    rows = []
    for key, b in (state.get(kind) or {}).items():
        y = yield_of(b)
        rows.append({"name": key, "leads": b.get("leads", 0),
                     "tested": b.get("tested", 0),
                     "survivors": b.get("survivors", 0), "batches": b.get("batches", 0),
                     "yield": y, "judged": y is not None,
                     "backlog": untested_of(b),
                     "hours_spent": round((b.get("cost_seconds") or 0) / 3600, 2),
                     "last": b.get("last")})
    rows.sort(key=lambda r: (r["yield"] is None, -(r["yield"] or 0)))
    return rows


def recommend(kind: str = "sources", limit: int = 3) -> dict:
    """Where the next unit of budget should go, and what to stop doing.

    Returns both sides: the sources worth more effort, and the ones that have produced
    leads but no survivors. A research plan that only adds cannot simplify.
    """
    rows = ranking(kind)
    judged = [r for r in rows if r["judged"]]
    good = [r for r in judged if (r["yield"] or 0) > 0][:limit]
    # only a source whose leads were actually run and all failed is a dead source
    dead = [r for r in judged if not r["yield"] and r["tested"] >= MIN_LEADS_TO_JUDGE]
    # debt first: leads sitting unmeasured are the cheapest progress available
    owed = sorted([r for r in rows if r["backlog"] > 0],
                  key=lambda r: -r["backlog"])
    unproven = [r for r in rows if not r["judged"] and not r["backlog"]]
    return {"pursue": good, "abandon": dead, "owed": owed, "unproven": unproven,
            "note": ("yield is survivors per TESTED lead; untested leads are the "
                     "loop's debt and are counted separately, never against a source")}


# ---------------------------------------------------------------------------
# Assumptions: the loop's beliefs, so they can be overturned rather than inherited
# ---------------------------------------------------------------------------

def assert_belief(claim: str, evidence: str, *, confidence: float = 0.5,
                  samples: int = 0, area: str = "") -> dict:
    """Store a belief with the evidence behind it. Confidence is 0..1, not a boolean."""
    state = _load()
    state["assumptions"][claim] = {
        "claim": claim, "evidence": evidence, "confidence": round(float(confidence), 2),
        "samples": int(samples), "area": area, "stated": _now(),
        "revised": None, "revisions": state["assumptions"].get(claim, {}).get("revisions", []),
    }
    _save(state)
    return state["assumptions"][claim]


def revise(claim: str, new_evidence: str, *, confidence: float, samples: int = 0) -> dict | None:
    """Overturn or strengthen a belief. The old statement is kept in `revisions`."""
    state = _load()
    old = state["assumptions"].get(claim)
    if not old:
        return None
    old.setdefault("revisions", []).append({
        "when": old.get("revised") or old.get("stated"),
        "evidence": old.get("evidence"), "confidence": old.get("confidence"),
        "samples": old.get("samples")})
    old["evidence"] = new_evidence
    old["confidence"] = round(float(confidence), 2)
    old["samples"] = int(samples)
    old["revised"] = _now()
    _save(state)
    return old


def beliefs(min_confidence: float = 0.0) -> list[dict]:
    state = _load()
    rows = [a for a in state.get("assumptions", {}).values()
            if (a.get("confidence") or 0) >= min_confidence]
    rows.sort(key=lambda a: -(a.get("confidence") or 0))
    return rows


def plan(budget_units: int = 3) -> list[dict]:
    """What to do next, derived from measured yield rather than from habit.

    Rules, in order:
      1. an unproven source with few leads gets one cheap batch, so it can be judged
      2. a source that has paid keeps paying until it stops
      3. a source with leads and no survivors is dropped, and the plan says so
      4. if nothing has evidence yet, fall back to the catalogue with the strongest prior
    """
    rec = recommend("sources")
    steps = []
    # 1. pay down the backlog before asking for more leads: an unmeasured lead has
    #    already cost the search and returned nothing yet
    for r in rec["owed"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "action": "test backlog",
                      "why": "%d leads found but never measured" % r["backlog"]})
    for r in rec["pursue"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "why": "yield %.3f over %d tested"
                      % (r["yield"], r["tested"]), "action": "continue"})
    for r in rec["abandon"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "action": "drop",
                      "why": "0 survivors from %d tested leads" % r["tested"]})
    for r in rec["unproven"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "action": "try once",
                      "why": "unjudged (%d leads, %d tested)"
                             % (r["leads"], r["tested"])})
    if not steps:
        steps.append({"source": "quantpedia", "action": "continue",
                      "why": "no measured history yet; the catalogue carries the "
                             "strongest stated prior (cost-adjusted Sharpe >= 0.8)"})
    return steps[:budget_units]


def status() -> dict:
    state = _load()
    return {"sources": len(state.get("sources") or {}),
            "methods": len(state.get("methods") or {}),
            "beliefs": len(state.get("assumptions") or {}),
            "updated": state.get("updated"),
            "ranking": ranking("sources")[:6], "plan": plan()}
