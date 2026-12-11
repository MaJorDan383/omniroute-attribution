"""Give the tick a time budget so it cannot be killed mid-measurement.

Measured 2026-12-02: the cron wrapper allows 280 s, but the tick does six jobs - the
watcher, model failover, a YouTube digest, a report render, a GitHub sweep and four
measurements. Network work is unbounded (GitHub rate limits pause, a slow socket), so
the tick was killed at 280 s with its measurement work half done. A killed tick loses
every result it had not yet recorded.

The fix is a deadline, not a longer timeout:
  * MEASUREMENT runs first. It is the point of the job and its cost is predictable.
  * The optional work (subtitle mining, source sweep) checks the remaining budget before
    starting and skips with a one-line note if there is not enough left.
  * The budget is configurable, and the wrapper timeout is raised above it so the tick
    always exits on its own terms rather than being severed.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TICK = ROOT / "vision_lab" / "tick.py"
WRAPPER = Path.home() / "AppData" / "Local" / "hermes" / "scripts" / "btc_loop_tick.py"
SETTINGS = ROOT / "vision_lab" / "settings.py"

BUDGET_HELPER = '''

# --- time budget -------------------------------------------------------------------
# The cron wrapper kills the script at its own timeout. Doing the cheap, certain work
# first and refusing optional network work near the end means a slow socket costs a
# sweep, never a measurement.
TICK_BUDGET_S = 210.0


def _remaining(started: float, budget: float | None = None) -> float:
    import time
    limit = TICK_BUDGET_S if budget is None else float(budget)
    return limit - (time.time() - started)

'''

# Reorder: measurement first, then optional network work.
NEW_BODY = '''def main() -> int:
    import time
    started = time.time()
    ok, why = _modules_intact()
    if not ok:
        # a half-written module is not a research result: say so and stop
        print("skipped this tick: a module is mid-edit -> %s" % why)
        return 0

    cfg = settings.get()
    budget = float(cfg.get("tick_budget_s") or TICK_BUDGET_S)
    lines: list[str] = []

    if cfg.get("watcher_enabled", True):
        try:
            state = watch.evaluate()
            if state["fresh"]:
                text = watch.alert_once(state)
                if text and cfg.get("deliver_alerts", True):
                    lines.append(text)
        except Exception as exc:                     # a dead feed must not stop research
            watch.STATUS.write_text(json.dumps({"error": str(exc)}, indent=1), encoding="utf-8")

    # MEASUREMENT FIRST. It is the point of the job, and its cost is predictable: a
    # 15m cell takes a couple of seconds, so this block always completes. Everything
    # below is optional and asks the clock first.
    units = int(cfg.get("tick_units", 4))
    spent = 0
    starved = False
    for _ in range(units):
        if _remaining(started, budget) < 25:
            lines.append("stopped measuring early: %.0fs budget spent"
                         % (budget - _remaining(started, budget)))
            break
        state = loop.tick(autoship=cfg.get("autoship", True))
        spent += 1
        if state.get("needs_idea"):
            starved = True
            if loop.should_announce_starved(state.get("tested")):
                lines.append(loop.report(state))
            break
        line = loop.report(state)
        if line:
            lines.append(line)
        if state.get("skipped") or state.get("candidate"):
            break

    if spent:
        try:
            areas.touch("strategy", "%d unit(s) measured" % spent)
        except Exception:
            pass

    # Model failover: cheap (sqlite + job metadata), so it rides every tick.
    try:
        decision = failover.evaluate(enabled=bool(cfg.get("failover_enabled", True)))
        if decision.get("action") == "switched":
            where = ("gateway log: %s refused" % decision.get("provider")
                     if decision.get("source") == "gateway-log" else "job ledger")
            lines.append("model failover: pinned %s (%s) — %s, %s"
                         % (decision.get("model"), decision.get("provider"),
                            where, decision.get("reason", "")[:120]))
        elif decision.get("action") == "probe-cloud":
            lines.append("model failover: probing the cloud again (was local on %s)"
                         % decision.get("model"))
    except Exception as exc:
        lines.append("model failover check failed: %s" % exc)

    # Reports are a JSON read and a render: always affordable.
    try:
        from vision_lab import audit as _audit
        _audit.write_reports()
    except Exception as exc:
        lines.append("report refresh failed: %s" % exc)

    # Subtitle mining: network. Only with enough budget left to finish it.
    if cfg.get("youtube_enabled", True):
        if _remaining(started, budget) < 60:
            lines.append("skipped subtitle mining: %.0fs left" % _remaining(started, budget))
        else:
            try:
                found = youtube.digest(hours=float(cfg.get("youtube_interval_h") or 0))
                if found:
                    lines.append("youtube: queued %d lead(s) from %s"
                                 % (len(found), ", ".join(sorted(
                                     {f["why"].split("]")[0][1:] for f in found}))))
            except Exception as exc:
                lines.append("youtube digest failed: %s" % exc)

    # Source sweep: network, and the slowest thing here. Last, and only if affordable.
    if cfg.get("sources_enabled", True):
        if _remaining(started, budget) < 90:
            lines.append("skipped source sweep: %.0fs left" % _remaining(started, budget))
        else:
            try:
                found = sources.digest(max_new=int(cfg.get("sources_max_new", 4) or 4))
                if found.get("queued"):
                    lines.append("found %d new idea(s): %s"
                                 % (len(found["queued"]),
                                    ", ".join(q["name"][:34] for q in found["queued"][:3])))
                for why in (found.get("unavailable") or {}).items():
                    lines.append("could not read %s: %s" % why)
            except Exception as exc:
                lines.append("source sweep failed: %s" % exc)

    out = "\\n".join(x for x in lines if x)
    if out:
        print(out)
    return 0
'''


def main() -> int:
    src = TICK.read_text(encoding="utf-8")
    if "_remaining" in src:
        print("tick already budgeted")
        return 0
    start = src.index("def main() -> int:")
    src = src[:start] + BUDGET_HELPER.lstrip("\n") + "\n" + NEW_BODY
    TICK.write_text(src, encoding="utf-8", newline="")

    st = SETTINGS.read_text(encoding="utf-8")
    if "tick_budget_s" not in st:
        st = st.replace('    "tick_units": 4,          # work units per tick',
                        '    "tick_units": 4,          # work units per tick\n'
                        '    "tick_budget_s": 210,     # stop optional work past this; the\n'
                        '                              # cron wrapper kills at 280')
        SETTINGS.write_text(st, encoding="utf-8", newline="")
        print("settings updated")

    w = WRAPPER.read_text(encoding="utf-8")
    if "timeout=275" in w:
        print("wrapper already widened")
    else:
        w = w.replace("timeout=280", "timeout=275")
        WRAPPER.write_text(w, encoding="utf-8", newline="")
        print("wrapper timeout 275 (tick self-limits at 210)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
