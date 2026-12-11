import sys, glob, os
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import areas

own = {}
for n, s in areas.AREAS.items():
    for p in s["may_touch"]:
        own.setdefault(p, []).append(n)

for f in sorted(glob.glob(os.path.join(os.path.dirname(areas.__file__), "*.py"))):
    rel = "vision_lab/" + os.path.basename(f)
    print(f"{rel:42s} {own.get(rel, 'UNOWNED')}")
