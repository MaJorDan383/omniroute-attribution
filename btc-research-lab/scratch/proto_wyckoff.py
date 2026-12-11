"""Prototype: Wyckoff distribution breakdown family, measured before shipping.

Lead: kingshukghosh71, "Wyckoff Distribution Schematic" (TradingView OTLOriik,
queued 2026-12-04 from the script library). The mechanism the lab has never
measured: a *range* built from a climax high and its automatic reaction low,
plus a failed upthrust above that range, then the breakdown below it. Every
other family here breaks a single level; this one needs the two-boundary range
and the upthrust test before the break counts.

Arms:
  wyckoff   - lead: breakdown only after a failed upthrust above the range top
  breakdown - control: the same range, the same breakdown close, no upthrust
              required (the identical break with the only idea withheld)
"""
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LAB))

from vision_lab import data, families  # noqa: E402


def fam_wyckoff(bars, pivot=5, look=30, ar_atr=2.0, arm="wyckoff", max_bars=12,
                vol_mult=0.0, range_life=120, **_):
    N = len(bars)
    pos = [0] * N
    if N < look + pivot + 2:
        return pos
    atr = families.alpha._atr(bars, 14)
    # trailing volume average, causal (window ends on i-1)
    vavg = [0.0] * N
    run_v = 0.0
    for i in range(N):
        w = min(i, 20)
        vavg[i] = (run_v / w) if w else 0.0
        run_v += bars[i]["v"]
        if i >= 20:
            run_v -= bars[i - 20]["v"]

    stage = 0            # 0 idle, 1 climax found, 2 range defined
    bc_hi = 0.0
    bc_bar = -1
    ar_lo = 0.0
    utad = False
    side, held, entry_level = 0, 0, 0.0
    last_hi = last_lo = None
    swings = []          # confirmed swing highs/lows in order (type, price, bar)

    for i in range(N):
        j = i - pivot
        if j >= pivot:
            left, right = bars[j - pivot:j], bars[j + 1:j + pivot + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) \
                        and bars[j]["h"] >= max(x["h"] for x in right):
                    last_hi = bars[j]["h"]
                    swings.append(("H", bars[j]["h"], j))
                if bars[j]["l"] < min(x["l"] for x in left) \
                        and bars[j]["l"] <= min(x["l"] for x in right):
                    last_lo = bars[j]["l"]
                    swings.append(("L", bars[j]["l"], j))
        b = bars[i]
        c = b["c"]
        a = atr[i] if atr[i] > 0 else None

        # --- manage an open short -------------------------------------------
        if side != 0:
            held += 1
            reclaim = c > entry_level
            if reclaim or held >= int(max_bars):
                side = 0
                stage = 0
            pos[i] = side
            continue

        if a is None:
            pos[i] = 0
            continue

        # --- stage 1: a climax high, then its automatic reaction -----------
        if stage == 0:
            # a confirmed swing high that is the highest high of the look bars
            # before it (bar j, confirmed pivot bars later)
            if last_hi is not None and j >= look and \
                    bars[j]["h"] >= max(x["h"] for x in bars[j - look:j]):
                climactic = True
                if vol_mult > 0 and vavg[j] > 0:
                    climactic = b["v"] >= vol_mult * vavg[j] or \
                                (bars[j]["h"] - bars[j]["l"]) >= 1.5 * a
                if climactic:
                    stage, bc_hi, bc_bar, utad = 1, bars[j]["h"], j, False
            pos[i] = 0
            continue

        if stage == 1:
            # range invalidated upward, or the climax went stale
            if c > bc_hi + 0.5 * a or (i - bc_bar) > int(range_life):
                stage = 0
                pos[i] = 0
                continue
            # a confirmed swing low far enough below the climax defines the range
            if last_lo is not None and last_lo <= bc_hi - ar_atr * a and j > bc_bar:
                stage, ar_lo, utad = 2, last_lo, False
            pos[i] = 0
            continue

        # --- stage 2: the range exists; wait for the upthrust, take the break
        if c > bc_hi:                       # range resolved upward: stand down
            stage = 0
            pos[i] = 0
            continue
        if b["h"] > bc_hi and c < bc_hi:    # failed poke above the range top
            utad = True
        if (i - bc_bar) > int(range_life):
            stage = 0
            pos[i] = 0
            continue
        ready = arm != "wyckoff" or utad
        if ready and c < ar_lo:
            side, held, entry_level = -1, 0, ar_lo
            pos[i] = side
            continue
        pos[i] = 0
    return pos


def measure(bars, tf, **kw):
    stop = kw.pop("stop_atr", 3.0)
    # temporary registration so families.run can execute it like any family
    families.FAMILIES["_wyckoff_proto"] = (fam_wyckoff, {"pivot": 5, "look": 30,
                                                         "ar_atr": 2.0,
                                                         "arm": "wyckoff",
                                                         "max_bars": 12})
    try:
        res = families.run(bars, "_wyckoff_proto", params=kw, stop_atr=stop)
    finally:
        families.FAMILIES.pop("_wyckoff_proto", None)
    return res


def main():
    tfs = sys.argv[1].split(",") if len(sys.argv) > 1 else ["15", "30", "60", "120", "240"]
    for tf in tfs:
        interval = {"15": "15m", "30": "30m", "60": "1h", "120": "2h", "240": "4h"}[tf]
        path = data.fetch("BTCUSDT", interval, days=2000)
        bars = data.load_csv(path)
        for arm in ("wyckoff", "breakdown"):
            for stop in (3.0, 5.0):
                r = measure(bars, tf, arm=arm, stop_atr=stop)
                s = r.get("scalp", {}).get("metrics", {})
                print("%-4s %-9s stop=%s trades=%4d win=%5.1f%% avg_r=%+.3f "
                      "net=%+.1f%% folds=%d/%d tpd=%.2f hold=%.0fm net/trade=$%+.3f"
                      % (tf, arm, stop, r.get("trades", 0), r.get("win_rate", 0),
                         r.get("avg_r", 0), r.get("net_pct", 0),
                         r.get("folds_positive", 0), r.get("folds_total", 0),
                         s.get("trades_per_day", 0), s.get("median_hold_minutes", 0),
                         s.get("net_per_trade_usd", 0)))
                sys.stdout.flush()


if __name__ == "__main__":
    main()
