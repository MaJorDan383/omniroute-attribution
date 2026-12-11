"""Which queued work orders can their own area actually execute? Read-only."""
import fnmatch
import json
import os
import re
import sys

ROOT = r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab"
sys.path.insert(0, ROOT)
from vision_lab import areas

MODULES = sorted(f[:-3] for f in os.listdir(os.path.join(ROOT, "vision_lab"))
                 if f.endswith(".py") and not f.startswith("__"))

def named_modules(text: str) -> list[str]:
    out = []
    for m in MODULES:
        if re.search(r"(?<![\w.])%s(\.py)?\b" % re.escape(m), text):
            out.append(m)
    return out

def reachable(area: str, module: str) -> bool:
    path = "vision_lab/%s.py" % module
    return any(fnmatch.fnmatch(path, pat) for pat in areas.AREAS[area]["may_touch"])

rows = json.loads(open(os.path.join(ROOT, "data", "research_backlog.json"),
                       encoding="utf-8").read())
rows = rows if isinstance(rows, list) else (rows.get("ideas") or [])
print(f"{'area':16s} {'idea':38s} modules named -> reachable?")
for r in rows:
    if r.get("status") != "queued" or (r.get("kind") or "plugin") != "plugin":
        continue
    area = (r.get("area") or "").strip()
    text = " ".join(str(r.get(k) or "") for k in ("name", "why", "source"))
    mods = named_modules(text)
    detail = [(m, reachable(area, m) if area in areas.AREAS else None) for m in mods]
    blocked = [m for m, ok in detail if ok is False]
    print(f"{area or '(none)':16s} {str(r.get('name'))[:38]:38s} "
          f"{detail}  {'BLOCKED' if blocked else ''}")
