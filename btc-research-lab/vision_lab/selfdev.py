"""Self-modification with guard rails.

The plugin is allowed to improve its own code, but only through this protocol:

    begin(note) ─► edit ─► verify() ─► log(note, result)
                    │
                    └─ verify fails ─► rollback()

`verify` runs the regression suite and the plugin validator, and it refuses to
report success if the suite got *weaker* than its recorded baseline (a rule that
passes by deleting its own tests is not a fix).

Scope: this guards the plugin tree. The operator may also change the research
repo, the cron jobs and the method itself — those are git-backed too, so the same
checkpoint/verify/rollback discipline applies, it just has to be driven with git
directly.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import areas, config

PLUG = config.LAB
TESTS = PLUG / "tests_regress.py"
LEDGER = config.DATA / "selfdev_log.jsonl"
BASELINE = config.DATA / "selfdev_baseline.json"


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(PLUG), capture_output=True, text=True)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dirty() -> list[str]:
    """Changed files, ignoring runtime state under data/ (it changes every tick)."""
    rows = []
    for ln in _git("status", "--porcelain").stdout.splitlines():
        if not ln.strip():
            continue
        path = ln[3:].strip().strip('"')
        if path.startswith("data/") or "/data/" in path:
            continue
        rows.append(ln)
    return rows


def status() -> dict:
    head = _git("log", "-1", "--oneline").stdout.strip()
    dirty = _dirty()
    return {"plugin": str(PLUG), "head": head, "dirty_files": dirty,
            "clean": not dirty, "python": sys.executable,
            "baseline": json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None}


def begin(note: str) -> dict:
    """Checkpoint the current tree so a bad edit can always be rolled back.

    Refuses while another session is mid-turn in this gateway. `begin` stages the
    whole tree (`add -A`) and commits it under this run's note, so starting one on
    top of a desktop session's half-finished work puts that work into a commit
    message that says nothing about it - 8861a9b on 2026-12-04 swept a cron run's
    in-flight edits into an unrelated "trailing stops and targets" commit. Waiting
    one tick costs a minute; committing someone else's draft costs the record.
    """
    from . import monitor                      # local: monitor does not import selfdev

    rival = monitor.foreign_turn()
    if rival:
        return {"checkpoint": None, "note": note, "ok": False,
                "refused": "another session is mid-turn in this gateway (%s); "
                           "checkpointing would commit its unfinished work"
                           % rival["id"]}
    _git("add", "-A")
    if _dirty():
        _git("-c", "user.email=hermes@local", "-c", "user.name=hermes",
             "commit", "-q", "-m", f"checkpoint before: {note or 'self-improvement'}")
    sha = _git("rev-parse", "--short", "HEAD").stdout.strip()
    return {"checkpoint": sha, "note": note, "ok": bool(sha)}


def _count_checks(output: str) -> tuple[int, int]:
    return len(re.findall(r"^\s+ok\s", output, re.M)), len(re.findall(r"^\s+FAIL\s", output, re.M))


def run_tests() -> dict:
    proc = subprocess.run([sys.executable, str(TESTS)], capture_output=True, text=True,
                          timeout=900)
    out = (proc.stdout or "") + (proc.stderr or "")
    ok, fail = _count_checks(out)
    return {"returncode": proc.returncode, "ok_checks": ok, "fails": fail,
            "passed": proc.returncode == 0 and fail == 0 and ok > 0,
            "tail": out.strip().splitlines()[-3:]}


def _validate() -> dict:
    exe = shutil.which("hermes")
    if not exe:
        return {"skipped": "hermes CLI not on PATH"}
    proc = subprocess.run([exe, "plugins", "validate", str(PLUG)], capture_output=True,
                          text=True, timeout=600)
    out = (proc.stdout or "") + (proc.stderr or "")
    return {"passed": "Validation passed" in out,
            "tail": [ln for ln in out.strip().splitlines() if ln.strip()][-3:]}


def changed_paths() -> list[str]:
    """Files touched since the last checkpoint (staged, unstaged and untracked)."""
    paths = []
    for ln in _git("status", "--porcelain").stdout.splitlines():
        if not ln.strip():
            continue
        path = ln[3:].strip().strip('"')
        if path:
            paths.append(path)
    return paths


def _isolation_fresh(area: str, paths: list[str]) -> dict:
    """`areas.check_isolation`, evaluated in a NEW interpreter.

    The gate is the one check that cannot be trusted from inside the process it
    guards. Hermes loads a plugin once and keeps it for the life of the host, so
    `verify` was judging a change against the area table - and the *function body* -
    that were imported hours earlier. Reproduced 2026-12-03: the file on disk
    allowed `lab_tools.py` for scheduling (and had for a day), a fresh interpreter
    returned ok, and this process still refused the edit naming that file, because
    its in-memory `check_isolation` predated the fix that made it read the file at
    all. Reading the table from disk is not enough when the reader itself is stale.

    So the isolation half is computed where the tick computes it: in a process that
    imported today's code. A failure to spawn is reported as unverified rather than
    as a pass, because "I could not check" must never read as "it is fine".
    """
    code = ("import json,sys;sys.path.insert(0,%r);"
            "from vision_lab import areas;"
            "print(json.dumps(areas.check_isolation(%r, json.loads(%r))))"
            % (str(config.LAB), area, json.dumps(paths)))
    try:
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, timeout=120, cwd=str(PLUG))
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:                       # noqa: BLE001 - reported, not hidden
        return {"ok": False, "violations": [], "area": area, "fresh": False,
                "error": "isolation could not be checked in a fresh process: %s" % exc}


def verify(allow_test_change: bool = False, area: str | None = None) -> dict:
    """Run the suite + validator; refuse success if the suite was weakened or the
    change strayed outside `area`."""
    tests = run_tests()
    baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
    prev = int(baseline.get("ok_checks", 0))
    weakened = tests["ok_checks"] < prev and not allow_test_change
    if tests["passed"] and not weakened:
        BASELINE.write_text(json.dumps({"ok_checks": max(prev, tests["ok_checks"]),
                                        "recorded": _now()}, indent=1), encoding="utf-8")
    validation = _validate()
    isolation = _isolation_fresh(area, changed_paths()) if area else None
    ok = (tests["passed"] and not weakened and validation.get("passed", True)
          and (isolation is None or isolation["ok"]))
    result = {"ok": ok, "tests": tests, "validation": validation, "isolation": isolation,
              "weakened": weakened, "previous_checks": prev, "ts": _now()}
    if isolation is not None and not isolation["ok"]:
        result["next"] = ("revert the files outside %r — a change must stay in one area: %s"
                          % (area, ", ".join(isolation["violations"])))
        result["rollback_paths"] = list(isolation["violations"])
    if not ok:
        # Name what may be undone. The instruction used to be a bare "rollback()", and
        # the agent obeyed it literally: on 2026-12-06 that reverted every modified file
        # and deleted every untracked one, taking another writer's module with it.
        result["rollback_paths"] = changed_paths()
        result["next"] = ("rollback(paths) with exactly the paths this change touched: "
                          "%s — do not revert the whole tree, other writers may be "
                          "mid-edit" % (", ".join(result["rollback_paths"]) or "none"))
    return result


# Paths a rollback must never delete, whatever a caller asks for.
PROTECTED_DIRS = ("data", "build", "runs", "__pycache__", ".git")


def rollback(paths=None) -> dict:
    """Undo ONLY the paths named, restoring them to HEAD and dropping new files there.

    `paths` is required. Until 2026-12-06 this function took no argument and ran
    `git checkout -- .` plus `git clean -fd`, so one area's failed verify reverted every
    modified file in the tree and deleted every untracked one - including another
    writer's in-progress module and the caller's own uncommitted rewrite. A rollback that
    cannot name what it is undoing will eventually undo someone else's work.

    Scope rules:
      * an empty or missing `paths` is refused, not defaulted to "everything"
      * a path under data/, build/, runs/, __pycache__/ or .git/ is refused
      * `clean` is limited to those paths, so untracked files elsewhere survive
      * tracked files are restored with `checkout -- <path>`, never `checkout -- .`
    """
    if not paths:
        return {"rolled_back": False, "refused": True,
                "why": "rollback needs the paths it is allowed to touch; refusing to "
                       "revert the whole tree because another writer may be mid-edit",
                "head": _git("rev-parse", "--short", "HEAD").stdout.strip()}
    named = []
    for p in ([paths] if isinstance(paths, str) else list(paths)):
        norm = str(p).replace("\\", "/")
        # str.lstrip("./") strips CHARACTERS, not the prefix: it turned ".git/HEAD" into
        # "git/HEAD" and quietly let a protected path through the check below.
        while norm.startswith("./"):
            norm = norm[2:]
        norm = norm.lstrip("/")
        if not norm:
            continue
        if any(norm == d or norm.startswith(d + "/") for d in PROTECTED_DIRS):
            return {"rolled_back": False, "refused": True,
                    "why": "%s is protected and is not rolled back" % norm,
                    "head": _git("rev-parse", "--short", "HEAD").stdout.strip()}
        named.append(norm)
    if not named:
        return {"rolled_back": False, "refused": True,
                "why": "no rollbackable paths given"}

    _git("checkout", "--", *named)
    # -d only within the named paths, so an untracked sibling elsewhere is kept
    for norm in named:
        _git("clean", "-fd", "-e", "data", "-e", "build", "-e", "runs",
             "--", norm)
    dirty = _dirty()
    return {"rolled_back": True, "paths": named, "clean": not dirty,
            "remaining": dirty,
            "head": _git("rev-parse", "--short", "HEAD").stdout.strip()}


def _writer() -> dict:
    """Who is committing: this process and the session that owns it.

    The ledger said nothing about the writer, so a commit made by another session
    looked exactly like one of ours: 8861a9b (2026-12-04) was authored by the same
    `hermes@local` identity, carried no ledger entry, and could only be attributed
    by cross-referencing the gateway's session table against commit times. Every
    entry now names its pid and session, so that reading is a lookup.
    """
    import os
    return {"pid": os.getpid(),
            "session": os.environ.get("HERMES_SESSION_ID") or "",
            "platform": os.environ.get("HERMES_CRON_SESSION") and "cron" or "interactive"}


def _commit(note: str) -> dict:
    """Commit the verified change under its own plain-English message.

    Nothing in the protocol committed the work. `log` recorded the change and
    stamped `head` and `files` from the last commit - so every ledger entry named
    the PREVIOUS change's files, and the new work sat uncommitted until the next
    `begin` swept it into a "checkpoint before: ..." commit. That is the same
    fault as 8861a9b from the other side: work attributed to a message that does
    not describe it. Three entries on 2026-12-05 all pointed at ece6201 and listed
    that checkpoint's data files while the real edit to monitor.py was still loose.
    """
    _git("add", "-A")
    staged = _git("diff", "--cached", "--name-only").stdout.strip()
    if staged:
        _git("-c", "user.email=hermes@local", "-c", "user.name=hermes",
             "commit", "-q", "-m", note or "self-improvement")
    return {"committed": bool(staged),
            "head": _git("rev-parse", "--short", "HEAD").stdout.strip(),
            "files": [ln.strip() for ln in _git("show", "--name-only",
                                                "--pretty=format:", "HEAD").stdout.splitlines()
                      if ln.strip()]}


def log(note: str, detail: dict | None = None) -> dict:
    with LEDGER.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": _now(), "note": note, "detail": detail or {},
                             "writer": _writer()}) + "\n")
    changelog = PLUG / "CHANGELOG.md"
    line = f"- {_now()} — {note}\n"
    if changelog.exists():
        changelog.write_text(changelog.read_text(encoding="utf-8") + line, encoding="utf-8")
    else:
        changelog.write_text("# Changelog\n\n" + line, encoding="utf-8")
    # The change, the changelog line and the ledger row land as one commit, so the
    # record and the work it describes can never drift apart. A rival session's
    # unfinished work must not be swept in by that commit - `begin` refuses the
    # same case; here the entry is still recorded, just not committed.
    from . import monitor
    rival = monitor.foreign_turn()
    landed = {"committed": False, "head": _git("rev-parse", "--short", "HEAD").stdout.strip(),
              "files": []} if rival else _commit(note)
    entry = {"ts": _now(), "note": note, "detail": detail or {},
             "writer": _writer(), "head": landed["head"], "files": landed["files"],
             "committed": landed["committed"]}
    if rival:
        entry["held_back"] = ("another session is mid-turn (%s); the change is recorded but "
                              "left uncommitted so its draft is not swept in" % rival["id"])
    return entry



def history(limit: int = 20) -> list[dict]:
    if not LEDGER.exists():
        return []
    rows = [json.loads(ln) for ln in LEDGER.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return rows[-limit:]
