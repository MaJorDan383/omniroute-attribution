"""One tick script: continuous research + the live watcher, in a single cron job.

That collapse is deliberate — the watcher is cheap (one HTTP fetch and a rule
evaluation) and it belongs on the same cadence as the loop, so a single 2-minute
job covers both instead of two jobs competing for the same clock.

Honours ``data/settings.json``: tick_units, autoship, watcher_enabled,
deliver_alerts. Prints nothing unless a signal fires or the loop has something
to say.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision_lab import areas, config, failover, loop, research, settings, watch, youtube, sources  # noqa: E402


def _modules_intact() -> tuple[bool, str]:
    """Refuse to run on a half-written module.

    A cron fire can land while the agent is mid-edit: on 2026-12-02 the tick died with
    `SyntaxError: no binding for nonlocal` and a missing costmodel attribute, then ran
    cleanly minutes later once the edit finished. Checking that the core modules still
    COMPILE costs milliseconds and turns a traceback into a one-line status.
    """
    import py_compile
    core = ("families.py", "research.py", "costmodel.py", "loop.py", "scalp.py",
            "venue.py", "data.py", "wf.py")
    base = Path(__file__).resolve().parent
    broken = []
    for name in core:
        path = base / name
        if not path.exists():
            broken.append("%s (missing)" % name)
            continue
        try:
            py_compile.compile(str(path), doraise=True, cfile=str(base / "__pycache__"
                                                                  / (name + "c")))
        except py_compile.PyCompileError as exc:
            first = str(exc).strip().splitlines()[-1][:120]
            broken.append("%s (%s)" % (name, first))
    return (not broken), "; ".join(broken)


# --- time budget -------------------------------------------------------------------
# Seconds kept back for discovery. The sweep needs 90s and the subtitle pass needs 60s,
# and both are checked AFTER measurement has run - which is why 20 of the last 40 ticks
# skipped the sweep and queued nothing. Measurement now stops before it can eat this.
#
# 100 rather than 150: the subtitle pass and the sweep are alternatives on most fires (both
# hit the network, and running both in one tick is what pushed the wrapper's 280s timeout
# before), so reserving for the sweep alone keeps measurement's share honest. A fire that
# wants both still finds its budget in the ordinary way.
RESERVED_FOR_DISCOVERY_S = 100.0

# What one measurement unit actually costs, as a SAFETY MARGIN over the measured mean.
#
# 42s was right when units ran full multi-year backtests; measured again on 2026-12-09 with
# the canonical queue they take 5.6-13.8s (mean 8.4s), because a canonical cell is one
# setting on one chart. The stale 45 was stopping the loop with 45s of budget still on the
# clock and, combined with the discovery reserve, left 124s of a 210s tick unused.
#
# 30s rather than 8.4: some cells are far heavier than the sample (a 5-minute chart over
# 2000 days is thousands of bars), and a unit that overruns its estimate is what would push
# the tick into the wrapper's 280s kill. Margin over precision.
UNIT_COST_S = 30.0

# REPORTS BELONG TO THE HOURLY AGENT JOB, NOT THIS TICK. A render costs 42-75s, which is
# a third of this budget; every earlier fix (hold a reserve, gate on cadence, make the
# reserve conditional) was treating the symptom of one job doing another job's work. The
# tick now only REPORTS staleness: the agent job renders hourly, so two hours of silence
# means that job is not running and the owner needs to hear it.
REPORT_STALE_H = 2.0

# The cron wrapper kills the script at its own timeout. Doing the cheap, certain work
# first and refusing optional network work near the end means a slow socket costs a
# sweep, never a measurement.
#
# 180 rather than 210: the loop can START a unit when left >= UNIT_COST_S (30s), and a
# unit measured 11-50s. So the worst case is budget + one unit, and a 210s budget could
# finish at 240s - exactly the cadence, which guarantees the next fire is thrown away.
# At 180 the worst case is 230s against a 240s schedule, and the ordinary fire - measured
# 185-198s - leaves a comfortable margin.
TICK_BUDGET_S = 180.0

# The cron cadence, in seconds, as the job actually runs it. The budget MUST stay under
# this: a tick that outlives its own schedule collides with the next fire, which the lock
# then throws away. Measured 2026-12-09 with a 2m cadence and a 210s budget - a 189s tick
# meant every other fire was skipped, so the tick ran every 4 minutes anyway and produced
# "skipped this tick: the previous one has been running 3s" instead of measuring.
# The job's schedule is `every 4m` to match; if that changes, this must change with it.
CRON_CADENCE_S = 240.0


def _remaining(started: float, budget: float | None = None) -> float:
    import time
    limit = TICK_BUDGET_S if budget is None else float(budget)
    return limit - (time.time() - started)


def main() -> int:
    import time
    started = time.time()
    ok, why = _modules_intact()
    if not ok:
        # a half-written module is not a research result: say so and stop
        print("skipped this tick: a module is mid-edit -> %s" % why)
        return 0

    # ONE TICK AT A TIME. The job fires every 2 minutes and a tick runs 150-200s, so the
    # next fire always lands while the previous is still measuring. Two concurrent units
    # measured 42.8s each against 20.8s solo - they contend for the CPU - and that doubling
    # is what pushed six consecutive fires into the wrapper's 275s kill. A held lock returns
    # immediately: the work is not lost, the next fire does it.
    lock = config.DATA / "tick.lock"
    try:
        if lock.exists():
            age = time.time() - lock.stat().st_mtime
            if age < 260:                     # a live tick, not a crashed one
                print("skipped this tick: the previous one has been running %.0fs" % age)
                return 0
        lock.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass                      # an unwritable lock must not stop the lab

    try:
        return _run(started)
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def _run(started: float) -> int:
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
        # Stop measurement while the discovery reserve is still intact. The old floor was
        # a bare 25s, which let measurement run until discovery had nothing left - the
        # reserve is what made "found 0 new ideas over 40 ticks" possible.
        # Reserve ONLY when a source can actually use the time. Measured 2026-12-09: the
        # sweep is due once in thirty fires (2h interval, 2-minute cadence) and the tick was
        # holding 100s back on every one of them, finishing in 86s of a 210s budget with
        # 124s unused. Two more cells per tick, thrown away.
        try:
            _sdue = bool(cfg.get("sources_enabled", True)) and sources.due(
                float(cfg.get("sources_interval_h") or 2.0))
        except Exception:
            _sdue = bool(cfg.get("sources_enabled", True))
        try:
            _ydue = bool(cfg.get("youtube_enabled", True)) and youtube.due(
                float(cfg.get("youtube_interval_h") or 6.0))
        except Exception:
            _ydue = bool(cfg.get("youtube_enabled", True))
        # NO REPORT RESERVE. The tick no longer renders (the hourly agent job does), so
        # there is nothing to keep time back for. This removes the whole class of bug the
        # last four commits were fighting: a reserve for work that was not this job's.
        keep = RESERVED_FOR_DISCOVERY_S if (_sdue or _ydue) else 0.0
        left = _remaining(started, budget)
        if left < max(25.0, keep + UNIT_COST_S):
            held = []
            if _sdue or _ydue:
                held.append("discovery")
            # A TICK THAT USED ITS BUDGET IS NOT NEWS. This line was printed on 95% of
            # fires - measured 2026-12-09, 18 of 19 in two hours - and a 32-slot delivery
            # queue filled in under four hours, so the owner was reading notifications from
            # two hours earlier while the lab was fine.
            #
            # Only two outcomes are worth a message: time held for discovery (which reports
            # for itself when it actually skips), and stopping with measurable time left and
            # nothing to spend it on - which is real waste.
            if not held and left > UNIT_COST_S * 2:
                # one line, so a test can match the sentence rather than guess at wrapping
                msg = ("stopped measuring early after %.0fs: %.0fs left and nothing "
                       "queued to spend it on") % (budget - left, left)
                lines.append(msg)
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

    # DISCOVERY SECOND, before the bookkeeping. The sweep and the subtitle pass are the
    # only steps that find something new to measure; the failover check, the served-surface
    # check and the report render are housekeeping. Running discovery last meant it spent
    # 78s of housekeeping before it got a turn, and it lost - 20 of 40 ticks skipped it.
    sweep_ran = False
    # SOURCE SWEEP FIRST. It is the higher-yield step: every `src_*` lead in the backlog
    # came from here, and those built most of the rule families. It runs before the
    # subtitle pass because the two cannot both fit in one tick (90s + 60s > the ~132s
    # left after measurement), so the order is what decides who gets the budget.
    if cfg.get("sources_enabled", True):
        # ASK WHETHER IT IS DUE BEFORE ASKING WHETHER THERE IS TIME. The budget check ran
        # first, so a sweep that was throttled - and would have cost nothing - was reported
        # as "skipped for lack of budget". Measured 2026-12-09: a tick using 194s of its 210s
        # printed "skipped source sweep: 53s left" for a sweep that was not due anyway, which
        # reads as the lab running out of time to discover when in fact it was not time yet.
        _sweep_due = True
        try:
            _sweep_due = sources.due(float(cfg.get("sources_interval_h") or 2.0))
        except Exception:
            _sweep_due = True
        if not _sweep_due:
            pass                     # digest() will say "not due yet" with the interval
        elif _remaining(started, budget) < 90:
            lines.append("skipped source sweep: %.0fs left" % _remaining(started, budget))
        else:
            try:
                found = sources.digest(
                    max_new=int(cfg.get("sources_max_new", 4) or 4),
                    hours=float(cfg.get("sources_interval_h") or 2.0))
                if found.get("queued"):
                    lines.append("found %d new idea(s): %s"
                                 % (len(found["queued"]),
                                    ", ".join(q["name"][:34] for q in found["queued"][:3])))
                for why in (found.get("unavailable") or {}).items():
                    lines.append("could not read %s: %s" % why)
                # A throttled pass is not a failed search. Without this line "no ideas" was
                # ambiguous between "nothing new exists" and "not due yet", and 40 silent
                # ticks were read as the former when almost all were the latter.
                if found.get("throttled") and not found.get("queued"):
                    lines.append("source sweep not due yet: %s" % found["throttled"])
                # A THROTTLED sweep spent nothing, so it must not claim the budget. Setting
                # the flag before this check made a not-due sweep starve the subtitles -
                # the exact failure this ordering was meant to fix, inverted.
                else:
                    sweep_ran = True
                    # A sweep that RAN and queued nothing was also silent, which is the
                    # third way "no ideas" could mean three different things. Say how many
                    # candidates were examined so "nothing new" is distinguishable from
                    # "never ran".
                    if not found.get("queued"):
                        counts = found.get("counts") or {}
                        unread = found.get("unavailable") or {}
                        if unread:
                            lines.append("source sweep read nothing: %s"
                                         % "; ".join("%s %s" % (k, str(v)[:60])
                                                     for k, v in unread.items()))
                        else:
                            lines.append("source sweep ran, nothing new (%d candidate(s) "
                                         "already known)" % int(counts.get("considered") or 0))
            except Exception as exc:
                lines.append("source sweep failed: %s" % exc)

    # Subtitle mining: network. Yields to a sweep that actually ran this tick - the two
    # need 150s together and only ~132s exist, so whichever runs first wins. A throttled
    # sweep returns immediately, which is why most ticks reach this line with budget.
    if cfg.get("youtube_enabled", True):
        # ASK WHETHER IT IS DUE FIRST HERE TOO. The source branch above was fixed to check
        # due-ness before budget; this branch kept the old order, so a fire that used 164s of
        # its 210s printed "skipped subtitle mining: 46s left" for subtitles that were 3.2h
        # into a 6h interval and could not have run. Measured 2026-12-09 03:31.
        _yt_due = True
        try:
            _yt_due = youtube.due(float(cfg.get("youtube_interval_h") or 6.0))
        except Exception:
            _yt_due = True
        if not _yt_due:
            pass                     # nothing to say: a 6h pass is not due every 2 minutes
        elif sweep_ran:
            lines.append("skipped subtitle mining: the source sweep used this tick's "
                         "discovery budget")
        elif _remaining(started, budget) < 60:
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


    # Copy-trading discovery: network, and the most expensive optional step here (it
    # probes wallets one at a time). So it rides its own long interval and yields to
    # everything that measures. A finding is a CANDIDATE address, never a position.
    try:
        if cfg.get("copytrade_enabled", True):
            from vision_lab import copytrade as _ct
            _ct_due = _ct.due(float(cfg.get("copytrade_interval_h") or 12.0))
            if _ct_due and (sweep_ran or _remaining(started, budget) < 150):
                pass                       # measurement and the sweep come first
            elif _ct_due:
                found = _ct.scan(top=int(cfg.get("copytrade_top") or 12),
                                 want=int(cfg.get("copytrade_want") or 3))
                if found.get("candidates"):
                    lines.append("copytrade: %d wallet(s) passed of %d probed - %s"
                                 % (found["kept"], found["probed"],
                                    ", ".join(c["address"][:12]
                                              for c in found["candidates"][:3])))
                elif found.get("probed"):
                    lines.append("copytrade: probed %d wallet(s), none passed the screen"
                                 % found["probed"])
    except Exception as exc:
        lines.append("copytrade scan failed: %s" % exc)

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

    # The served surface: is a LIVE process still serving an older table? This tick's
    # own modules were just imported from disk, so it can never be the stale one - the
    # question only has an answer about *other* processes, which is why it reads their
    # load-time rows rather than a shared stamp. Announced once per distinct gap: a
    # host stays stale for hours and the same sentence every two minutes is noise.
    try:
        surf = areas.stale_hosts()
        notice = config.DATA / "surface_notice.json"
        prev = {}
        if notice.exists():
            try:
                prev = json.loads(notice.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                prev = {}
        line = areas.stale_notice(surf)
        if line and prev.get("line") != line:
            lines.append(line)
            config.write_json_atomic(notice, {"line": line})
        elif not line and prev and not prev.get("cleared"):
            config.write_json_atomic(notice, {"cleared": True})
    except Exception as exc:
        lines.append("surface check failed: %s" % exc)

    # THE TICK DOES NOT RENDER REPORTS. This was the wrong division of labour and it took
    # six rounds to see it plainly: a 75s HTML render inside a 210s measurement budget, on
    # a fire that also wants the sweep. Every previous fix - reserve the time, gate on
    # cadence, make the reserve conditional, make the render faster - was treating the
    # symptom of a job doing work that belongs to another job.
    #
    # The agent job (hourly, see cron c6dfc5f7599e) owns `btc_write_reports` and has the
    # budget for it. The tick's job is to MEASURE and to keep the registry honest. So the
    # tick now reports staleness instead of fixing it: if the page has not been rendered in
    # far longer than the agent's schedule, that is worth one line - because it means the
    # agent job is not running, which the owner needs to know.
    try:
        stamp = config.DATA / "reports_stamp.json"
        age_h = 1e9
        if stamp.exists():
            try:
                at = json.loads(stamp.read_text(encoding="utf-8")).get("at")
                if at:
                    age_h = (datetime.now(timezone.utc)
                             - datetime.fromisoformat(at)).total_seconds() / 3600.0
            except (json.JSONDecodeError, OSError):
                pass
        # the agent job runs hourly; this many hours of silence means it is not running.
        # ONCE PER DISTINCT AGE BUCKET, not every fire: a stale page stays stale for hours
        # and the identical sentence every 4 minutes is what filled the delivery queue
        # before. The bucket is the whole hour, so the owner is told at 2h, 3h, 4h - each a
        # new fact - and not 15 times inside one of them.
        if age_h > REPORT_STALE_H:
            notice = config.DATA / "reports_stale_notice.json"
            bucket = int(age_h)
            prev = {}
            if notice.exists():
                try:
                    prev = json.loads(notice.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    prev = {}
            if prev.get("bucket") != bucket:
                lines.append("reports last rendered %dh ago - the hourly agent job is not "
                             "keeping them current" % bucket)
                config.write_json_atomic(notice, {"bucket": bucket})
        else:
            # recovered: clear the notice so the next lapse speaks immediately
            notice = config.DATA / "reports_stale_notice.json"
            if notice.exists():
                try:
                    notice.unlink()
                except OSError:
                    pass
    except Exception as exc:
        lines.append("report staleness check failed: %s" % exc)


    out = "\n".join(x for x in lines if x)
    if out:
        print(out)
    return 0
