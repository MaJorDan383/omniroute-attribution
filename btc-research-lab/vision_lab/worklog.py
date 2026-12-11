"""What is the lab doing right now, and what did it just do?

One read-only view over state that already exists — no new bookkeeping:

* the cron ledger (`cron/executions.db`) says whether an agent run is live and
  how the last ones ended, including the failures the output files hide;
* `data/selfdev_log.jsonl` says what each completed change was and what it
  measured;
* `git log` says what actually landed;
* `areas` says which area is stale and how much budget it has spent;
* the monitor signature says what the next wake-up will be told to do.

`lab.py work` prints it as text, `--json` for machines, and the chip turns the
live run into a working indicator on the status bar.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timezone

from . import areas, config, monitor

HERMES_HOME = config.LAB.parent.parent          # .../plugins/<lab> -> .../hermes
CRON = HERMES_HOME / "cron"
JOBS = CRON / "jobs.json"
EXECUTIONS = CRON / "executions.db"
AGENT_JOB_NAME = "BTC lab agent"


def _jobs() -> list[dict]:
    if not JOBS.exists():
        return []
    try:
        return json.loads(JOBS.read_text(encoding="utf-8")).get("jobs", [])
    except (json.JSONDecodeError, OSError):
        return []


def agent_job() -> dict | None:
    jobs = _jobs()
    for job in jobs:
        if (job.get("name") or "").strip().lower() == AGENT_JOB_NAME.lower():
            return job
    return None


def executions(limit: int = 6) -> list[dict]:
    job = agent_job()
    if not job or not EXECUTIONS.exists():
        return []
    rows: list[dict] = []
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % EXECUTIONS.as_posix(), uri=True)
        try:
            cur = conn.execute(
                "select status, claimed_at, finished_at, error, source from executions "
                "where job_id=? order by rowid desc limit ?", (job.get("id"), limit))
            for status, claimed, finished, error, source in cur.fetchall():
                rows.append({"status": status, "claimed": claimed, "finished": finished,
                             "error": error, "source": source,
                             "seconds": _seconds(claimed, finished)})
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return rows


def _seconds(start: str | None, end: str | None) -> float | None:
    if not start:
        return None
    try:
        a = datetime.fromisoformat(start)
        b = datetime.fromisoformat(end) if end else datetime.now(timezone.utc)
        return round((b - a).total_seconds(), 1)
    except ValueError:
        return None


def selfdev(limit: int = 5) -> list[dict]:
    path = config.DATA / "selfdev_log.jsonl"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:][::-1]


def commits(limit: int = 5) -> list[str]:
    try:
        out = subprocess.run(["git", "log", "--oneline", "-%d" % limit], cwd=config.LAB,
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [ln for ln in out.splitlines() if ln.strip()]


def backlog() -> dict:
    path = config.DATA / "research_backlog.json"
    empty = {"queued": 0, "done": 0, "by_area": {}, "unassigned": 0}
    if not path.exists():
        return dict(empty)
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return dict(empty)
    queued = [r for r in rows if (r.get("status") or "queued") == "queued"]
    by_area: dict[str, int] = {}
    unassigned = 0
    for row in queued:
        # Never invent an owner here either. This fallback filed a blank-area row as
        # validation work, so the snapshot the owner reads reported a queue that was
        # somebody else's (2026-12-02).
        key = (row.get("area") or "").strip()
        if not key:
            unassigned += 1
            continue
        by_area[key] = by_area.get(key, 0) + 1
    return {"queued": len(queued), "done": sum(1 for r in rows if r.get("status") == "done"),
            "by_area": by_area, "unassigned": unassigned}


def snapshot() -> dict:
    runs = executions()
    live = next((r for r in runs if r["status"] == "running"), None)
    state = areas.load()
    worked = max((v.get("last") or "" for v in state.values()), default="")
    return {
        "now": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "monitor": monitor.signature(),
        "live_run": live,
        "recent_runs": runs[:5],
        "next_area": areas.next_area(),
        "last_work": worked or None,
        "areas": [{k: row[k] for k in ("area", "owner", "runs", "runs_last_hour",
                                       "budget_per_hour", "last")}
                  for row in areas.status()],
        "backlog": backlog(),
        "changes": selfdev(),
        "commits": commits(),
        "tested": _tested(),
    }


def _tested() -> int | None:
    """How many *distinct* experiments the registry holds.

    Counting lines counted repeats: 2,097 rows were 363 real measurements, and the
    screen said 2,097. `research.load()` already drops rows flagged as duplicates, so
    that is the number a person can act on.
    """
    try:
        from . import research
        return len(research.load())
    except Exception:
        return None


def _minutes(seconds) -> str:
    try:
        s = float(seconds or 0)
    except (TypeError, ValueError):
        return "an unknown time"
    if s < 60:
        return "%d seconds" % round(s)
    if s < 3600:
        return "%d minutes" % round(s / 60)
    return "%.1f hours" % (s / 3600)


def _when(ts: str | None) -> str:
    if not ts:
        return "not yet"
    stamp = ts[:16].replace("T", " at ")
    return stamp


def _plain_note(note: str) -> str:
    """Soften a change note's shorthand without hiding what moved.

    Change notes stay somewhat technical on purpose — they are the audit trail, and a
    note that conceals what changed is worse than one that needs a second read. The
    layman-facing sentences live in the status lines and in `plain.verdict`.
    """
    for old, new in ((" measured=", " — the numbers were: "),
                     ("gross_r", "profit before fees"),
                     ("net_r", "profit after fees"),
                     ("COST DEFAULT", "fee setting")):
        note = note.replace(old, new)
    return note[:240]


def render(snap: dict) -> str:
    """The screen you read: plain sentences, with the technical detail available via --json."""
    out = []
    live = snap.get("live_run")
    if live:
        out.append("Right now: I am working (for %s, since %s)."
                   % (_minutes(live.get("seconds")), _when(live.get("claimed"))))
    else:
        out.append("Right now: nothing is running. I am waiting.")

    monitor = (snap.get("monitor") or "").strip()
    if monitor.startswith("busy"):
        out.append("Next: I will not start a second run on top of one that is still going.")
    elif monitor.startswith("paused"):
        out.append("Next: research is paused until you resume it.")
    elif monitor.startswith("steady"):
        out.append("Next: nothing to do until the work I just finished needs a follow-up.")
    elif monitor.startswith("discover"):
        out.append("Next: the queue of untried ideas is empty, so my next run will go "
                   "looking for new ones in the published strategy libraries.")
    elif monitor.startswith("unworkable"):
        out.append("Next: my queue holds only jobs that name code no work area is "
                   "allowed to edit, so I cannot start any of them until the queue is fixed.")
    elif monitor.startswith("due"):
        out.append("Next: a piece of work is overdue, so my next run will pick it up.")

    bl = snap.get("backlog") or {}
    area_names = {"families": "turning ideas into testable rules",
                  "validation": "checking the results are honest",
                  "execution-model": "how orders actually fill",
                  "confidence": "how much to trust a signal",
                  "reporting": "the reports you read",
                  "scheduling": "the automation itself",
                  "alerting": "when I message you",
                  "doctrine": "the rules I hold myself to",
                  "strategy": "trade rules"}
    queued = bl.get("by_area") or {}
    unassigned = int(bl.get("unassigned") or 0)
    if queued or unassigned:
        parts = ["%d on %s" % (n, area_names.get(a, a)) for a, n in sorted(queued.items())]
        if unassigned:
            parts.append("%d with no owner yet" % unassigned)
        out.append("Waiting in my queue: %d jobs — %s."
                   % (bl.get("queued", 0), ", ".join(parts)))
    else:
        out.append("My queue is empty: %d jobs finished so far." % bl.get("done", 0))
    out.append("Tested so far: %s combinations of rule, timeframe, stop distance and "
               "fee assumption." % snap.get("tested"))
    if snap.get("recent_runs"):
        out.append("")
        out.append("My last few working sessions:")
        for r in snap["recent_runs"]:
            status = {"completed": "finished", "running": "still going",
                      "failed": "broke off", "missed": "was skipped",
                      "unknown": "was interrupted"}.get(r["status"], r["status"])
            err = (r.get("error") or "").lower()
            if "claim" in err or "restarted" in err or "owner exited" in err:
                tail = " — another session started on top of it, so its work was dropped"
            elif err:
                tail = " — it stopped early"
            else:
                tail = ""
            out.append("  %s, after %s%s." % (status, _minutes(r.get("seconds")), tail))
    if snap.get("changes"):
        out.append("")
        out.append("What I changed, newest first:")
        for c in snap["changes"]:
            out.append("  %s: %s" % (_when(c.get("ts")),
                                     _plain_note((c.get("note") or "").strip())))
    if snap.get("commits"):
        out.append("")
        out.append("Saved versions (newest first):")
        out.extend("  " + line for line in snap["commits"])
    return "\n".join(out)


def main(as_json: bool = False) -> int:
    snap = snapshot()
    print(json.dumps(snap, indent=1) if as_json else render(snap))
    return 0
