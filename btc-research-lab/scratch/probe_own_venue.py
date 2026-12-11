import sys, fnmatch
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import areas

for path in ["vision_lab/venue.py", "vision_lab/data.py", "vision_lab/research.py",
             "vision_lab/sim_stops.py", "vision_lab/scalp.py"]:
    ok_areas = [n for n in areas.AREAS if areas.check_isolation(n, [path])["ok"]]
    print(f"{path:30s} workable by: {ok_areas or 'NOBODY'}")
