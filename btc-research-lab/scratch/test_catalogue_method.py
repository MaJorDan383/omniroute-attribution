"""Tests for the two new layers: the catalogue screener and the method tracker."""
import json
import sys
import tempfile
from pathlib import Path

CHECKS = []


def check(name, ok, detail=""):
    CHECKS.append((name, bool(ok), detail))


def run():
    sys.path.insert(0, ".")
    from vision_lab import methodology, quantpedia

    # --- catalogue screening: the fields that let it rank without guessing
    recs = [
        {"symbol": "#1", "name": "Good", "paperSharpeRatio": 1.2,
         "transactionCosts": "Included", "paperBacktestDuration": 20,
         "keywords": ["momentum"], "urlSlug": "good"},
        {"symbol": "#2", "name": "NoCosts", "paperSharpeRatio": 1.5,
         "transactionCosts": "Excluded", "paperBacktestDuration": 20,
         "keywords": ["momentum"], "urlSlug": "nocosts"},
        {"symbol": "#3", "name": "Mentioned", "paperSharpeRatio": 1.4,
         "transactionCosts": "Mentioned", "paperBacktestDuration": 20,
         "keywords": ["reversal"], "urlSlug": "mentioned"},
        {"symbol": "#4", "name": "Short", "paperSharpeRatio": 1.9,
         "transactionCosts": "Included", "paperBacktestDuration": 3,
         "keywords": ["reversal"], "urlSlug": "short"},
        {"symbol": "#5", "name": "NoSharpe", "transactionCosts": "Included",
         "paperBacktestDuration": 20, "keywords": [], "urlSlug": "nosh"},
        {"symbol": "#6", "name": "LowSharpe", "paperSharpeRatio": 0.3,
         "transactionCosts": "Included", "paperBacktestDuration": 20,
         "keywords": [], "urlSlug": "low"},
    ]
    sc = quantpedia.screen(recs)
    check("catalogue:only-evidence-passes", sc["passed"] == 1, "passed %d" % sc["passed"])
    check("catalogue:keeps-the-right-one",
          [r["name"] for r in sc["kept"]] == ["Good"],
          str([r["name"] for r in sc["kept"]]))
    # "Mentioned" costs must not pass: mentioning a cost is not charging it
    check("catalogue:mentioned-costs-rejected",
          any(r["name"] == "Mentioned" for r in sc["kept"]) is False)
    check("catalogue:counts-each-reason",
          sc["dropped"]["costs_excluded"] == 2
          and sc["dropped"]["no_sharpe"] == 1
          and sc["dropped"]["sharpe_too_low"] == 1
          and sc["dropped"]["too_short"] == 1,
          str(sc["dropped"]))
    check("catalogue:states-its-bar",
          sc["bar"]["min_sharpe"] == 0.8 and sc["bar"]["costs"] == ["Included"],
          str(sc["bar"]))

    # a higher bar must admit fewer, never more
    sc2 = quantpedia.screen(recs, min_sharpe=1.1)
    check("catalogue:bar-bites", sc2["passed"] <= sc["passed"],
          "%d vs %d" % (sc2["passed"], sc["passed"]))

    # classification must be a known transfer path or an explicit unknown
    fam, note = quantpedia.classify(recs[0])
    check("catalogue:classifies-family", fam == "momentum", fam)
    fam2, _ = quantpedia.classify({"name": "Zzz", "keywords": []})
    check("catalogue:admits-unknown", fam2 == "unclassified", fam2)

    # --- methodology: yield is survivors per TESTED lead, never per lead
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        methodology.STATE = td / "method_state.json"
        methodology.LOG = td / "method_log.jsonl"

        # a source with many leads and nothing tested must NOT be judged
        methodology.record("srcA", "m1", leads=10, tested=0, survivors=0)
        rows = methodology.ranking("sources")
        a = [r for r in rows if r["name"] == "srcA"][0]
        check("method:untested-is-not-judged", a["judged"] is False, str(a["yield"]))
        check("method:backlog-is-visible", a["backlog"] == 10, str(a["backlog"]))

        # the plan must ask to test the backlog, not drop the source
        plan = methodology.plan()
        check("method:plan-pays-down-backlog",
              any(s["action"] == "test backlog" for s in plan), str(plan))
        check("method:does-not-drop-untested",
              all(s["action"] != "drop" for s in plan), str(plan))

        # now test them: 10 tested, 0 survivors -> a genuinely dead source
        methodology.record("srcA", "m1", leads=0, tested=10, survivors=0)
        rows = methodology.ranking("sources")
        a = [r for r in rows if r["name"] == "srcA"][0]
        check("method:judged-after-testing", a["judged"] is True, str(a["yield"]))
        check("method:zero-yield-when-all-fail", (a["yield"] or 0) == 0.0, str(a["yield"]))
        plan = methodology.plan()
        check("method:dead-source-is-dropped",
              any(s["source"] == "srcA" and s["action"] == "drop" for s in plan), str(plan))

        # a productive source outranks a dead one
        methodology.record("srcB", "m2", leads=0, tested=10, survivors=3)
        rows = methodology.ranking("sources")
        order = [r["name"] for r in rows]
        check("method:ranks-by-yield", order.index("srcB") < order.index("srcA"), str(order))
        b = [r for r in rows if r["name"] == "srcB"][0]
        check("method:yield-value", abs(b["yield"] - 0.3) < 1e-9, str(b["yield"]))

        # beliefs are revisable, and the old statement is kept
        methodology.assert_belief("4h beats 15m for trend", "confirmed on 3 families",
                                  confidence=0.6, samples=3)
        revised = methodology.revise("4h beats 15m for trend",
                                      "decayed: 0.4%/yr last 12 months",
                                      confidence=0.2, samples=12)
        check("method:belief-revised", revised and revised["confidence"] == 0.2)
        check("method:belief-keeps-history",
              len(revised.get("revisions") or []) == 1,
              str(revised.get("revisions")))
        check("method:belief-old-claim-preserved",
              (revised["revisions"][0]["evidence"] or "").startswith("confirmed"),
              str(revised["revisions"][0]))

        # an empty tracker must still produce a plan instead of nothing
        methodology.STATE = td / "empty.json"
        plan = methodology.plan()
        check("method:plan-never-empty", len(plan) >= 1, str(plan))
        check("method:plan-falls-back-to-prior",
              "prior" in (plan[0]["why"] or ""), plan[0]["why"])

    return CHECKS


if __name__ == "__main__":
    rows = run()
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print("  %s %s %s" % ("ok  " if ok else "FAIL", name, "" if ok else detail))
    print("\n%d checks, %d failed" % (len(rows), len(bad)))
    raise SystemExit(1 if bad else 0)
