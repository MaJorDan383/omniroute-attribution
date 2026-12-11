"""Show tested and backlog in the method status table, not just leads."""
from pathlib import Path

P = Path("vision_lab/cli.py")
s = P.read_text(encoding="utf-8")

OLD = '''    for r in st["ranking"]:
        print("  %-16s leads %3d survivors %2d yield %s"
              % (r["name"], r["leads"], r["survivors"],
                 "n/a" if r["yield"] is None else "%.3f" % r["yield"]))'''

NEW = '''    if st["ranking"]:
        print("  %-16s %5s %6s %9s %7s" % ("source", "leads", "tested", "survivors", "yield"))
        for r in st["ranking"]:
            print("  %-16s %5d %6d %9d %7s"
                  % (r["name"], r["leads"], r.get("tested", 0), r["survivors"],
                     "n/a" if r["yield"] is None else "%.3f" % r["yield"]))'''

assert OLD in s
s = s.replace(OLD, NEW, 1)

# the "methods" view has the same columns
OLD2 = '''        for r in rows:
            print("  %-22s leads %3d survivors %2d yield %s"
                  % (r["name"], r["leads"], r["survivors"],
                     "n/a" if r["yield"] is None else "%.3f" % r["yield"]))'''
NEW2 = '''        for r in rows:
            print("  %-22s leads %3d tested %3d survivors %2d yield %s"
                  % (r["name"], r["leads"], r.get("tested", 0), r["survivors"],
                     "n/a" if r["yield"] is None else "%.3f" % r["yield"]))'''
assert OLD2 in s
s = s.replace(OLD2, NEW2, 1)

P.write_text(s, encoding="utf-8", newline="")
print("cli display updated")
