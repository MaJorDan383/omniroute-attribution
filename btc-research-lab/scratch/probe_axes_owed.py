"""Does the missing surface grid change the verdict for the two families whose
axes are owed to validation? Measure the stop-only probe (in force now) against
the full grid the queue proposes, on BTC, in per-trade net dollars."""
import sys, json
sys.path.insert(0, '.')
from vision_lab import wf, families, data, research

PROPOSED = {
    "liquidity_sweep": {"pivot": [3, 5, 8], "vol_mult": [0.0, 1.0, 1.5], "max_bars": [6, 12]},
    "grid_fade": {"step_atr": [1.0, 2.0, 3.0], "target_atr": [0.0, 1.0, 2.0]},
}

def run(fam, tf, days, stop):
    bars = data.load_csv(data.fetch("BTCUSDT", tf, days))
    saved = dict(wf.PARAM_AXES)
    out = {}
    for name, axes in (("stop-only", {}), ("full-grid", PROPOSED[fam])):
        if axes:
            wf.PARAM_AXES[fam] = axes
        else:
            wf.PARAM_AXES.pop(fam, None)
        s = wf.surface(bars, fam, families.FAMILIES[fam][1], stop)
        c = s.get("centre") or {}
        pts = [(p["label"], p.get("trades"), p.get("mean_r_net")) for p in s.get("points") or []]
        out[name] = {"plateau": s.get("plateau"), "support": s.get("support"),
                     "retention": s.get("retention"), "scorable": s.get("scorable"),
                     "centre_trades": c.get("trades"), "centre_r": c.get("mean_r_net"),
                     "why": s.get("why"), "points": pts,
                     "skipped": [x.get("axis") for x in s.get("skipped_axes") or []]}
        wf.PARAM_AXES.clear(); wf.PARAM_AXES.update(saved)
    return out

for fam, tf, days, stop in (("liquidity_sweep", "15", 400, 3.0),
                            ("liquidity_sweep", "5", 300, 3.0),
                            ("grid_fade", "15", 400, 3.0),
                            ("grid_fade", "5", 300, 3.0)):
    r = run(fam, tf, days, stop)
    print("==", fam, tf, "days", days, "stop", stop)
    for k, v in r.items():
        print("  %-10s plateau=%s support=%s retention=%s scorable=%s centre=(%s trades, %sR) skipped=%s"
              % (k, v["plateau"], v["support"], v["retention"], v["scorable"],
                 v["centre_trades"], v["centre_r"], v["skipped"]))
        for p in v["points"]:
            print("      ", p)
        if v["why"]:
            print("       why:", v["why"])
