"""Research loop: registry, next-experiment brief, and an optional model hook.

The loop is deliberately dumb about *where* ideas come from. A task list is
derived from what has and has not been measured, and an external command can be
plugged in to propose the next idea (that is where the local model goes):

    set VISION_LAB_MODEL_CMD=python C:/path/to/local_llm.py   # stdin: brief, stdout: idea

Without it, the brief is deterministic: every unmeasured family x timeframe pair,
plus the neighbourhood around whatever is currently best.
"""
from __future__ import annotations

import itertools
import json
import os
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import config, data, families, wf

REGISTRY = config.DATA / "research_registry.jsonl"
BACKLOG = config.DATA / "research_backlog.json"


def _integrity_path():
    """Resolved at call time so tests (and profiles) can point config.DATA elsewhere."""
    return config.DATA / "data_integrity.json"


def _registry_path():
    """Resolved at call time, for the same reason as `_integrity_path`."""
    return config.DATA / "research_registry.jsonl"


# A measurement is only worth its series: the cache for an interval is shared
# across lookbacks, so a run can be handed bars that are not the interval it
# asked for. `1m` and `1M` differ only in case, and on a case-insensitive
# filesystem (Windows, macOS) they are the same filename -- six families were
# once measured on 88 monthly bars plus one hour of minute bars and recorded as
# "1m" results. Nothing downstream could tell: the folds still split, the trades
# still summed to the curve. So the series is checked before any family runs,
# and a bad series refuses the measurement instead of grading it.
STEP_TOLERANCE = 0.05          # median spacing within 5% of the interval (months drift)
MIN_COVERAGE = 0.90            # share of the bars the requested window implies

# Curated, reputable sources for signal research. The loop itself cannot read
# these; an agent with the web toolset checks them, extracts an idea and records
# it here with `add_idea`, so the implementation queue is evidence-driven.
WEB_SOURCES = [
    {"name": "arXiv q-fin (trading & microstructure)",
     "url": "https://arxiv.org/list/q-fin.TR/recent",
     "why": "preprints that usually state costs and out-of-sample behaviour"},
    {"name": "Quantpedia blog",
     "url": "https://quantpedia.com/blog/",
     "why": "catalogued anomalies with notes on decay after publication"},
    {"name": "Rob Carver (investment-and-trading)",
     "url": "https://investment-and-trading.blogspot.com/",
     "why": "practitioner detail on trend, vol targeting and transaction costs"},
    {"name": "AQR research",
     "url": "https://www.aqr.com/Insights/Research",
     "why": "trend/momentum evidence across many assets and decades"},
    {"name": "BIS working papers",
     "url": "https://www.bis.org/list/bispapers/index.htm",
     "why": "market structure, funding and liquidation dynamics"},
    {"name": "SSRN financial markets abstracts",
     "url": "https://papers.ssrn.com/sol3/JELJOUR_Results.cfm?form_name=journalBrowse&journal_id=1131",
     "why": "working papers including crypto momentum and reversal"},
]


def backlog(kind: str | None = None) -> list[dict]:
    if not BACKLOG.exists():
        return []
    try:
        rows = json.loads(BACKLOG.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    for row in rows:
        row.setdefault("kind", "strategy")
    return [r for r in rows if kind is None or r["kind"] == kind]


def mark_idea(name: str, status: str = "done") -> list[dict]:
    """Update an idea's status (queued -> done/abandoned) so the loop moves on."""
    rows = backlog()
    for row in rows:
        if row["name"] == name:
            row["status"] = status
    config.write_json_atomic(BACKLOG, rows)
    return rows


def add_idea(name: str, why: str, source: str = "", kind: str = "strategy",
             area: str = "") -> dict:
    """Record a research idea (from the web, a paper, or the user) for later testing.

    A lead that comes back is not a new lead. This used to drop the existing row and
    write a fresh ``queued`` one, so re-finding a file whose rule had ALREADY been
    measured and rejected put it straight back in the queue and bought the same
    rejection twice - doctrine's keep-the-failures rule, defeated by one dict write.
    Measured 2026-12-07: a 'CLOSED' grid ladder returned to 'queued' the moment its
    file was seen again. A finished idea now keeps its status and only records that
    it was sighted again; only an unqueued-and-unfinished row is replaced.
    """
    name = name.strip().lower().replace(" ", "_")
    rows = backlog()
    seen = datetime.now(timezone.utc).isoformat(timespec="seconds")
    prior = next((r for r in rows if r.get("name") == name), None)
    if prior is not None and (prior.get("status") or "queued") != "queued":
        prior["seen_again"] = seen
        prior["sightings"] = int(prior.get("sightings") or 1) + 1
        config.write_json_atomic(BACKLOG, rows)
        return prior
    rows = [r for r in rows if r.get("name") != name]
    entry = {"name": name, "why": why.strip(), "source": source.strip(),
             "kind": kind if kind in ("strategy", "plugin") else "strategy",
             "area": area.strip(),
             "added": seen,
             "status": "queued"}
    rows.append(entry)
    config.write_json_atomic(BACKLOG, rows)
    return entry


# Structural ideas not yet implemented as families. The research loop picks one,
# implements it in families.py, and measures it — that is where new edge comes
# from, not from nudging an existing parameter.
IDEAS = [
    # `ibs_reversion` was built on 2026-12-10 (fam_ibs_reversion) and measured on every
    # trading frame the same day, so it is no longer an unbuilt idea. It was the last
    # entry here. A stale row on this list is not harmless: `research.brief` reads the
    # list as "not yet implemented", so the tick kept asking for a family that already
    # existed and the queue looked stuck with work to do that was done.
]

# Six leads that lived on this list until 2026-12-08 are now families and have been
# measured on every trading frame: keltner_break (was `keltner_breakout`),
# macd_hist, donchian_trail, zscore_reversion, shooting_star and vwap_dev (was
# `vwap_deviation`). They are listed here rather than deleted so the next reader can
# see they were ideas before their numbers existed; `btc_research_brief` reads this
# list as "not yet implemented", so leaving them in would have proposed work that is
# already done.
#
# `london_breakout` (07:00-08:00 UTC range, trade the break) was the last idea on
# this list and is now `families.london_breakout`, measured on the six frames that
# can hold an hourly window. Measured 2026-12-09: the break loses after costs on
# every intraday frame (-$0.30 a trade at 15m, -$0.09 at 1h), and the clock-deleted
# control is no worse — so the London hour is not what makes that level. The two
# replacements above are the next unbuilt mechanisms, not parameter nudges of it.

# timeframe -> history budget, sized to keep every run in a comparable bar range
# timeframe -> days of history to load. Minutes come first because the lab is a
# scalping lab; the longer frames stay so a discovered edge can be compared.
TIMEFRAMES = {"1": 120, "5": 300, "15": 400, "30": 800, "60": 1500, "120": 2000,
              "240": 2000, "D": 2000, "W": 3000, "M": 3000}

# The owner's policy (2026-12-02): every strategy is tested at 5 minutes or slower,
# scalps are targeted on 15 minutes, and direction comes from a higher timeframe where
# appropriate.
#
# 15m leads and 5m follows because those are the scalp targets. 30m through monthly stay
# in the rotation as a CONTROL group: they produced every profitable reading this lab has
# (ha_trend 2h at +$9.26 a trade, sma_cross daily at +$3.48), and without them there is no
# comparison showing why fast trading loses. 1-minute is deliberately absent - it is no
# longer a trading timeframe, only the intrabar tape the stop simulator reads.
TRADING_TIMEFRAMES = ("15", "5", "30", "60", "120", "240", "D", "W", "M")
TIMEFRAME_ORDER = TRADING_TIMEFRAMES

# Frames that may confirm a trade frame. Strictly slower, per the same instruction.
CONFIRM_FRAMES = ("240", "D", "W", "M")


def confirmations_for(timeframe: str) -> tuple[str, ...]:
    """Which higher timeframes may confirm this one."""
    from .confirm import allowed_confirmations
    return allowed_confirmations(timeframe)


def record(entry: dict) -> None:
    """Append a measurement, refusing an exact repeat of one already on file.

    `duplicate_of()` existed for this and the writer never called it, which is how 3,029
    identical experiments - same rule, chart, resolved params, stop, cost arm and bar
    count - ended up in an append-only file and were counted as work done. The guard is
    applied here, at the only place that can enforce it, and the refusal is recorded on
    the row rather than dropped silently so a queue bug stays visible.

    A refusal row (`refused`) carries no series, so `duplicate_of` is not consulted for
    it: recording a refusal as a repeat of an earlier graded row would hide the reason
    the rule never ran.
    """
    entry = dict(entry)
    entry.setdefault("ts", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if not entry.get("refused"):
        try:
            prior = duplicate_of(entry)
        except Exception:
            prior = None                     # a broken guard must not lose a measurement
        if prior:
            entry["duplicate_of"] = prior.get("ts")
    with _registry_path().open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def duplicate_of(entry: dict) -> dict | None:
    """The already-recorded row this measurement repeats, if any.

    The rsi queue bug re-ran one configuration 1,708 times before it was found. Those
    rows are still in the registry and every consumer counts them as work done, which
    is the lie behind "2,097 experiments". A repeat is detectable at write time: same
    family, timeframe, resolved params, stop, lookback and cost settings.

    Two rules matter, and both were wrong before:

    * A **refusal** recorded nothing — the series never reached the family — so it is
      not a measurement that can make a later, graded one a "repeat". Recording a
      refutation-proof row as a duplicate of a bad series would hide real evidence
      behind a defect, which is the same class of mistake as keeping the oldest row.
    * The row returned is the one `load()` would surface, i.e. the newest graded
      measurement, so the audit trail points at today's numbers rather than at the
      first time the config was ever attempted.
    """
    want = _identity(entry)
    mine = _carries_evidence(entry)
    best = None
    for row in _raw():
        if _identity(row) != want:
            continue
        if mine and not _carries_evidence(row):
            continue
        if best is None or _supersedes(row, best):
            best = row
    return best


def _identity(row: dict) -> tuple:
    """What makes two registry rows measurements of the *same* experiment.

    Family, interval, stop, lookback, how the fills were paid for, and the resolved
    parameters. Two rows with the same identity describe the same config; a different
    cost arm is a different experiment and must not be collapsed into one.
    """
    from . import loop as _loop  # local import: loop imports research
    return (row.get("family"), str(row.get("timeframe")),
            float(row.get("stop_atr") or 3.0), row.get("days"),
            _loop._cost_key(row.get("venue")),
            json.dumps(_loop.resolved(row.get("family"), row.get("params")), sort_keys=True))


def _stamp(row: dict) -> str:
    return str(row.get("ts") or "")


def _fold_verdict(folds_positive: int, folds_total: int,
                  canonical_positive: int, avg_r: float) -> str:
    """The grade a fold record earns, on folds ALONE. Never reads `luck`.

    Kept separate from `_verdict_of` because the two callers apply it to different
    inputs: `run_one` grades the row it is about to store, and `_verdict_of`
    re-derives a label for an older row. Both must produce the same word for the
    same evidence, so the expression lives here once.
    """
    if avg_r > 0 and folds_positive == folds_total:
        return "candidate"
    if avg_r > 0 and canonical_positive == folds_total:
        return "fragile-folds"
    return "rejected"


# Severity of a stored grade, worst last. A read-time re-grade may only move a row
# DOWN this list: the stored word was written against evidence the row still carries,
# and a consumer must never be handed a promotion the measurement never earned.
#
# `in-sample-only` ranks EQUAL to `lucky` on purpose. Both are refusals that name a
# specific reason — one from the walk-forward audit (it stops working out of sample),
# one from the leave-best-out pass (the record is a few fills). Neither is a
# correction of the other, so neither may silently replace it; a test pins that an
# audited refusal keeps its word.
_GRADE_RANK = {"candidate": 4, "fragile-folds": 3, "lucky": 2, "in-sample-only": 2,
               "rejected": 1}


def _demotes(stored: str | None, graded: str | None) -> bool:
    """Would re-grading move this row DOWN from what is stored?

    Concretely: a row written by the older `run_one` carries `candidate` and a `luck`
    stamp that contradicts it. A row can also carry `in-sample-only`, which is stricter
    than `fragile-folds` on a different axis, so the two are ranked equal and neither is
    allowed to overwrite the other — only a genuine demotion is applied.

    An unknown stored word is left alone: nothing here is entitled to relabel a grade
    this lab does not emit.
    """
    if not stored or not graded:
        return False
    have = _GRADE_RANK.get(stored)
    want = _GRADE_RANK.get(graded)
    if have is None or want is None:
        return False
    return want < have


def thin_record(row: dict) -> dict | None:
    """The row's own leave-best-out re-grade, when it says the record is a few fills.

    `run_one` and `crossval._measure` stamp `luck` on every row (one pass over
    trades already simulated, plus a set of random books), and until 2026-12-04
    nothing that GRADED a row read it: the field was consumed only by the breadth
    label, three hops away in a symbol cache most rows never reach. So a config
    whose profit disappears the moment each stretch's best trades are removed was
    stored — and advertised — as a candidate.

    That refusal turned out to be over-broad. Measured 2026-12-05: the raw fold
    count fails 60-70% of random-entry books with the same shape, so it refused
    every positively-skewed rule (every trend follower) for being skewed rather
    than for being lucky — every supertrend cell was refused as `lucky` while
    sitting inside the random books' own spread (p = 0.30-0.50). The stamp now
    carries `bar` = `wf.LUCK_VERSION` and a `shaky` derived from the comparison.
    Only a stamp at that version is read; an older one was graded on a bar that
    cannot separate a rule from a dart, so it is "not checked" rather than a
    refusal, which is the same state a row with no stamp is in.

    Returns the evidence dict when the record is thin, else None.
    """
    luck = row.get("luck")
    if not isinstance(luck, dict) or not luck.get("folds_total"):
        return None
    if luck.get("bar") != wf.LUCK_VERSION:
        return None
    if not luck.get("shaky"):
        return None
    return {"folds_positive": luck.get("folds_positive"),
            "folds_total": luck.get("folds_total"),
            "kept_r": luck.get("kept_r"), "removed": luck.get("removed"),
            "p_control": luck.get("p_control"),
            "why": luck.get("why")}


def _stale_luck(row: dict) -> bool:
    """Is this row's stored `lucky` a refusal no current test supports?

    `lucky` means "remove each stretch's best fills and it loses in every stretch",
    and a row is only entitled to that word when the cut that produces it is the
    calibrated one (`wf.LUCK_VERSION`). Measured 2026-12-06 on the live registry: 99
    rows carry `lucky` written by the withdrawn pre-v2 cut, and `thin_record()`
    confirms **none** of them on today's bar — because that cut refused every
    positively-skewed rule (every trend follower) for being skewed, not for being
    lucky.

    The read-time grader already ignored those stamps (`thin_record` reads the bar
    version first), but `load()` never revised the stored WORD, so every consumer
    that reads `verdict` directly — the bar's own gate above all — kept refusing 99
    rows for a reason nothing tests any more. Two of them are this lab's result.

    A withdrawn stamp is not evidence, exactly as an unreadable null bar is not: the
    row falls back to the fold grade it would have had, with the old word kept in
    `verdict_stored`.
    """
    return str(row.get("verdict") or "") == "lucky" and thin_record(row) is None


def _verdict_of(row: dict) -> str | None:
    """The row's grade, derived from its own numbers when the label was never attached.

    `run_one` used to return before grading a repeat, so twelve measured rows in the
    live registry carry trades, folds and an expectancy but no label. Those numbers are
    the measurement; the label is a function of them, and re-deriving it here costs a
    comparison. Anything that cannot be derived from what the row holds stays None
    rather than being guessed.

    A stored label is NOT returned unread. `run_one` grades before it stamps the
    leave-best-out re-grade, so a row written by an older `run_one` can carry a
    `candidate` label and a `luck` stamp that contradicts it — 7 such rows on
    2026-12-04. The stored label is kept unless the row's own stamp refutes it, so
    a grade can only be lowered here, never raised.
    """
    total = row.get("folds_total")
    if not total or not row.get("trades"):
        return row.get("verdict") or None
    positive = row.get("folds_positive") or 0
    canonical = row.get("folds_positive_canonical", positive)
    grade = _fold_verdict(positive, total, canonical, row.get("avg_r") or 0.0)
    # A record that cannot pay once its best fills are removed is not a candidate:
    # the same refusal the breadth label makes, applied where the row is graded so
    # every consumer (the queue, the board, the card) sees it. Only ever a demotion.
    if thin_record(row) and grade != "rejected":
        grade = "lucky"
    # A stored REFUSAL is the more specific finding and is kept: `in-sample-only`
    # means a walk-forward audit already watched this rule stop working, which says
    # what `lucky` does not. Everything else is re-derived, so a stored `candidate`
    # cannot survive evidence that now refuses it.
    #
    # `lucky` is kept here because this reader can only ever DEMOTE — deciding that a
    # stored refusal no longer applies is a policy question, not a grade, and it has
    # exactly one owner: `effective_verdict`, which every consumer goes through.
    stored = row.get("verdict")
    stored_rank = _GRADE_RANK.get(stored) if stored else None
    if stored_rank is not None and stored_rank <= _GRADE_RANK["fragile-folds"]:
        return stored
    return grade


def _carries_evidence(row: dict) -> bool:
    """Did this row measure anything, or only report a failure to try?

    Three kinds of row live in the file: a graded measurement, a measurement whose
    grading was skipped (the ordering bug in `run_one` wrote rows with numbers and no
    verdict), and a row that recorded no measurement at all — a bad series, a crash.
    The first two are evidence about the rule; the third is evidence about the data.

    "refused" is a verdict string but not a measurement: the series never reached the
    family, so nothing was learned about the config. "no trades" is a real result — the
    rule was run and fired nothing — and counts.
    """
    if row.get("trades"):
        return True
    return bool(row.get("verdict")) and row.get("verdict") not in ("refused",)


def _supersedes(new: dict, old: dict) -> bool:
    """Does `new` describe today's code better than `old`?

    Evidence beats a refusal: a row that never reached the family recorded nothing
    about the rule, so it must not displace the only real measurement of that config.

    Between two rows that both measured something, the later stamp wins — the code
    may have been fixed in between. That is the whole point: the vol_shelves 5m
    measurement was taken on a version whose shelf rejected price from both
    directions, then fixed, then re-measured, and the registry served the pre-fix
    numbers forever because the earlier row was kept.

    A missing verdict does not demote a row: the numbers are the measurement and the
    label is derived from them. Pure, so a test can pin every direction.
    """
    if _carries_evidence(new) != _carries_evidence(old):
        return _carries_evidence(new)
    return _stamp(new) >= _stamp(old)



def effective_verdict(row: dict) -> str | None:
    """The word this row is entitled to TODAY, on the evidence it still carries.

    The registry is an append-only log, so every row keeps whatever word was current
    the day it was written. Three things have since changed what a word is allowed
    to mean, and one reader decides all of them so that no two consumers can
    disagree about the same row:

    * a row whose grading was skipped carries numbers and no word — the word is a
      function of those numbers and is derived here;
    * a stored `candidate` whose own leave-best-out stamp now refuses it (a row
      written by an older `run_one`, which graded before it stamped) is demoted;
    * a stored `lucky` from the cut the lab withdrew is not a refusal at all.

    The second is a demotion only (`_demotes` refuses every other direction), so
    this can never promote a row past what its author measured.

    Measured 2026-12-06 on the live registry: 99 rows carry `lucky` from the
    pre-calibration cut, and `thin_record()` confirms none of them on today's bar —
    that cut refused every positively-skewed rule for being skewed, which is what a
    trend follower is supposed to be. The read-time grader already ignored those
    stamps, but the *board's* gate read the stored string, so the board was empty
    and this lab's two best cells were invisible to the owner.
    """
    stored = row.get("verdict")
    if _stale_luck(row):
        return _verdict_of({**row, "verdict": None}) or stored
    derived = _verdict_of(row)
    if not stored:
        return derived
    if derived and _demotes(stored, derived):
        return derived
    return stored


def _raw() -> list[dict]:
    """Every row in the file, duplicates included, in written order."""
    if not _registry_path().exists():
        return []
    rows = []
    for line in _registry_path().read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return rows


def load(include_duplicates: bool = False) -> list[dict]:
    """The measurements a consumer should grade on: one row per experiment.

    The file is an append-only log, so a config appears once per run. What used to be
    returned was the *first* row of each repeated config, filtered by the
    `duplicate_of` stamp — which meant a rule that was measured, then fixed, then
    re-measured was graded forever on the code of its own bug (vol_shelves 5m: 2,926
    stale trades surfaced, the 1,055 post-fix trades hidden as the duplicate).

    The stamp answers "is this row a repeat?"; it must not answer "which row is
    evidence?". The newest graded row of each config is the one that describes the
    code as it stands, and that is what every reader gets.
    """
    rows = _raw()
    if include_duplicates:
        return rows
    newest: dict[tuple, dict] = {}
    for row in rows:
        key = _identity(row)
        if key not in newest or _supersedes(row, newest[key]):
            newest[key] = row
    out = []
    for row in newest.values():
        # One reader decides the word a row is entitled to today (see
        # `effective_verdict`): it derives a missing label from the row's own
        # numbers, demotes a `candidate` its own stamp now refuses, and ignores a
        # `lucky` from the leave-best-out cut the lab withdrew. Doing it here rather
        # than in each consumer is what stopped the board's gate and this reader
        # disagreeing about the same row.
        word = effective_verdict(row)
        if word and word != row.get("verdict"):
            row = {**row, "verdict": word, "verdict_stored": row.get("verdict"),
                   "verdict_derived": True}
        row = _stale_null(row)
        out.append(row)
    # ...and the same treatment for the per-trade bar. A row graded at a two-sigma
    # bar when the lab has since tried 1,600 configurations is not evidence that
    # the row has an edge; it is evidence that 1,600 shots at a coin landed two
    # sigma out once. Re-derive the reading against today's search size so the
    # column cannot print a verdict the lab no longer stands behind.
    from . import metrics as metrics_mod
    overall, _ = metrics_mod.trials_of(out)
    # ...and the random-entry column the same way, against ITS search. The two
    # columns answer different questions and are graded against different search
    # sizes: `overall` is every configuration the lab tried (a money claim competes
    # with all of them), while the timing control's search is the rules whose
    # entries were actually timed against a dart.
    null_trials = wf.null_trials_of(out)
    stitched = []
    for row in out:
        # A row measured before the bar existed still holds every number the bar is
        # made of. Rebuild it rather than printing "not tested" beside money the
        # report ranks against readings that do have one — then grade the rebuilt
        # bar against today's search exactly like a fresh one, so the two cannot
        # disagree about which bar applies.
        built = _edge_from_stored(row)
        if built:
            row = {**row, "net_edge": built, "edge_derived": True}
        stitched.append(_stamp_power(_rebar_edge(_rebar_null(row, null_trials), overall)))
    return stitched


def _edge_from_stored(row: dict) -> dict | None:
    """Rebuild a per-trade error bar from the numbers a row already keeps.

    The bar was added to `wf.net_edge` on 2026-12-03, so the 1,548 rows measured
    before it carry every input and none of the answer: `selection.sharpe` is the
    net per-trade Sharpe and `n` the trade count, which invert to the standard
    error exactly (sharpe = mean/se, se = sd/sqrt(n)); `folds[*].sum_r_net` over
    the trade counts is the net mean per trade; `avg_r - mean_r` is the toll.
    Measured on the registry, that reproduces a bar that already exists to within
    1.3% on all 483 rows and agrees with its verdict on 482 (the one dissent is a
    row at -1.998 sigma against a -2.00 bar, i.e. its own rounding).

    Refuses — rather than guessing — when the row lacks a net Sharpe, net folds,
    or a non-zero mean, or when the stored counts do not add up to the row's own
    trade count. A rebuilt bar whose inputs are inconsistent is worse than no bar:
    it would print a verdict about trades it cannot describe.
    """
    if row.get("net_edge"):
        return None
    if not row.get("trades"):
        return None
    sel = row.get("selection") or {}
    folds = [f for f in (row.get("folds") or [])
             if f.get("sum_r_net") is not None and f.get("trades")]
    if not sel.get("sharpe") or not sel.get("n") or not folds:
        return None
    n = int(row["trades"])
    count = sum(int(f["trades"]) for f in folds)
    if int(sel["n"]) != n or count != n:
        return None
    mean = sum(float(f["sum_r_net"]) for f in folds) / count
    if not mean:
        return None
    t_stat = float(sel["sharpe"]) * (n ** 0.5)
    se = mean / t_stat
    if not se or se <= 0:
        return None
    gross = row.get("avg_r")
    toll = (float(gross) - mean) if isinstance(gross, (int, float)) else None
    if toll is not None and toll <= 0:
        toll = None
    # Stored Sharpe is rounded to 4dp and the fold sums to 3, so a rebuilt `se` is
    # good to about 1%: measured max 1.29% on the 483 rows that can be checked.
    # That precision is passed through so the power question is declined rather
    # than decided when the band straddles the toll.
    return wf.edge_from_summary({"n": n, "mean_r": mean, "sd_r": se * (n ** 0.5),
                                 "toll_r": toll}, se_rel=_EDGE_SE_REL)


# The widest relative error a reconstructed standard error showed against a bar
# measured from the trade list: 1.29% over 483 rows (99th percentile 0.39%). Rounded
# up, so the power stamp declines to answer inside a band it could not resolve.
_EDGE_SE_REL = 0.02


def _stamp_power(row: dict) -> dict:
    """Derive 'could this test have seen its own fee bill' for an older row.

    The power stamp was added to `wf.net_edge` on 2026-12-03, so every row measured
    before it carries the numbers it is computed from but not the answer: `se_r`
    (the spread of the trades), `bar` (the threshold), and — because net_r is gross
    r minus the cost charged against the same risk unit — the toll itself, as
    `avg_r - mean_r`.

    That makes the stamp reconstructible rather than a reason to re-run 300 cells.
    Measured on the current registry: 12 older cells gain a stamp this way and all
    twelve are underpowered (two-hour band walkers whose smallest detectable edge is
    0.19R against a 0.01-0.04R toll). A re-run would have produced the same twelve
    numbers at the cost of the tape time.

    Refuses to invent the toll when the two means do not bracket it (a row with no
    cost charged, or a stored `avg_r` that predates the net fields): a zero toll
    there would read as 'the bar is comfortable' when nothing was measured.
    """
    if not isinstance(row, dict):
        return row
    edge = row.get("net_edge")
    if not isinstance(edge, dict) or not edge or "powered" in edge:
        return row
    se, bar = edge.get("se_r"), edge.get("bar")
    gross, net = row.get("avg_r"), edge.get("mean_r")
    if not isinstance(se, (int, float)) or not isinstance(bar, (int, float)) or se <= 0:
        return row
    if not isinstance(gross, (int, float)) or not isinstance(net, (int, float)):
        return row
    toll = float(gross) - float(net)
    if toll <= 0:
        return row
    # Same asymmetry as `wf.edge_from_summary`: a losing row is decided on the
    # loss bar, so its power has to be measured at that bar too. Grading it at the
    # search bar is how 219 losing rows were labelled "too weak to judge" when
    # their own 2-sigma test could see an edge the size of their fee bill.
    loss_bar_ = wf.loss_bar()
    mde = wf.settle_bar(net, float(bar), loss_bar_) * float(se)
    n = int(edge.get("n") or 0)
    return {**row, "net_edge": {
        **edge,
        "mde_r": round(mde, 4),
        "toll_r": round(toll, 4),
        "powered": bool(mde <= toll),
        "trades_for_toll": (int(round(n * (mde / toll) ** 2))
                            if mde > toll and n else None),
        "power_derived": True,
    }}


def _rebar_edge(row: dict, trials: int) -> dict:
    """Re-grade a stored per-trade reading against the size of today's search.

    `net_edge` was stamped with a fixed two-sigma bar, which is the correct bar
    for one pre-registered hypothesis and the wrong one for the best of 1,624.
    Measured 2026-12-03: 201 barred rows, 4 reading "edge clears zero", against an
    expected 4.6 false positives from that many coin-flip tests at that threshold
    — i.e. every "real edge" this lab had reported was, arithmetically, the noise
    floor of its own search.

    The stored point estimate is left untouched: `t`, `mean_r`, `sd_r` and the
    confidence interval are what the simulator measured and re-running them would
    only add another row of the same hypothesis. What changes is the WORD printed
    beside them, because that word is a claim about the search and the search has
    grown since. The bar the reading was originally graded on is kept as
    `graded_at_bar` so the revision is auditable rather than silent.
    """
    edge = row.get("net_edge")
    if not isinstance(edge, dict) or not edge:
        return row
    t = edge.get("t")
    if t is None:
        return row
    bar = wf.search_bar(trials)
    lb = wf.loss_bar()
    if (abs(float(edge.get("bar") or 0.0) - bar) < 1e-9
            and abs(float(edge.get("loss_bar") or lb) - lb) < 1e-9):
        return row
    new = dict(edge)
    new["bar"] = round(bar, 2)
    new["loss_bar"] = round(lb, 2)
    new["trials"] = int(trials)
    new["graded_at_bar"] = edge.get("bar")
    new["reading"] = ("edge clears zero" if t >= bar else
                      "measurably loses" if t <= -lb else
                      "indistinguishable from zero")
    mean, sd = edge.get("mean_r"), edge.get("sd_r")
    new["trades_to_show"] = wf.trades_to_settle(mean, sd, bar, lb)
    # The power stamp moves with the bar for the same reason the word does: it is
    # the bar multiplied by the standard error, so a row re-graded against a
    # bigger search can become too weak to see its own toll without any of its
    # trades changing. Left behind, `mde_r` would contradict `bar` in the same
    # dict and the report would print a stale "it could have seen this".
    #
    # The bar here is `wf.settle_bar`, not the raw search bar: a losing row is
    # decided at 2 sigma (wf.loss_bar), so grading its power at 3.43 would both
    # overstate the count and let a test that demonstrably lost money be excused
    # as one that could never have seen an answer.
    se = edge.get("se_r")
    if isinstance(se, (int, float)) and se > 0:
        mde = wf.settle_bar(mean, bar, lb) * float(se)
        new["mde_r"] = round(mde, 4)
        toll = edge.get("toll_r")
        if isinstance(toll, (int, float)) and toll > 0:
            new["powered"] = bool(mde <= toll)
            new["trades_for_toll"] = (int(round(int(edge.get("n") or 0) * (mde / toll) ** 2))
                                      if mde > toll and edge.get("n") else None)
    return {**row, "net_edge": new}


def _rebar_null(row: dict, trials: int) -> dict:
    """Re-word a stored random-entry reading against today's timing search.

    `random_timing` graded its edge at a flat two sigma until 2026-12-03, which is
    the right bar for ONE pre-registered hypothesis and the wrong one for the
    maximum of a search: the lab has now timed the entries of every rule it
    measured, so the best of them inherits the maximum of that many draws.

    Measured on the registry that prompted this: 620 configs carry a control, 97
    of them read "informative", and their largest edge_t is 3.19 — inside the 3.12
    that 620 coin flips are expected to produce. Every one of those readings was
    its own search's reflection, not timing skill.

    Only the WORD and the bar are revised; the measured numbers (edge_r, edge_t,
    the two standard errors) are what the simulator produced and re-running them
    would add another row of the same hypothesis. The original bar is kept as
    `graded_at_t_bar` so the revision is auditable.
    """
    nt = row.get("null_timing")
    if not isinstance(nt, dict) or not nt or nt.get("edge_t") is None:
        return row
    bar = wf.search_bar(trials, floor=wf.NULL_MIN_T)
    old_bar = nt.get("t_bar")
    # Compared at the precision the bar is STORED in (two decimals). Comparing the
    # full float makes the re-grade non-idempotent — the stored 3.12 differs from
    # the computed 3.1185 by 0.0015, so every load would count it as a fresh
    # revision and rewrite `graded_at_t_bar` to the value it just wrote.
    if isinstance(old_bar, (int, float)) and round(float(old_bar), 2) == round(bar, 2):
        return row          # already graded against this search
    t = float(nt["edge_t"])
    informative = t >= bar
    net_r = nt.get("net_r")
    new = dict(nt)
    new["t_bar"] = round(bar, 2)
    new["trials"] = int(trials)
    # The ORIGINAL bar is kept on a re-grade: this field is the audit trail of what
    # the reading was first compared against, so a second pass must not overwrite
    # it with the interim value it wrote.
    new["graded_at_t_bar"] = nt.get("graded_at_t_bar", old_bar)
    new["reading"] = ("clears the toll" if informative
                      and isinstance(net_r, (int, float)) and net_r > 0 else
                      "informative but under the toll" if informative else
                      "worse than random" if t <= -wf.NULL_MIN_T else
                      "no timing information" if float(nt.get("edge_r") or 0) <= 0 else
                      "indistinguishable from random")
    return {**row, "null_timing": new}


def _stale_null(row: dict) -> dict:
    """A random-timing reading graded on a broken error bar is not a reading.

    The control's 2-sigma bar divided the edge by the Monte Carlo error of the
    control's own average, omitting the rule book's sampling error — so it called
    49% of 120 books with genuinely random entries "informative" (and 73% at more
    draws, the signature of a wrong denominator). Readings stamped before
    `wf.NULL_BAR_VERSION` were graded that way and are set aside here, moved to
    `null_timing_stale` so the numbers stay auditable, rather than being handed to
    a reader as evidence. `None` is the state every consumer already understands
    as "not tested", so nothing downstream has to learn a new word.
    """
    nt = row.get("null_timing")
    if not isinstance(nt, dict) or not nt:
        return row
    if nt.get("bar") == wf.NULL_BAR_VERSION:
        return row
    return {**row, "null_timing": None, "null_timing_stale": nt}


def key(entry: dict) -> tuple:
    return (entry.get("family"), entry.get("timeframe"), json.dumps(entry.get("params"),
                                                                   sort_keys=True))


def done() -> set[tuple]:
    return {key(e) for e in load()}


def leaderboard(rows: list[dict] | None = None) -> list[dict]:
    """Rank the hypotheses in ONE unit: folds won after costs, then net R per trade.

    What this used to be, and what it cost. The sort key was
    ``(folds_positive, avg_r)``, and neither half was the unit it looked like:

    * ``avg_r`` is the *gross* price-move multiple on every row — the tie-break was
      a number the venue had already taken a cut of. Measured 2026-12-02, at equal
      fold count, 329 pairs are ordered backwards by it, i.e. a config that loses
      money sits above one that keeps it (``ha_trend 15`` gross +0.082 / net -0.049
      above ``rsi_reversion 240`` gross +0.058 / net +0.054).
    * ``folds_positive`` is post-cost on 740 rows and pre-cost on 176 legacy ones,
      where the stored count equals the number of *gross*-positive folds for 173 of
      them. The first row of the shortlist was one of those: ``ha_trend 120`` at a
      3xATR stop claiming 6/6 that was counted before fees, against the live rule's
      own cell which is honestly 5/6 net.

    So the first entry of the board the owner reads was a pre-cost result, and the
    search's "current best" was the same row. It made +5.60 USD a trade — at 0.09
    trades a day, holding 62 hours. Both facts were true and the ranking said
    "best".

    Nothing is dropped: all 1,244 rows are still returned. The ordering is what
    changed, so that a row can only outrank another on a number both of them
    actually paid for:
    post-cost folds first, then pre-cost rows (flagged ``folds_graded_on="gross"``),
    then rows with no fold detail at all, and within each band by folds won and then
    by per-trade expectancy in that band's own unit.
    """
    rows = rows if rows is not None else load()
    ranked = []
    for r in rows:
        s = wf.net_fold_summary(r.get("folds"), r.get("folds_positive"))
        if s is None:
            # No fold detail to count. Keep the stored columns (so nothing that
            # reads this board loses a row) but rank it below anything measured.
            ranked.append({**r, "folds_graded_on": None,
                           "net_r": None, "folds_net_positive": None})
            continue
        row = {**r, "folds_graded_on": s["graded_on"],
               "net_r": (round(s["net_r"], 4) if s["net_r"] is not None else None),
               "folds_net_positive": s["positive"], "folds_net_total": s["total"]}
        ranked.append(row)
    # Post-cost rows first (graded_on="net" outranks "gross"), then fold count, then
    # expectancy. A pre-cost row can never outrank a post-cost one.
    order = {"net": 2, "gross": 1, None: 0}
    return sorted(ranked, key=lambda r: (order.get(r["folds_graded_on"], 0),
                                        r.get("folds_net_positive")
                                        if r.get("folds_net_positive") is not None
                                        else (r.get("folds_positive") or 0),
                                        (r.get("net_r") if r.get("net_r") is not None
                                         else (r.get("avg_r") or -9e9))),
                  reverse=True)


def shortlist_text(rows: list[dict] | None = None, top: int = 8) -> str:
    """The board as text, stating for each row which unit its fold count is in.

    The CLI's table prints ``avgR`` (gross, always) beside a fold count that is
    post-cost on most rows and pre-cost on the legacy ones, in the same column. A
    reader cannot tell which is which, so the fix here is only that the unit is
    printed beside the number: ``6/6 net`` versus ``6/6 gross``.

    The last column is the random-timing control in one word, because it changes
    what the row above it means: a rule whose entries do not beat a dart is dead
    however small its loss per trade, and a rule whose entries do beat it but by
    less than the toll is a cost problem, not a signal problem. Rows measured
    before the control existed say ``untested`` rather than being assumed either
    way.
    """
    rows = leaderboard(rows)
    out = ["%-15s %4s %6s %7s %8s %6s  %s"
           % ("family", "tf", "trades", "netR", "folds", "money", "entries vs a dart")]
    for r in rows[:top]:
        m = ((r.get("scalp") or {}).get("metrics")) or {}
        grad = {"net": "net", "gross": "gross", None: "n/a"}.get(r.get("folds_graded_on"), "n/a")
        npt = m.get("net_per_trade_usd")
        null = r.get("null_timing") or {}
        if not null:
            verdict = "untested"
        elif null.get("error"):
            verdict = "unproven"
        else:
            verdict = {"no timing information": "no better than random",
                       "worse than random": "worse than random",
                       "indistinguishable from random": "indistinguishable from random",
                       "informative but under the toll": "real but under the toll",
                       "clears the toll": "beats the toll"}.get(
                           str(null.get("reading") or ""), "unproven")
            verdict += " (%+.3fR)" % (null.get("edge_r") or 0.0)
        out.append("%-15s %4s %6d %7s %8s %6s  %s"
                   % (r.get("family"), str(r.get("timeframe")), r.get("trades") or 0,
                      ("%+.3f" % r["net_r"]) if r.get("net_r") is not None else "n/a",
                      "%d/%d %s" % (r.get("folds_net_positive")
                                    if r.get("folds_net_positive") is not None
                                    else (r.get("folds_positive") or 0),
                                    r.get("folds_net_total") or (r.get("folds_total") or 0), grad),
                      ("%+.2f" % npt) if npt is not None else "n/a", verdict))
    return "\n".join(out)


def best_row(rows: list[dict] | None = None) -> dict | None:
    """The one config the search should refine next: the best POST-COST result.

    This exists so a caller cannot accidentally anchor on a pre-cost row the way
    `leaderboard()[0]` used to: a legacy row whose fold count was taken before fees
    is not evidence that a rule survives the venue, and refining its neighbourhood
    spends the queue on a result the fees may already have erased.
    """
    for r in leaderboard(rows):
        if r.get("folds_graded_on") == "net" and r.get("net_r") is not None:
            return r
    return None


# One parsed frame per (file, mtime, size) for the life of the process.
#
# Measured 2026-12-09: a single `run_one` on WEEKLY bars - about 300 rows - took 44
# seconds, because `data.fetch` -> `load_csv` re-parsed the 1,064,291-row 5-minute CSV
# three times inside one measurement, and the loop calls that path for every cell. The
# profile put 1,064,291 `csv.__next__` calls and 8.5s of `load_csv` at the top, with SSL
# reads and `time.sleep` behind them from the freshness check.
#
# The key includes the file's mtime and size, so an append by another process (the tick
# and the hourly agent job both write these files) invalidates the entry rather than
# serving a stale frame. That is what makes a cache safe here: the data really does change
# underneath, and the only correct key is the file identity.
_BARS_CACHE: dict[tuple, list[dict]] = {}
_BARS_CACHE_MAX = 6


def _load_cached(path) -> list[dict]:
    from pathlib import Path as _P
    p = _P(path)
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return data.load_csv(p)          # unreadable stat: just read it
    hit = _BARS_CACHE.get(key)
    if hit is not None:
        return hit
    bars = data.load_csv(p)
    if len(_BARS_CACHE) >= _BARS_CACHE_MAX:
        _BARS_CACHE.clear()              # a tick measures a handful of frames; no LRU needed
    _BARS_CACHE[key] = bars
    return bars


def _bars(timeframe: str, days: int = 2000) -> tuple[list[dict], list[tuple[int, int]]]:
    path = data.fetch("PIONEX:BTCUSDT.P", timeframe, days)
    bars = _load_cached(path)
    return bars, wf.folds_by_time(bars, 6)


def series_problems(bars: list[dict], timeframe: str, days: int,
                    step_ms: int | None = None) -> list[str]:
    """What is wrong with this series for a `timeframe` measurement, if anything.

    Pure and cheap so it is testable offline. Three independent failure modes,
    each of which silently produced a gradeable result before:

    * **wrong spacing** — the bars are not the interval that was asked for
      (`1m` and `1M` resolving to one cache file);
    * **missing bars** — a gap in the middle makes the span look long while most
      of it is absent, so folds fall on empty stretches and "trades per day"
      divides by a span the data does not cover;
    * **duplicated timestamps** — one bar counted twice inflates the trade count
      and telescopes a hold to zero bars.
    """
    from . import venue
    problems: list[str] = []
    if len(bars) < 2:
        return ["series has %d bars; nothing to measure" % len(bars)]
    try:
        step = step_ms or venue.step_ms(_binary_interval(timeframe))
    except ValueError:
        return ["unsupported timeframe %r for an integrity check" % timeframe]

    steps = [bars[i]["t"] - bars[i - 1]["t"] for i in range(1, len(bars))]
    ordered = sorted(steps)
    median = ordered[len(ordered) // 2]
    if median <= 0:
        return ["series is not time-ordered (median bar spacing %s)" % median]
    if abs(median - step) > step * STEP_TOLERANCE:
        problems.append("bars are %.1f min apart but %s was requested (expected %.1f min)"
                        % (median / 60_000, timeframe, step / 60_000))

    # Coverage is measured against the span the series actually covers, not the
    # window requested: a venue whose history is younger than `days` is short but
    # sound (weekly/monthly here), while a series that is dense for an hour and
    # monthly for seven years fails this outright.
    span = bars[-1]["t"] - bars[0]["t"]
    implied = int(round(span / max(median, 1))) + 1
    coverage = len(bars) / implied if implied else 0.0
    gaps = sum(1 for s in steps if s > median * 1.5)
    if coverage < MIN_COVERAGE:
        problems.append("only %d bars over a %.0f-day span that implies %d (%.2f%% coverage, "
                        "%d gap(s))" % (len(bars), span / 86_400_000, implied,
                                        100 * coverage, gaps))

    dupes = sum(1 for s in steps if s == 0)
    if dupes:
        problems.append("%d duplicated timestamps" % dupes)
    return problems


def _binary_interval(timeframe: str) -> str:
    """TradingView-style code -> the venue's interval string (`1` -> `1m`)."""
    from . import data as data_mod
    return data_mod.normalise_interval(timeframe)


def check_series(bars: list[dict], timeframe: str, days: int) -> dict:
    """Audit a series and remember every refusal, so drift shows up as a series.

    The sidecar is the point: one refusal is a bug, a run of them is a data
    problem, and only the sidecar makes that difference visible after the fact.
    """
    problems = series_problems(bars, timeframe, days)
    record = {"ok": not problems, "timeframe": str(timeframe), "days": int(days),
              "bars": len(bars), "problems": problems}
    if bars:
        record["first"] = bars[0]["t"]
        record["last"] = bars[-1]["t"]
    try:
        history = json.loads(_integrity_path().read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        history = {}
    key = str(timeframe)
    row = history.setdefault(key, {"refusals": 0, "checks": 0, "recent": []})
    row["checks"] = int(row.get("checks", 0)) + 1
    if problems:
        row["refusals"] = int(row.get("refusals", 0)) + 1
        recent = [r for r in (row.get("recent") or [])][-9:]
        recent.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "bars": len(bars), "problems": problems})
        row["recent"] = recent
    row["last"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        _integrity_path().write_text(json.dumps(history, indent=1), encoding="utf-8")
    except OSError:
        pass
    return record


def quarantine(timeframes: tuple[str, ...], reason: str) -> dict:
    """Withdraw every registry row for `timeframes` and archive them.

    A measurement graded on a series that was never the interval claimed is not
    evidence, and `keep-the-failures` is a rule about honest failures, not about
    keeping rows whose input was defective. The rows are moved to an archive
    file rather than dropped, so the withdrawal is auditable.
    """
    rows = load()
    doomed = [r for r in rows if str(r.get("timeframe")) in timeframes]
    kept = [r for r in rows if str(r.get("timeframe")) not in timeframes]
    archive = config.DATA / "research_registry_quarantined.jsonl"
    if doomed:
        with archive.open("a", encoding="utf-8") as fh:
            for r in doomed:
                fh.write(json.dumps({**r, "quarantined": datetime.now(timezone.utc)
                                     .isoformat(timespec="seconds"),
                                     "quarantine_reason": reason}) + "\n")
        _registry_path().write_text("".join(json.dumps(r) + "\n" for r in kept), encoding="utf-8")
    return {"withdrawn": len(doomed), "remaining": len(kept), "timeframes": list(timeframes),
            "archive": str(archive) if doomed else None, "reason": reason}


def _candidate_pool(family: str, timeframe: str, params: dict | None, stop_atr: float,
                    rows: list[dict] | None = None, cap: int = 12,
                    entry_fill: str | None = None,
                    exit_fill: str | None = None) -> dict:
    """Every config this lab measured in the same cell, plus the one being graded.

    The walk-forward has to choose among the configs that actually competed, not
    among the ones someone remembers: the cell's registry rows *are* the search.
    Capped, because a cell is bounded by `PARAM_GRID` plus its stop grid and the
    extra simulations are the only cost of this audit.

    `entry_fill`/`exit_fill` narrow the search to configs measured on the same
    cost arm as the row being audited. They are a filter, not a second shortlist:
    a maker-entry config never competed against a taker-entry one for this row's
    place, because the two are different experiments (see `_walk_forward_block`).
    Left as None the pool is the cell's whole history, which is what every row
    written before 2026-12-06 was graded on.
    """
    seen: dict[str, tuple[dict, float]] = {}
    for row in (rows or []):
        if str(row.get("timeframe")) != str(timeframe) or row.get("family") != family:
            continue
        if not row.get("trades"):
            continue
        if entry_fill is not None or exit_fill is not None:
            venue = row.get("venue") if isinstance(row.get("venue"), dict) else {}
            # A row with no venue block was never stamped with an arm. Excluding it
            # would silently shrink the pool to the rows written after the stamp
            # existed, which is a different search; keep it, because its absence
            # is "not stated", not "a different arm".
            if venue:
                v_entry = venue.get("entry_fill") or "taker"
                v_exit = venue.get("exit_fill") or "taker"
                if entry_fill is not None and v_entry != entry_fill:
                    continue
                if exit_fill is not None and v_exit != exit_fill:
                    continue
        key = json.dumps([row.get("params") or {}, row.get("stop_atr")], sort_keys=True)
        seen[key] = (row.get("params") or {}, float(row.get("stop_atr") or 3.0))
    key = json.dumps([params or {}, stop_atr], sort_keys=True)
    seen.setdefault(key, (params or {}, float(stop_atr)))
    if len(seen) > cap:
        # keep the config being graded plus the alphabetically-first others, so the
        # pool is deterministic rather than whichever rows happened to be newest
        mine = seen.pop(key)
        trimmed = dict(sorted(seen.items())[:cap - 1])
        trimmed[key] = mine
        seen = trimmed
    return {f"{json.dumps(p, sort_keys=True)}/s{st:g}": (p, st) for (p, st) in seen.values()}


def _walk_forward_block(bars: list[dict], family: str, timeframe: str,
                        params: dict | None, stop_atr: float,
                        rows: list[dict] | None = None,
                        entry_fill: str | None = None,
                        exit_fill: str | None = None,
                        maker_fill: str | None = None) -> dict:
    """Simulate the cell's configs once each and run the purged walk-forward.

    The cost arm is passed through, and until 2026-12-06 it was not: this block
    called `families.run` with its defaults, so every candidate in the audit was
    re-simulated taker-entry/taker-exit while the row being graded may have been
    measured at maker entry. Two things went wrong at once, and both are the same
    mistake — grading a different experiment than the one on the row:

      * the search the walk-forward had to choose from was not the search that
        produced the row, so the out-of-sample number described configs the row
        never competed against;
      * the measured edge itself moved. On the 1-hour supertrend cell (mult 6,
        ATR length 10, 3x stop, 1,500 days) the same trades pay **+0.436R** out of
        sample at maker entry with 4 of 4 slices positive and a newest slice of
        +0.304R, and **+0.349R** at taker entry where the newest slice keeps only
        37% of the average — `_oos_holds` accepts the first and refuses the
        second with the words "it has faded, not cooled". Same rule, same tape,
        same days: only the fee on one leg differs.
    """
    pool = _candidate_pool(family, timeframe, params, stop_atr, rows,
                           entry_fill=entry_fill, exit_fill=exit_fill)
    cost = {}
    if entry_fill:
        cost["entry_fill"] = entry_fill
    if exit_fill:
        cost["exit_fill"] = exit_fill
    if maker_fill:
        cost["maker_fill"] = maker_fill
    candidates = {}
    for label, (p, st) in pool.items():
        try:
            sim = families.run(bars, family, params=p, stop_atr=st, **cost)
        except Exception:
            continue
        if sim.get("trades"):
            candidates[label] = (sim["trade_list"], {"params": p, "stop_atr": st})
    if not candidates:
        return {"slices": [], "slice_count": 0, "trades": 0, "avg_r": None,
                "oos_r": None, "why": "no config in this cell produced trades"}
    return wf.walk_forward(bars, candidates)


def _oos_holds(wf_block: dict | None, min_slices: int = 2) -> tuple[bool, str]:
    """Does the walk-forward support the rule the six folds just promoted?

    Pure, so the gate and the tests read the same rule. The bar is deliberately
    weak on *magnitude* and strict on *sign*: the out-of-sample expectancy has to
    be positive, positive in most slices, and — the part a decayed edge fails —
    still positive on the most recent slice. A rule that paid well five years ago
    and nothing since is exactly what an averaged number hides.
    """
    if not isinstance(wf_block, dict) or not wf_block.get("slice_count"):
        return False, "no walk-forward record"
    total = int(wf_block.get("slice_count") or 0)
    good = int(wf_block.get("positive_slices") or 0)
    need = min(int(min_slices), total)
    if total < 2:
        return False, "walk-forward had %d scorable slice(s)" % total
    oos = wf_block.get("oos_r")
    if oos is None:
        return False, "walk-forward scored no out-of-sample trades"
    if oos <= 0:
        return False, ("out-of-sample %+.3fR over %d trades — the fold edge does not "
                       "survive having to choose the rule on the past"
                       % (oos, wf_block.get("trades") or 0))
    if good < need:
        return False, ("out-of-sample positive in only %d/%d slices (%+.3fR overall)"
                       % (good, total, oos))
    last = wf_block.get("last_slice_r")
    if last is None or last <= 0:
        return False, ("out-of-sample decays to %s on the latest slice (%d trades) — the "
                       "edge is in the old regime, not the tape being traded"
                       % (("%+.3fR" % last) if last is not None else "no trades",
                          wf_block.get("last_slice_trades") or 0))
    retained = wf_block.get("retained")
    if retained is not None and retained < wf.WF_MIN_RETAINED:
        return False, ("latest slice keeps only %.0f%% of its out-of-sample edge "
                       "(%+.3fR vs %+.3fR) — it has faded, not cooled"
                       % (100 * retained, last, oos))
    return True, "out-of-sample %+.3fR over %d trades, %d/%d slices positive, latest %+.3fR" % (
        oos, wf_block.get("trades") or 0, good, total, last)


def run_one(family: str, timeframe: str = "240", params: dict | None = None,
            stop_atr: float = 3.0, days: int | None = None,
            entry_fill: str = "taker", exit_fill: str = "taker",
            maker_fill: str = "touch", stop_fill: str = "stop",
            check_stops: bool = True, size_mode: str = "risk",
            margin_pct: float | None = None, max_leverage: float | None = None,
            take_profit: float | None = None) -> dict:
    """Measure one rule and record it.

    The cost arguments are not decoration: until they existed here, the queue could
    *propose* a maker arm and this recorder would silently measure a taker one
    instead, recording a lie under the honest name. Every cost axis the queue can
    search has to reach the simulator.

    `stop_fill` was the one axis that still lied after the others were fixed: this
    recorder accepted it, passed it to `families.run`, and never loaded the
    1-minute series — so a caller asking for a taped stop got `stop(no-tape)` and
    level fills, every time.

    Two things now fix that, and neither changes a stored number:

    * the tape is loaded here, so `"gap"` (level unless the trigger minute opened
      through it) and `"subbar"` (the pessimistic worse-of bound) are arms this
      recorder can actually measure;
    * `check_stops` verifies the **level** arm — the default, and the assumption
      every row in the registry already carries — from the tape, and stamps what
      it found. That is the difference between "we assume stops fill at their
      level" and "on these 589 stops, none gapped, so they did".

    The default stays `"stop"` on purpose: `loop._cost_key` treats the stop arm as
    part of a run's identity, so switching the default would make every one of the
    1,157 measured rows look unmeasured and re-run the whole registry.
    """
    days = days or TIMEFRAMES.get(str(timeframe), 2000)
    bars, folds = _bars(timeframe, days)
    # Refuse to grade a series that is not the interval asked for: a wrong or
    # holed series still produces folds, trades and an equity curve, so without
    # this gate the defect is invisible in the result.
    audit = check_series(bars, timeframe, days)
    if not audit["ok"]:
        refused = {"family": family, "timeframe": timeframe, "params": params or {},
                   "stop_atr": stop_atr, "trades": 0, "verdict": "refused",
                   "folds_positive": 0, "folds_total": 0, "avg_r": 0.0,
                   "worst_fold_r": 0.0, "bars": len(bars), "days": days,
                   "integrity": audit,
                   # The cost arm this refusal was asked for. Without it the row does
                   # not describe the same experiment as the graded run that follows,
                   # so the two are never recognised as the same config and the bad
                   # series is retried forever (sma_cross monthly: 770 identical
                   # refusals, one every three minutes).
                   "venue": {"entry_fill": "maker" if str(entry_fill).lower().startswith("maker") else "taker",
                             "exit_fill": "maker" if str(exit_fill).lower().startswith("maker") else "taker",
                             "maker_fill": "through" if str(maker_fill).lower().startswith("through") else "touch",
                             "stop_fill": stop_fill or "stop",
                             # The sizing arm it was asked for, same argument as the
                             # fills above and measured 2026-12-09: the canonical
                             # queue retires a cell only when the row's own sizing
                             # matches the arm, so a refusal stamped with no sizing
                             # (the margin arms read back as `risk` 0x) could never
                             # retire any of them and sma_cross monthly was refused
                             # once per arm, forever, at ~5s a time.
                             "size_mode": str(size_mode or "risk").lower(),
                             "margin_pct": (float(margin_pct) if str(size_mode).lower() == "margin"
                                            and margin_pct is not None else None),
                             "max_leverage": (families.MAX_LEVERAGE if max_leverage is None
                                              else min(float(max_leverage), families.MAX_LEVERAGE))},
                   "reason": "series is not a usable %sm series: %s"
                             % (timeframe, "; ".join(audit["problems"]))}
        record(refused)    # recorded, not silently retried; the loop moves past it
        return refused
    # The tape the fills are priced from. Loading it here rather than in the
    # simulator is the whole fix: `families.run` can only read a tape it is
    # handed, and this recorder used to hand it none, so `stop_fill="subbar"`
    # measured level fills and stamped them `stop(no-tape)`. A stop that cannot
    # be priced from tape is now declared by the run's own venue block, not by
    # the caller's intention.
    stop_index = None
    tape = None
    taped_arm = str(stop_fill).lower().startswith(("sub", "gap"))
    if taped_arm or check_stops:
        try:
            from . import sim_stops
            # Which tape can reach THIS frame, chosen by measured coverage rather
            # than by grain: the minute feed covers 99.7% of a 5-minute frame and
            # 15% of a 2,000-day 15-minute one, so grain alone would leave the lead
            # scalp frame permanently unverified. The chosen tape names itself, and
            # a coarse one caps the claim the row is allowed to make.
            stop_index = sim_stops.tape_for(bars, "BTCUSDT", allow_fetch=True)
            if stop_index:
                tape = stop_index.doc()
            else:
                stop_index = None
        except Exception:                    # no tape: the run declares it, never fakes it
            stop_index = None
    stats = families.run(bars, family, params=params, stop_atr=stop_atr,
                         entry_fill=entry_fill, exit_fill=exit_fill,
                         maker_fill=maker_fill, stop_fill=stop_fill,
                         stop_index=stop_index, size_mode=size_mode,
                         margin_pct=(50.0 if margin_pct is None else margin_pct),
                         max_leverage=max_leverage, take_profit=take_profit)
    # The stop assumption, checked rather than assumed. The level arm is what
    # every stored row was measured with; the gap arm is what the tape can show.
    # They agree on BTC in every cell probed (0 gapped stops in 3,846 sampled
    # stops across 5m/15m), so the cheap default is *right* — but "right so far"
    # is a claim that has to be re-tested on each run, not a licence to stop
    # looking. When they disagree the tape wins: the row is then recorded from
    # the gap arm and says why, because a level fill that gapped is optimistic by
    # exactly the gap.
    stop_check = None
    if (check_stops and stop_index and not taped_arm and stats.get("trades")
            and (stats.get("venue") or {}).get("stops_exited")):
        # Coverage first, simulation second. The 300-day tape covers 99.7% of the
        # 5m cache but only 15% of a 400-day 15m one, so checking a slow frame
        # would pay for a second full simulation to learn that almost every stop
        # is outside the tape. Price the coverage from the bars before spending
        # anything: below half, the honest word is `unmeasured`, and that is known
        # without running the arm.
        try:
            step = (bars[1]["t"] - bars[0]["t"]) if len(bars) > 1 else 0
            # A sample, not the whole file: coverage is a property of where the
            # tape sits, and 4,000 evenly-spaced probes answer it without paying
            # a minute lookup per bar on a 192,000-bar frame.
            stride = max(1, len(bars) // 4000)
            probes = bars[::stride]
            covered = sum(1 for b in probes if stop_index.covers(b["t"], step))
            cover_share = (covered / len(probes)) if probes else 0.0
            exited = (stats.get("venue") or {}).get("stops_exited") or 0
            # The grain that priced these stops. A 5-minute tape reading a
            # 15-minute bar is a real sub-bar measurement, but a weaker one than a
            # minute tape: it can miss a gap inside one of its own bars. Every row
            # records which tape answered, so a verified cell never overstates the
            # resolution behind it.
            grain = getattr(stop_index, "grain", 60_000)
            grain_txt = getattr(stop_index, "label", "1-minute")
            coarse = grain > 60_000
            if cover_share < 0.5:
                stop_check = {
                    "arm_measured": "stop", "arm_checked_against": None,
                    "stops_exited": exited, "sampled": 0, "gapped": None,
                    "sampled_share": 0.0, "tape_bar_share": round(cover_share, 3),
                    "tape_grain": grain_txt,
                    "verdict": "unmeasured",
                    "why": ("the %s tape reaches only %.0f%% of this frame's "
                            "bars, so the level fill is an assumption here, not a "
                            "measurement" % (grain_txt, 100.0 * cover_share)),
                }
            else:
                gapped_run = families.run(bars, family, params=params, stop_atr=stop_atr,
                                          entry_fill=entry_fill, exit_fill=exit_fill,
                                          maker_fill=maker_fill, stop_fill="gap",
                                          stop_index=stop_index)
                gv = gapped_run.get("venue") or {}
                sampled, gaps = gv.get("stops_sampled") or 0, gv.get("stops_gapped") or 0
                exited = gv.get("stops_exited") or exited
                share = (sampled / exited) if exited else None
                delta = (gapped_run.get("avg_r") or 0.0) - (stats.get("avg_r") or 0.0)
                if sampled and not gaps:
                    # A coarse tape agreeing with the level is a real measurement,
                    # but a weaker one: it can miss a gap inside its own bars, so
                    # the row is labelled with the grain rather than presented as a
                    # minute read. Only a minute tape earns the unqualified word.
                    verdict = "verified" if not coarse else "verified-coarse"
                    why = ("%d of %d stops priced from the %s tape, none opened "
                           "through its level, so the level fill is what the tape "
                           "shows%s"
                           % (sampled, exited, grain_txt,
                              "" if not coarse else
                              " (a gap smaller than one %d-minute bar could not be "
                              "seen, so this reads as a floor on the cost, not a "
                              "ceiling)" % (grain // 60_000)))
                elif gaps:
                    verdict = "level-assumption-wrong"
                    why = ("%d of %d sampled stops opened through their level; this "
                           "row is optimistic by %.4fR a trade"
                           % (gaps, sampled, max(0.0, -delta)))
                else:
                    verdict = "unmeasured"
                    why = ("the %s tape covers %.0f%% of this frame's bars but no "
                           "stop in the run fell inside it, so the level fill is an "
                           "assumption here" % (grain_txt, 100.0 * cover_share))
                stop_check = {
                    "arm_measured": "stop", "arm_checked_against": "gap",
                    "stops_exited": exited, "sampled": sampled, "gapped": gaps,
                    "sampled_share": round(share, 3) if share is not None else None,
                    "tape_bar_share": round(cover_share, 3),
                    "tape_grain": grain_txt,
                    "avg_r_delta": round(delta, 4),
                    "verdict": verdict, "why": why,
                }
                if gaps:
                    # The tape contradicts the assumption on this cell. The numbers
                    # stay on the arm the row's identity names — swapping them would
                    # make the queue see a different config and re-run it forever —
                    # but the row is stamped with the measured overstatement so no
                    # reader treats the level fill as verified. A non-zero count
                    # here is a work order, not a footnote.
                    stop_check["recorded_from"] = "stop"
                    stop_check["optimistic_by_r"] = (round(-delta, 4)
                                                     if delta < 0 else 0.0)
        except Exception as exc:             # a failed check is declared, not hidden
            stop_check = {"verdict": "error", "why": str(exc)}

    # The doctrine's own null, on every measurement: what the same trades would
    # have earned entered at random times, with the same stop, holds and sides.
    # Without it a rule that lost 7 cents a trade looked the same whether its
    # entries carried no information at all or carried information worth less
    # than the toll — and those two need opposite next experiments.
    null_timing = None
    # The size of the timing search, which is what the control's threshold has to
    # be graded against. Read before this run is recorded, and the run itself joins
    # the count (a candidate is one more hypothesis tried).
    from . import metrics as metrics_mod
    null_trials = wf.null_trials_of(load(), candidate={
        "family": family, "timeframe": timeframe, "params": stats["params"],
        "stop_atr": stop_atr})
    if stats.get("trades"):
        try:
            null_timing = wf.random_timing(bars, stats["trade_list"], stop_atr,
                                           trials=null_trials)
        except Exception as exc:             # a failed control is declared, not hidden
            null_timing = {"reading": "unproven", "error": str(exc)[:200]}

    if not stats["trades"]:
        empty = {"family": family, "timeframe": timeframe, "params": stats["params"],
                 "stop_atr": stop_atr, "trades": 0, "verdict": "no trades",
                 "days": days, "venue": stats.get("venue"),
                 "folds_positive": 0, "folds_total": 0, "avg_r": 0.0, "worst_fold_r": 0.0}
        record(empty)      # so the brief stops re-proposing it
        return empty
    fr = wf._fold_stats(bars, {"trade_list": stats["trade_list"]}, folds)
    # The candidate is the best of every configuration this lab has measured, so
    # its own Sharpe has to be deflated by that search before it is graded. The
    # count is read from the registry (it grows as the loop works) plus this
    # measurement, which joins the search it is being graded against.
    from . import metrics as metrics_mod
    me = {"family": family, "timeframe": timeframe, "params": stats["params"],
          "stop_atr": stop_atr, "days": days}
    overall, within = metrics_mod.trials_of(load(), family, str(timeframe), candidate=me)
    trials = overall
    # Graded on the net series, like every fold statistic above: a candidate whose
    # gross Sharpe is bought by the search was, net, bought even more cheaply.
    net_series = wf.net_rs(stats["trade_list"])
    selection = metrics_mod.deflate(net_series, trials)
    selection["within_cell"] = metrics_mod.deflate(net_series, within)
    # One partition can be luck. The same trades are re-graded under five further
    # boundary phases, and the *reported* fold count is conservative: a rule that
    # survives the sweep keeps its full count, and a rule whose 6/6 only exists on
    # the canonical cut is recorded at its worst phase. Every downstream consumer
    # (the loop's candidate test, the ship gate, the breadth label, the card)
    # then reads an honest number without needing to know the sweep exists.
    robustness = wf.fold_sweep(bars, stats["trade_list"], len(fr))
    # Per-trade expectancy per fold, the same unit as `avg_r` and as the boundary
    # sweep — and after both cost legs, because a fold that only paid gross is not
    # a fold that paid. Measured on this registry: 3 of the 7 hypotheses ever
    # graded all-fold-positive lose a fold when the fee is charged, so this is the
    # difference between a 6/6 and a ship gate that lets a break-even rule through.
    canonical_positive = wf.folds_positive_count(fr)
    # The same six stretches in money rather than per-risk. A report prints
    # "made $1.22 a trade" and "won money in N of the 6 stretches" in one breath,
    # and until this existed the second was a per-risk average: measured 2026-12-04
    # on supertrend 15m, stretch 5 averages +0.007R and -$0.03 a trade on identical
    # fills, and across 60 phase-cuts of 10 live rules the two units disagree about
    # a stretch's sign 10 times. Capped by the worst phase for the same reason the
    # R count is (see `wf.grade`).
    canonical_money = wf.folds_positive_money_count(fr)
    money_caps = [p["folds_positive_money"] for p in (robustness.get("phases") or [])
                  if isinstance(p.get("folds_positive_money"), int)]
    reported_money = (canonical_money if canonical_money is None else
                      (min([canonical_money] + money_caps) if money_caps
                       else canonical_money))
    canonical_worst = wf.fold_worst_r(fr) or 0.0
    robust = bool(robustness.get("robust"))
    reported_positive = (canonical_positive if robust or not robustness.get("phase_count")
                         else min(canonical_positive, robustness["min_folds_positive"]))
    # The ranking key is "worst fold first", so that number must not be the
    # flattering partition either. The typical (median) phase is used when it is
    # worse than the canonical cut: a rule whose worst fold is +0.15R/trade on one
    # cut and +0.06R/trade on most others is a +0.06R rule.
    median_worst = robustness.get("median_worst_r")
    reported_worst = (min(canonical_worst, median_worst)
                      if isinstance(median_worst, (int, float)) else canonical_worst)
    entry = {
        "family": family, "timeframe": timeframe,
        "params": stats["params"], "stop_atr": stop_atr,
        "trades": stats["trades"], "win_rate": round(stats["win_rate"], 1),
        "avg_r": round(stats["avg_r"], 3),
        "profit_factor": round(stats["profit_factor"], 2) if stats["profit_factor"] else None,
        "net_pct": round(stats["net_pct"], 1), "max_dd_pct": round(stats["max_dd_pct"], 1),
        "sharpe": round(stats["sharpe"], 2),
        "folds_positive": reported_positive, "folds_total": len(fr),
        "folds_positive_canonical": canonical_positive,
        # The same six stretches counted in money. A reader of the "per trade"
        # column is reading dollars, so the stretch count he reads beside it must
        # be dollars too; `folds_positive` stays for the gates, which grade on
        # per-risk R because that is the unit that survives position sizing.
        "folds_positive_money": reported_money,
        "fold_unit": "per-trade R, net of both legs",
        "fold_unit_money": "per-trade dollars, net of fees, funding and spread",
        "worst_fold_r": round(reported_worst, 2),
        "worst_fold_r_canonical": round(canonical_worst, 2),
        "folds": fr, "selection": selection,
        # How much of the fold record is a handful of trades rather than a rule.
        # Stamped on every measurement because it costs one pass over trades that
        # were already simulated, plus one set of random books.
        #
        # Graded against those books since LUCK_VERSION 2. Until then this was the
        # raw fold count, and that bar cannot tell a rule from a dart: measured
        # 2026-12-05, random books with the same count, sides, holds, stop and toll
        # fail it 60-70% of the time, and every supertrend cell was refused by it
        # while sitting inside the random books' own spread (p = 0.30-0.50).
        "luck": wf.luck_vs_control(bars, stats["trade_list"], stop_atr, len(fr)),
        "bars": len(bars), "days": days,
        "scalp": stats.get("scalp"),
        # HOW the run was executed. Without this a maker arm and a taker arm are
        # indistinguishable in the registry, so the cost paper trail cannot be read
        # back and the queue cannot tell that it already measured one of them.
        "venue": stats.get("venue"),
        # What the 1-minute tape covered, when one was loaded. A taped arm whose
        # tape reached 15% of the bars is a measurement of 15% of the stops, and
        # the row has to say so: `stops_unsampled` gives the count, this gives the
        # coverage that explains it.
        "stop_tape": tape,
        # The level assumption, checked against the tape on THIS run. A row that
        # says `verified` had every stop in it re-priced from the minute data and
        # none of them gapped; a row that says `unmeasured` is a level fill nobody
        # could check. Before this stamp existed, every level row read the same
        # whether or not the tape had ever looked at it.
        "stop_check": stop_check,
        # What random entry times would have earned with this rule's own stop,
        # holds and sides. `reading` is one of: edge clears the toll / edge
        # smaller than the toll / no timing information. A row with no control
        # (fewer than 40 trades) carries None and reads as unproven.
        "null_timing": null_timing,
        # Is the per-trade edge this row reports distinguishable from zero? Every
        # number above is a point estimate and the registry keeps no trade list,
        # so this is the only place the bar can be measured: 2 sigma on the mean
        # of the trades themselves. A cell reading "+0.027 a trade" whose own 2
        # sigma spans zero is not an edge and should never be ranked as one.
        # `trades_to_show` says how many trades the rule would need before its
        # mean cleared that bar, which is the honest answer to "how long a test
        # is this" — and it cannot be reconstructed later, so it is stored.
        #
        # The bar is the size of the SEARCH, not a fixed 2.0: 1,624 tried
        # configurations manufacture a 2-sigma winner out of pure noise once every
        # 44 measurements, and that is how many "real edges" this lab had. `trials`
        # is passed so the reading is graded against that search from the first
        # write, rather than re-derived later in `load`.
        "net_edge": wf.net_edge(stats["trade_list"], trials=trials),
        # The four numbers the bar is made of, stored beside it. The registry keeps
        # no trade list, so without this a row can only be re-graded against a
        # search that grew by trusting `net_edge`'s stored word; with it, the bar is
        # arithmetic on the row. 1,548 older rows had to be reconstructed from their
        # folds for exactly this reason (see research._edge_from_stored).
        "edge_summary": wf.edge_summary(stats["trade_list"]),
        "robustness": robustness,
    }
    entry["verdict"] = _fold_verdict(entry["folds_positive"], entry["folds_total"],
                                     canonical_positive, entry["avg_r"])
    # A record that pays only because of its few best fills is refused at the point it
    # is graded, not three hops later in the breadth label. The stamp is already on the
    # row (`luck`, computed above from trades that were already simulated), and until
    # now nothing that GRADED a row read it — so a 4-hour trailing rule that keeps 2 of
    # 6 stretches and -0.05R a trade without its best fills was stored as a candidate.
    if entry["verdict"] != "rejected" and thin_record(entry):
        entry["verdict"] = "lucky"
    # The six folds are graded on a config that was chosen by looking at them. Only
    # a row that could actually be promoted pays for the audit: the pool is this
    # cell's own measured configs, simulated once each, and a purged walk-forward
    # then has to choose on the past and score on the future. A row that fails the
    # folds — or whose record is a few fills — is already refused, so the extra
    # simulations would buy nothing.
    if entry["verdict"] not in ("rejected", "lucky"):
        # The audit is run on the row's OWN cost arm, taken from the venue block the
        # simulator just stamped. Handing it the defaults made the out-of-sample
        # verdict a statement about a taker/taker experiment the row never ran: on
        # the 1-hour supertrend cell the maker arm keeps 4 of 4 slices at +0.436R
        # while the taker arm is refused for holding 37% of its edge.
        venue = stats.get("venue") or {}
        try:
            entry["walk_forward"] = _walk_forward_block(
                bars, family, timeframe, stats["params"], stop_atr, load(),
                entry_fill=venue.get("entry_fill") or entry_fill,
                exit_fill=venue.get("exit_fill") or exit_fill,
                maker_fill=venue.get("maker_fill") or maker_fill)
        except Exception as exc:                  # an audit failure must not fake a pass
            entry["walk_forward"] = {"slices": [], "slice_count": 0, "avg_r": None,
                                     "oos_r": None, "error": str(exc)}
        # Stamped so a reader can tell which arm the audit was run on. Absent on
        # every row written before 2026-12-06, which is honest: those audits were
        # run at the defaults whether or not that matched their own row.
        entry["walk_forward_arm"] = {
            "entry_fill": venue.get("entry_fill") or entry_fill,
            "exit_fill": venue.get("exit_fill") or exit_fill,
            "maker_fill": venue.get("maker_fill") or maker_fill}
        entry["oos_holds"], entry["oos_why"] = _oos_holds(entry["walk_forward"])
        if entry["verdict"] == "candidate" and not entry["oos_holds"]:
            entry["verdict"] = "in-sample-only"
    # Stamped last, and after grading. This used to return early, so a rule that was
    # measured, then fixed, then re-measured had its *fix* recorded with no verdict at
    # all and the queue kept reading the pre-fix grade. `duplicate_of` tells the queue
    # "do not re-run this config"; it does not get to decide which row is evidence.
    dup = duplicate_of(entry)
    if dup is not None:
        entry["duplicate_of"] = dup.get("ts") or True
    record(entry)
    return entry


def portfolio_ledger() -> Path:
    """Where every portfolio measurement is appended, so the claim is auditable."""
    return config.DATA / "portfolio_registry.jsonl"


def portfolio_test(a: dict, b: dict, days: int | None = None,
                   entry_fill: str = "taker", exit_fill: str = "taker",
                   maker_fill: str = "touch", stop_fill: str = "stop",
                   bucket_ms: int = 86_400_000, record_row: bool = True) -> dict:
    """Trade two rules side by side and measure what the pair adds, if anything.

    Each spec is ``{"family", "timeframe", "params", "stop_atr"}``. Both legs are
    simulated on the cached venue tape with the *same* cost settings and the same
    risk per trade, so the only difference between them is the rule. Fees and
    funding are already inside each trade row, so the combination is arithmetic on
    money the single-rule measurements booked — not a new model.

    The comparison is made per **day**, not per trade, because that is the trade
    the owner is actually making: run both rules, or run the better one. A second
    rule that doubles the trade count but halves the edge has added a fee bill,
    and a second rule that repeats the first has added a fee bill too.
    """
    from . import metrics as metrics_mod
    legs, refused = [], []
    for label, spec in (("A", a), ("B", b)):
        tf = str(spec.get("timeframe") or "60")
        d = days or TIMEFRAMES.get(tf, 2000)
        bars, _ = _bars(tf, d)
        audit = check_series(bars, tf, d)
        if not audit["ok"]:
            refused.append({"label": label, "why": "series is not a usable %sm series: %s"
                            % (tf, "; ".join(audit["problems"]))})
            continue
        stats = families.run(bars, spec["family"], params=spec.get("params"),
                             stop_atr=float(spec.get("stop_atr") or 3.0),
                             entry_fill=entry_fill, exit_fill=exit_fill,
                             maker_fill=maker_fill, stop_fill=stop_fill)
        legs.append({"label": label, "trades": stats.get("trade_list") or [],
                     "spec": {"family": spec["family"], "timeframe": tf,
                              "params": stats.get("params"),
                              "stop_atr": float(spec.get("stop_atr") or 3.0)},
                     "span": (bars[0]["t"], bars[-1]["t"]),
                     "bars": len(bars), "days": d,
                     "usd_per_trade": ((stats.get("scalp") or {}).get("metrics") or {})
                     .get("net_per_trade_usd")})
    if refused:
        return {"verdict": "unmeasurable", "why": "; ".join(
            "%s: %s" % (r["label"], r["why"]) for r in refused), "refused": refused}
    # Both legs are graded over the window both tapes actually cover — the answer
    # to "run both or run the better one" cannot be read over a period one of
    # them was never asked about.
    lo = max(leg["span"][0] for leg in legs)
    hi = min(leg["span"][1] for leg in legs)
    window = (lo // int(bucket_ms), hi // int(bucket_ms)) if hi > lo else None
    book = metrics_mod.portfolio(legs, bucket_ms=bucket_ms, window=window)
    book["leg_specs"] = {leg["label"]: leg["spec"] for leg in legs}
    book["leg_usd"] = {leg["label"]: leg["usd_per_trade"] for leg in legs}
    book["coverage"] = {leg["label"]: {"bars": leg["bars"], "days": leg["days"]}
                        for leg in legs}
    book["execution"] = {"entry_fill": entry_fill, "exit_fill": exit_fill,
                         "maker_fill": maker_fill, "stop_fill": stop_fill}
    if record_row:
        row = {k: book.get(k) for k in
               ("verdict", "why", "legs", "combined", "best_single", "max_corr",
                "gain_per_day_r", "relative_sharpe", "usd_per_trade", "usd_per_day",
                "best_usd_per_day", "scalp", "leg_specs", "coverage", "execution",
                "bucket_minutes", "criteria")}
        row["ts"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with portfolio_ledger().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
        book["recorded"] = True
    return book


def brief(limit: int = 8) -> dict:
    """What has not been measured yet, plus the neighbourhood of the best result.

    The list of unswept family/frame units is built from TIMEFRAME_ORDER, the frames
    this lab is allowed to trade - not from TIMEFRAMES, which is a history-budget
    lookup that still carries the 1-minute tape the stop simulator reads. Reading the
    budget table here made the agent's work order disagree with the tick's: measured
    on the live registry 2026-12-04, all 9 unswept units the brief offered were
    1-minute, so `brief(limit=8)` was eight jobs at a frame the doctrine forbids
    ("test nothing faster than 5 minutes") and none at the frames that matter.
    `loop.next_task` already walked TIMEFRAME_ORDER and was correct; the two readers
    now agree.
    """
    rows = load()
    # a family/timeframe pair counts as tested whatever parameters were used
    seen_pairs = {(r["family"], str(r["timeframe"])) for r in rows}
    todo = []
    for fam, tf in itertools.product(families.FAMILIES, TIMEFRAME_ORDER):
        if (fam, str(tf)) in seen_pairs:
            continue
        todo.append({"why": f"{fam} has never been run on {tf}",
                     "cmd": f"experiment --family {fam} --timeframe {tf}"})

    best = best_row(rows) if rows else None
    around = []
    if best:
        tried_stops = {r.get("stop_atr") for r in rows
                       if r["family"] == best["family"] and r["timeframe"] == best["timeframe"]}
        for mult in (2.0, 4.0, 5.0):
            if mult in tried_stops:
                continue
            around.append({"why": f"{best['family']} at stop {mult}xATR "
                                  f"(best so far used {best.get('stop_atr', 3.0)}x)",
                           "cmd": f"experiment --family {best['family']} --timeframe "
                                  f"{best['timeframe']} --stop-atr {mult}"})
    tried = {r["family"] for r in rows}
    ideas = [i for i in IDEAS if i["name"] not in tried]
    # Say why the list is empty rather than leaving a reader to infer that the lab
    # has run out of things to do: every family having touched every trading frame
    # is a different fact from "nobody has looked".
    note = ("every rule has now been measured on every trading timeframe; the next "
            "work is new rules, new exits and deeper parameter sweeps, not new frames")
    return {"best": best, "untested": todo[:limit], "untested_total": len(todo),
            "untested_note": note if not todo else "",
            "refinements": around[:3],
            "ideas": ideas, "web_backlog": backlog(), "web_sources": WEB_SOURCES,
            "measured": len(rows)}


def model_proposal(brief_payload: dict, timeout: float = 120.0) -> str | None:
    """Ask a locally supplied model what to try next (env VISION_LAB_MODEL_CMD)."""
    cmd = os.environ.get("VISION_LAB_MODEL_CMD")
    if not cmd:
        return None
    prompt = (
        "You are advising a BTC perpetual research loop. Below is what has been measured "
        "and what has not. Reply with ONE concrete next experiment as shell arguments to "
        "`experiment --family ... --timeframe ... [--stop-atr N]`, and one sentence of why. "
        "Prefer ideas that have never been measured and that differ structurally, not "
        "another parameter nudge.\n\n" + json.dumps(brief_payload, indent=1)
    )
    # `cmd` is operator configuration (an env var the user sets), not remote input.
    # Split it into argv so no shell metacharacter can be interpreted either way.
    try:
        out = subprocess.run(shlex.split(cmd), input=prompt, capture_output=True,
                             text=True, timeout=timeout)
        return (out.stdout or "").strip() or None
    except Exception as exc:
        return f"(model hook failed: {exc})"


# --------------------------------------------------------------- sizing frontier
FRONTIER = config.DATA / "frontier.json"

# The owner's tradeable band, expressed in notional rather than in the two knobs
# that multiply to it: 50-80% of equity posted as margin at a 5-10x venue cap.
# Those four corners (2.5x, 4x, 5x, 8x the account) are the only bets the owner
# has allowed, so a size that fits the 30% drawdown limit only OUTSIDE that band
# is a size the owner cannot take. Saying "the drawdown fits at 1x" without that
# sentence would be a recommendation for a bet that is not on the menu.
OWNER_ARMS = ((50.0, 5.0), (80.0, 5.0), (50.0, 10.0), (80.0, 10.0))
OWNER_NOTIONAL_BAND = (2.5, 8.0)


def _span_days(bars: list[dict]) -> float:
    if len(bars) < 2:
        return 0.0
    return (bars[-1]["t"] - bars[0]["t"]) / 86_400_000.0


def _monthly_pct(total_pct: float, span_days: float) -> float | None:
    """Total return over the test, restated as a compounded monthly rate.

    The same conversion `grade.grade` uses (annualise, then take the twelfth
    root), kept here so a frontier number and a bar verdict cannot disagree
    about what a total return is worth per month.
    """
    if not span_days or span_days <= 0:
        return None
    years = span_days / 365.0
    base = 1.0 + float(total_pct) / 100.0
    if base <= 0 or years <= 0:
        return -100.0
    return (((base ** (1.0 / years)) ** (1.0 / 12.0)) - 1.0) * 100.0


def _frontier_probe(bars, family, params, stop_atr, notional_x, lev_cap,
                    fills):
    """One run at a fixed notional multiple of the account.

    Sizing is named in notional because that is the quantity the drawdown
    responds to; it is mapped onto (margin%, cap) at the call site. The cap is a
    parameter rather than derived, because the venue's cap also widens which
    stops it will accept (a stop wider than 1/cap of price is refused), so
    switching caps mid-sweep would compare two different trade sets and call the
    difference "size".
    """
    margin = 100.0 * float(notional_x) / float(lev_cap)
    return families.run(
        bars, family, params=params, stop_atr=stop_atr,
        entry_fill=fills["entry_fill"], exit_fill=fills["exit_fill"],
        maker_fill=fills["maker_fill"], stop_fill=fills["stop_fill"],
        size_mode="margin", margin_pct=margin, max_leverage=lev_cap)


def leverage_frontier(family: str, timeframe: str = "240", params: dict | None = None,
                      stop_atr: float = 3.0, days: int | None = None,
                      target_dd: float = 30.0, record: bool = True,
                      entry_fill: str = "taker", exit_fill: str = "taker",
                      maker_fill: str = "touch", stop_fill: str = "stop") -> dict:
    """The largest position a rule can carry before its drawdown hits `target_dd`,
    and what it paid per month there.

    This is the answer to a question the registry could not ask. Every stored row
    was measured at one position size, and the owner's sizes (50-80% margin at
    5-10x) are 2.5-8x the account — so a rule measured at 1% risk reads as "13%
    drawdown" while the same trades at the owner's smallest allowed bet read as
    61%. Sweeping more parameter arms cannot answer "how much can this rule
    carry"; on the live registry the 1,037 margin-sized rows with at least 30
    trades include 23 net-positive ones and not a single one kept drawdown under
    30%, which is a statement about the sizes tried, not about the rules.

    So the position size is treated as the variable: the rule's own trades are
    replayed at a fixed multiple of the account, the sweep is bisected for the
    multiple whose worst peak-to-trough loss is `target_dd`, and the monthly rate
    is read at that size. Notional is held by a single venue cap (10x) during the
    bisection so the trade set is identical at every size and only the bet
    changes; the owner's four real (margin, cap) arms are then measured
    separately, because on a cap of 5x the venue also accepts wider stops.

    The row is recorded in `data/frontier.json`, NOT in the research registry:
    it is a second reading of a rule already measured, and adding it to the
    registry would inflate the trial count every future candidate is deflated by.
    """
    days = days or TIMEFRAMES.get(str(timeframe), 2000)
    bars, _folds = _bars(timeframe, days)
    audit = check_series(bars, timeframe, days)
    if not audit["ok"]:
        return {"family": family, "timeframe": timeframe, "params": params or {},
                "stop_atr": stop_atr, "error": "series is not usable: "
                + "; ".join(audit["problems"])}
    fills = {"entry_fill": entry_fill, "exit_fill": exit_fill,
             "maker_fill": maker_fill, "stop_fill": stop_fill}
    span = _span_days(bars)

    cache: dict[tuple, dict] = {}

    def probe(notional_x: float, lev_cap: float = 10.0) -> dict:
        key = (round(float(notional_x), 4), float(lev_cap))
        if key not in cache:
            cache[key] = _frontier_probe(bars, family, params, stop_atr,
                                         notional_x, lev_cap, fills)
        return cache[key]

    def dd_at(notional_x: float) -> float:
        st = probe(notional_x)
        return float(st.get("max_dd_pct") or 0.0)

    def pack(notional_x: float, st: dict) -> dict:
        total = float(st.get("net_pct") or 0.0)
        monthly = _monthly_pct(total, span)
        return {"notional_x": round(float(notional_x), 3),
                "total_pct": round(total, 1),
                "max_dd_pct": round(float(st.get("max_dd_pct") or 0.0), 1),
                "monthly_pct": None if monthly is None else round(monthly, 2),
                "trades": int(st.get("trades") or 0)}

    # A rule that never fires has no drawdown at any size, so a bisection would
    # happily report 10x the account at a 0% worst loss. That is not a fit, it is
    # an empty history; say so instead of letting the arithmetic answer.
    if int(probe(1.0).get("trades") or 0) == 0:
        from . import costmodel
        empty = {"family": family, "timeframe": str(timeframe),
                 "params": params or {}, "stop_atr": stop_atr,
                 "target_dd_pct": target_dd, "span_days": round(span, 1),
                 "bars": len(bars), "frontier": None, "arms": [],
                 "band_x": list(OWNER_NOTIONAL_BAND), "inside_band": False,
                 "verdict": "the rule placed no trades on this history",
                 "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "cost_model": costmodel.version()}
        if record:
            _record_frontier(empty)
        return empty

    # Bisect for the drawdown target on a fixed cap (10x), so every probe runs
    # the same trades. The low bound is the smallest bet worth naming, the high
    # bound is the venue ceiling: above it the position is refused, not sized.
    lo, hi = 0.1, 10.0
    d_lo, d_hi = dd_at(lo), dd_at(hi)
    if d_lo > target_dd:
        front, how = None, ("even %.2fx the account loses more than %.0f%% at its "
                            "worst: the limit cannot be met by sizing down"
                            % (lo, target_dd))
    elif d_hi <= target_dd:
        front, how = hi, ("%.0fx (the venue ceiling) still kept the worst loss inside "
                          "%.0f%%: the drawdown limit is not what binds" % (hi, target_dd))
    else:
        for _ in range(22):
            mid = (lo + hi) / 2.0
            if dd_at(mid) <= target_dd:
                lo = mid
            else:
                hi = mid
        front = lo
        how = ("%.2fx the account is where the worst loss reaches about %.0f%%; "
               "one step larger crosses it" % (front, target_dd))
    frontier = None
    if front is not None:
        frontier = pack(front, probe(front))
        lev = 10.0 if front >= 5.0 else 5.0
        frontier["margin_pct"] = round(100.0 * front / lev, 1)
        frontier["max_leverage"] = lev
        frontier["why"] = how

    # The four bets the owner is actually allowed to make, each with its own cap.
    arms = []
    for margin, lev in OWNER_ARMS:
        st = _frontier_probe(bars, family, params, stop_atr,
                             (margin / 100.0) * lev, lev, fills)
        row = pack((margin / 100.0) * lev, st)
        row.update({"margin_pct": margin, "max_leverage": lev})
        arms.append(row)

    from . import costmodel
    band_lo, band_hi = OWNER_NOTIONAL_BAND
    inside = bool(frontier and band_lo <= frontier["notional_x"] <= band_hi)
    result = {"family": family, "timeframe": str(timeframe),
              "params": params or {}, "stop_atr": stop_atr,
              "target_dd_pct": target_dd, "span_days": round(span, 1),
              "bars": len(bars), "frontier": frontier, "arms": arms,
              "band_x": [band_lo, band_hi], "inside_band": inside,
              "verdict": ("fits inside the owner's band" if inside else
                          ("fits only below the owner's smallest bet" if frontier and
                           frontier["notional_x"] < band_lo else
                           ("drawdown never reaches the limit inside the venue cap"
                            if frontier and frontier["notional_x"] > band_hi else
                            "no size meets the drawdown limit"))),
              "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "cost_model": costmodel.version()}
    if record:
        _record_frontier(result)
    return result


def _frontier_key(row: dict) -> str:
    return "|".join((str(row.get("family")), str(row.get("timeframe")),
                     json.dumps(row.get("params") or {}, sort_keys=True),
                     str(row.get("stop_atr"))))


def _record_frontier(result: dict) -> None:
    """Upsert one frontier reading. Keyed by rule and settings, not by time.

    A newer reading replaces the older one so the file stays a picture of the
    rules as they stand; the size at which a rule stopped fitting the drawdown
    limit is a property of its trades, and a second copy would only invite a
    reader to average two answers to one question.
    """
    book: dict = {}
    try:
        if FRONTIER.exists():
            book = json.loads(FRONTIER.read_text(encoding="utf-8")) or {}
    except (OSError, json.JSONDecodeError):
        book = {}
    book[_frontier_key(result)] = result
    FRONTIER.write_text(json.dumps(book, indent=1, sort_keys=True), encoding="utf-8")


def frontier_book() -> list[dict]:
    """Every recorded frontier reading, newest first."""
    try:
        book = json.loads(FRONTIER.read_text(encoding="utf-8")) if FRONTIER.exists() else {}
    except (OSError, json.JSONDecodeError):
        return []
    rows = [r for r in book.values() if isinstance(r, dict)]
    rows.sort(key=lambda r: r.get("ts") or "", reverse=True)
    return rows
