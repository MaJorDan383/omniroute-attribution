"""Prototype: LuxAlgo 'CHoCH + wick sweep -> break to continuation' (video aPsGPQfOclo).

Read from the two queued subtitle leads:
  1. "we want to get alerted when there's a wick sweep"
  2. "when a change of character occurs and a wick-based sweep happens, a signal
     should occur when that actual break occurs to the continuation"

So: a trend flip (close through the opposite confirmed swing), then a wick that
pokes beyond a level and closes back inside (liquidity taken and refused), then an
entry on the close beyond the sweep candle -- continuation, not the sweep itself.

Every arm is measured so the lead's two halves are attributable:
  both   = CHoCH, then sweep, then the break (the lead)
  choch  = the CHoCH break alone, no sweep required
  sweep  = a sweep break alone, no CHoCH required
  break  = the plain confirmed-swing break (the geometry everything sits on)
"""
import sys, time
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import research, families


def choch_sweep(bars, n=5, window=12, gate="both", max_bars=12):
    N = len(bars)
    pos = [0] * N
    last_hi = last_lo = None
    prev_hi = prev_lo = None
    trend = 0
    armed_up = armed_dn = False
    choch_dir, choch_bar, choch_level = 0, -10**9, 0.0
    sweep_dir, sweep_bar, sweep_lvl = 0, -10**9, 0.0
    side, held = 0, 0
    for i in range(N):
        j = i - n
        if j >= n:
            left, right = bars[j - n:j], bars[j + 1:j + n + 1]
            if right:
                if bars[j]["h"] > max(x["h"] for x in left) and bars[j]["h"] >= max(x["h"] for x in right):
                    prev_hi, last_hi = last_hi, bars[j]["h"]
                if bars[j]["l"] < min(x["l"] for x in left) and bars[j]["l"] <= min(x["l"] for x in right):
                    prev_lo, last_lo = last_lo, bars[j]["l"]
        b = bars[i]
        c = b["c"]
        prev = bars[i - 1]["c"] if i else c
        if last_hi is not None and prev <= last_hi:
            armed_up = True
        if last_lo is not None and prev >= last_lo:
            armed_dn = True

        broke_up = last_hi is not None and armed_up and c > last_hi
        broke_dn = last_lo is not None and armed_dn and c < last_lo
        if broke_up:
            if trend < 0:
                choch_dir, choch_bar, choch_level = 1, i, last_hi
            trend = 1
            armed_up = False
        elif broke_dn:
            if trend > 0:
                choch_dir, choch_bar, choch_level = -1, i, last_lo
            trend = -1
            armed_dn = False

        # wick sweep: pokes beyond a confirmed swing, closes back inside
        if last_hi is not None and b["h"] > last_hi and c < last_hi:
            sweep_dir, sweep_bar, sweep_lvl = -1, i, b["l"]
        elif last_lo is not None and b["l"] < last_lo and c > last_lo:
            sweep_dir, sweep_bar, sweep_lvl = 1, i, b["h"]

        if side == 0:
            take = 0
            if gate == "break":
                take = 1 if broke_up else (-1 if broke_dn else 0)
            elif gate == "choch":
                take = 1 if (broke_up and trend >= 0 and choch_dir == 1 and choch_bar == i) else 0
                if not take and broke_dn and choch_dir == -1 and choch_bar == i:
                    take = -1
            elif gate == "sweep":
                if sweep_dir == 1 and i > sweep_bar and c > sweep_lvl:
                    take = 1
                elif sweep_dir == -1 and i > sweep_bar and c < sweep_lvl:
                    take = -1
            else:  # both
                if (choch_dir == 1 and i - choch_bar <= window and sweep_dir == 1
                        and i > sweep_bar and c > sweep_lvl):
                    take = 1
                elif (choch_dir == -1 and i - choch_bar <= window and sweep_dir == -1
                      and i > sweep_bar and c < sweep_lvl):
                    take = -1
            if take:
                side, held = take, 0
            pos[i] = side
            continue
        held += 1
        flip = (last_lo is not None and c < last_lo) if side > 0 else (last_hi is not None and c > last_hi)
        if flip or held >= int(max_bars):
            side = 0
        pos[i] = side
    return pos


def measure(tf, gate, n=5, window=12, max_bars=12, stop=3.0):
    bars, _ = research._bars(tf, research.TIMEFRAMES[tf])
    p = choch_sweep(bars, n=n, window=window, gate=gate, max_bars=max_bars)
    trades = families._trades(bars, p, stop_atr=stop) if hasattr(families, "_trades") else None
    return bars, p


if __name__ == "__main__":
    for tf in ("15", "5"):
        bars, _ = research._bars(tf, research.TIMEFRAMES[tf])
        print(tf, "bars", len(bars))
        for gate in ("both", "choch", "sweep", "break"):
            t0 = time.time()
            p = choch_sweep(bars, gate=gate)
            frac = sum(1 for x in p if x) / len(p)
            print("  %-6s positions %5.1f%%  %.2fs" % (gate, 100 * frac, time.time() - t0))
