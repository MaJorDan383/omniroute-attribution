"""Reproduce: queued work orders whose own area cannot touch the file they name."""
import fnmatch
import json
import os
import re
import sys

ROOT = r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab"
sys.path.insert(0, ROOT)
from vision_lab import areas

mods = [f[:-3] for f in os.listdir(os.path.join(ROOT, "vision_lab")) if f.endswith(".py")]
rows = json.loads(open(os.path.join(ROOT, "data", "research_backlog.json"), encoding="utf-8").read())

print("Owner coverage of the modules the queue names:")
for r in rows:
    if r.get("status") != "queued" or (r.get("kind") or "plugin") != "plugin":
        continue
    area = (r.get("area") or "").strip()
    text = " ".join(str(r.get(k) or "") for k in ("name", "why", "source"))
    named = [m for m in mods
             if re.search(r"vision_lab[/\\]%s\.py|\b%s\.py\b|\b%s\(" % ((re.escape(m),) * 3), text)]
    print(f"\n  {r['name']}  area={area or '(none)'}  owner={areas.AREAS.get(area, {}).get('owner')}")
    for m in sorted(set(named)):
        path = "vision_lab/%s.py" % m
        ok = area in areas.AREAS and any(fnmatch.fnmatch(path, p)
                                         for p in areas.AREAS[area]["may_touch"])
        print(f"      {path:28s} editable by {area or '?':16s} -> {ok}")
