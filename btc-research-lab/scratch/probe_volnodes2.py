"""Second look at the volume-node prototype: is the +0.01R net real, or a fee dust pile?"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision_lab import families, research, wf
from probe_volnodes import fam_vol_nodes

P = {"look": 576, "bins": 30, "refresh": 12, "min_touches": 12, "max_bars": 12}


def main():
    families.FAMILIES["_volnodes"] = (fam_vol_nodes, P)
    try:
        for tf, days in (("5", 300), ("15", 400)):
            bars, folds = research._bars(tf, days)
            span = (bars[-1]["t"] - bars[0]["t"]) / 86_400_000
            print(f"\n=== {tf}m {span:.0f}d ===")
            arms = (("taker/taker", {}),
                    ("maker entry", {"entry_fill": "maker"}),
                    ("maker both, through", {"entry_fill": "maker",
                                             "exit_fill": "maker",
                                             "maker_fill": "through"}))
            for label, kw in arms:
                s = families.run(bars, "_volnodes", params=P, stop_atr=3.0, **kw)
                tr = s["trade_list"]
                if not tr:
                    print(f"  {label}: no trades")
                    continue
                gross = sum(t["r"] for t in tr) / len(tr)
                feeR = sum(t["fee"] / t["risk_usd"] for t in tr if t.get("risk_usd")) / len(tr)
                netr = gross - feeR
                hold_med = sorted(t["bars"] for t in tr)[len(tr) // 2]
                fr = wf._fold_stats(bars, {"trade_list": tr}, folds)
                pos = sum(1 for f in fr if f["mean_r_net"] > 0)
                worst = min(f["mean_r_net"] for f in fr)
                print(f"  {label:<20} trades={len(tr):>5} tpd={len(tr)/span:5.2f} "
                      f"grossR={gross:+.4f} feeR={feeR:.4f} netR={netr:+.4f} "
                      f"${netr*10:+.3f}/tr@1%risk hold~{hold_med}b folds={pos}/{len(fr)} "
                      f"worst={worst:+.3f}")
                v = s["venue"]
                print(f"      {v['entry_fill']}/{v['exit_fill']} unfilled={v['entries_unfilled']} "
                      f"rejected-touch={v['touches_rejected']} capped={v['size_capped']}")
    finally:
        families.FAMILIES.pop("_volnodes", None)


if __name__ == "__main__":
    main()
