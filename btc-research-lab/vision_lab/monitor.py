"""Should the research *agent* wake right now? The cron monitor's brain.

Cron runs the agent only when the monitor's output changes, so the signature must
change while work is pending and stay byte-identical while it is not:

    paused                         -> the loop is paused
    busy                           -> this job's own run is in flight elsewhere
    busy other                     -> another session (desktop/CLI) is mid-turn
    steady                         -> an agent area was worked in the last hour
    steady sweep_at=<utc>          -> the queue is empty and the discovery sweep is
                                      not due yet; the moment it opens is printed
                                      once, never counted down
    due <area> ideas=<n> wait=<h>h -> work is pending, nobody has worked for <h>h
    due unassigned ideas=<n>       -> queued work exists but nobody owns it
    needs-idea <bucket>            -> the backlog is empty; re-research every 3h

The first version printed the queued idea names, which only change when the agent
consumes one — so a stalled agent could never un-stall itself (three consecutive
`no_change` ticks in the log). `wait=` now counts on its own, so a run that fails
or does nothing is retried in an hour instead of being suppressed forever, and
`areas.touch()` (called from btc_selfdev log) resets it when work lands.

This lives in the plugin, in the `scheduling` area, so the agent can improve its
own wake-up logic. The file under ~/.hermes/scripts is a two-line shim because
Hermes only accepts monitor scripts from that directory.

The gate must exclude the fire it is evaluating. The monitor runs inside the
gateway that owns the fire, and that fire's ledger row is already `running` when
this code runs, so "any running row = busy" reports itself as a rival forever
(2026-11-30 22:44 -> dead: every fire aborted in ~12s, `busy <own id>`). Rows are
discounted only when the pid is one of our ancestors AND the claim is
SELF_FIRE_GRACE_SECONDS old or newer; anything else still shuts the gate, and an
unreadable process table fails closed.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import sqlite3

from . import areas, config

_MONITOR_STARTED_AT = time.time()

IDLE_GRACE_HOURS = 0.5          # do not re-wake sooner than this after real work
RETRY_BUCKET_SECONDS = 15 * 60  # while work is pending, re-ask every cron tick
IDEA_BUCKET_SECONDS = 3 * 3600  # re-research cadence when the backlog is empty
# A wake is a request for the NEXT run, not a standing order. It used to be the
# latter: `request_wake` stamps a nonce and never expires it, so a stamp written
# on 2026-12-01 ("verify a scheduled agent run end-to-end") was still opening the
# gate on 2026-12-08 — `wake=3` appeared in every signature for seven days, cut
# through the idle grace (so the gate said `due discovery ideas=1 wait=0h` seconds
# after the discovery area had been worked), and, once the queue emptied, forced
# `discover` while `sources.digest` answered `throttled 3.4h`: the same wasted wake
# the 6-hour sweep interval had just been introduced to stop, re-entering through
# the nonce door. A wake older than this is stale and does not open the gate.
WAKE_TTL_HOURS = 1.0
def _wake_path():
    """Resolved at call time so tests (and profiles) can point config.DATA elsewhere."""
    return config.DATA / "AGENT_WAKE.json"


def _json(name: str, default):
    path = config.DATA / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _parse_ts(ts: str | None) -> float | None:
    """Epoch seconds for a ledger timestamp, or None when unparseable/absent."""
    if not ts:
        return None
    try:
        then = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return then.timestamp()


def _hours_since(ts: str | None, now: datetime) -> float:
    if not ts:
        return 1e6
    try:
        then = datetime.fromisoformat(ts)
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return max(0.0, (now - then).total_seconds() / 3600.0)
    except ValueError:
        return 1e6


def request_wake(reason: str = "") -> int:
    """Ask the monitor to change its signature, so the next tick wakes the agent.

    Without this, "the agent should run now" has no expression: the gate only
    fires when its own counters move. The chip and `lab.py wake` both use it.
    """
    path = _wake_path()
    nonce = 0
    if path.exists():
        try:
            nonce = int(json.loads(path.read_text(encoding="utf-8")).get("nonce") or 0)
        except (json.JSONDecodeError, OSError, ValueError):
            nonce = 0
    nonce += 1
    path.write_text(json.dumps({"nonce": nonce, "reason": reason[:120],
                                "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}),
                    encoding="utf-8")
    return nonce


# How often an empty queue asks for a fresh sweep. This MUST match the interval the
# sweep itself enforces, and it used to be a hard-coded 30 minutes against the sweep's
# 6 hours: the gate asked for discovery 12 times for every sweep it could actually
# have, so eleven agent wakes in a row were handed a work order their own tool
# refused. Measured 2026-12-07 on this host: the last three discovery wakes read
# `throttled 1.7h since the last sweep` and produced no sweep at all.
#
# Fixed two ways, because either alone leaves the gap open: the bucket now reads the
# sweep's own interval from config (so the two numbers cannot drift apart), and the
# branch below refuses to name discovery as the work order unless the sweep's own
# on-disk stamp says a sweep is genuinely possible now. `steady` is the honest
# answer while it is not - the signature flips to `discover` on its own the moment
# `sources.digest` records a sweep old enough to replace, so nothing is suppressed.
DISCOVER_BUCKET_SECONDS = int(config.DISCOVER_SWEEP_INTERVAL_H * 3600)
# The interval itself, captured at import. Not read from `config` at call time: the
# monitor tests swap `monitor.config` for a two-field stand-in (path fixtures only),
# and a call-time attribute lookup would then raise instead of answering. A number
# that both this gate and `sources.digest` must agree on belongs in one place, and
# this is this module's copy of it.
SWEEP_INTERVAL_H = float(config.DISCOVER_SWEEP_INTERVAL_H)


def _sweep_due() -> tuple[bool, float | None, str | None]:
    """May `sources.digest` run right now? Read its own stamp, not a guess.

    Read from `data/source_state.json` with the stdlib rather than importing
    `sources`: the monitor runs under the cron store interpreter by design, and
    `sources` pulls in the analysis stack. `last_digest` is the same field
    `digest()` checks, so the two cannot disagree about whether a sweep is due.

    The third element is the absolute UTC moment the sweep opens. It is returned
    so the idle signature can name WHEN rather than counting down to it: a
    countdown re-renders on every tick and each re-render is a wake.
    """
    st = _json("source_state.json", {}) or {}
    last = st.get("last_digest")
    if not last:
        return True, None, None      # never swept: a sweep is always possible
    try:
        then = datetime.fromisoformat(str(last))
    except ValueError:
        return True, None, None      # unreadable stamp: do not withhold the work
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    age_h = (datetime.now(timezone.utc) - then).total_seconds() / 3600.0
    opens = then + timedelta(hours=SWEEP_INTERVAL_H)
    due_at = opens.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    return age_h >= SWEEP_INTERVAL_H, age_h, due_at


def _wake_nonce() -> int:
    """The nonce of a wake that is still live, or 0.

    A wake opens the gate exactly once, for a short while. Reading only the
    number made it permanent: the 2026-12-01 stamp was still cutting through the
    idle grace on 2026-12-08 and re-naming empty-queue work as `discover` that
    `sources.digest` then refused as `throttled`. A stamp with no readable time,
    or one older than WAKE_TTL_HOURS, is not a wake.
    """
    path = _wake_path()
    if not path.exists():
        return 0
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        nonce = int(doc.get("nonce") or 0)
    except (json.JSONDecodeError, OSError, ValueError, AttributeError):
        return 0
    if not nonce:
        return 0
    at = doc.get("at") if isinstance(doc, dict) else None
    if not at:
        return 0
    try:
        then = datetime.fromisoformat(str(at))
    except ValueError:
        return 0
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    age_h = (datetime.now(timezone.utc) - then).total_seconds() / 3600.0
    if age_h < 0 or age_h > WAKE_TTL_HOURS:
        return 0
    return nonce


HERMES_HOME = config.LAB.parent.parent
EXECUTIONS = HERMES_HOME / "cron" / "executions.db"
JOBS = HERMES_HOME / "cron" / "jobs.json"
# Every gateway session that is mid-turn holds a row here, whether or not it was
# started by cron. This is the only place a desktop session is visible at all.
STATE_DB = HERMES_HOME / "state.db"
AGENT_JOB = "BTC lab agent"

# A turn lease lasts about five minutes. A row that claims more than this is a
# leftover from a gateway that died, not a live writer: honouring it would shut
# the gate forever, which is the one failure this check must not create.
LEASE_MAX_SECONDS = 900

# A fire's ledger row is claimed about a second before the monitor runs for that
# same fire, so a row this fresh and owned by our own process tree *is* the fire
# being evaluated, not a competitor. The bound is the scheduler's own 600s
# inactivity watchdog: older than that, an ancestor-owned row is either a wedged
# claim or a rival fire, and shutting the gate is the safe direction.
SELF_FIRE_GRACE_SECONDS = 600


def _process_table() -> dict[int, int]:
    """{pid: ppid} for every live process. Stdlib only: cron runs this under the
    store interpreter, which has no psutil."""
    table: dict[int, int] = {}
    import os
    import sys

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            TH32CS_SNAPPROCESS = 0x00000002

            class _PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
            k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
            k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if not snap or snap == ctypes.c_void_p(-1).value:
                return {}
            try:
                entry = _PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                ok = k32.Process32FirstW(snap, ctypes.byref(entry))
                while ok:
                    table[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                    ok = k32.Process32NextW(snap, ctypes.byref(entry))
            finally:
                k32.CloseHandle(snap)
        except Exception:
            return {}
        return table

    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open("/proc/%s/stat" % name, "rb") as fh:
                    data = fh.read().decode("utf-8", "replace")
                # comm may contain spaces/parens: split after the LAST ')'
                table[int(name)] = int(data.rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
    except OSError:
        return {}
    return table


def ancestors(pid: int | None = None) -> set[int]:
    """Every live ancestor pid of ``pid`` (default: this process)."""
    import os

    table = _process_table()
    if not table:
        return set()
    seen: set[int] = set()
    cur = os.getpid() if pid is None else int(pid)
    for _ in range(64):
        parent = table.get(cur)
        if not parent or parent in seen or parent == cur:
            break
        seen.add(parent)
        cur = parent
    return seen


def _running_rows(job_id: str) -> list[dict]:
    """Every running ledger row for the job, newest first."""
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % EXECUTIONS.as_posix(), uri=True)
        try:
            columns = {r[1] for r in conn.execute("pragma table_info(executions)")}
            pid_col = "pid" if "pid" in columns else "null"
            rows = conn.execute(
                "select id, claimed_at, %s from executions"
                " where job_id=? and status='running' order by rowid desc" % pid_col,
                (job_id,)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [{"id": r[0], "since": r[1], "pid": r[2]} for r in rows]


def running_run() -> dict | None:
    """The live execution of the agent job that is NOT this fire, if any.

    The scheduler already refuses to overlap its own fires, but a manual
    `hermes cron run` does not, and two agent sessions editing the same plugin is
    exactly how a change gets rolled back under another change's feet. The gate is
    consulted before the session starts, so `busy` is the cheapest possible lock.

    The monitor is itself a subprocess of the gateway that owns the fire it is
    evaluating, and that fire's ledger row is already `running` by the time this
    runs. A naive "any running row = busy" therefore counts the fire's own claim as
    a competitor and the gate never opens again (2026-11-30: every 15m fire from
    22:44 aborted itself in ~12s). So the newest row is discounted when it belongs
    to one of our own ancestors AND was claimed within SELF_FIRE_GRACE_SECONDS;
    anything older is a live session in this gateway and still shuts the gate.
    """
    if not JOBS.exists() or not EXECUTIONS.exists():
        return None
    try:
        jobs = json.loads(JOBS.read_text(encoding="utf-8")).get("jobs", [])
    except (json.JSONDecodeError, OSError):
        return None
    job = next((j for j in jobs
                if (j.get("name") or "").strip().lower() == AGENT_JOB.lower()), None)
    if not job:
        return None

    rows = _running_rows(str(job.get("id") or ""))
    if not rows:
        return None
    own = ancestors()
    # "Is this row my own fire?" is claimed-before-I-started-but-not-long-before.
    # Age cannot be measured against `now` (a long agent run would drift past the
    # grace and the gate would slam shut mid-session); it is measured against this
    # module's import time, which is seconds after the fire's claim.
    since = _parse_ts(rows[0].get("since"))
    mine = bool(
        rows[0].get("pid") in own
        and since is not None
        and -60.0 <= (_MONITOR_STARTED_AT - since) <= SELF_FIRE_GRACE_SECONDS
    )
    if mine:
        rows = rows[1:]
    return rows[0] if rows else None


def foreign_turn() -> dict | None:
    """A session that is mid-turn in this gateway and did NOT come from this job.

    The ledger above only knows cron fires. A desktop (or CLI) session started in
    the same gateway holds no ledger row at all, so on 2026-12-04 a desktop session
    wrote this plugin tree, ran its own backtests and committed all of it as
    8861a9b while a cron fire held the gate - `_running_rows` could not see it and
    the gate stayed open. Every session turn, whichever surface it came from, takes
    a row in `state.db:session_turn_leases`.

    Rows are dropped when they name this job's own id (a cron fire is already
    covered by the ledger, and this fire would otherwise shut its own gate) and
    when the claim is older than LEASE_MAX_SECONDS (a gateway that died mid-turn
    must not wedge the lab permanently). An unreadable database returns nothing:
    the ledger check still runs, and a lease table that cannot be read must not be
    reported as a competing writer.
    """
    if not STATE_DB.exists():
        return None
    now = time.time()
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % STATE_DB.as_posix(), uri=True,
                               timeout=2.0)
        try:
            rows = conn.execute(
                "select conversation_id, holder, acquired_at, expires_at"
                " from session_turn_leases").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    for conv, holder, acquired, expires in rows:
        holder = holder or ""
        # Any cron fire in this gateway is either this job (covered by the ledger
        # above, and its own claim must not shut its own gate) or the two-minute
        # research tick, which is a script that touches no source file. Counting
        # those would flap the gate shut for roughly half of every 2-minute cycle.
        # The holder format is `pid=N:turn=...:cron:<job>:<exec>:...:platform=cron`.
        if ":cron:" in holder or "platform=cron" in holder:
            continue
        try:
            live_for = now - float(acquired)
        except (TypeError, ValueError):
            continue
        if live_for < 0 or live_for > LEASE_MAX_SECONDS:
            continue
        try:
            if float(expires) < now:
                continue
        except (TypeError, ValueError):
            continue
        return {"id": str(conv)[:8], "holder": holder[:40], "seconds": int(live_for)}
    return None


def signature() -> str:
    if (config.DATA / "PAUSE").exists():
        return "paused"

    # A fixed word, never the id. The signature exists to answer "did the state
    # change", and cron treats every change as a wake; both ids churn on their own.
    # The foreign conversation id changes whenever a different desktop/CLI session
    # takes a turn (measured 2026-12-08: -6b -> -46 -> -6b across three fires, each
    # one waking the agent to answer SILENT while two sessions held leases), and a
    # run id changes with every fire. Leaving the busy state is what opens the
    # gate: the next answer is a different string, so no id is needed to detect it.
    # A foreign turn is checked first so an own row that stops being discounted
    # after SELF_FIRE_GRACE_SECONDS cannot alternate between two busy words while a
    # foreign session is still live.
    foreign = foreign_turn()
    if foreign:
        # Same answer, different reason: a session that is not this job is mid-turn
        # in this gateway and may be editing the same tree.
        return "busy other"

    live = running_run()
    if live:
        # stable while it runs: the retry bucket must not open the gate on top of it
        return "busy"

    now = datetime.now(timezone.utc)
    state = areas.load()
    ideas = _json("research_backlog.json", [])

    queued: dict[str, int] = {}
    stray: list[str] = []
    for idea in ideas:
        if (idea.get("kind") or "plugin") != "plugin":
            continue
        if (idea.get("status") or "queued") != "queued":
            continue
        # Never invent an owner. Filing a blank area under "validation" made a
        # mis-filed job bill validation for work it did not own (2026-12-02, two
        # execution-model tasks), and an unrecognised name cannot be worked at
        # all - `verify(area=...)` refuses an unknown area - so counting it would
        # be a work order nobody can execute. Both are surfaced as unassigned.
        area = (idea.get("area") or "").strip()
        if area in areas.AGENT_AREAS:
            queued[area] = queued.get(area, 0) + 1
        elif area not in areas.AREAS:
            # a known loop-owned area (strategy) is worked by the tick, not me
            stray.append(idea.get("name") or "?")

    # Work the area cannot touch is not overdue work, it is a broken order. Count
    # it apart so the gate names the real fault instead of billing an area for a
    # job `verify(area=...)` would refuse (2026-12-02: both pending
    # execution-model orders named files no area owned).
    blocked = areas.unworkable_orders(ideas)
    for row in blocked:
        area_name = row["area"]
        if area_name in queued:
            queued[area_name] -= 1
            if queued[area_name] <= 0:
                queued.pop(area_name)

    nonce = _wake_nonce()
    if not queued and not stray and not blocked:
        # An empty queue is not a reason to idle: finding ideas is the lab's first
        # job, and the discovery sweep is a work order like any other. The bucket
        # keeps it from re-firing every 2 minutes when a sweep comes back empty.
        #
        # But only ask for a sweep that the sweep will actually run. The bucket was
        # 30 minutes against the sweep's own 6-hour interval, so the gate named
        # `discover` four times an hour and `sources.digest` answered `throttled`
        # eleven times out of twelve - an agent wake spent on an order its own tool
        # refuses. When the sweep is not due yet, the honest answer is `steady`; the
        # moment it opens is printed because a silent idle is indistinguishable from
        # a stuck one.
        #
        # That moment, not the remaining time. The countdown (`sweep_in=5.5h`, one
        # decimal) re-rendered every six minutes, and every re-render is a DIFFERENT
        # signature - so the gate fired the agent for its own stopwatch. Measured on
        # this host 2026-12-08: the last three wakes on the record (10:34, 10:52,
        # 11:08) all opened on `steady sweep_in=1.6h / 1.3h / 1.0h` and all three
        # replied SILENT; simulated across one non-due hour at the scheduler's own
        # 2-minute cadence the signature took NINE distinct values and changed eight
        # times, i.e. roughly ten wakes an hour spent reporting that nothing had
        # happened. A SILENT reply delivers nothing, so the owner never even saw the
        # diffs: the whole cost was tokens, not information. The absolute time is
        # constant for the entire wait, so the idle state is now byte-identical until
        # the sweep genuinely opens (which flips the branch to `discover` on its own).
        #
        # An explicit wake (`monitor.request_wake`) still opens the gate: that is a
        # caller asking for a sweep out of band, and the sweep can be forced.
        due, _age_h, due_at = _sweep_due()
        if not due and not nonce:
            # `due_at` is set for every not-due answer: not being due means the stamp
            # parsed. No countdown fallback exists because a countdown *is* the defect
            # being removed here.
            return "steady sweep_at=%s" % (due_at or "unknown")
        import time
        bucket = int(time.time() // DISCOVER_BUCKET_SECONDS)
        return "discover bucket=%d%s" % (bucket, " wake=%d" % nonce if nonce else "")
    if blocked and not queued and not stray:
        # Nothing executable is pending; the queue is full of orders that cannot
        # be filled. That is a scheduling fault with its own signature, so it
        # cannot be silently read as "the backlog is empty, go discover".
        names = ",".join(sorted(r["name"] for r in blocked))[:80]
        return "unworkable block=%s wake=%d" % (names, nonce) if nonce else \
               "unworkable block=%s" % names

    last_any = max((state.get(a, {}).get("last") for a in areas.AGENT_AREAS),
                   key=lambda ts: ts or "", default=None)
    if not last_any:
        # never worked: count from the oldest pending idea so the clock advances
        last_any = min((i.get("added") for i in ideas if i.get("added")), default=None)
    idle_hours = _hours_since(last_any, now)
    if idle_hours < IDLE_GRACE_HOURS and not _wake_nonce():
        return "steady"

    # Unassigned work still changes the signature, so it cannot be quietly
    # swallowed by the discovery bucket the way the old fallback did: a queued
    # row nobody can work is a scheduling fault, and the fix is to file it.
    area = "unassigned" if not queued else min(
        queued, key=lambda a: state.get(a, {}).get("last") or "")
    count = len(stray) if area == "unassigned" else queued[area]
    # The bucket makes a pending work order re-fire on its own every tick. Without
    # it, a run that dies mid-flight (claim lost, gateway restart) consumes the one
    # signature change and the agent is suppressed until the hour counter flips --
    # which is exactly how three 15-minute ticks passed doing nothing.
    import time
    bucket = int(time.time() // RETRY_BUCKET_SECONDS)
    return "due %s ideas=%d wait=%dh retry=%d%s" % (
        area, count, int(idle_hours), bucket,
        " wake=%d" % nonce if nonce else "")


def main() -> int:
    print(signature())
    return 0
