"""Sweep the volatility-expansion gate and grade it by fold, not by aggregate.

A single positive aggregate cell is what this lab exists to distrust. So every
cell is split into six equal-time folds on the same trades and reported with the
count of folds that paid after costs, plus trades/day — a rule that only pays by
trading rarely is a different object from a scalp.

Speed: the relative-ATR percentile rank is computed once per tape and cached. The
first version recomputed it inside every cell, which made a 36-cell sweep an
O(N*look*36) walk; the rank array is the expensive part and it depends on none of
n / trail_atr / q.
"""
import sys
from bisect import bisect_left, insort
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision_lab import alpha, data, families  # noqa: E402

DAY = 86_400_000
_RANK: dict = {}


def rank_of(bars, look=576):
    """Per-bar percentile rank of relative ATR within a trailing window (causal)."""
    if id(bars) in _RANK:
        return _RANK[id(bars)]["rank"]
    atr = alpha._atr(bars, 14)
    rel = [atr[i] / bars[i]["c"] if bars[i]["c"] else 0.0 for i in range(len(bars))]
    out = [1.0] * len(bars)
    win: list[float] = []
    for i, v in enumerate(rel):
        insort(win, v)
        if len(win) > look:
            win.pop(bisect_left(win, rel[i - look]))
        if i >= 30:
            out[i] = (bisect_left(win, v) + 1) / len(win)
    _RANK[id(bars)] = {"rank": out, "atr": atr}
    return out


def vol_break(bars, n=20, trail_atr=3.0, regime_len=200, q=0.6, look=576, **_):
    """trail_ride's channel break, allowed only while relative ATR is elevated."""
    N = len(bars)
    rank = rank_of(bars, look)
    atr = _RANK[id(bars)]["atr"]
    ema_r = alpha._ema([b["c"] for b in bars], regime_len) if regime_len else [0.0] * N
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
            if up[i] is None or atr[i] <= 0 or rank[i] < q:
                continue
            if c > up[i] and (not regime_len or c > ema_r[i]):
                side, extreme = 1, c
            elif c < dn[i] and (not regime_len or c < ema_r[i]):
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


families.FAMILIES["_vb"] = (vol_break, {"n": 20, "trail_atr": 3.0, "regime_len": 200,
                                        "q": 0.6, "look": 576})

TF = {"5": "data/BINANCE_USDM_BTCUSDT_5m.csv",
      "15": "data/BINANCE_USDM_BTCUSDT_15m.csv"}

GRID = [{"n": n, "trail_atr": t, "q": q, "regime_len": r}
        for n in (20, 55) for t in (2.0, 3.0, 4.0) for q in (0.6, 0.75, 0.85)
        for r in (0, 200)]


def costed(t):
    return (t["fee"] + (t.get("funding") or 0.0)) / t["risk_usd"]


def folds(tl, k=6):
    if not tl:
        return []
    t0, t1 = tl[0]["entry_t"], tl[-1]["exit_t"]
    span = max(t1 - t0, 1)
    out = [[] for _ in range(k)]
    for t in tl:
        i = min(k - 1, int((t["entry_t"] - t0) / span * k))
        out[i].append(t)
    return [(len(f), (sum(x["r"] for x in f) / len(f) - sum(costed(x) for x in f) / len(f))
             if f else 0.0) for f in out]


def main():
    rows = []
    for tf, path in TF.items():
        bars = data.load_csv(Path(path))
        rank_of(bars, 576)          # warm the cache once per tape
        for p in GRID:
            for arm in (("maker", "maker"), ("taker", "taker")):
                st = families.run(bars, "_vb", params=p, stop_atr=3.0,
                                  entry_fill=arm[0], exit_fill=arm[1])
                tl = st["trade_list"]
                if len(tl) < 100:
                    continue
                span = max((tl[-1]["exit_t"] - tl[0]["entry_t"]) / DAY, 1e-9)
                net = sum(t["r"] for t in tl) / len(tl) - sum(costed(t) for t in tl) / len(tl)
                fs = folds(tl)
                pos = sum(1 for _, r in fs if r > 0)
                rows.append((net, tf, arm[0], p, len(tl), len(tl) / span, pos, fs))
    rows.sort(key=lambda r: -r[0])
    print("top cells by net R/trade (Pionex costs)")
    for net, tf, arm, p, n, tpd, pos, fs in rows[:18]:
        f = " ".join(f"{r:+.2f}" for _, r in fs)
        print(f"  {tf:>2}m {arm:<5} {str(p):<60} n={n:5d} tpd={tpd:5.2f} "
              f"NET={net:+.3f} folds+={pos}/6  [{f}]")
    print("\ngraded cells:", len(rows),
          "| cells positive:", sum(1 for r in rows if r[0] > 0),
          "| all-fold-positive:", sum(1 for r in rows if r[6] == 6))


if __name__ == "__main__":
    main()
