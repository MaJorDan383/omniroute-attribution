import sys, glob, os, fnmatch, json
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import areas, research

root = r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab"
files = ["vision_lab/" + os.path.basename(f)
         for f in glob.glob(os.path.join(root, "vision_lab", "*.py"))]

rows = []
for f in sorted(files):
    owners = [n for n, s in areas.AREAS.items()
              if any(fnmatch.fnmatch(f, pat) for pat in s["may_touch"])]
    rows.append((f, owners))

for f, owners in rows:
    print(f"{f:34s} {owners}")
print()
print("UNOWNED:", [f for f, o in rows if not o])

print("\n--- queued ideas vs their area's reachable files")
raw = json.loads(open(os.path.join(root, "data", "research_backlog.json"),
                      encoding="utf-8").read())
rows_txt = raw if isinstance(raw, list) else (raw.get("ideas") or raw.get("rows") or [])
for r in rows_txt:
    if r.get("status") != "queued":
        continue
    area = r.get("area") or ""
    text = (r.get("why") or "") + " " + (r.get("name") or "")
    named = [m for m in ["venue.py", "research.py", "families.py", "costmodel.py",
                         "wf.py", "crossval.py", "metrics.py", "card.py",
                         "monitor.py", "loop.py", "worklog.py"] if m in text]
    reach = []
    for m in named:
        path = "vision_lab/" + m
        ok = area in areas.AREAS and any(fnmatch.fnmatch(path, pat)
                                         for pat in areas.AREAS[area]["may_touch"])
        reach.append((m, ok))
    print(f"{area:16s} {r.get('name'):38s} names={reach}")
