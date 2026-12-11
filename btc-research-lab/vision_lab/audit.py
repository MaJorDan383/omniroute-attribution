"""Give the agent a self-audit it can actually run, and make reports a deliverable.

The owner's objection was fair: a human kept finding the defects (a typo, a meaningless
sentence, a missing report) that the agent's own `reporting` and `scheduling` areas
exist to catch. Two structural changes:

1. **`btc_audit`** - one tool that runs the checks a reviewer would run: do the modules
   compile, do the tests pass, does every report render without banned vocabulary or
   unformatted placeholders, is the tick healthy. It returns findings the agent must fix
   in its own area, so "find and fix this stuff by itself" becomes a reachable action
   rather than an aspiration.

2. **Reports are registered deliverables.** The inventory (what was tested) and the
   board (how close to working) are written on a schedule and their paths recorded, so
   the owner is never again shown maintenance notes instead of results.
"""
from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import config, inventory, research

BANNED = ("cost_ratio", "gross_r", "net_r", " tpd ", " avg_r ", " PF ", "folds")
PLACEHOLDER = re.compile(r"%[sd]|\{\w+\}")


def _compile_all() -> dict:
    import py_compile
    base = Path(__file__).resolve().parent
    broken = []
    for path in sorted(base.glob("*.py")):
        try:
            py_compile.compile(str(path), doraise=True,
                               cfile=str(base / "__pycache__" / (path.name + "c")))
        except py_compile.PyCompileError as exc:
            broken.append({"file": path.name,
                           "error": str(exc).strip().splitlines()[-1][:160]})
    return {"ok": not broken, "broken": broken}


def _fit(name: str, html: str) -> list[dict]:
    """Everything that makes a rendered page unfit for the owner to read.

    Shared by the in-memory render and the file that was actually delivered, because
    the two are not the same page. Measured 2026-12-08: `_reports` passed a perfect
    in-memory render while the file on disk was a 13 KB page with neither section.
    """
    if not html or len(html) < 200:
        return [{"report": name, "error": "rendered almost nothing"}]
    out = []
    for token in BANNED:
        if token in html:
            out.append({"report": name,
                        "error": "internal shorthand leaked: %r" % token})
    # a sentence with an unfilled format slot is a broken report, not a cosmetic issue
    for hit in PLACEHOLDER.findall(re.sub(r"<[^>]+>", " ", html))[:3]:
        out.append({"report": name,
                    "error": "unformatted placeholder %r in visible text" % hit})
    if "None" in re.sub(r"<[^>]+>", " ", html):
        out.append({"report": name,
                    "error": "the word 'None' appears in visible text"})
    return out


def _missing_rules(html: str) -> list[str]:
    """Rules the registry holds that the page never names.

    Coverage: the page exists to say which strategies were tested. It named 18
    of the registry's 50 rules on 2026-12-08 - `harmonic` (15m, minus $1.04 a
    trade) was absent from its own report - and every check here passed,
    because none of them asked whether the rules were on it. A report that
    hides a rejection is a defect, not a style choice.
    """
    text = re.sub(r"<[^>]+>", " ", html).replace("_", " ").lower()
    return [r["rule"] for r in inventory.rule_index()
            if r["rule"].replace("_", " ").lower() not in text]


def _delivered(fresh: str) -> dict:
    """Judge THE FILE the owner opens, not the page this process just rendered.

    Measured 2026-12-08, 15:06 local. `btc_write_reports` ran on the long-lived host,
    whose `audit` predates the fresh-render guard, and wrote a 13,171-byte
    `runs/inventory.html` carrying neither "Strategies that trade a few times a
    week" nor "Every rule that was tested" over a good 28,825-byte page. It reported
    success with no renderer named. `btc_audit` was then asked whether the reports
    were fit to read and answered `problems: []`, because `_reports` rendered its own
    page in memory and never opened the deliverable. The tick healed the file seven
    minutes later, so from the outside nothing was wrong - the audit simply could
    not see the one page that matters.
    """
    path = config.RUNS / "inventory.html"
    out = {"checked": [], "problems": []}
    disk = _read(path)
    out["checked"].append("inventory (delivered)")
    if not disk:
        out["problems"].append(
            {"report": "inventory (delivered)",
             "error": "the page the owner opens is missing or empty: %s" % path})
        return out
    lost = _lost_marks(fresh, disk)
    if lost:
        out["problems"].append(
            {"report": "inventory (delivered)",
             "error": "the page on disk is missing the section %r that a fresh render "
                      "carries (%d bytes, older or degraded): rewrite it with "
                      "btc_write_reports and restart the plugin host if it will not "
                      "render" % (lost[0], len(disk))})
        return out                     # a degraded page's rule list is noise, not news
    out["problems"] += _fit("inventory (delivered)", disk)
    absent = _missing_rules(disk)
    if absent:
        out["problems"].append(
            {"report": "inventory (delivered)",
             "error": "the page on disk does not name %d of the rules it tested: %s"
                      % (len(absent), ", ".join(absent[:6]))})
    return out


def _reports() -> dict:
    """Render every user-facing report, then check the one that was delivered."""
    out = {"checked": [], "problems": []}
    samples = []
    fresh_page = ""
    try:
        fresh_page = inventory.board()
        samples.append(("inventory", fresh_page))
        absent = _missing_rules(fresh_page)
        if absent:
            out["problems"].append(
                {"report": "inventory",
                 "error": "the report does not name %d of the rules it tested: %s"
                          % (len(absent), ", ".join(absent[:6]))})
    except Exception as exc:
        out["problems"].append({"report": "inventory", "error": str(exc)[:200]})
    try:
        from . import showcase
        samples.append(("board", showcase.board(research.load())))
    except Exception as exc:
        out["problems"].append({"report": "board", "error": str(exc)[:200]})

    for name, html in samples:
        out["checked"].append(name)
        out["problems"] += _fit(name, html)

    # The deliverable, as opposed to this process's idea of it.
    try:
        disk = _delivered(fresh_page)
        out["checked"] += disk["checked"]
        out["problems"] += disk["problems"]
    except Exception as exc:                       # noqa: BLE001 - reported, not hidden
        out["problems"].append({"report": "inventory (delivered)",
                                "error": str(exc)[:200]})
    return out


def _tests(budget: float = 340.0) -> dict:
    """Run the suite, but never longer than the caller can wait.

    Measured on this host 2026-12-09: `tests_regress.py` takes about nine minutes
    and passes ("all checks passed"), while the tool gateway kills a call at 420 s.
    With the old 900 s budget the documented audit could not answer at all —
    `btc_audit(with_tests=True)` died at the gateway ceiling with no findings and
    no test result, and the only way to learn the suite's state was to run it by
    hand. Stopping before the caller's ceiling keeps the rest of the audit (compile,
    tick, reports, gate) alive and says plainly what happened, instead of losing
    all of it to one long subprocess.
    """
    script = config.LAB / "tests_regress.py"
    if not script.exists():
        return {"ok": False, "error": "tests_regress.py missing"}
    try:
        proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                              timeout=budget, cwd=str(config.LAB))
    except subprocess.TimeoutExpired:
        return {"ok": False, "timed_out": True, "budget_s": budget,
                "error": ("suite did not finish in %ds; run `python tests_regress.py` "
                          "directly (about 9 min on this host) — this is a budget "
                          "limit, not a failing test" % int(budget))}
    tail = (proc.stdout or "").strip().splitlines()[-3:]
    passed = (proc.stdout or "").count("\n  ok ")
    fails = re.findall(r"FAIL (\S+)", proc.stdout or "")
    return {"ok": proc.returncode == 0, "passed": passed, "failures": fails[:5],
            "tail": tail}


def _tick_health() -> dict:
    from . import tick
    ok, why = tick._modules_intact()
    return {"ok": ok, "why": why}


def _backlog_bookkeeping() -> list[dict]:
    """Queued work orders that contradict themselves.

    Two defects reached this queue in one day (2026-12-04) and both were found by
    reading, not by a check: rows whose text opened with FIXED/DONE were still
    billed as unpaid work, and 8 of 13 queued plugin orders named files their own
    area may not edit. Neither is a trading result, and neither is fixable by the
    area being billed - so they are reported here, under scheduling, which owns the
    queue's bookkeeping.
    """
    from . import areas

    try:
        rows = research.backlog()
    except Exception as exc:                       # noqa: BLE001 - reported, not hidden
        return [{"area": "scheduling", "severity": "medium",
                 "about": "the work queue could not be read",
                 "detail": str(exc)[:200]}]

    out = []
    for row in areas.self_declared_done(rows):
        out.append({"area": "scheduling", "severity": "medium",
                    "about": "a queued work order says its own work is finished",
                    "detail": "%r opens with %r but is still queued, so its area is "
                              "billed for work that already landed; close it "
                              "(status=done) or rewrite it"
                              % (row["name"], row["marker"])})
    for row in areas.unworkable_orders(rows):
        out.append({"area": "scheduling", "severity": "high",
                    "about": "a queued work order cannot be worked by any area",
                    "detail": "%r is filed under %r and names %s, which no area "
                              "owns; no `verify(area=...)` will ever accept the fix"
                              % (row["name"], row["area"], ", ".join(row["blocked"]))})
    for row in areas.misfiled_orders(rows):
        out.append({"area": "scheduling", "severity": "low",
                    "about": "a queued work order is filed under the wrong area",
                    "detail": "%r is filed under %r but its text names %s, owned by "
                              "%s; refile it or state the file it will edit with "
                              "`touches`"
                              % (row["name"], row["area"], ", ".join(row["names"]),
                                 ", ".join(row["owners"]) or "nobody")})
    return out


def run(with_tests: bool = True) -> dict:
    """Everything a reviewer would check, in one pass."""
    findings = []
    comp = _compile_all()
    if not comp["ok"]:
        findings += [{"area": "scheduling", "severity": "high",
                      "about": "module does not compile",
                      "detail": b["error"], "file": b["file"]} for b in comp["broken"]]
    tick = _tick_health()
    if not tick["ok"]:
        findings.append({"area": "scheduling", "severity": "high",
                         "about": "the cron tick would skip",
                         "detail": tick["why"]})
    rep = _reports()
    findings += [{"area": "reporting", "severity": "medium",
                  "about": "report is not fit to read",
                  "detail": p.get("error"), "report": p.get("report")}
                 for p in rep["problems"]]
    if with_tests:
        tests: dict = _tests()
        if tests.get("timed_out"):
            # A budget limit is not a failing test: say which it is, or the next
            # reader spends an hour "fixing" a suite that passes.
            findings.append({"area": "validation", "severity": "medium",
                             "about": "the regression suite did not finish inside the audit budget",
                             "detail": tests.get("error")})
        elif not tests.get("ok"):
            failures = tests.get("failures") or []
            findings.append({"area": "validation", "severity": "high",
                             "about": "the regression suite fails",
                             "detail": ", ".join(str(f) for f in failures)[:300]})
    else:
        tests = {"skipped": True}
    gate = _gate_is_current()
    if not gate["ok"]:
        findings.append({"area": "scheduling", "severity": "high",
                         "about": "the self-change gate is running stale code",
                         "detail": gate["why"]})
    findings += _backlog_bookkeeping()
    return {"ok": not findings, "findings": findings,
            "compile": comp["ok"], "tick": tick, "reports": rep, "tests": tests,
            "gate": gate}


def _gate_is_current() -> dict:
    """Does the isolation gate agree with the code on disk?

    The gate is the one check that judges whether a change may land, so a stale
    copy of it is worse than no gate: it refuses legal edits (2026-12-03, a file
    the registry had allowed for a day) and it would equally wave a bad one past
    rules it no longer holds. Ask both readers the same question and report a
    disagreement - the in-process answer is what the running host uses, the
    fresh-process answer is what the code on disk says.
    """
    try:
        from . import areas, selfdev
        probe = ["vision_lab/cli.py", "lab_tools.py"]
        here = areas.check_isolation("scheduling", probe)
        fresh = selfdev._isolation_fresh("scheduling", probe)
        if not fresh.get("fresh", True) and fresh.get("error"):
            return {"ok": False, "why": fresh["error"]}
        if bool(here.get("ok")) != bool(fresh.get("ok")):
            return {"ok": False,
                    "why": "the running gate and the code on disk disagree on whether "
                           "scheduling may edit cli.py/lab_tools.py (running: ok=%r, "
                           "disk: ok=%r, violations=%r) - the host is holding an "
                           "older plugin than the file on disk"
                           % (here.get("ok"), fresh.get("ok"),
                              fresh.get("violations"))}
        return {"ok": True, "running_ok": here.get("ok"), "disk_ok": fresh.get("ok")}
    except Exception as exc:                       # noqa: BLE001 - reported, not hidden
        return {"ok": False, "why": "could not compare the gate with disk: %s" % exc}


# The headings that make a page the deliverable the owner opens it for. Each is a
# promise the page makes: which rules clear the bar, and which rules were tested at
# all. A page missing either one is not a thinner page, it is a different page.
TABLE_MARK = "Strategies that trade a few times a week"
INDEX_MARK = "Every rule that was tested"
MARKS = (TABLE_MARK, INDEX_MARK)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    except OSError:
        return ""


def _lost_marks(old: str, markup: str) -> list[str]:
    """Which sections the page on disk carries that this render would drop.

    Measured 2026-12-08, three times: the *fresh* branch wrote a 13,171-byte page
    carrying neither mark over a 28,482-byte page carrying both, and reported
    success. The cause is not a stale host — a re-render ninety seconds later was
    complete — it is that the render read `research_registry.jsonl` while the
    tick was appending to it, so two tables came out empty. The guard for exactly
    this comparison lived only on the in-process fallback, so the branch that the
    host actually takes had none.
    """
    return [m for m in MARKS if m in old and m not in markup]


def _keep_or_write(path: Path, markup: str) -> str | None:
    """Write the fallback render over `path`, unless it would cost a better page.

    The fallback branch below renders from THIS process's memory, and that is the
    older copy whenever the renderer has been improved since the host started. So the
    fallback is not a harmless degradation: it can actively destroy the deliverable.
    Measured 2026-12-07: the fresh render transiently failed (the tick was rewriting
    the registry as it was read), the fallback wrote the host's 13,204-byte page with
    no table of strategies that clear the bar over a good 20,467-byte page that had
    one, and reported success.

    The test is the marks, not the size. My first attempt compared byte counts and
    passed its own test with a tiny fixture, then let the real 13 KB degraded page
    through on the very next live write — size separates nothing here, because both
    pages are tens of kilobytes. What separates them is that the page on disk says
    which strategies clear the bar and the stale render does not.

    Measured AGAIN 2026-12-08, the same defect one section further on: the guard read
    one mark, so a stale render that still carried the cleared table — but predated
    the rule index, which is the section that names a rule that LOST money — replaced
    a good 28,131-byte page naming all 49 rules with a 13,171-byte one naming 18.
    Both pages had the table. Only one had the index. So the guard now compares every
    mark in `MARKS`, and refuses any swap that drops one the page on disk has.

    Refusing that swap cannot freeze the page on a stale truth: a rule that stops
    clearing the bar loses its table in a *fresh* render, which is written normally.
    The only way a mark-less render reaches this branch is a degraded one.
    """
    old = _read(path)
    lost = _lost_marks(old, markup)
    if lost:
        return ("kept the page already on disk, which carries %r, instead of replacing "
                "it with this process's older render, which does not (%d bytes against "
                "%d)" % (lost[0], len(old), len(markup)))
    path.write_text(markup, encoding="utf-8")
    return None


def _render_page(path: Path) -> dict:
    """Render the page in a FRESH interpreter, and say which one produced it.

    The tool that writes this page runs inside the long-lived plugin host, which
    imported `inventory` when it started. That process keeps serving the module it
    loaded, so after any edit to the renderer it writes the OLD page — and because
    it writes to the same path the owner reads, a good page is replaced by a worse
    one. Measured 2026-12-07: the host wrote a 13 KB page with no table of
    strategies that clear the bar (its renderer predated the one-anchor change),
    while the code on disk rendered 20 KB with the table. Nothing errored, nothing
    warned; the deliverable simply lost its main content.

    `_stale_host_hint` and `areas.check_surface` already exist for this class of
    fault in the *tool surface*. The page had no equivalent, so this renders from
    the file rather than from memory: a fresh interpreter always sees the code on
    disk. It renders to a scratch file and is only moved into place once it is
    complete, so a crash or a kill mid-render cannot leave the owner's page
    half-written. If the subprocess cannot run, the in-process render is used and
    the result says so, so a degraded write is visible instead of silent — and
    `_keep_or_write` refuses to spend a good page on it.
    """
    scratch = path.with_name(path.name + ".fresh")
    snippet = (
        "import sys\n"
        "sys.path.insert(0, %r)\n"
        "from vision_lab import inventory\n"
        "html = inventory.board()\n"
        "with open(%r, 'w', encoding='utf-8') as fh:\n"
        "    fh.write(html)\n"
        "print('\\n'.join(inventory.text_report().splitlines()[:2]))\n"
        % (str(config.LAB), str(scratch))
    )
    old = _read(path)
    why = ""
    # Two attempts, because the fault this guard exists for is transient: the
    # render raced the tick's append on the registry. Retrying once inside the
    # same call is what turns "a good page lost until someone notices" into
    # "a good page never lost".
    for attempt in (1, 2):
        try:
            proc = subprocess.run([sys.executable, "-c", snippet], capture_output=True,
                                  text=True, timeout=180, cwd=str(config.LAB))
            if proc.returncode == 0 and scratch.exists() and scratch.stat().st_size > 2000:
                rendered = _read(scratch)
                lost = _lost_marks(old, rendered)
                if not lost:
                    scratch.replace(path)
                    return {"summary": [ln for ln in (proc.stdout or "").splitlines() if ln][:2],
                            "renderer": "fresh-process"}
                # A degraded render is not a page. Say which section went missing
                # rather than reporting a success the owner will not recognise.
                why = ("fresh render dropped %r, which the page on disk carries "
                       "(%d bytes against %d)%s"
                       % (lost[0], len(rendered), len(old),
                          "; retried" if attempt == 1 else ""))
                if attempt == 1:
                    continue
                return {"summary": [], "renderer": "kept the previous page",
                        "warning": why,
                        "kept": why}
            tail = ((proc.stderr or proc.stdout or "").strip().splitlines() or [""])[-1]
            why = "fresh render failed: %s" % tail[:160]
        except Exception as exc:                   # noqa: BLE001 - fall back, but say so
            why = "fresh render could not run: %s" % str(exc)[:160]
        finally:
            try:
                if scratch.exists():
                    scratch.unlink()
            except OSError:
                pass
    kept = _keep_or_write(path, inventory.board())
    if kept:
        return {"summary": inventory.text_report().splitlines()[:2],
                "renderer": "kept the previous page", "warning": why, "kept": kept}
    return {"summary": inventory.text_report().splitlines()[:2],
            "renderer": "in-process (STALE if the host predates the last edit)",
            "warning": why}


def write_reports() -> dict:
    """Write the deliverables the owner actually wants to read... and check them.

    The writer used to report success on the strength of a `subprocess.run` return
    code. Measured 2026-12-08 at 15:06 local: a `btc_write_reports` call on the
    long-lived host wrote a 13,171-byte page with neither section over a good
    28,825-byte one, returned the two summary lines, and said nothing was wrong -
    the summary lines are `inventory.text_report()`, which renders from memory and
    therefore describes the page that SHOULD have landed, not the one that did.
    So the write now reads the file back and reports what is on disk.
    """
    written = {}
    config.RUNS.mkdir(parents=True, exist_ok=True)
    path = config.RUNS / "inventory.html"
    try:
        res = _render_page(path)
        res.update(_confirm(path))
        written["tested"] = {"path": str(path), **res}
    except Exception as exc:
        written["tested"] = {"path": str(path), "error": str(exc)[:200],
                             "verified": False}
    # The stamp the measurement tick reads. `vision_lab/tick.py` compares its `at` against
    # the agent schedule and prints one line when the pages have gone stale - "the agent job
    # is not running" - so the stamp has to be written by the job that renders, and only
    # when the page actually landed. Before this, the writer lived in the tick and was
    # removed with the render (commit 70156cd), which left the reader measuring a file
    # nothing produced: on 2026-12-09 the stamp in the tree had been hand-edited to
    # `sig: "manual"` to silence the warning, which is precisely the kind of number this
    # lab forbids. A failed render leaves the stamp alone on purpose - that is the case the
    # warning exists for.
    if written.get("tested", {}).get("verified"):
        try:
            written["tested"]["stamp"] = stamp_reports()
        except Exception as exc:                   # noqa: BLE001 - reported, not hidden
            written["tested"]["stamp_error"] = str(exc)[:160]
    return written


def stamp_reports() -> dict:
    """Record that the pages were written just now, for the tick's staleness line.

    `sig` is how many measurements the page was rendered from, so a reader can tell a
    fresh render of a grown registry from a re-render of the same rows. Older stamps in
    the tree carried exactly this (`"sig": "11170"`), which is why the count is kept.
    """
    try:
        sig = "%d" % len(research.load())
    except Exception:                              # noqa: BLE001 - the stamp is not a report
        sig = ""
    stamp = {"at": datetime.now(timezone.utc).isoformat(), "sig": sig}
    config.write_json_atomic(config.DATA / "reports_stamp.json", stamp)
    return stamp


def _confirm(path: Path) -> dict:
    """Did the page on disk end up a page the owner can read?

    This is the difference between a write and a deliverable. It answers by opening
    the file, so it is true whatever branch produced it.
    """
    disk = _read(path)
    try:
        fresh = inventory.board()
    except Exception as exc:                       # noqa: BLE001 - reported, not hidden
        return {"verified": False, "why": "could not render a reference page: %s"
                % str(exc)[:160]}
    lost = _lost_marks(fresh, disk)
    if lost:
        return {"verified": False, "bytes": len(disk),
                "why": "the page on disk is missing the section %r - it is older than "
                       "this process's renderer or it was written degraded" % lost[0]}
    problems = [p["error"] for p in _fit("inventory", disk)]
    if problems:
        return {"verified": False, "bytes": len(disk), "why": problems[0]}
    absent = _missing_rules(disk)
    if absent:
        return {"verified": False, "bytes": len(disk),
                "why": "the page on disk never names %d of the rules it is supposed to "
                       "report (%s)" % (len(absent), ", ".join(absent[:4]))}
    return {"verified": True, "bytes": len(disk), "sections": len(MARKS)}
