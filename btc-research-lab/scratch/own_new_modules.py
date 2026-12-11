"""Give the new modules owners: discovery owns the catalogue, scheduling owns the method."""
from pathlib import Path

P = Path("vision_lab/areas.py")
s = P.read_text(encoding="utf-8")

# discovery gains the catalogue: finding better sources IS discovery's stated purpose
OLD_DISC = '''        "may_touch": ["vision_lab/sources.py", "vision_lab/youtube.py",
                      "vision_lab/pine_ingest.py", "vision_lab/research.py",
                      "vision_lab/charts.py", "vision_lab/capture_worker.py"],'''
NEW_DISC = '''        "may_touch": ["vision_lab/sources.py", "vision_lab/youtube.py",
                      "vision_lab/pine_ingest.py", "vision_lab/research.py",
                      "vision_lab/charts.py", "vision_lab/capture_worker.py",
                      # quantpedia.py is a source like the others, only screened on
                      # stated evidence (costs included, enough history). Finding a
                      # better source of strategies is discovery's whole purpose.
                      "vision_lab/quantpedia.py"],'''
assert OLD_DISC in s
s = s.replace(OLD_DISC, NEW_DISC, 1)

# families gains ema_offset: it is a rule family like sma_cross
OLD_FAM = '''        "may_touch": ["vision_lab/families.py", "vision_lab/alpha.py"],'''
if OLD_FAM in s:
    NEW_FAM = '''        "may_touch": ["vision_lab/families.py", "vision_lab/alpha.py",
                      "vision_lab/ema_offset.py"],'''
    s = s.replace(OLD_FAM, NEW_FAM, 1)
else:
    raise SystemExit("families anchor not found")

# scheduling gains methodology: it is the automation's own research policy
OLD_SCHED = '''                      "vision_lab/failover.py", "vision_lab/worklog.py", "__init__.py",'''
NEW_SCHED = '''                      "vision_lab/failover.py", "vision_lab/worklog.py", "__init__.py",
                      # methodology.py decides which sources get budget next and keeps
                      # the loop's beliefs revisable. That is automation policy, so it
                      # belongs with the cadences rather than with any one rule family.
                      "vision_lab/methodology.py",'''
assert OLD_SCHED in s
s = s.replace(OLD_SCHED, NEW_SCHED, 1)

P.write_text(s, encoding="utf-8", newline="")
print("areas updated")
