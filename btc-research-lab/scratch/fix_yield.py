"""Judge a source on what it had TESTED, not on what it merely found.

The first version divided survivors by leads, so a source whose leads had not been run
yet scored 0.0 and was recommended for abandonment. That is the wrong incentive: it
punishes a source for the loop's own failure to test, and would have thrown away the
catalogue before a single strategy from it was measured.
"""
from pathlib import Path

P = Path("vision_lab/methodology.py")
s = P.read_text(encoding="utf-8")

OLD_YIELD = '''def yield_of(bucket: dict) -> float | None:
    """Survivors per lead. None when there is not enough evidence to judge."""
    if (bucket.get("leads") or 0) < MIN_LEADS_TO_JUDGE:
        return None
    return (bucket.get("survivors") or 0) / float(bucket["leads"])'''

NEW_YIELD = '''def yield_of(bucket: dict) -> float | None:
    """Survivors per TESTED lead. None until enough have actually been run.

    Dividing by leads would score a source 0.0 for leads the loop never got around to
    testing, which blames the source for our own backlog. Only a lead that was measured
    counts as evidence about the source.
    """
    if (bucket.get("tested") or 0) < MIN_LEADS_TO_JUDGE:
        return None
    return (bucket.get("survivors") or 0) / float(bucket["tested"])


def untested_of(bucket: dict) -> int:
    """Leads found but never measured - the loop's own debt, not the source's fault."""
    return max(0, (bucket.get("leads") or 0) - (bucket.get("tested") or 0))'''

assert OLD_YIELD in s
s = s.replace(OLD_YIELD, NEW_YIELD, 1)

OLD_RANK = '''        rows.append({"name": key, "leads": b.get("leads", 0),
                     "survivors": b.get("survivors", 0), "batches": b.get("batches", 0),
                     "yield": y, "judged": y is not None,
                     "hours_spent": round((b.get("cost_seconds") or 0) / 3600, 2),
                     "last": b.get("last")})'''
NEW_RANK = '''        rows.append({"name": key, "leads": b.get("leads", 0),
                     "tested": b.get("tested", 0),
                     "survivors": b.get("survivors", 0), "batches": b.get("batches", 0),
                     "yield": y, "judged": y is not None,
                     "backlog": untested_of(b),
                     "hours_spent": round((b.get("cost_seconds") or 0) / 3600, 2),
                     "last": b.get("last")})'''
assert OLD_RANK in s
s = s.replace(OLD_RANK, NEW_RANK, 1)

OLD_REC = '''    rows = ranking(kind)
    judged = [r for r in rows if r["judged"]]
    good = [r for r in judged if (r["yield"] or 0) > 0][:limit]
    dead = [r for r in judged if not r["yield"] and r["leads"] >= MIN_LEADS_TO_JUDGE]
    unproven = [r for r in rows if not r["judged"]]
    return {"pursue": good, "abandon": dead, "unproven": unproven,
            "note": ("yield is survivors per lead over the recorded window; a source "
                     "with leads and no survivors is spend, not progress")}'''
NEW_REC = '''    rows = ranking(kind)
    judged = [r for r in rows if r["judged"]]
    good = [r for r in judged if (r["yield"] or 0) > 0][:limit]
    # only a source whose leads were actually run and all failed is a dead source
    dead = [r for r in judged if not r["yield"] and r["tested"] >= MIN_LEADS_TO_JUDGE]
    # debt first: leads sitting unmeasured are the cheapest progress available
    owed = sorted([r for r in rows if r["backlog"] > 0],
                  key=lambda r: -r["backlog"])
    unproven = [r for r in rows if not r["judged"] and not r["backlog"]]
    return {"pursue": good, "abandon": dead, "owed": owed, "unproven": unproven,
            "note": ("yield is survivors per TESTED lead; untested leads are the "
                     "loop's debt and are counted separately, never against a source")}'''
assert OLD_REC in s
s = s.replace(OLD_REC, NEW_REC, 1)

OLD_PLAN = '''    rec = recommend("sources")
    steps = []
    for r in rec["pursue"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "why": "yield %.3f over %d leads"
                      % (r["yield"], r["leads"]), "action": "continue"})
    for r in rec["abandon"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "why": "0 survivors from %d leads" % r["leads"],
                      "action": "drop"})
    for r in rec["unproven"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "why": "unjudged (%d leads so far)" % r["leads"],
                      "action": "try once"})'''
NEW_PLAN = '''    rec = recommend("sources")
    steps = []
    # 1. pay down the backlog before asking for more leads: an unmeasured lead has
    #    already cost the search and returned nothing yet
    for r in rec["owed"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "action": "test backlog",
                      "why": "%d leads found but never measured" % r["backlog"]})
    for r in rec["pursue"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "why": "yield %.3f over %d tested"
                      % (r["yield"], r["tested"]), "action": "continue"})
    for r in rec["abandon"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "action": "drop",
                      "why": "0 survivors from %d tested leads" % r["tested"]})
    for r in rec["unproven"]:
        if len(steps) >= budget_units:
            break
        steps.append({"source": r["name"], "action": "try once",
                      "why": "unjudged (%d leads, %d tested)"
                             % (r["leads"], r["tested"])})'''
assert OLD_PLAN in s
s = s.replace(OLD_PLAN, NEW_PLAN, 1)

OLD_ST = '''        print("  %-16s leads %3d survivors %2d yield %s"'''
P.write_text(s, encoding="utf-8", newline="")
print("methodology fixed: yield is survivors per tested lead, backlog tracked separately")
