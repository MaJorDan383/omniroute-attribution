"""ha_trend n=1 is searched by the queue but sits off the declared grid, so the
surface probes the stop alone and can call it a plateau. Compare that reading
with the one the same config gets once n is walkable."""
import sys, json
sys.path.insert(0, '.')
from vision_lab import wf, families, data, loop

bars = data.load_csv(data.fetch("BTCUSDT", "15", 400))
full = dict(wf.PARAM_AXES)
for label, axes in (("declared now", {"n": [2, 3, 4, 5, 6]}),
                    ("queue-wide", {"n": [1, 2, 3, 4, 5, 6, 8, 10, 13, 21]})):
    wf.PARAM_AXES["ha_trend"] = axes
    s = wf.surface(bars, "ha_trend", {"n": 1}, 3.0)
    print("%-12s plateau=%-5s support=%s retention=%s scorable=%s walked=%s centre=%sR"
          % (label, s.get("plateau"), s.get("support"), s.get("retention"),
             s.get("scorable"), sorted({p["axis"] for p in s.get("points") or []}),
             (s.get("centre") or {}).get("mean_r_net")))
    for p in s.get("points") or []:
        print("     ", p["label"], p.get("trades"), p.get("mean_r_net"))
    print("     why:", s.get("why"))
    wf.PARAM_AXES.clear(); wf.PARAM_AXES.update(full)
