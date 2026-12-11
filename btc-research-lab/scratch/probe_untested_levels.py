"""Exploratory probe: do UNTOUCHED pivot levels act as a magnet / a stop pool?

Lead (ukalgorithms, "Resting Liquidity + Structure", TradingView BdfWVJWb):
  the informative level is one that price has NOT yet revisited. The script's
  heatmap grows a bar per bar a historical pivot level goes untested, on the
  argument that untested levels still hold resting orders.

Two mechanisms a scalp could express:
  (a) magnet  — price is drawn toward the nearest untested level above/below;
  (b) break   — the first touch of a long-untested level runs hard through it.

EXPLORATORY only (no costs, no folds). No number here enters the registry.
"""
from __future__ import annotations

import csv
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from vision_lab import alpha, data  # noqa: E402


def load(tf: str, days: int):
    path = data.fetch("BTCUSDT", tf, days=days)
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            try:
                rows.append({"t": int(r["timestamp"]), "o": float(r["open"]),
                             "h": float(r["high"]), "l": float(r["low"]),
                             "c": float(r["close"]), "v": float(r["volume"])})
            except (KeyError, TypeError, ValueError):
                continue
    return rows


def main():
    for tf, days, horizon in (("15", 400, 12), ("5", 300, 24)):
        bars = load(tf, days)
        N = len(bars)
        atr = alpha._atr(bars, 14)
        pivot = 5
        # live levels: price, index, arm-time (when it became known), touched flag
        levels = []
        hi_stack, lo_stack = [], []
        events = []
        last_hi = last_lo = None
        for i in range(N):
            j = i - pivot
            if j >= pivot:
                left, right = bars[j - pivot:j], bars[j + 1:j + pivot + 1]
                if right:
                    if bars[j]["h"] > max(x["h"] for x in left) \
                            and bars[j]["h"] >= max(x["h"] for x in right):
                        last_hi = bars[j]["h"]
                        hi_stack.append([last_hi, i, False])
                    if bars[j]["l"] < min(x["l"] for x in left) \
                            and bars[j]["l"] <= min(x["l"] for x in right):
                        last_lo = bars[j]["l"]
                        lo_stack.append([last_lo, i, False])
            if atr[i] <= 0:
                continue
            b = bars[i]
            # mark touched
            for lv in hi_stack:
                if b["h"] >= lv[0] and i > lv[1]:
                    lv[2] = True
            for lv in lo_stack:
                if b["l"] <= lv[0] and i > lv[1]:
                    lv[2] = True
            hi_stack = [x for x in hi_stack if not x[2]][-6:]
            lo_stack = [x for x in lo_stack if not x[2]][-6:]
            if not hi_stack or not lo_stack or hi_stack[-1][2] or lo_stack[-1][2]:
                continue
            pass
            up_lv, up_age = hi_stack[-1][0], i - hi_stack[-1][1]
            dn_lv, dn_age = lo_stack[-1][0], i - lo_stack[-1][1]
            if up_lv <= b["c"] or dn_lv >= b["c"]:
                continue                      # a level already inside/behind price
            events.append({"i": i, "up": up_lv, "up_age": up_age,
                           "dn": dn_lv, "dn_age": dn_age, "c": b["c"],
                           "a": atr[i]})
        print(f"\n=== {tf}m: {len(bars)} bars, {len(events)} bars with both sides "
              f"untouched ({len(events) / days:.1f}/day) ===")
        # (a) magnet: does price travel more toward the nearer untested level than away?
        toward = away = 0.0
        gaps = []
        for e in events:
            i = e["i"]
            if i + horizon >= N:
                continue
            up_gap = (e["up"] - e["c"]) / e["a"]
            dn_gap = (e["c"] - e["dn"]) / e["a"]
            gaps.append((up_gap, dn_gap, e["up_age"], e["dn_age"]))
        print(f"  median gap above {statistics.median(g[0] for g in gaps):.2f} ATR, "
              f"below {statistics.median(g[1] for g in gaps):.2f} ATR")
        # where does price go over the horizon, relative to the two levels?
        frac_up = frac_dn = 0
        for e in events:
            i = e["i"]
            if i + horizon >= N:
                continue
            end = bars[i + horizon]["c"]
            up_gap = (e["up"] - e["c"]) / e["a"]
            dn_gap = (e["c"] - e["dn"]) / e["a"]
            if min(up_gap, dn_gap) > 0.5:
                if end > e["c"]:
                    frac_up += 1
                else:
                    frac_dn += 1
        tot = frac_up + frac_dn
        if tot:
            print(f"  next {horizon} bars: up {100.0 * frac_up / tot:.1f}% "
                  f"down {100.0 * frac_dn / tot:.1f}% (n={tot})")
        # (b) does the side with the FARTHER untested level get reached less?
        #     measure ATR-normalised travel toward each level, split by which is nearer
        same_dir = []
        for e in events:
            i = e["i"]
            if i + horizon >= N:
                continue
            up_gap = (e["up"] - e["c"]) / e["a"]
            dn_gap = (e["c"] - e["dn"]) / e["a"]
            end = bars[i + horizon]["c"]
            travel = (end - e["c"]) / e["a"]
            nearer = 1 if up_gap < dn_gap else -1
            same_dir.append(travel * nearer)
        if same_dir:
            print(f"  travel toward the nearer untested level: "
                  f"{statistics.mean(same_dir):+.3f} ATR over {horizon} bars "
                  f"(n={len(same_dir)})")
        # (c) age effect: does an OLDER untested level get reached more often?
        by_age = {}
        for e in events:
            i = e["i"]
            if i + horizon >= N:
                continue
            end = bars[i + horizon]["c"]
            for key, lv, age in (("up", e["up"], e["up_age"]), ("dn", e["dn"], e["dn_age"])):
                bucket = "old" if age >= 40 else "new"
                reached = (end >= lv) if key == "up" else (end <= lv)
                by_age.setdefault(bucket, []).append(1.0 if reached else 0.0)
        for k, v in sorted(by_age.items()):
            print(f"  level age {k:3s}: reached in {100.0 * statistics.mean(v):.1f}% "
                  f"of {len(v)} cases")


if __name__ == "__main__":
    main()
