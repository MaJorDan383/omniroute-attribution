import json
from vision_lab import crossval

params = {"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0}
arm = {"entry_fill": "maker", "exit_fill": "taker", "maker_fill": "through"}
out = crossval.validate("supertrend", "15", params=params, stop_atr=5.0, days=2000, arm=arm)
summary = {
    "label": out.get("label"), "days": out.get("days"), "arm": out.get("arm"),
    "symbols": {s: {k: r.get(k) for k in ("trades", "avg_r_net", "folds_positive",
                                          "folds_total", "worst_fold_r", "thin",
                                          "net_pct", "max_dd_pct")}
                for s, r in out["symbols"].items()},
    "faded": (out.get("basis") or {}).get("faded"),
    "surface": (out.get("basis") or {}).get("surface"),
    "luck": (out.get("basis") or {}).get("luck"),
    "selection": ((out["symbols"].get("BTCUSDT") or {}).get("selection")),
}
print(json.dumps(summary, indent=1))
open("scratch/verify_st_15m.json", "w").write(json.dumps(out, indent=1))
