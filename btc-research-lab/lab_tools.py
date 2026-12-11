"""Tool surface for the BTC research lab.

Every handler is cheap and side-effect-explicit: the loop/experiment tools write
to the registry, `btc_ship_rule` is the only one that can change the live rule,
and nothing here places orders.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

try:                                   # inside Hermes
    from tools.registry import tool_error, tool_result
except ImportError:                    # standalone (tests, cron, plain python)
    import json as _jsonlib             # NB: not `_json`, that name is a helper below

    def tool_result(data=None, **kwargs) -> str:
        return _jsonlib.dumps(data if data is not None else kwargs, default=str)

    def tool_error(message, **extra) -> str:
        return _jsonlib.dumps({"error": str(message), **extra}, default=str)

LAB_ROOT = Path(__file__).resolve().parent
if str(LAB_ROOT) not in sys.path:
    sys.path.insert(0, str(LAB_ROOT))

from vision_lab import (areas, config, doctrine, families, genstrategy, loop,
                        pine_ingest, research, review, specmeasure,
                        selfdev as selfdev_mod, showcase, sources, watch)  # noqa: E402

TOOLSET = "btc_research_lab"


def _json(payload) -> str:
    return tool_result(payload)


# --------------------------------------------------------------------- tools
def live_status(args: dict, **_) -> str:
    try:
        live = json.loads((config.DATA / "live_config.json").read_text(encoding="utf-8"))
        status = json.loads((config.DATA / "watch_status.json").read_text(encoding="utf-8")) \
            if (config.DATA / "watch_status.json").exists() else {}
        return _json({
            "rule": live.get("rule_text") or live.get("family"),
            "symbol": live.get("symbol"), "interval": live.get("interval"),
            "stop_atr": live.get("stop_atr"),
            "backtest": live.get("backtest"),
            "confidence": live.get("confidence"),
            "position": status.get("position"), "last_bar": status.get("last_bar"),
            "last_close": status.get("last_close"), "fresh_signal": status.get("fresh_signal"),
            "note": "position 1 = long, -1 = short, 0 = flat",
        })
    except Exception as exc:
        return tool_error(f"live status unavailable: {exc}")


def loop_tick(args: dict, **_) -> str:
    """Run work units in a FRESH interpreter, not in this one.

    The gateway that hosts these tools is long-lived: it imports `vision_lab` once
    and keeps the modules it loaded. A measurement fix landed on disk is therefore
    invisible to an in-process tick, and on 2026-12-09 that cost real work — the
    canonical sizing sweep livelocked for hours, re-measuring cells whose fix
    (`loop._cost_key` now naming the leverage arm) was already on disk while this
    process kept proposing them. The page renderer already runs in a subprocess
    for the same reason; measurement deserves it more, because a stale tick writes
    rows, not warnings.

    The command is exactly what the cron tick runs (`vision_lab.cli loop --tick`),
    so a tool-driven unit and a scheduled unit are the same unit.
    """
    import subprocess
    try:
        n = max(1, min(int(args.get("units", 3)), 10))
        cmd = [sys.executable, "-m", "vision_lab.cli", "loop", "--tick", "-n", str(n)]
        if args.get("no_autoship"):
            cmd.append("--no-autoship")
        proc = subprocess.run(cmd, cwd=str(LAB_ROOT), capture_output=True, text=True,
                              timeout=900)
        if proc.returncode != 0:
            return tool_error("tick failed: %s" % (proc.stderr or "").strip()[-400:])
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        return _json({"ran": len(lines), "messages": lines})
    except Exception as exc:
        return tool_error(f"tick failed: {exc}")


def loop_control(args: dict, **_) -> str:
    try:
        action = (args.get("action") or "status").lower()
        if action == "pause":
            loop.pause(args.get("reason") or "")
        elif action == "resume":
            loop.resume()
        return _json(loop.status())
    except Exception as exc:
        return tool_error(f"loop control failed: {exc}")


def research_brief(args: dict, **_) -> str:
    try:
        payload = research.brief(limit=int(args.get("limit", 6)))
        rows = research.leaderboard()[:int(args.get("top", 8))]
        payload["leaderboard"] = [{k: r.get(k) for k in
                                   ("family", "timeframe", "trades", "win_rate", "avg_r",
                                    "profit_factor", "net_pct", "max_dd_pct",
                                    "folds_positive", "folds_total", "worst_fold_r")}
                                  for r in rows]
        payload["web_backlog"] = research.backlog()
        payload["web_sources"] = research.WEB_SOURCES
        return _json(payload)
    except Exception as exc:
        return tool_error(f"brief failed: {exc}")


def _stale_host_hint() -> str:
    """A refusal that may be this process's fault must say so, not blame the caller.

    On 2026-12-06 `btc_run_experiment(family="supertrend")` answered "unknown family;
    choose from [21 names]" against a tree of 35. The name was right and the caller
    was right; the process answering was days behind. A bare "unknown family" sends
    the agent off to write a rule that already exists, so an unknown-name refusal now
    checks the files on disk (a fresh read, on the error path only) and names the gap.
    """
    try:
        row = areas.check_surface()
        if row.get("drift"):
            gap = row.get("unresolved") or {}
            if gap:
                # The refusal may be caused by a FUNCTION this process lacks, not a
                # rule it never loaded (2026-12-08: btc_add_idea died on
                # areas.declares_done while its rule table matched the files).
                names = ", ".join("%s.%s" % (mod, "/".join((spec or {}).get("names") or []))
                                  for mod, spec in sorted(gap.items())[:3])
                return (" (this host is serving an older copy of the lab: it cannot "
                        "answer %s. Restart the gateway before believing this "
                        "refusal.)" % names)
            return (" (this host is serving an older copy of the lab: the files define "
                    "%s rules. Restart the gateway before believing this refusal.)"
                    % (row.get("families_on_disk") or "more"))
    except Exception:                                # a hint must never mask the error
        pass
    return ""


def run_experiment(args: dict, **_) -> str:
    try:
        family = args.get("family")
        if family not in families.FAMILIES:
            return tool_error(f"unknown family {family!r}; choose from "
                              f"{sorted(families.FAMILIES)}{_stale_host_hint()}")
        entry = research.run_one(family, str(args.get("timeframe", "240")),
                                 params=args.get("params"),
                                 stop_atr=float(args.get("stop_atr", 3.0)))
        return _json(entry)
    except Exception as exc:
        return tool_error(f"experiment failed: {exc}")


def ship_rule(args: dict, **_) -> str:
    try:
        family = args.get("family")
        if family not in families.FAMILIES:
            return tool_error(f"unknown family {family!r}")
        entry = research.run_one(family, str(args.get("timeframe", "240")),
                                 params=args.get("params"),
                                 stop_atr=float(args.get("stop_atr", 3.0)))
        bt = entry
        if bt.get("folds_positive") != bt.get("folds_total") or bt.get("avg_r", 0) <= 0:
            return tool_error("refused: rule is not positive in every fold, so it is not shipped")
        scalp = (bt.get("scalp") or {}).get("verdict") or {}
        if not scalp.get("scalp"):
            return tool_error("refused: not a scalp — " + "; ".join(scalp.get("reasons") or
                                                                    ["no scalp measurement"]))
        cfg = review.build_family(family, str(args.get("timeframe", "240")),
                                  params=args.get("params"),
                                  stop_atr=float(args.get("stop_atr", 3.0)))
        review.write(cfg)
        return _json({"shipped": cfg.get("rule_text"), "backtest": cfg.get("backtest"),
                      "confidence": cfg.get("confidence")})
    except Exception as exc:
        return tool_error(f"ship failed: {exc}")


def add_idea(args: dict, **_) -> str:
    try:
        name = (args.get("name") or "").strip()
        why = (args.get("why") or "").strip()
        source = (args.get("source") or "").strip()
        if not name:
            return tool_error("name is required")
        # marking an existing idea done/abandoned keeps the backlog honest
        status = (args.get("status") or "").strip()
        if status:
            rows = research.mark_idea(name.strip().lower().replace(" ", "_"), status)
            hit = next((r for r in rows if r["name"] == name.strip().lower().replace(" ", "_")), None)
            if not hit:
                return tool_error(f"no idea named {name!r} in the backlog")
            return _json({"updated": hit, "backlog": len(rows)})
        if not why:
            return tool_error("why is required when adding a new idea")
        # A queued row is billed to its area as unpaid work. A row whose text opens
        # by saying it is already FIXED/DONE is therefore a promise to do work that
        # has landed - it billed validation and reporting for finished jobs on
        # 2026-12-04 until a human-read pass found them. Refuse it at the writer:
        # record the outcome with status=done, or write the work that remains.
        marker = areas.declares_done(why)
        if marker:
            return tool_error(
                "a new idea is queued work, but this one opens with %r, which says it is "
                "already finished; file it with status=done instead, or write only the "
                "part that still remains" % marker, name=name)
        kind = args.get("kind") or "strategy"
        area = (args.get("area") or "").strip()
        # A plugin idea is a work order: it has to name the area that will execute
        # it, or it sits in the queue as work nobody can pick up. This tool handed
        # every row over with a blank area for a day (its argument was accepted and
        # dropped), and the monitor could only report them as unassigned.
        if kind == "plugin" and area not in areas.AGENT_AREAS:
            return tool_error(
                "area is required for a plugin idea, and must be one the agent can work: %s"
                % ", ".join(sorted(areas.AGENT_AREAS)), got=area, kind=kind)
        entry = research.add_idea(name, why, source, kind, area=area)
        return _json({"added": entry, "backlog": len(research.backlog())})
    except Exception as exc:
        return tool_error(f"could not add idea: {exc}")


def selfdev(args: dict, **_) -> str:
    """Self-modification protocol: checkpoint, verify, rollback, log."""
    try:
        action = (args.get("action") or "status").lower()
        if action == "begin":
            return _json(selfdev_mod.begin(args.get("note") or ""))
        if action == "verify":
            return _json(selfdev_mod.verify(bool(args.get("allow_test_change")),
                                            area=(args.get("area") or None)))
        if action == "rollback":
            return _json(selfdev_mod.rollback())
        if action == "log":
            entry = selfdev_mod.log(args.get("note") or "", args.get("detail"))
            area = args.get("area")
            if area:
                # the cron monitor reads this clock: a logged change means the
                # area is no longer overdue, so the next wake-up is suppressed
                try:
                    areas.touch(area, (args.get("note") or "")[:80])
                except Exception:
                    pass
            return _json(entry)
        return _json({"status": selfdev_mod.status(), "history": selfdev_mod.history(10)})
    except Exception as exc:
        return tool_error(f"selfdev failed: {exc}")


def work_areas(args: dict, **_) -> str:
    """The area registry: what each area owns, its budget, and what was worked.

    Each section is read separately. The tool that DIAGNOSES a stale host must not die
    of staleness itself, and it did: on 2026-12-08 the live host's older `areas` module
    made `areas.summary()` raise, the single try/except turned that into one bare
    sentence, and the drift report - the one thing that would have explained the fault -
    was never returned. A failing section now says which one failed, and the rest of
    the report still arrives.
    """
    out: dict = {}
    for key, fn in (("summary", areas.summary),
                    ("areas", areas.status),
                    ("next_area", lambda: areas.next_area(args.get("prefer"))),
                    ("surface", areas.check_surface)):
        try:
            out[key] = fn()
        except Exception as exc:                    # noqa: BLE001 - named, not hidden
            out[key] = {"unavailable": "%s: %s" % (type(exc).__name__, exc)}
    out["isolation"] = ("one change may touch only its area's files "
                        "(tests/docs always allowed)")
    if all("unavailable" in str(v)[:20] for v in (out.get("summary"),
                                                  out.get("areas"),
                                                  out.get("surface"))):
        return tool_error("the area report is unavailable from this process: %s"
                          % out["summary"]["unavailable"])
    return _json(out)


def doctrine_tool(args: dict, **_) -> str:
    """Read the principles, or amend them (its own gated area)."""
    try:
        if (args.get("action") or "read") == "amend":
            entry = doctrine.amend(args.get("rule") or "", args.get("why") or "",
                                   args.get("source") or "")
            return _json({"amended": entry, "total": len(doctrine.all_principles())})
        return _json({"principles": doctrine.all_principles(),
                      "rendered": doctrine.render(), "amendments": len(doctrine.amendments())})
    except Exception as exc:
        return tool_error(f"doctrine failed: {exc}")


# -------------------------------------------------------------------- schemas
def _schema(name: str, description: str, props: dict | None = None) -> dict:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props or {}}}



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
        payload = {"ok": True, "compiled": True, "source": source, "saved": str(path),
                   "validation": {"compiler": "TradingView (pine_check)",
                                  "control_ok": validation.get("control_ok")}}
        if args.get("run", True):
            # Measured by the family harness, NOT by replaying the Pine. PineForge's
            # fill gate silently drops positions it cannot fund, so a generated
            # script's backtest is not trustworthy; families.run sizes, fills and
            # charges costs explicitly and produced every reliable number here.
            payload["measured"] = specmeasure.measure(
                spec, timeframe=str(spec.get("timeframe") or "15"))
            payload["measured_by"] = "families.run (family harness)"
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


def capture_chart(args: dict, **_) -> str:
    """Screenshot the TradingView chart so a vision-capable model can read it.

    The owner's requirement is that the lab can look at charts. The capture path
    already exists in vision_lab.charts; this exposes it. It launches a headless
    Chrome and takes 45-60 s per chart, so it is deliberately manual rather than
    inside the tick.
    """
    try:
        from vision_lab import charts
        interval = str(args.get("interval") or "15")
        symbol = str(args.get("symbol") or "PIONEX:BTCUSDT.P")
        out = config.RUNS / ("chart_%s_%s.png" % (
            symbol.replace(":", "_").replace(".", "_"), interval))
        out.parent.mkdir(parents=True, exist_ok=True)
        res = charts.capture(symbol, interval, out)
        return _json({"ok": bool(out.exists()), "path": str(out),
                      "symbol": symbol, "interval": interval, "detail": res})
    except Exception as exc:
        return tool_error("chart capture failed: %s" % exc)


def propose(args: dict, **_) -> str:
    """Record an LLM-generated hypothesis as a work order, with its reasoning.

    The owner asked the lab to use the model's own intelligence rather than only
    parameter nudges. This is the landing place for that: a deliberate, argued idea
    becomes a backlog row like any other, and is measured like any other. It is a
    lead, never evidence.
    """
    try:
        name = (args.get("name") or "").strip()
        why = (args.get("why") or "").strip()
        if not name or not why:
            return tool_error("a proposal needs a name and a why")
        # Same invariant as add_idea: a queued row is billed to its area as unpaid
        # work, so a proposal whose opening words say it is already FIXED/DONE would
        # bill that area to redo a finished job.
        marker = areas.declares_done(why)
        if marker:
            return tool_error(
                "this proposal opens with %r, which says the work is already finished; a "
                "queued order must describe work that still remains" % marker, name=name)
        entry = research.add_idea(name=name, why=why,
                                  source=args.get("source") or "model proposal",
                                  kind="plugin", area=args.get("area") or "families")
        return _json({"ok": True, "idea": entry})
    except Exception as exc:
        return tool_error("propose failed: %s" % exc)


def self_audit(args: dict, **_) -> str:
    """Run the checks a reviewer would run, and return findings to fix.

    This exists because the agent kept shipping reports with a typo, a sentence with no
    meaning, and a missing deliverable, and a human was finding them instead. Run it
    before finishing a unit of work in the reporting, scheduling or validation areas.
    """
    try:
        from vision_lab import audit
        return _json(audit.run(with_tests=bool(args.get("with_tests", False))))
    except Exception as exc:
        return tool_error("audit failed: %s" % exc)


def write_reports(args: dict, **_) -> str:
    """Write the reports the owner reads: what was tested, and how close it is."""
    try:
        from vision_lab import audit
        return _json({"ok": True, "written": audit.write_reports()})
    except Exception as exc:
        return tool_error("report write failed: %s" % exc)


def sources_board(args: dict, **_) -> str:
    """Which ideas from the owner's sources actually earned money, and how much."""
    try:
        from vision_lab import sources_report
        return _json({"ok": True,
                      "text": sources_report.text_report(),
                      "leaderboard": sources_report.leaderboard()})
    except Exception as exc:
        return tool_error("sources report failed: %s" % exc)


def tune_trailer(args: dict, **_) -> str:
    """Tune trailing stop / trailing target for a rule, and report vs no trailer."""
    try:
        from vision_lab import families as fam, research, trailer
        rule = str(args.get("family") or "")
        tf = str(args.get("timeframe") or "120")
        if rule not in fam.FAMILIES:
            return tool_error("unknown rule %r; available: %s"
                              % (rule, ", ".join(sorted(fam.FAMILIES))))
        bars, _ = research._bars(tf, research.TIMEFRAMES.get(tf, 1500))
        fn, defaults = fam.FAMILIES[rule]
        target = fn(bars, **defaults)
        fixed = trailer.simulate(bars, target, stop_atr=float(args.get("stop_atr") or 3.0))
        tuned = trailer.tune(bars, target, stop_atr=float(args.get("stop_atr") or 3.0))
        if tuned.get("ok"):
            trailer.remember("%s:%s" % (rule, tf), tuned)
        return _json({"ok": bool(tuned.get("ok")),
                      "no_trailer": {"trades": fixed["n"],
                                     "net_per_trade": round(fixed["net_usd"]
                                                            / max(fixed["n"], 1), 4)},
                      "best_trailer": tuned.get("best"),
                      "runner_up": tuned.get("runner_up"),
                      "tried": tuned.get("tried"),
                      "why": tuned.get("why")})
    except Exception as exc:
        return tool_error("trail tuning failed: %s" % exc)


def report(args: dict, **_) -> str:
    """Write the research report, plus a TradingView-shaped report for the best rule."""
    try:
        rows = research.load()
        whole = showcase.board(rows, sources.status())
        path = config.RUNS / "board.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(whole, encoding="utf-8")
        out = {"ok": True, "board": str(path)}
        # The same pick the dashboard and the board make: a raw sort on money per
        # trade has no sample floor and once headlined a rule with a single trade
        # in six years (2026-12-03). showcase.closest owns that ranking.
        pick = showcase.closest(rows)
        out["closest_basis"] = pick["basis"]
        out["closest_trades"] = pick["trades"]
        out["closest_is_thin"] = pick["thin"]
        if pick["entry"] is not None:
            best = config.RUNS / "best.html"
            best.write_text(showcase.render(pick["entry"]), encoding="utf-8")
            out["closest"] = str(best)
            out["closest_summary"] = (pick["entry"].get("scalp") or {}).get("metrics")
        return _json(out)
    except Exception as exc:
        return tool_error("report failed: %s" % exc)


SCHEMAS = {
    "btc_live_status": _schema(
        "btc_live_status",
        "Current live BTC rule: which family/timeframe it is, its backtest record, the current "
        "position and the last closed bar. Read-only."),
    "btc_loop_tick": _schema(
        "btc_loop_tick",
        "Run the continuous research loop for a few work units right now (each unit is one "
        "family/timeframe experiment, ~1-3 s). Returns messages only when a candidate is found, "
        "a rule is shipped, or the measurable queue is exhausted.",
        {"units": {"type": "integer", "minimum": 1, "maximum": 10,
                   "description": "Work units to run (default 3)."},
         "no_autoship": {"type": "boolean",
                         "description": "Record candidates without switching the live rule."}}),
    "btc_loop_control": _schema(
        "btc_loop_control",
        "Pause, resume or inspect the research loop. Pausing is honoured by the cron tick and the "
        "agent loop alike.",
        {"action": {"type": "string", "enum": ["status", "pause", "resume"]},
         "reason": {"type": "string", "description": "Why it was paused (kept in the state)."}}),
    "btc_research_brief": _schema(
        "btc_research_brief",
        "Everything the research decision needs: leaderboard ranked by fold consistency, the next "
        "unmeasured work units, structural ideas not yet implemented, the web-research backlog and "
        "the curated web sources to check.",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 20},
         "top": {"type": "integer", "minimum": 1, "maximum": 30}}),
    "btc_run_experiment": _schema(
        "btc_run_experiment",
        "Measure one rule family on one timeframe and record it in the registry. Timeframes: "
        "15,30,60,120,240,D,W,M. Returns trades, win rate, average R, profit factor, drawdown, "
        "per-period results and a verdict.",
        {"family": {"type": "string", "description": "Family name from families.FAMILIES."},
         "timeframe": {"type": "string", "description": "15|30|60|120|240|D|W|M"},
         "stop_atr": {"type": "number", "description": "Catastrophe stop in ATR multiples."},
         "params": {"type": "object", "description": "Family parameters, e.g. {\"n\": 3}."}}),
    "btc_ship_rule": _schema(
        "btc_ship_rule",
        "Make a family the live rule — but only if it is positive in every period and has a "
        "positive average R; anything else is refused. Re-runs the measurement itself.",
        {"family": {"type": "string"}, "timeframe": {"type": "string"},
         "stop_atr": {"type": "number"}, "params": {"type": "object"}}),
    "btc_work_areas": _schema(
        "btc_work_areas",
        "The isolated areas of work (stat, execution-model, validation, confidence, "
        "reporting, scheduling, alerting, doctrine) with their budgets and which one to "
        "work next. One change may touch one area only.",
        {"prefer": {"type": "string", "description": "Force a specific area instead of "
                                                     "the rotation."}}),
    "btc_doctrine": _schema(
        "btc_doctrine",
        "Read the principles this system holds itself to (each with the failure it "
        "prevents and where it is enforced), or amend them with a new one.",
        {"action": {"type": "string", "enum": ["read", "amend"]},
         "rule": {"type": "string", "description": "The principle, imperative and short."},
         "why": {"type": "string", "description": "The failure it prevents."},
         "source": {"type": "string", "description": "Where the lesson came from."}}),
    "btc_selfdev": _schema(
        "btc_selfdev",
        "Change the plugin's OWN code safely. Protocol: action='begin' (git checkpoint), edit "
        "files inside the plugin, action='verify' (runs the regression suite + plugin validator; "
        "refuses success if the suite got weaker), action='rollback' if verify fails, then "
        "action='log' with a one-line note. action='status' shows tree state and history.",
        {"action": {"type": "string", "enum": ["status", "begin", "verify", "rollback", "log"]},
         "note": {"type": "string", "description": "Why (begin) / what changed (log)."},
         "allow_test_change": {"type": "boolean",
                               "description": "Only when tests legitimately changed shape; "
                                              "weakening the suite is refused without it."},
         "detail": {"type": "object", "description": "Optional structured detail for the log."},
         "area": {"type": "string",
                  "description": "Work area this change belongs to; verify refuses edits "
                                 "outside it."}}),
    "btc_add_idea": _schema(
        "btc_add_idea",
        "Record a research idea into the backlog (with its source), or mark an existing idea "
        "done/abandoned via `status`. Use after web research so an idea is not lost, and after "
        "implementing one so it stops being proposed.",
        {"name": {"type": "string", "description": "Short slug, e.g. 'keltner_squeeze'."},
         "why": {"type": "string", "description": "The claim and why it might work, one sentence."},
         "source": {"type": "string", "description": "URL or citation for the idea."},
         "kind": {"type": "string", "enum": ["strategy", "plugin"],
                  "description": "strategy = a trading rule; plugin = an improvement to this plugin itself."},
         "area": {"type": "string",
                  "description": "Which work area will execute this idea. Required when kind=plugin, "
                                 "otherwise the row sits in the queue with no owner."},
         "status": {"type": "string", "enum": ["queued", "done", "abandoned"],
                    "description": "Mark an existing idea instead of adding one."}}),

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
    "btc_capture_chart": _schema(
        "btc_capture_chart",
        "Screenshot the live TradingView chart to a PNG so a vision model can read the "
        "structure (ranges, levels, wicks). Takes 45-60s: launch a headless browser and "
        "let the chart render. Returns the image path.",
        {"symbol": {"type": "string", "description": "Defaults to PIONEX:BTCUSDT.P."},
         "interval": {"type": "string", "enum": ["1", "5", "15", "30", "60", "240"]}}),
    "btc_propose": _schema(
        "btc_propose",
        "Record a hypothesis you reasoned out yourself as a work order, with the argument "
        "for it. It is queued and measured like any other lead - never treated as evidence. "
        "Use this for ideas that are not a parameter nudge: a new mechanism, a regime, a "
        "cross-asset relationship, an execution trick.",
        {"name": {"type": "string"}, "why": {"type": "string"},
         "source": {"type": "string"},
         "area": {"type": "string", "enum": ["families", "strategy", "execution-model",
                                             "validation", "confidence", "reporting"]}}),
    "btc_audit": _schema(
        "btc_audit",
        "Audit your own work the way a reviewer would: do the modules compile, would the "
        "tick skip, does every report render without internal shorthand or unformatted "
        "placeholders, does the regression suite pass. Returns findings tagged with the "
        "area that owns each one. Run this before you finish a unit of work.",
        {"with_tests": {"type": "boolean",
                        "description": ("Run the regression suite as part of the audit. "
                                        "Off by default: the suite takes about 9 minutes "
                                        "on this host, longer than the tool's 7-minute "
                                        "ceiling, so asking for it here returns a "
                                        "'did not finish inside the budget' finding. "
                                        "Run `python tests_regress.py` directly for the "
                                        "full result.")}}),
    "btc_write_reports": _schema(
        "btc_write_reports",
        "Write the reports the owner actually reads: which strategies were tested against "
        "the data and what each measured. Returns the file paths."),
    "btc_sources_report": _schema(
        "btc_sources_report",
        "Every implemented rule grouped by where the idea came from - your YouTube "
        "channels, LuxAlgo, GitHub repos, the TradingView library, or built in-house - with "
        "the best reading across nine timeframes, its trade count and its monthly return. "
        "Use this before proposing a new idea: it shows what has already been tried."),
    "btc_tune_trailer": _schema(
        "btc_tune_trailer",
        "Tune a rule's trailing stop and trailing take-profit on the cached bars, and "
        "report the result against the same rule with no trailer. Every configuration is "
        "measured, so the recommendation is a backtest result rather than a textbook "
        "setting. Measured on ha_trend 2h: tightening the trail from 8 ATR to 2 ATR turned "
        "+$0.91 a trade into -$0.59 and tripled the trade count.",
        {"family": {"type": "string"}, "timeframe": {"type": "string",
         "enum": ["5", "15", "30", "60", "120", "240", "D"]},
         "stop_atr": {"type": "number"}}),
    "btc_report": _schema(
        "btc_report",
        "Write the research report to HTML: the source landscape, the closest-to-working "
        "rules, and a TradingView-shaped report for the best one. Returns file paths."),
}

HANDLERS = {
    "btc_live_status": live_status,
    "btc_loop_tick": loop_tick,
    "btc_loop_control": loop_control,
    "btc_research_brief": research_brief,
    "btc_run_experiment": run_experiment,
    "btc_ship_rule": ship_rule,
    "btc_add_idea": add_idea,
    "btc_selfdev": selfdev,
    "btc_work_areas": work_areas,
    "btc_doctrine": doctrine_tool,
    "btc_discover": discover,
    "btc_make_pine": make_pine,
    "btc_condition_list": condition_list,
    "btc_ingest_pine": ingests_pine,
    "btc_report": report,
    "btc_capture_chart": capture_chart,
    "btc_propose": propose,
    "btc_audit": self_audit,
    "btc_write_reports": write_reports,    "btc_sources_report": sources_board,    "btc_tune_trailer": tune_trailer,
}
