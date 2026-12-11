"""Prototype: breakout -> retest -> rejection entry ("trade the retest, not the break").

Lead: PineTrades "find accurate buy sell setups" (queued idea
yt_pinetrades_find_accurate_buy_sell_setups_1): after the retest, wait for a
candle that closes back beyond the previous candle's extreme.

Measured here (not yet in families.py) so the design is chosen from numbers.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vision_lab import families, research


def fam_retest(bars, n=20, retest_bars=6, max_bars=24, **_):
    """Break an N-bar channel, then enter on the pullback that fails.

    Bar i-1 closes beyond the channel built from bars[i-n-1:i-1] (the window
    ends on the bar before the break, so the break bar cannot be inside its own
    channel). Then within `retest_bars` bars price must come back to the channel
    edge and be rejected: a candle whose low touches the level (long) and which
    closes back above the previous candle's high. That is the PineTrades trigger.

    Deliberately distinct from `range_fade`, which takes the *same* poke as a
    fade because the poke closed back inside; here the break has held and this
    is the retest entry.
    """
    N = len(bars)
    pos = [0] * N
    side, held, armed, armed_level, armed_dir, left = 0, 0, False, 0.0, 0, 0
    for i in range(n + 2, N):
        b = bars[i]
        if side == 0:
            if not armed:
                win = bars[i - n - 1:i - 1]
                up = max(x["h"] for x in win)
                lo = min(x["l"] for x in win)
                p = bars[i - 1]
                if p["c"] > up:
                    armed, armed_level, armed_dir, left = True, up, 1, retest_bars
                elif p["c"] < lo:
                    armed, armed_level, armed_dir, left = True, lo, -1, retest_bars
            else:
                left -= 1
                prev = bars[i - 1]
                if armed_dir > 0:
                    touched = b["l"] <= armed_level
                    reject = b["c"] > prev["h"] and b["c"] > armed_level
                else:
                    touched = b["h"] >= armed_level
                    reject = b["c"] < prev["l"] and b["c"] < armed_level
                if touched and reject:
                    side, held, armed = armed_dir, 0, False
                elif left <= 0:
                    armed = False
            pos[i] = side
            continue
        held += 1
        if held >= max_bars:
            side = 0
        pos[i] = side
    return pos


def main():
    families.FAMILIES["_retest"] = (fam_retest, {"n": 20, "retest_bars": 6, "max_bars": 24})
    try:
        for tf, days in (("5", 300), ("15", 400)):
            bars, _folds = research._bars(tf, days)
            span = (bars[-1]["t"] - bars[0]["t"]) / 86_400_000 if len(bars) > 1 else 0
            print(f"\n=== {tf}m  {len(bars)} bars  {span:.0f}d ===")
            for n in (10, 20, 40):
                for rb in (3, 6, 12):
                    for mb in (12, 24, 48):
                        s = families.run(bars, "_retest",
                                         params={"n": n, "retest_bars": rb, "max_bars": mb},
                                         stop_atr=3.0, funding="off")
                        tpd = s["trades"] / span if span else 0
                        print(f"  n={n:>2} rb={rb:<2} mb={mb:<2} trades={s['trades']:>5} "
                              f"tpd={tpd:5.2f} avgR={s['avg_r']:+.4f} "
                              f"win={s.get('win_rate')} net={s.get('net_pct')}")
    finally:
        families.FAMILIES.pop("_retest", None)


if __name__ == "__main__":
    main()
