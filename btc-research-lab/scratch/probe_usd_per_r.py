"""Why is USD-per-R not constant? Take one real run and audit the identity
    net_usd_per_trade  ~=  mean(net R) * mean(risk_usd)

If risk_usd is honest (1% of a $1,000 book = $10) every trade should carry
~$10 of risk. Printed for a scalp cell that loses money and one that does not.
"""
import sys

sys.path.insert(0, ".")
from vision_lab import data, families, wf  # noqa: E402

for fam, tf, stop in (("psar", "15", 8.0), ("liquidity_sweep", "15", 8.0)):
    bars = data.load_csv(data.fetch("PIONEX:BTCUSDT.P", tf, 2000))
    step = {"5": 5 * 60_000, "15": 15 * 60_000}[tf]
    sim = families.run(bars, fam, params=families.FAMILIES[fam][1], stop_atr=stop)
    tl = sim["trade_list"]
    risk = [t.get("risk_usd") for t in tl]
    lev = [t.get("leverage_at_entry") for t in tl]
    notl = [t.get("notional") for t in tl]
    rs = wf.net_rs(tl)
    n = len(tl)
    print("\n%s %sm stop %s  trades %d" % (fam, tf, stop, n))
    print("  mean risk_usd   %8.3f   (a 1%% risk of $1,000 is 10.00)"
          % (sum(r for r in risk if r) / max(1, len([r for r in risk if r]))))
    print("  risk_usd min/max %s / %s"
          % (min(r for r in risk if r), max(r for r in risk if r)))
    print("  mean net R      %+8.4f" % (sum(rs) / n))
    print("  mean net USD    %+8.4f  (from scalp block identity)" % (sim["net_per_trade"] if "net_per_trade" in sim else float("nan")))
    print("  product R*risk  %+8.4f" % (sum(rs) / n * (sum(r for r in risk if r) / max(1, len([r for r in risk if r])))))
    capped = [i for i, l in enumerate(lev) if l is not None and l >= 9.99]
    print("  trades at the 10x cap: %d of %d (%.1f%%)"
          % (len(capped), n, 100.0 * len(capped) / n))
    if capped:
        cc = capped[:5]
        print("  sample capped trades: leverage %s  risk_usd %s  notional %s"
              % ([round(lev[i], 2) for i in cc],
                 [round(risk[i], 2) for i in cc],
                 [round(notl[i], 0) if notl[i] else None for i in cc]))
