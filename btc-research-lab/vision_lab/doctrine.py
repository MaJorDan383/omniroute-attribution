"""The doctrine: principles this system holds itself to, and may amend.

These are not slogans. Each one exists because a specific failure mode was
observed in this project, and each is checked somewhere in the code — the rule is
literally where it is enforced. The agent reads this before designing, applies it,
and may amend it (area "doctrine", its own gated change) when it learns something
the list does not capture.

`data/doctrine_amendments.json` holds additions so the shipped list stays the
baseline and every amendment is dated and attributed to a run.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import config

AMENDMENTS = config.DATA / "doctrine_amendments.json"

PRINCIPLES = [
    {"id": "evidence-over-opinion",
     "rule": "A claim ships only with a run that produced it; a number without a "
             "re-runnable command is not evidence.",
     "why": "Retracted 'matches TradingView' claims came from reasoning, not runs.",
     "enforced": "review.build_family / btc_ship_rule refuse unmeasured rules"},
    {"id": "costs-first",
     "rule": "Fees, slippage and (for perps) funding are part of every measurement, "
             "never a later adjustment.",
     "why": "Sub-hourly families look positive gross and are negative net; 15m is a "
            "fee graveyard here.",
     "enforced": "families.run charges both legs; tick/limit fill rules"},
    {"id": "no-lookahead",
     "rule": "A decision on bar i may use only bars <= i, and fills the next open.",
     "why": "A deferred-confirmation lookahead turned -65% into a fake +95.9%.",
     "enforced": "tests_regress causality + fill-at-open checks"},
    {"id": "breadth-over-size",
     "rule": "A rule is graded on how many independent symbols and folds it survives, "
             "not on how large its BTC result was.",
     "why": "Six-fold BTC fits can be pure curve-fit; the crossval label exists for this.",
     "enforced": "crossval.validate -> HIGH/MODERATE/BTC-ONLY/UNPROVEN"},
    {"id": "reject-by-default",
     "rule": "The null hypothesis wins ties. A setup must beat its own random-timing "
             "control and its own unfiltered geometry.",
     "why": "A mid-range entry looked like a pattern and tested at 51.3% (coin flip).",
     "enforced": "vision-lab null comparison; ship gate on portfolio of folds"},
    {"id": "one-variable-per-change",
     "rule": "Change one thing per experiment, and record the delta it caused.",
     "why": "Bundled changes made it impossible to tell which idea earned its place.",
     "enforced": "research registry keys one family/params/stop per row"},
    {"id": "keep-the-failures",
     "rule": "Negative results stay in the registry and are never re-run silently.",
     "why": "Re-testing a rejected family burns the queue; 0/35 pattern families here.",
     "enforced": "loop.next_task skips measured units; ideas carry done/abandoned"},
    {"id": "delete-before-adding",
     "rule": "Prefer removing a moving part to adding one. A job, module or setting that "
             "earns nothing is a cost.",
     "why": "Four cron jobs became two with identical behaviour; dead wrappers were shadowed.",
     "enforced": "areas.scheduling owns cadences; the agent may delete jobs"},
    {"id": "isolate-areas",
     "rule": "One change touches one area. Overlaps are declared, not assumed.",
     "why": "A 'small fix' that edits the simulator, the loop and the report at once "
            "cannot be verified or rolled back cleanly.",
     "enforced": "areas.check_isolation inside selfdev.verify(area=...)"},
    {"id": "verify-then-report",
     "rule": "Every self-change runs begin -> verify -> log; a failed verify is rolled "
             "back, and the tests may only grow.",
     "why": "A change that passes by deleting its own tests is not a fix.",
     "enforced": "selfdev.verify refuses a weaker suite"},
    {"id": "measure-the-machine",
     "rule": "Improve the measurement apparatus (fills, folds, calibration) before "
             "hunting more parameters: it multiplies every future result.",
     "why": "Cross-asset grading reclassified rules that BTC alone had labelled HIGH.",
     "enforced": "areas.execution-model / validation / confidence budgets"},
    {"id": "weekday-objective",
     "rule": "The goal is a PROFITABLE strategy that trades a few times a week and does "
             "not need years to double. The bar: 0.5-20 trades a week, positive after "
             "fees, funding and spread, at least 20% a year, and it must not depend on "
             "one stretch of history. Scalping is no longer required - a rule trading "
             "twice a week that works beats a scalp that does not.",
     "why": "Owner's instruction 2026-12-02: 'we don't need to scalp, I just don't want "
            "crazy strategies that take years to make 100% profit'. The old bar graded "
            "43 fast rules and only 3 ever cleared it.",
     "enforced": "vision_lab/grade.py; inventory.board leads with it"},
    {"id": "timeframe-policy",
     "rule": "Test nothing faster than 5 minutes. Scalps are targeted on 15 minutes. "
             "Direction comes from a higher timeframe (4h, daily, weekly, monthly) where "
             "appropriate, joined causally - a bar may only see higher-frame bars that "
             "had already CLOSED. 30m and slower stay in the rotation as a control "
             "group, because they are the only profitable readings this lab has.",
     "why": "The owner's instruction. Ten equal-weight timeframes put 77% of the effort "
            "outside the frames that matter, and 1-minute results were the worst of the "
            "set (costs 41-85% of gross).",
     "enforced": "research.TIMEFRAME_ORDER; vision_lab/confirm.py; tests_regress"},
    {"id": "audit-before-finishing",
     "rule": "Run btc_audit before finishing any unit of work in reporting, scheduling or "
             "validation. A typo, a sentence with no meaning, a report that will not "
             "render, a module that would break the tick - these are yours to find, not "
             "the owner's. Findings come back tagged with the area that owns them; fix "
             "them in that area.",
     "why": "A human kept finding defects the agent shipped: 'Bitance' for Binance, a "
            "verdict sentence reading 'the closest is psar at each trade lost 7 cents a "
            "trade', and no report of which strategies had been tested at all.",
     "enforced": "vision_lab/audit.py + btc_audit + the tick refreshing reports"},
    {"id": "reports-are-the-deliverable",
     "rule": "The owner must always be able to see which strategies were tested against "
             "the data and what each measured. Maintenance notes about fees and spreads "
             "are not that. btc_write_reports keeps the inventory current on every tick.",
     "why": "The chat filled with fix-log excerpts while the owner had no view of the "
            "actual backtest inventory.",
     "enforced": "vision_lab/inventory.py; tick calls audit.write_reports()"},
    {"id": "engine-fill-semantics",
     "rule": "An explicit qty whose notional exceeds strategy.equity is silently refused "
             "by the fill gate (no trade row), while an omitted qty is accepted and then "
             "clamped to cash/price. On this engine that makes a leveraged position with "
             "an explicit qty impossible at any margin, and an omitted qty a tiny "
             "position. Until the harness emits a qty the gate accepts, generated "
             "strategy numbers are not trustworthy - measure rules in families.py.",
     "why": "Same script shape produced 2,716 trades one run and 0 the next; four sizing "
            "readings were tried and each returned a confident wrong answer.",
     "enforced": "vision_lab/genstrategy.py known-limit comment; tests_regress floor at 2x"},
    {"id": "size-before-you-believe",
     "rule": "A backtest is only as good as its position size and its fill. Assert the "
             "contract size, the leverage and the exit bar explicitly before trusting "
             "any number, and cap leverage at 10x in code.",
     "why": "Two silent defects each produced thousands of confident results: a $2 "
            "notional that closed every trade on its entry bar, and a margin "
            "multiplier that built 10x the intended position and liquidated it.",
     "enforced": "genstrategy.pine_source + tests_regress test_leverage_capped"},
    {"id": "discover-then-measure",
     "rule": "The lab's first job is to FIND rules, then prove them. Every cycle: walk "
             "the real sources (GitHub repos, TradingView scripts, video subtitles, "
             "papers), turn what is found into a measurable family, sweep its own "
             "variables widely, and test it on cached venue data. A day that only "
             "re-ran known functions was a wasted day.",
     "why": "Year one produced 363 real measurements from 8 hand-written functions and "
            "0 discovered scripts. Discovery was doctrine, never code.",
     "enforced": "sources.digest on the tick; pine_ingest; areas.discovery/families"},
    {"id": "improve-the-apparatus",
     "rule": "The lab may improve its own code: bug fixes, efficiency, new capability, "
             "and how results are presented. A finding nobody can read is not a finding "
             "- the report is part of the research.",
     "why": "The duplicate-row flood and the unreachable PineForge path each cost days "
            "of work that looked like progress.",
     "enforced": "areas.scheduling/reporting + selfdev verify; showcase reports"},
    {"id": "research-the-sources",
     "rule": "Read the world before inventing: GitHub repos for open-source BTC/Pionex "
             "tooling and backtests, published papers, TradingView/Pine scripts via the "
             "bridge, chart captures, and trading-channel subtitles. Best first, in this "
             "order: prioritized desired additions > failed audited approaches > new "
             "open-source code > community sentiment.",
     "why": "Two of the three biggest wins here (PineForge fills, cross-asset grading) "
            "came from outside code, not from parameter nudges.",
     "enforced": "areas.strategy research budget; research.add_idea sources"},
    {"id": "leads-are-not-evidence",
     "rule": "A video, blog or X thread is a lead, never a result. Subtitle-mined claims "
             "enter the backlog tagged with their URL and are graded like any other idea; "
             "no number is ever taken from a talk.",
     "why": "Channel claims are unfalsifiable until a run reproduces them on BTC/Pionex "
            "costs; the lab's whole value is that every row was measured.",
     "enforced": "youtube.digest -> research.add_idea(source=url); review/ship refuse "
                 "unmeasured rules"},
    {"id": "plain-language",
     "rule": "Report for a layman, in dollars and sentences. No 'R', 'PF', 'folds', "
             "'ATR', 'DSR', 'tpd', 'cost_ratio', no parameter dumps. Say 'it made "
             "$0.38 a trade before fees and lost $0.60 after them' rather than "
             "'avg_r +0.065, cost_ratio 0.59'. Say 'it won money in 4 of the 6 "
             "stretches of history' rather than 'folds 4/6'. Say 'three times a "
             "typical five-minute swing' rather than '3xATR'.",
     "why": "The owner is not a programmer. A report that needs a glossary is not a "
            "report; it is a diff with prose around it.",
     "enforced": "vision_lab/plain.py; loop.report; worklog.render; agent prompt"},
    {"id": "cheap-by-default",
     "rule": "Compute is cheap and inference is expensive: a 2-minute script tick spends "
             "no tokens, the agent wakes only when design is needed.",
     "why": "720 LLM calls a day to do arithmetic would be slower and costlier.",
     "enforced": "cron tick (no_agent) + monitor-gated agent job"},
]


def amendments() -> list[dict]:
    if not AMENDMENTS.exists():
        return []
    try:
        return json.loads(AMENDMENTS.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []


def amend(text: str, why: str, source: str = "") -> dict:
    """Add a principle the baseline does not capture. Dedupes by text."""
    rows = amendments()
    norm = " ".join(text.lower().split())
    for row in rows:
        if " ".join(row["rule"].lower().split()) == norm:
            return row
    entry = {"id": f"amendment-{len(rows) + 1}", "rule": text.strip(), "why": why.strip(),
             "source": source.strip(), "added": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    rows.append(entry)
    AMENDMENTS.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return entry


def all_principles() -> list[dict]:
    return PRINCIPLES + amendments()


def render() -> str:
    lines = []
    for p in all_principles():
        lines.append(f"- **{p['id']}** — {p['rule']}")
        if p.get("why"):
            lines.append(f"  why: {p['why']}")
        if p.get("enforced"):
            lines.append(f"  enforced by: {p['enforced']}")
    return "\n".join(lines)
