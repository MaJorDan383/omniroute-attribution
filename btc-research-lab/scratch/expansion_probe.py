"""Prototype candidates for the vol-expansion lead, measured through the real executor.

Three mechanisms, same fills/costs/sizing as every registered family:

  A ignition   — bar i-1's range is the widest of the last k bars and it closes in
                 the top (long) / bottom (short) quartile of that range: "range
                 expansion continues". Exit after `hold` bars (the executor's ATR
                 stop still applies).
  B ignition-fade — the same bar, taken the other way. A wide bar that immediately
                 fails is a liquidity grab; this is the opposite claim on the same
                 event, and only one of them can be right.
  C vol-gated channel break — trail_ride's breakout, but only while relative ATR is
                 above its own rolling percentile. This is the queued "regime filter"
                 idea in its most favorable form.

The self-check at the end is the point: if A beats B on net the expansion carries
information; if both lose by roughly the cost of a round trip, the event is real
price behaviour that is not an edge at this speed, which is what this lab keeps
finding and must keep saying.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision_lab import alpha, data, families  # noqa: E402


def ign(bars, k=20, q=0.25, hold=12, fade=False, **_):
    N = len(bars)
    pos = [0] * N
    rng = [b["h"] - b["l"] for b in bars]
    side, left = 0, 0
    for i in range(1, N):
        if side:
            left -= 1
            pos[i] = side if left > 0 else 0
            if left <= 0:
                side = 0
            continue
        prev = bars[i - 1]
        r = rng[i - 1]
        if r <= 0:
            continue
        lo = max(0, i - 1 - k)
        widest = all(r >= rng[j] for j in range(lo, i - 1))
        if not widest:
            continue
        frac = (prev["c"] - prev["l"]) / r
        d = 1 if (frac >= 1 - q and prev["c"] >= prev["o"]) else \
            (-1 if (frac <= q and prev["c"] < prev["o"]) else 0)
        if d == 0:
            continue
        if fade:
            d = -d
        side, left = d, hold
        pos[i] = d
    return pos


def volgate(bars, n=20, trail_atr=3.0, regime_len=200, q=0.6, look=576, **_):
    """trail_ride entries, allowed only when relative ATR is above its own percentile."""
    N = len(bars)
    atr = alpha._atr(bars, 14)
    ema_r = alpha._ema([b["c"] for b in bars], regime_len)
    rel = [atr[i] / bars[i]["c"] if bars[i]["c"] else 0.0 for i in range(N)]
    hi = [False] * N
    for i in range(N):
        w = rel[max(0, i - look):i + 1]
        if len(w) >= 30:
            hi[i] = sum(1 for x in w if x <= rel[i]) / len(w) >= q
    up, dn = [None] * N, [None] * N
    for i in range(n, N):
        win = bars[i - n:i]
        up[i] = max(x["h"] for x in win)
        dn[i] = min(x["l"] for x in win)
    pos = [0] * N
    side, extreme = 0, 0.0
    for i in range(n + 1, N):
        b = bars[i]
        c = b["c"]
        if side == 0:
            if up[i] is None or atr[i] <= 0 or not hi[i]:
                continue
            if c > up[i] and c > ema_r[i]:
                side, extreme = 1, c
            elif c < dn[i] and c < ema_r[i]:
                side, extreme = -1, c
            pos[i] = side
            continue
        if side > 0:
            extreme = max(extreme, b["h"])
            if c < extreme - trail_atr * atr[i]:
                side = 0
        else:
            extreme = min(extreme, b["l"])
            if c > extreme + trail_atr * atr[i]:
                side = 0
        pos[i] = side
    return pos


families.FAMILIES["_ign"] = (ign, {"k": 20, "q": 0.25, "hold": 12, "fade": False})
families.FAMILIES["_volgate"] = (volgate, {"n": 20, "trail_atr": 3.0, "regime_len": 200,
                                           "q": 0.6, "look": 576})

TF = {"5": "data/BINANCE_USDM_BTCUSDT_5m.csv",
      "15": "data/BINANCE_USDM_BTCUSDT_15m.csv"}

CASES = [
    ("_ign", {"k": 20, "hold": 12}),
    ("_ign", {"k": 20, "hold": 12, "fade": True}),
    ("_ign", {"k": 40, "hold": 24}),
    ("_ign", {"k": 40, "hold": 24, "fade": True}),
    ("_volgate", {"q": 0.6}),
    ("_volgate", {"q": 0.85}),
]


def report(tag, st):
    tl = st["trade_list"]
    if not tl:
        print(f"  {tag:<34} no trades")
        return
    n = len(tl)
    span = max((tl[-1]["exit_t"] - tl[0]["entry_t"]) / 86400000.0, 1e-9)
    gross_r = sum(t["r"] for t in tl) / n
    cost_r = sum((t["fee"] + (t.get("funding") or 0.0)) / t["risk_usd"] for t in tl) / n
    net_usd = sum(t["pnl"] for t in tl) - sum((t["fee"] + (t.get("funding") or 0.0)) for t in tl)
    holds = sorted(t["bars"] for t in tl)
    print(f"  {tag:<34} n={n:5d} tpd={n / span:5.2f} hold={holds[n // 2] * 0 + 0:>3}"
          f" medbars={holds[n // 2]:4d} grossR={gross_r:+.3f} costR={cost_r:.3f} "
          f"NET={gross_r - cost_r:+.3f} usd/trade={net_usd / n:+.4f}")


for tf, path in TF.items():
    bars = data.load_csv(Path(path))
    print(f"\n=== {tf}m bars={len(bars)}")
    for name, params in CASES:
        tag = f"{name} {params}"
        for arm in ({"entry_fill": "taker", "exit_fill": "taker"},
                    {"entry_fill": "maker", "exit_fill": "maker"}):
            st = families.run(bars, name, params=params, stop_atr=3.0, **arm)
            report(f"{tag} {arm['entry_fill']}/{arm['exit_fill']}", st)
