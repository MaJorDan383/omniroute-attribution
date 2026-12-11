"""Append the catalogue + method checks into the main regression suite."""
from pathlib import Path

P = Path("tests_regress.py")
s = P.read_text(encoding="utf-8")

ANCHOR = '''    print("all checks passed")'''
if ANCHOR not in s:
    raise SystemExit("ANCHOR NOT FOUND")

BLOCK = '''    # --- catalogue (Quantpedia) and the method tracker ------------------------
    try:
        from vision_lab import methodology as _meth, quantpedia as _qp

        _recs = [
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
        ]
        _sc = _qp.screen(_recs)
        check("catalogue:only-evidence-passes", _sc["passed"] == 1,
              "passed %d" % _sc["passed"])
        check("catalogue:keeps-the-right-one",
              [r["name"] for r in _sc["kept"]] == ["Good"])
        # "Mentioned" is not "Included": talking about costs is not charging them
        check("catalogue:mentioned-costs-rejected",
              not any(r["name"] == "Mentioned" for r in _sc["kept"]))
        check("catalogue:counts-each-reason",
              _sc["dropped"]["costs_excluded"] == 2
              and _sc["dropped"]["too_short"] == 1, str(_sc["dropped"]))
        check("catalogue:states-its-bar",
              _sc["bar"]["min_sharpe"] == 0.8 and _sc["bar"]["costs"] == ["Included"])
        check("catalogue:bar-bites",
              _qp.screen(_recs, min_sharpe=1.5)["passed"] <= _sc["passed"])
        check("catalogue:classifies-family", _qp.classify(_recs[0])[0] == "momentum")
        check("catalogue:admits-unknown",
              _qp.classify({"name": "Zzz", "keywords": []})[0] == "unclassified")

        # the method tracker must never judge a source on leads it never tested
        import tempfile as _tf
        _td = Path(_tf.mkdtemp())
        _old_state, _old_log = _meth.STATE, _meth.LOG
        _meth.STATE, _meth.LOG = _td / "s.json", _td / "l.jsonl"
        _meth.record("srcA", "m1", leads=10, tested=0, survivors=0)
        _a = [r for r in _meth.ranking("sources") if r["name"] == "srcA"][0]
        check("method:untested-is-not-judged", _a["judged"] is False, str(_a["yield"]))
        check("method:backlog-is-visible", _a["backlog"] == 10, str(_a["backlog"]))
        _plan = _meth.plan()
        check("method:plan-pays-down-backlog",
              any(s["action"] == "test backlog" for s in _plan), str(_plan))
        check("method:does-not-drop-untested",
              all(s["action"] != "drop" for s in _plan), str(_plan))
        _meth.record("srcA", "m1", leads=0, tested=10, survivors=0)
        _a = [r for r in _meth.ranking("sources") if r["name"] == "srcA"][0]
        check("method:judged-after-testing", _a["judged"] is True)
        check("method:dead-source-is-dropped",
              any(s["action"] == "drop" for s in _meth.plan()))
        _meth.record("srcB", "m2", leads=0, tested=10, survivors=3)
        _order = [r["name"] for r in _meth.ranking("sources")]
        check("method:ranks-by-yield", _order.index("srcB") < _order.index("srcA"))
        _meth.assert_belief("4h beats 15m", "3 families", confidence=0.6, samples=3)
        _rev = _meth.revise("4h beats 15m", "decayed", confidence=0.2, samples=12)
        check("method:belief-keeps-history", len(_rev.get("revisions") or []) == 1)
        # an empty tracker still has to produce a plan
        _meth.STATE = _td / "empty.json"
        check("method:plan-never-empty", len(_meth.plan()) >= 1)
        _meth.STATE, _meth.LOG = _old_state, _old_log
    except Exception as _exc:
        check("catalogue-method:loads", False, "%s: %s" % (type(_exc).__name__, _exc))

'''

s = s.replace(ANCHOR, BLOCK + ANCHOR, 1)
P.write_text(s, encoding="utf-8", newline="")
print("tests appended")
