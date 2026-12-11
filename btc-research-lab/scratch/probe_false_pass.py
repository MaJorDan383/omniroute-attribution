"""Find a stored cell that the current surface calls a PLATEAU while having walked
no family knob, and show what the same cell reads once its knob is walkable."""
import sys, json
sys.path.insert(0, '.')
from vision_lab import wf, families, data

FULL = dict(wf.PARAM_AXES)
cases = [("ha_trend", {"n": 13}, "240"), ("ha_trend", {"n": 21}, "240"),
         ("ha_trend", {"n": 8}, "120"), ("ha_trend", {"n": 13}, "120"),
         ("bb_walk", {"n": 10, "k": 1.5, "confirm": 1}, "120")]
for fam, params, tf in cases:
    bars = data.load_csv(data.fetch("BTCUSDT", tf, 400))
    for stop in (2.0, 3.0, 4.0, 5.0):
        wf.PARAM_AXES[fam] = {"n": [2, 3, 4, 5, 6]} if fam == "ha_trend" else \
                             {"n": [15, 20, 25, 30], "k": [1.5, 2.0, 2.5, 3.0], "confirm": [1, 2, 3, 4]}
        blind = wf.surface(bars, fam, params, stop)
        if blind.get("plateau") is not True:
            wf.PARAM_AXES.clear(); wf.PARAM_AXES.update(FULL)
            continue
        walked = sorted({p["axis"] for p in blind["points"]})
        # now make the value the queue proposed walkable
        if fam == "ha_trend":
            wf.PARAM_AXES[fam] = {"n": [1, 2, 3, 4, 5, 6, 8, 10, 13, 21]}
        else:
            wf.PARAM_AXES[fam] = {"n": [10, 20, 40], "k": [1.5, 2.0, 2.5, 3.0], "confirm": [1, 2, 3, 5]}
        full_s = wf.surface(bars, fam, params, stop)
        print("FALSE PASS  %-9s %-3s %-40s stop=%s" % (fam, tf, json.dumps(params), stop))
        print("   blind : plateau=%s walked=%s support=%s retention=%s centre=%sR"
              % (blind["plateau"], walked, blind["support"], blind["retention"],
                 (blind["centre"] or {}).get("mean_r_net")))
        print("   full  : plateau=%s walked=%s support=%s retention=%s"
              % (full_s["plateau"], sorted({p["axis"] for p in full_s["points"]}),
                 full_s["support"], full_s["retention"]))
        print("   why full:", full_s.get("why"))
        wf.PARAM_AXES.clear(); wf.PARAM_AXES.update(FULL)
        break
