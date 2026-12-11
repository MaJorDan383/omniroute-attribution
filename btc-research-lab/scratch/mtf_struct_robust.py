"""Robustness battery on the one candidate the prototype flagged.

Candidate: 30-minute supertrend ratchet, entries only while the 4h swing
structure reads NEUTRAL (trend broken, no new trend confirmed).
Question: is that a rule, or the best of 40 cells?
"""
import sys
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab\scratch")
from vision_lab import families, research, wf, metrics, data
import mtf_structure_proto as P


def stats_for(bars, htf="240", arm="neutral", stop=5.0, entry="maker"):
    pos = P.fam(bars, htf=htf, arm=arm)
    shadow = families.FAMILIES["supertrend"]
    families.FAMILIES["_p"] = (lambda _b, **_kw: pos, shadow[1])
    try:
        return families.run(bars, "_p", params={}, stop_atr=stop,
                            entry_fill=entry, exit_fill="taker")
    finally:
        del families.FAMILIES["_p"]


def batch(bars, label, folds, arm):
    s = stats_for(bars, arm=arm)
    net = wf.net_rs(s["trade_list"])
    m = (s.get("scalp") or {}).get("metrics") or {}
    fr = wf._fold_stats(bars, {"trade_list": s["trade_list"]}, folds)
    pos = wf.folds_positive_count(fr)
    print(f"{label:12s} n={s['trades']:4d} avg_net_r={sum(net)/len(net):+.4f} "
          f"net%={s['net_pct']:+7.1f} $/trade={m.get('net_per_trade_usd'):+.3f} "
          f"folds={pos}/{len(fr)} foldR=" +
          " ".join("%+.2f" % f["mean_r_net"] for f in fr))
    print(f"{'':12s} sweep={json_brief(wf.fold_sweep(bars, s['trade_list'], len(fr)))}")
    print(f"{'':12s} luck={json_brief(wf.leave_best_out(bars, s['trade_list'], len(fr)))}")
    print(f"{'':12s} fwd ={json_brief(wf.walk_forward(bars, {'fixed': (s['trade_list'], {})}))}")
    print(f"{'':12s} sel ={json_brief(metrics.deflate(net, 40))}")
    return s


def json_brief(d):
    if not isinstance(d, dict):
        return repr(d)[:160]
    keys = ("folds_positive", "folds_total", "kept_r", "removed", "shaky",
            "passes", "grade", "why", "positive_slices", "slice_count",
            "avg_r", "oos_r", "last_slice_r", "retained", "min_positive",
            "worst_positive")
    out = {k: d[k] for k in keys if k in d}
    return repr(out)[:300]


if __name__ == "__main__":
    bars, folds = research._bars("30", research.TIMEFRAMES["30"])
    print("30m bars", len(bars), "folds", folds)
    for arm in ("off", "aligned", "counter", "neutral"):
        batch(bars, "30m/" + arm, folds, arm)
    print()
    # cross-asset: ETH and SOL on the same rule, same folds
    for sym in ("ETHUSDT", "SOLUSDT"):
        try:
            path = data.fetch("PIONEX:%s.P" % sym, "30", research.TIMEFRAMES["30"])
            b2 = data.load_csv(path)
        except Exception as e:
            print(sym, "unavailable:", e)
            continue
        f2 = wf.folds_by_time(b2, 6)
        print(f"--- {sym} {len(b2)} bars")
        for arm in ("off", "neutral"):
            batch(b2, sym[:3] + "/" + arm, f2, arm)
