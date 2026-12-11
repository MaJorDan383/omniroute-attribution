"""Probe: do the losing trades of the scalp families concentrate in low volatility?

If the fee bill is the killer (fee = 0.10% of notional vs a typical 5m excursion of
~0.05%), then the trades taken when ATR/price is smallest should be the worst ones,
and a volatility gate should have something to bite on. If the loss is spread evenly
across volatility, a vol filter cannot rescue anything and should not be built.

No new code paths: families.run already returns the trade list, and ATR is already
computed the same way the executor computes it.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision_lab import alpha, data, families  # noqa: E402

TF = {"5": "data/BINANCE_USDM_BTCUSDT_5m.csv",
      "15": "data/BINANCE_USDM_BTCUSDT_15m.csv"}

FAMS = [("psar", {}), ("ha_trend", {"n": 2}), ("sma_cross", {"fast": 9, "slow": 21}),
        ("range_fade", {"n": 20})]

for tf, path in TF.items():
    bars = data.load_csv(Path(path))
    atr = alpha._atr(bars, 14)
    rel = [atr[i] / bars[i]["c"] for i in range(len(bars))]
    # rank of each bar's relative ATR within a trailing 576-bar window (2 days at 5m)
    win = 576 if tf == "5" else 192
    rank = [None] * len(bars)
    for i in range(len(bars)):
        lo = max(0, i - win)
        w = rel[lo:i + 1]
        if len(w) < 30:
            continue
        rank[i] = sum(1 for x in w if x <= rel[i]) / len(w)
    print(f"\n=== {tf}m   bars={len(bars)} days={len(bars)*int(tf)/1440:.0f}")
    for name, params in FAMS:
        try:
            st = families.run(bars, name, params=params, stop_atr=3.0)
        except Exception as exc:  # noqa: BLE001
            print(f"  {name}: failed {exc}")
            continue
        tl = st["trade_list"]
        if not tl:
            print(f"  {name}: no trades")
            continue
        buckets = {"<20": [], "20-40": [], "40-60": [], "60-80": [], ">80": []}
        for t in tl:
            r = rank[t["entry_i"]]
            if r is None:
                continue
            key = ("<20" if r < 0.2 else "20-40" if r < 0.4 else "40-60" if r < 0.6
                   else "60-80" if r < 0.8 else ">80")
            buckets[key].append(t)
        print(f"  {name} {params}: {len(tl)} trades")
        for k, ts in buckets.items():
            if not ts:
                print(f"    vol {k:>5}: none")
                continue
            n = len(ts)
            gross_r = sum(t["r"] for t in ts) / n
            cost_r = sum((t["fee"] + t.get("funding", 0.0)) / t["risk_usd"] for t in ts) / n
            net_r = gross_r - cost_r
            move = sum(abs(t["exit_px"] - t["entry_px"]) / t["entry_px"] for t in ts) / n * 100
            span_days = max((tl[-1]["exit_t"] - tl[0]["entry_t"]) / 86400000.0, 1e-9)
            print(f"    vol {k:>5}: n={n:4d} grossR={gross_r:+.3f} costR={cost_r:.3f} "
                  f"NET/net={net_r:+.3f} avg|move|={move:.3f}% "
                  f"tpd={n / span_days:.2f}")
