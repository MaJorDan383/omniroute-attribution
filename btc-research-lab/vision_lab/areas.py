"""Work areas: isolation per area of work, and a fair rotation over them.

One change touches one area. That is enforced, not suggested: `selfdev.verify(area=...)`
compares the diff against the area's declared file set and refuses a change that
strays into another area's code. Overlap is declared explicitly (the cost model and
the rule families both live in `families.py` because fills and rules share the
simulator), so isolation is a property of the *change*, not of file ownership.

Each area also carries a cadence and a budget, which is how the automation stays
cheap: the loop spends its ticks on cheap measurement in the areas that need it,
and the expensive agent work goes to one area per wake-up.
"""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import config

STATE = config.DATA / "areas_state.json"

# Always allowed alongside any area: tests and documentation describe the change.
ALWAYS = ("tests_regress.py", "skills/**", "README.md", "CHANGELOG.md", "plugin.yaml")

# How a work order's own text can declare that its work already landed. Only the
# opening words of `why` are read (see `self_declared_done`), and each must be
# followed by a non-letter so "DONE" cannot match inside a longer word.
DONE_MARKERS = ("TESTED AND REJECTED", "TESTED AND REFUTED", "FIXED", "DONE",
                "CLOSED", "COMPLETED", "FINISHED", "ABANDONED", "REJECTED",
                "SUPERSEDED", "NO LONGER RELEVANT", "ALREADY DONE")

AREAS: dict[str, dict] = {
    "strategy": {
        "label": "Rule design",
        "why": "new families and their entry/exit logic",
        "may_touch": ["vision_lab/families.py", "vision_lab/alpha.py",
                      "vision_lab/ema_offset.py",
                      # provenance.py is written when a rule is created: a rule the loop
                      # builds must record where its idea came from at the moment it is
                      # built, not when a human remembers to edit a table.
                      "vision_lab/provenance.py"],
        "primary": ["vision_lab/families.py", "vision_lab/alpha.py"],
        "budget_per_hour": 180,          # cheap: the loop measures here
        "owner": "loop",
    },
    "discovery": {
        "label": "Finding ideas",
        "why": "walk GitHub, TradingView, papers and video subtitles for new rules",
        # `charts.py` and `capture_worker.py` are the first step of that walk: the
        # chart image a read is made from. A capture that fails silently is a
        # discovery defect, so discovery owns the painter rather than leaving it in
        # the unowned set (2026-12-04: 17 modules belonged to no area, so a defect
        # in any of them could not be verified by the area that saw the symptom).
        "may_touch": ["vision_lab/sources.py", "vision_lab/youtube.py",
                      "vision_lab/pine_ingest.py", "vision_lab/research.py",
                      "vision_lab/charts.py", "vision_lab/capture_worker.py",
                      # quantpedia.py is a source like the others, only screened on
                      # stated evidence (costs included, enough history). Finding a
                      # better source of strategies is discovery's whole purpose.
                      # copytrade.py is the same question asked of wallets instead of
                      # documents: a source of trade decisions, screened on the wallet's
                      # own fills rather than its leaderboard claim.
                      "vision_lab/quantpedia.py", "vision_lab/copytrade.py"],
        "primary": ["vision_lab/sources.py"],
        "budget_per_hour": 2,
        "owner": "agent",
    },
    "families": {
        "label": "New rule families",
        "why": "turn a lead (video, repo, paper, chart) into an indicator that can be measured",
        # loop.py carries PARAM_GRID and research.py the TIMEFRAME defaults: a new
        # family that cannot be wired into the queue is dead code, so the overlap is
        # declared here rather than left as an isolation failure the agent has to
        # discover mid-change.
        "may_touch": ["vision_lab/families.py", "vision_lab/alpha.py",
                      "vision_lab/youtube.py", "vision_lab/research.py",
                      "vision_lab/loop.py",
                      # Turning a found lead into something measurable is this area's
                      # whole job, and the Pine half of that pipeline belonged to no
                      # area at all: `pine.py` maps a hypothesis onto the templates,
                      # `genstrategy.py` writes and compiles the script,
                      # `specmeasure.py` measures a generated spec through the family
                      # harness, `schema.py` validates the hypothesis it starts from,
                      # `confirm.py` supplies the higher-frame context such a rule
                      # uses, and `score.py` records the reading.
                      "vision_lab/pine.py", "vision_lab/genstrategy.py",
                      "vision_lab/specmeasure.py", "vision_lab/schema.py",
                      "vision_lab/confirm.py", "vision_lab/score.py",
                      # The TradingView compiler is how a generated rule is checked
                      # before it is measured, and `mcp_client.py` is the stdio bridge
                      # it speaks through, so both belong to the area that generates.
                      "vision_lab/validate.py", "vision_lab/mcp_client.py",
                      # `ha_variants.py` is five distinct Heikin-Ashi *mechanics*
                      # (flip, wick fade, body expansion, and the raw-candle control
                      # that is the null for all of them) kept beside the harness
                      # rather than inside it. They produced 90 registry
                      # measurements - ha_body 18, ha_control 30, ha_flip 24,
                      # ha_wick 18 - and belonged to no area, so the orphan checks
                      # were red and `verify` was blocked for every area until the
                      # module was given an owner (2026-12-05). A rule module that
                      # can be measured is a family's file whichever way it is
                      # registered.
                      "vision_lab/ha_variants.py"],
        "primary": ["vision_lab/families.py"],
        "budget_per_hour": 3,
        "owner": "agent",
    },
    "execution-model": {
        "label": "Fills, costs, funding",
        "why": "how a decision becomes a fill: fees, slippage, funding, sizing",
        # The tape and the venue that produces it are part of the fill model, not
        # background plumbing: a splice that silently keeps Binance's bars, or a
        # 400-bar refusal recorded as "the venue has no series", changes what every
        # fill is measured against. Both were unowned before 2026-12-02, so the
        # queued work order that names them was an instruction to edit a file this
        # area could not touch — `verify(area="execution-model")` refused it, and the
        # gate kept naming the area as overdue.
        "may_touch": ["vision_lab/families.py", "vision_lab/alpha.py",
                      "vision_lab/costmodel.py", "vision_lab/sim_*.py",
                      # Trailing stops/targets change when a trade ends, so they are
                      # part of the fill model: `trailer.py` owns the exit policy and
                      # must be editable where the exits are measured.
                      "vision_lab/trailer.py",
                      "vision_lab/venue.py", "vision_lab/data.py",
                      # The compiled-strategy runtime is the fill model's other half:
                      # `build.py` compiles a Pine template, `engine.py` drives the
                      # PineForge runtime and parses its trade list, and `runner.py`
                      # is the subprocess wrapper around the upstream script. All
                      # three were unowned, so an execution-model defect visible only
                      # through a compiled run could not be verified here.
                      "vision_lab/build.py", "vision_lab/engine.py",
                      "vision_lab/runner.py",
                      # The recorder decides *which* fill model a measurement is
                      # written under: `run_one` accepts `stop_fill` and would
                      # silently price every stop at its level if it never loaded
                      # the tape. That is a fill-model decision living in the
                      # recorder, and it is the queued order that was impossible
                      # while research.py had no execution-model overlap.
                      "vision_lab/research.py"],
        "primary": ["vision_lab/costmodel.py", "vision_lab/families.py", "vision_lab/alpha.py"],
        "budget_per_hour": 4,
        "owner": "agent",
    },
    "validation": {
        "label": "Evidence quality",
        "why": "fold construction, cross-asset breadth, leakage, multiple-testing correction",
        # `grade.py` is the bar itself - what a measurement is allowed to claim. The
        # queued order to add a newest-stretch requirement to it is filed under
        # validation and could not be worked there, because the file sat with
        # scheduling: the bar is the definition of evidence quality, so it moves to
        # the area that owns the evidence. `scalp.py` computes the frequency and
        # cost figures the bar reads, which is why it sits here beside `metrics.py`.
        "may_touch": ["vision_lab/crossval.py", "vision_lab/wf.py", "vision_lab/metrics.py",
                      "vision_lab/grade.py", "vision_lab/scalp.py",
                      "vision_lab/research.py"],
        "primary": ["vision_lab/crossval.py", "vision_lab/wf.py", "vision_lab/metrics.py"],
        "budget_per_hour": 4,
        "owner": "agent",
    },
    "confidence": {
        "label": "Calibration",
        "why": "what a confidence label is allowed to mean, measured per bucket",
        "may_touch": ["vision_lab/calibration.py", "vision_lab/review.py", "vision_lab/wf.py"],
        "primary": ["vision_lab/calibration.py", "vision_lab/review.py"],
        "budget_per_hour": 4,
        "owner": "agent",
    },
    "reporting": {
        "label": "Reports and cards",
        "why": "the artefacts a human reads: the card, the hypothesis report",
        # `inventory.py` renders the main deliverable and `audit.py` writes it and
        # runs the reviewer's checks; neither belonged to any area, so the reporting
        # area could not edit the module that writes its own report (2026-12-03).
        # Overlap with scheduling on audit.py is declared, not assumed: that file
        # also checks the tick and the gate, which is scheduling's machinery.
        "may_touch": ["vision_lab/card.py", "vision_lab/report.py",
                      "vision_lab/showcase.py", "vision_lab/sources_report.py",
                      "vision_lab/inventory.py", "vision_lab/audit.py",
                      # `plain.py` is the plain-English helper EVERY report is
                      # required to use, by doctrine, and it belonged to no area - so
                      # the queued order to fix its verbless "less than a cent" branch
                      # was filed under reporting and unworkable. The report's own
                      # vocabulary belongs with the report. `tvreport.py` renders the
                      # TradingView-shaped result, which is a report.
                      "vision_lab/plain.py", "vision_lab/tvreport.py",
                      "dashboard/**", "desktop/**"],
        "primary": ["vision_lab/showcase.py", "vision_lab/card.py", "desktop/plugin.js"],
        "budget_per_hour": 4,
        "owner": "agent",
    },
    "scheduling": {
        "label": "Automation itself",
        "why": "the loop, the tick, cadences, budgets, and the area registry",
        "may_touch": ["vision_lab/loop.py", "vision_lab/tick.py", "vision_lab/areas.py",
                      "vision_lab/settings.py", "vision_lab/cli.py", "vision_lab/monitor.py",
                      "vision_lab/failover.py", "vision_lab/worklog.py", "__init__.py",
                      # methodology.py decides which sources get budget next and keeps
                      # the loop's beliefs revisable. That is automation policy, so it
                      # belongs with the cadences rather than with any one rule family.
                      "vision_lab/methodology.py",
                      # `config.py` is the file every module reads for paths, limits
                      # and the cost-model version. Nobody owned it, so a defect
                      # there could be *seen* by every area and *fixed* by none -
                      # the same shape as the report renderer. Scheduling owns the
                      # automation's settings, and these are its settings.
                      "vision_lab/config.py",
                      # The agent's own tool surface is automation. A tool that drops an
                      # argument nobody owns is a defect no area could verify, which is
                      # how btc_add_idea filed every idea with no owner for a day.
                      "lab_tools.py",
                      # The gate itself. `selfdev.verify` decides whether a change may
                      # land, and it belonged to no area, so a defect in the gate could
                      # not be verified by any area. Declared here because it is the
                      # automation. (`audit.py` and `inventory.py` are also declared by
                      # reporting: those write the report and audit it, and the gate
                      # check they gained is scheduling's.)
                      "vision_lab/selfdev.py", "vision_lab/audit.py",
                      "vision_lab/inventory.py",
                      # The agent's own tool surface, split out so lab_tools.py stays
                      # readable: a tool that wires a capability to the wrong place is
                      # an automation defect, and this module was unowned.
                      "vision_lab/tool_wiring.py"],
        "primary": ["vision_lab/loop.py", "vision_lab/tick.py", "vision_lab/areas.py",
                    "vision_lab/monitor.py", "vision_lab/failover.py", "lab_tools.py"],
        "budget_per_hour": 2,
        "owner": "agent",
    },
    "alerting": {
        "label": "Signals out",
        "why": "what reaches the user and when: the watcher, alert text, delivery",
        "may_touch": ["vision_lab/watch.py", "vision_lab/tick.py", "dashboard/**"],
        "primary": ["vision_lab/watch.py"],
        "budget_per_hour": 2,
        "owner": "agent",
    },
    "doctrine": {
        "label": "Principles",
        "why": "the rules the system holds itself to; amending them is its own area",
        "may_touch": ["vision_lab/doctrine.py", "skills/**"],
        "primary": ["vision_lab/doctrine.py", "skills/btc-research-lab/SKILL.md"],
        "budget_per_hour": 1,
        "owner": "agent",
    },
}


AGENT_AREAS = tuple(name for name, spec in AREAS.items() if spec["owner"] == "agent")

# ------------------------------------------------------- served-surface drift
# Hermes registers a plugin's Python tools ONCE, when the plugin loads, and reloads
# them only in a *new session*. A long-lived gateway therefore keeps serving the
# lab_tools module it imported at startup: editing the file changes nothing the
# agent can call until the gateway restarts. That is how btc_add_idea was fixed to
# require an `area` on 2026-12-02 13:27, verified green by selfdev, and then handed
# to the agent at 18:20 still dropping the argument (`"area": ""`). The self-check
# cannot live in the agent's own process (that process holds the stale module, so
# it would compare the stale copy against itself and always agree); it lives in the
# 2-minute tick, a fresh interpreter that imports the file as it is on disk.
SURFACE = config.DATA / "tool_surface.json"

# The parts of the tool surface a caller can actually reach through the host.
# A handler body is not observable from a schema; a missing parameter is.
SURFACE_TOOLS = ("btc_add_idea", "btc_propose", "btc_selfdev", "btc_work_areas")


def _called_names() -> dict:
    """Every vision_lab name the tool handlers CALL, read from lab_tools.py's source.

    The fingerprint used to hash four tool schemas and the family table - everything
    about *arguments* and *rules* - and nothing about the modules the handlers reach
    into. On 2026-12-08 ``btc_add_idea`` refused a valid idea with AttributeError on
    ``areas.declares_done``: the function was on disk (areas.py line 635), so the
    window's ``check_surface`` happily answered "drift: false" while the request was
    impossible to serve. A host can hold the current rule table and still be missing
    the function a handler calls, so the names are part of the contract too.

    Read with `ast` rather than by importing, because the list needed is the one the
    FILES call; the resolution against this process's modules is `_unresolved`, and
    the two sides being different is exactly what makes the check honest.
    """
    try:
        src = (config.LAB / "lab_tools.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
    except (OSError, SyntaxError):
        return {}
    alias: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        mod = node.module or ""
        if mod == "vision_lab":                      # from vision_lab import areas, ...
            for a in node.names:
                alias[a.asname or a.name] = a.name
        elif mod.startswith("vision_lab."):          # from vision_lab import x as y
            tail = mod.split(".", 1)[1]
            for a in node.names:
                alias[a.asname or a.name] = tail
    out: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            mod = alias.get(node.value.id)
            if mod:
                out.setdefault(mod, set()).add(node.attr)
    return {name: sorted(attrs) for name, attrs in sorted(out.items())}


def _unresolved(calls: dict | None = None) -> dict:
    """Names the files call that THIS process's modules cannot answer, with a reason.

    Resolution deliberately reads `sys.modules` first: a long-lived host imported the
    plugin once, so that is its actual copy, and a name its copy never grew is the
    defect this guard exists for. A module the process has not imported yet is loaded
    now, which yields the current file - correctly, because nothing in this process can
    be calling into a copy it never loaded.
    """
    import importlib
    import sys

    calls = _called_names() if calls is None else calls
    out: dict[str, dict] = {}
    for mod, attrs in calls.items():
        full = "vision_lab." + mod
        module = sys.modules.get(full)
        if module is None:
            try:
                module = importlib.import_module(full)
            except Exception as exc:                   # noqa: BLE001 - reported
                out[mod] = {"names": list(attrs),
                            "error": "the module itself will not load: %s" % exc}
                continue
        gone = [a for a in attrs if not hasattr(module, a)]
        if gone:
            out[mod] = {"names": gone}
    return out


def _family_contract() -> dict:
    """What the measuring tools actually serve: each rule's name and its defaults.

    The four tool schemas above are only the arguments a human edits. The tools that
    MEASURE answer from ``families.FAMILIES``, and that table lived outside the
    fingerprint entirely: on 2026-12-06 the running host refused
    ``btc_run_experiment(family="supertrend")`` with "unknown family; choose from
    21 names" against a tree that defines 35, while this guard - whose whole job is
    to catch a host serving stale code - reported ``drift: false``, because no
    argument had changed. A rule's defaults are what a measurement resolves to, so
    both the names and the defaults are part of the contract.
    """
    from . import families                       # late: families imports costmodel

    out = {}
    for name in sorted(families.FAMILIES):
        _fn, defaults = families.FAMILIES[name]
        # Lists, not the tuples `dict.items()` yields: the other side of the
        # comparison is a JSON read, where every tuple has already become a list,
        # and comparing the two shapes directly marked all 35 rules as "defaults
        # changed" on a tree that had not changed at all.
        out[name] = [[k, v] for k, v in sorted((defaults or {}).items())]
    return out


def _surface_payload() -> dict:
    """The contract THIS process serves, read from the modules as it imported them."""
    import sys

    root = str(config.LAB)
    if root not in sys.path:
        sys.path.insert(0, root)
    import lab_tools as tools                     # noqa: PLC0415 - deliberately late

    return {"tools": {name: sorted(((tools.SCHEMAS.get(name) or {})
                                    .get("parameters") or {}).get("properties") or {})
                      for name in SURFACE_TOOLS},
            "families": _family_contract(),
            # The functions the handlers call, and which of them this process cannot
            # answer. A host on the current rule table but an older `areas` module was
            # invisible to every earlier version of this guard (2026-12-08).
            "unresolved": _unresolved()}


def _normalise(payload: dict) -> dict:
    """Both sides through JSON, so a tuple and a list compare equal.

    The in-process table yields tuples; the fresh read is JSON, where they are lists.
    Comparing the two directly marked all 35 rules as "defaults changed" on a tree
    that had not changed at all - the test caught it on the first run.
    """
    return json.loads(json.dumps(payload, sort_keys=True, default=str))


def _payload_hash(payload: dict) -> str:
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def surface_hash() -> str:
    """Fingerprint of the surface this process serves.

    Only the observable contract is hashed - each tool's declared parameters, and
    each rule's name and defaults - so a comment or a handler-internal edit does not
    raise a false alarm.
    """
    return _payload_hash(_surface_payload())


def surface_on_disk() -> dict:
    """The same contract, read by a NEW interpreter: the files as they are now.

    A fingerprint can only be compared against something it was not produced by. The
    earlier design had each process stamp its hash to `data/tool_surface.json` and
    had the checker compare that stamp with the file's own hash - but every process
    that imports the plugin writes that stamp (the host at load, the validator, the
    tests, this tick), so the last writer always agreed with the files and the check
    answered "no drift" by construction. Measured 2026-12-06: the live host rejected
    `supertrend` with "choose from 21 names" against 35 on disk while both the area
    report and the tick reported no drift, because a validator's stamp had overwritten
    the host's. The only honest comparison is this process's own table against a
    fresh read of the files, which needs no stamp at all.
    """
    code = ("import json,sys;sys.path.insert(0,%r);"
            "from vision_lab import areas;print(json.dumps(areas._surface_payload()))"
            % str(config.LAB))
    import subprocess
    import sys
    try:
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, timeout=180, cwd=str(config.LAB))
        row = json.loads((proc.stdout or "").strip().splitlines()[-1])
        return {"ok": True, "payload": row, "hash": _payload_hash(row)}
    except Exception as exc:                       # noqa: BLE001 - reported, not hidden
        return {"ok": False, "error": "the files could not be re-read in a fresh "
                                      "process: %s" % exc}


def check_surface() -> dict:
    """Does this process serve the rules and arguments the files define right now?

    Called from anywhere it answers a real question, because the two sides are a
    process's own imported modules and a fresh read of the same files on disk.
    """
    mine = _normalise(_surface_payload())
    on_disk = surface_on_disk()
    out = {"hash": _payload_hash(mine), "declared": mine["tools"],
           "families": len(mine["families"]), "checked": _now()}
    if not on_disk["ok"]:
        out.update({"drift": None, "fresh": False, "error": on_disk["error"]})
        return out
    theirs = on_disk["payload"]
    disk_fam, mine_fam = theirs["families"], mine["families"]
    missing = sorted(set(disk_fam) - set(mine_fam))
    extra = sorted(set(mine_fam) - set(disk_fam))
    changed = sorted(name for name in set(disk_fam) & set(mine_fam)
                     if disk_fam[name] != mine_fam[name])
    tools_differ = sorted(name for name in SURFACE_TOOLS
                          if (theirs["tools"].get(name) or []) != (mine["tools"].get(name) or []))
    # Names the handlers call that a module cannot answer. Two very different faults
    # look the same until they are split: a name the FILES define but this process's
    # modules lack is a stale host (the 2026-12-08 AttributeError); a name missing in
    # the fresh read as well is a broken call written into lab_tools.py itself, which
    # no restart can fix and which must not be blamed on staleness.
    mine_calls = mine.get("unresolved") or {}
    disk_calls = theirs.get("unresolved") or {}

    def _names(row):
        return {"%s.%s" % (mod, name) for mod, spec in row.items()
                for name in (spec or {}).get("names") or []}

    mine_gone, disk_gone = _names(mine_calls), _names(disk_calls)
    broken_calls = sorted(disk_gone)                 # the files call what nothing defines
    unresolved = ({mod: spec for mod, spec in mine_calls.items()}
                  if mine_gone - disk_gone else {})
    drift = bool(missing or extra or changed or tools_differ or unresolved
                 or broken_calls or on_disk["hash"] != out["hash"])
    out.update({"drift": drift, "fresh": True, "hash_on_disk": on_disk["hash"],
                "families_on_disk": len(disk_fam), "missing": missing,
                "extra": extra, "defaults_changed": changed,
                "tools_differ": tools_differ, "unresolved": unresolved,
                "broken_calls": broken_calls})
    if drift:
        bits = []
        if missing:
            bits.append("%d rule(s) on disk that this process has never loaded (%s)"
                        % (len(missing), ", ".join(missing[:4])))
        if extra:
            bits.append("%d rule(s) here that no longer exist in the files (%s)"
                        % (len(extra), ", ".join(extra[:4])))
        if changed:
            bits.append("%d rule(s) whose defaults have changed (%s)"
                        % (len(changed), ", ".join(changed[:4])))
        if tools_differ:
            bits.append("different arguments for %s" % ", ".join(tools_differ))
        if unresolved:
            bits.append("functions this process cannot answer (%s)"
                        % ", ".join("%s.%s" % (mod, "/".join(spec["names"]))
                                    for mod, spec in sorted(unresolved.items())[:4]))
        if bits:
            out["note"] = ("this process is serving an older copy of the lab: %s. "
                           "Restart the gateway (or use a new session) before trusting "
                           "a refusal or a number from it." % "; ".join(bits))
        if broken_calls:
            # Not a stale host: the CALL is broken in the files, so a restart cures
            # nothing and saying "restart" would send the reader down the wrong path.
            out["note"] = ("the tool handlers call functions no module defines (%s). "
                           "This is a fault in lab_tools.py on disk, not an old copy: "
                           "restarting will not fix it." % ", ".join(broken_calls[:4])
                           + ((" " + out["note"]) if "note" in out else ""))
    return out


def record_surface(hash_: str | None = None) -> dict:
    """Append this process's load-time identity to a per-process log.

    Not the source of truth for this process's own drift (see `check_surface`, which
    compares live modules with a fresh read), but the only evidence available about a
    *different* process: the gateway imports the plugin once and may keep it for days,
    and its own code is then too old to notice or say so. Each process appends its own
    row keyed by pid, so a validator or a test run can no longer overwrite the host's
    stamp - the flaw that made the 2026-12-06 report say `drift: false` while the live
    host knew 21 of 35 rules.
    """
    payload = {"hash": hash_ or surface_hash(),
               "families": len(_family_contract()),
               # What this process cannot answer, as "module.name" strings. A live
               # host's rule count can match the files exactly and a function still
               # be missing (2026-12-08: btc_add_idea / areas.declares_done), so the
               # gap itself is recorded for a later tick to name.
               "missing_functions": sorted(
                   "%s.%s" % (mod, name)
                   for mod, spec in (_unresolved() or {}).items()
                   for name in (spec or {}).get("names") or []),
               "recorded": _now(), "pid": None, "started": None}
    try:
        import os
        payload["pid"] = os.getpid()
        payload["started"] = _process_started(os.getpid())
    except Exception:
        pass
    rows = []
    if SURFACE.exists():
        try:
            old = json.loads(SURFACE.read_text(encoding="utf-8"))
            rows = old if isinstance(old, list) else [old]
        except (json.JSONDecodeError, OSError):
            rows = []
    rows = [r for r in rows if isinstance(r, dict) and r.get("pid") != payload["pid"]]
    rows.append(payload)
    config.write_json_atomic(SURFACE, rows[-25:])
    return payload


def _process_started(pid: int) -> float | None:
    """When a process was created, so pid reuse cannot disguise a different process."""
    try:
        import psutil                                 # noqa: PLC0415 - optional
        return float(psutil.Process(pid).create_time())
    except Exception:
        return None


def _alive(pid: int | None, started: float | None = None) -> bool:
    if not pid:
        return False
    try:
        import psutil                                 # noqa: PLC0415 - optional
        proc = psutil.Process(int(pid))
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if started is not None and abs(proc.create_time() - float(started)) > 2.0:
            return False                              # a different process reused the pid
        return True
    except Exception:
        return False


def stale_hosts() -> dict:
    """Live plugin-loaded processes whose surface no longer matches the files.

    The question the stamp was invented for, asked honestly: of the processes still
    running, which ones loaded a table the files have since moved past? Dead pids are
    dropped (a test run or a validator cannot go on serving anything), so what is left
    is the host - and it is exactly the case its own code can no longer report, because
    an old host runs an old `check_surface`.
    """
    on_disk = surface_on_disk()
    out = {"verified": on_disk["ok"], "live": 0, "stale": [], "checked": _now()}
    if not on_disk["ok"]:
        out["error"] = on_disk["error"]
        return out
    rows = []
    if SURFACE.exists():
        try:
            old = json.loads(SURFACE.read_text(encoding="utf-8"))
            rows = old if isinstance(old, list) else [old]
        except (json.JSONDecodeError, OSError):
            rows = []
    import os
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = row.get("pid")
        if pid == os.getpid() or not _alive(pid, row.get("started")):
            continue
        out["live"] += 1
        if row.get("hash") != on_disk["hash"]:
            out["stale"].append({"pid": pid, "hash": row.get("hash"),
                                 "families": row.get("families"),
                                 "missing_functions": row.get("missing_functions") or [],
                                 "loaded": row.get("recorded")})
    out["families_on_disk"] = len(on_disk["payload"]["families"])
    return out


def stale_notice(surf: dict) -> str:
    """The one sentence to tell the owner about a stale process, or "" if none.

    Lives here rather than inline in `tick.py` so each shape of gap can be tested.
    Two gaps are not interchangeable: a process that cannot ANSWER a function its
    handlers call breaks requests outright (2026-12-08: btc_add_idea died on
    areas.declares_done while its rule count matched the files exactly), while one
    merely behind on rules refuses names it never loaded. The first is named by
    function, the second by rule count.
    """
    if not surf.get("verified"):
        return ("could not tell whether a running process serves today's rules: %s"
                % (surf.get("error") or "no answer"))
    if not surf.get("stale"):
        return ""
    oldest = surf["stale"][0]
    told = str(oldest.get("loaded") or "?")[:16]
    missing_fn = oldest.get("missing_functions") or []
    if missing_fn:
        return ("a running process (serving since %s) cannot answer %s, which the "
                "files define - restart the gateway before trusting a refusal from it"
                % (told, ", ".join(missing_fn[:3])))
    return ("a running process (serving since %s%s) is older than the files, which "
            "define %s rules - restart the gateway before trusting a refusal or a "
            "number from it"
            % (told,
               "" if not oldest.get("families") else ", %s rules" % oldest["families"],
               surf.get("families_on_disk") or "?"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load() -> dict:
    if not STATE.exists():
        return {}
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def save(state: dict) -> None:
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def touch(area: str, note: str = "") -> dict:
    state = load()
    row = state.setdefault(area, {"runs": 0})
    row["runs"] = int(row.get("runs", 0)) + 1
    row["last"] = _now()
    row["note"] = note
    # keep a short run history so the budget can be enforced, not just declared
    history = [t for t in (row.get("recent") or []) if isinstance(t, str)][-24:]
    history.append(row["last"])
    row["recent"] = history
    save(state)
    return row


def _runs_last_hour(row: dict) -> int:
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    cutoff = _dt.now(_tz.utc) - _td(hours=1)
    count = 0
    for ts in row.get("recent") or []:
        try:
            if _dt.fromisoformat(ts) >= cutoff:
                count += 1
        except ValueError:
            continue
    return count


def status() -> list[dict]:
    state = load()
    out = []
    for name, spec in AREAS.items():
        row = state.get(name, {})
        out.append({"area": name, "label": spec["label"], "why": spec["why"],
                    "owner": spec["owner"], "budget_per_hour": spec["budget_per_hour"],
                    "runs": row.get("runs", 0), "last": row.get("last"),
                    "runs_last_hour": _runs_last_hour(row),
                    "over_budget": _runs_last_hour(row) >= int(spec.get("budget_per_hour", 4)),
                    "may_touch": spec["may_touch"]})
    return out


# ----------------------------------------------------------------- isolation
def _norm(path: str) -> str:
    return str(path).replace("\\", "/").lstrip("./")


def check_isolation(area: str, changed_paths: list[str]) -> dict:
    """Is this change confined to `area`? Data/state files never count.

    The registry is re-read from disk rather than trusted from memory. `verify`
    runs inside the long-lived host process, which imported this module at startup,
    so a change to an area's file list made after that import was invisible to the
    check: on 2026-12-02 execution-model gained `venue.py` in its `may_touch`, the
    file on disk said so, a fresh interpreter returned ok with no violations, and
    `verify` refused the same edit naming `venue.py`. A legal edit to a file the
    registry allows could therefore never verify — the gate blocked the work it was
    supposed to protect. Same class of defect as the served tool surface, and fixed
    the same way: compare against the file, not the process.
    """
    table, always = registry()
    if area not in table:
        return {"ok": False, "violations": [], "error": f"unknown area {area!r}"}
    allowed = list(table[area]["may_touch"]) + list(always)
    violations, hits = [], []
    for raw in changed_paths:
        path = _norm(raw)
        if path.startswith("data/") or path.startswith("build/") or path.startswith("runs/"):
            continue
        if any(fnmatch.fnmatch(path, pat) for pat in allowed):
            if any(fnmatch.fnmatch(path, pat) for pat in table[area]["primary"]):
                hits.append(path)
            continue
        violations.append(path)
    return {"ok": not violations, "violations": violations, "primary_touched": hits,
            "area": area, "allowed": allowed}


def registry() -> tuple[dict, tuple]:
    """`(AREAS, ALWAYS)` as the file on disk defines them.

    Evaluated from the source rather than by importing a fresh interpreter: this is
    called on every verify, and a subprocess per call would add a second of latency
    to a check that runs on a 2-minute tick. The two tables are literal assignments
    of literals (a test pins that), which is what makes `ast.literal_eval` a faithful
    reader here. Anything unparseable falls back to the imported tables, so a
    syntax error mid-edit degrades to the old behaviour instead of crashing verify.
    """
    src_path = Path(__file__).resolve()
    try:
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return AREAS, ALWAYS
    found: dict[str, object] = {}
    for node in tree.body:
        # `AREAS: dict[str, dict] = {...}` is an AnnAssign, not an Assign; reading
        # only plain assignments silently skipped the table and fell back to the
        # imported one, which is exactly the staleness this function exists to
        # avoid. Both forms are read, because the annotation is not the point.
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            name, value = getattr(node.targets[0], "id", ""), node.value
        else:
            continue
        if name not in ("AREAS", "ALWAYS") or value is None:
            continue
        try:
            found[name] = ast.literal_eval(value)
        except ValueError:
            return AREAS, ALWAYS
    table = found.get("AREAS")
    always = found.get("ALWAYS")
    if not isinstance(table, dict) or not isinstance(always, tuple):
        return AREAS, ALWAYS
    return table, always


def declares_done(text: str | None) -> str | None:
    """The marker a work order's opening words use to say it is already finished.

    A one-string reader so the queue's writer and its audit cannot disagree about
    what "this row claims to be done" means. Only the OPENING words count: a live
    order may legitimately mention a finished piece inside its text.
    """
    head = str(text or "").strip().upper()
    for marker in DONE_MARKERS:
        if not head.startswith(marker):
            continue
        rest = head[len(marker):]
        # a word boundary, so an order that opens with "DONEFIX" or "FIXEDNESS" is
        # not read as a completion claim; punctuation, a colon or a date all pass
        if rest and rest[0].isalpha():
            continue
        return marker
    return None


def self_declared_done(rows: list[dict]) -> list[dict]:
    """Queued work orders whose own first words say the work already landed.

    A queued row is a promise of unpaid work, and `monitor.signature()` prices it
    that way: it is counted against the area, and the area is woken to do it. A row
    that opens with TESTED AND REJECTED / FIXED / DONE therefore bills an area for
    a job its own text says is finished - found three times on 2026-12-04
    (`breadth_gate_grades_taker_even_for_maker_rows` said FIXED, and was still
    naming validation as overdue). The fix is not to parse prose in the monitor and
    forgive it: a queued row that declares itself done is a bookkeeping defect at
    the moment it is written, so it is refused at the writers the agent uses and
    reported here for the rows already on disk.
    """
    out = []
    for row in rows or []:
        if (row.get("status") or "queued") != "queued":
            continue
        marker = declares_done(row.get("why"))
        if marker:
            out.append({"name": row.get("name"), "area": (row.get("area") or "").strip(),
                        "marker": marker})
    return out


def unworkable_orders(rows: list[dict]) -> list[dict]:
    """Queued plugin work whose own area cannot edit the files it names.

    The area registry is what `selfdev.verify(area=...)` enforces, so an order
    that names a module its area does not own is not a hard job — it is an
    impossible one, and it stays queued forever while the gate reports the area
    as overdue. Both of the orders pending on 2026-12-02 were of this shape:
    `pionex_splice_audit` and `stopfill_in_registry` are filed under
    execution-model and name `venue.py` and `research.py`, neither of which any
    area could reach at the time (the first had no owner at all; the second
    belongs to validation). The backlog note for the second says so in its own
    words — "the blocker is ownership" — and still counted against the area.

    Returns the offending rows with the paths that blocked them, so the fault is
    visible in the queue the owner reads instead of only at verify time.

    An order whose prose names only some OTHER area's file is ``misfiled_orders``:
    reported, not blocked, because its area can still execute it - by refiling it
    in one tool call, which is executable work, not a dead instruction. If the
    order really does mean to edit that file, `verify(area=...)` refuses the edit
    at the point of change, which is where that judgement belongs.
    """
    mods = _modules()
    if mods is None:
        return []

    out = []
    for row in rows or []:
        if (row.get("status") or "queued") != "queued":
            continue
        if (row.get("kind") or "plugin") != "plugin":
            continue
        area = (row.get("area") or "").strip()
        if area not in AREAS:
            continue          # unassigned is scheduling's own separate fault
        blocked = [p for p in _named_files(row, mods) if not _owned_by_any(p)]
        if blocked:
            out.append({"name": row.get("name"), "area": area, "blocked": blocked})
    return out


def _modules() -> list[str] | None:
    """Every module name in the package, or None if the directory cannot be read."""
    import os

    lab = getattr(config, "LAB", None)
    if lab is None:
        return None
    try:
        return [f[:-3] for f in os.listdir(Path(lab) / "vision_lab")
                if f.endswith(".py") and not f.startswith("__")]
    except OSError:
        return None


def _named_files(row: dict, mods: list[str]) -> list[str]:
    """The files an order's text names, as `vision_lab/<name>.py` paths.

    Three ways a work order names code, all read here:

    * an explicit path, ``vision_lab/<name>.py`` - read whether or not that module
      exists today, because "nobody owns this path" is exactly what this catches;
    * a bare ``<name>.py``, matched only against real modules so ordinary prose
      cannot invent one;
    * an ATTRIBUTE of a module, ``families.NO_PARAM_AXES``. Queued on 2026-12-03:
      an order instructing another area to "delete the families-side exemption row
      from families.NO_PARAM_AXES" named no path, so it was billed to validation as
      executable work while validation's own verify refused it. A module's
      attribute is its code; naming it is naming the file.
    """
    import re

    text = " ".join(str(row.get(k) or "") for k in ("name", "why", "source", "how"))
    named = {"vision_lab/%s.py" % m
             for m in re.findall(r"vision_lab[/\\]([\w\-]+)\.py", text)}
    for m in mods:
        esc = re.escape(m)
        if re.search(r"(?<![\w/\\])%s\.py\b" % esc, text):
            named.add("vision_lab/%s.py" % m)
        # `mod.ATTR` / `mod.ATTR[` / `mod.ATTR(` - an attribute, not a sentence
        if re.search(r"(?<![\w.])%s\.([A-Z][A-Z0-9_]{2,})\b" % esc, text) or \
           re.search(r"(?<![\w.])%s\.([a-z_][a-z0-9_]{2,})\s*[\(\[=,)]" % esc, text):
            named.add("vision_lab/%s.py" % m)
    return sorted(named)


def _area_may(area: str, path: str) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in AREAS[area]["may_touch"])


def _owned_by_any(path: str) -> bool:
    return any(_area_may(name, path) for name in AREAS)


def misfiled_orders(rows: list[dict]) -> list[dict]:
    """Queued orders whose text names only files another area owns.

    Not a block: the area can refile the order and work it. Reported so the
    mis-filing is visible and gets fixed instead of being billed as a fault the
    area has no way to act on. Excludes anything `unworkable_orders` already
    claimed, so one row is never counted twice.
    """
    hard = {r["name"] for r in unworkable_orders(rows)}
    mods = _modules() or []
    out = []
    for row in rows or []:
        if (row.get("status") or "queued") != "queued":
            continue
        if (row.get("kind") or "plugin") != "plugin":
            continue
        area = (row.get("area") or "").strip()
        if area not in AREAS or row.get("name") in hard:
            continue
        named = _named_files(row, mods)
        if not named or any(_area_may(area, p) for p in named):
            continue                      # nothing named, or it names its own file
        owners = sorted({n for n in AREAS for p in named if _area_may(n, p)})
        out.append({"name": row.get("name"), "area": area, "names": named,
                    "owners": owners})
    return out


def next_area(prefer: str | None = None) -> str:
    """Rotation over agent areas: least recently worked, skipping any over budget.

    The budget is enforced here, not merely declared: an area that has already
    spent its hourly allowance is skipped so one topic cannot monopolise the
    expensive (inference) side of the system.
    """
    if prefer and prefer in AREAS:
        return prefer
    state = load()
    candidates = []
    for name, spec in AREAS.items():
        if spec["owner"] != "agent":
            continue
        row = state.get(name, {})
        if _runs_last_hour(row) >= int(spec.get("budget_per_hour", 4)):
            continue
        candidates.append((row.get("last") or "", name))
    if not candidates:                     # everything is over budget: pick the oldest
        candidates = [((state.get(n, {}).get("last") or ""), n)
                      for n, s_ in AREAS.items() if s_["owner"] == "agent"]
    candidates.sort()
    return candidates[0][1] if candidates else "validation"


def summary() -> dict:
    rows = status()
    return {"areas": len(rows),
            "agent_areas": sum(1 for r in rows if r["owner"] == "agent"),
            "loop_areas": sum(1 for r in rows if r["owner"] == "loop"),
            "worked": [{"area": r["area"], "runs": r["runs"], "last": r["last"]}
                       for r in rows if r["runs"]]}
