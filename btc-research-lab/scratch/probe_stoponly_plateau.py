"""Can a probe that walked NO family knob report a plateau (i.e. a pass)?

Takes the lab's own best cell (ha_trend 2h n=3, the live rule) and asks the
surface for its verdict twice: with its declared n axis, and with that axis
withheld (the state 306 of 1,128 measured configs are actually in)."""
import sys, json
sys.path.insert(0, '.')
from vision_lab import wf, families, data

bars = data.load_csv(data.fetch("BTCUSDT", "120", 2000))
fam, params, stop = "ha_trend", {"n": 3}, 3.0
full = dict(wf.PARAM_AXES)
for label, axes in (("declared: n", {"n": [2, 3, 4, 5, 6]}), ("no family axis", {})):
    wf.PARAM_AXES[fam] = axes
    s = wf.surface(bars, fam, params, stop)
    c = s.get("centre") or {}
    walked = sorted({p["axis"] for p in s.get("points") or []})
    print("%-16s plateau=%-5s support=%s retention=%s scorable=%s walked=%s"
          % (label, s.get("plateau"), s.get("support"), s.get("retention"),
             s.get("scorable"), walked))
    print("                 centre: %s trades, %sR net" % (c.get("trades"), c.get("mean_r_net")))
    print("                 why:", s.get("why"))
    for p in s.get("points") or []:
        print("                   ", p["label"], p.get("trades"), p.get("mean_r_net"))
    wf.PARAM_AXES.clear(); wf.PARAM_AXES.update(full)
