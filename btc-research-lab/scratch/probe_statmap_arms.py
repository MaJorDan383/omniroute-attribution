"""Decisive probe: does a deep counter-excursion from an epoch open predict the
next move, in the target/stop form a family would actually book?

Three arms on the same tape, same epoch boundaries, same 1-ATR target and stop:
  * 'deep'   - enter only when the excursion against the open reached `shake`
               ATR and the bar closed back on the far side (the lead's
               "manipulation then distribution" claim);
  * 'shallow'- the identical reclaim, restricted to excursions BELOW `shallow`
               ATR, i.e. no shake-out at all (the null);
  * 'any'    - every close back through the open, with the excursion size
               recorded so the two halves can be compared directly.

Reported as the fraction that reach the target first, and the mean R under
1-ATR-each symmetry, gross.
"""
import statistics as st
import sys

sys.path.insert(0, r"C:/Users/MaJor/AppData/Local/hermes/plugins/btc-research-lab")
from vision_lab import alpha, research


def walk(bars, atr, i, d, target, stop, max_bars):
    """1 if the target is hit first, 0 for the stop, None for a time exit."""
    t_px = bars[i]["c"] + d * target
    s_px = bars[i]["c"] - d * stop
    for j in range(i + 1, min(i + 1 + max_bars, len(bars))):
        hit_t = bars[j]["h"] >= t_px if d > 0 else bars[j]["l"] <= t_px
        hit_s = bars[j]["l"] <= s_px if d > 0 else bars[j]["h"] >= s_px
        if hit_s:                       # pessimistic: stop wins a doubly-touched bar
            return 0.0, -1.0
        if hit_t:
            return 1.0, target / stop
    return None, (d * (bars[min(i + max_bars, len(bars) - 1)]["c"] - bars[i]["c"])
                  / stop)


def probe(tf="15", epoch_bars=16, max_bars=16, days=2000, shake=1.0, shallow=0.3):
    bars, _ = research._bars(tf, days)
    atr = alpha._atr(bars, 14)
    N = len(bars)
    arms = {"deep": [], "shallow": [], "any": []}
    for e in range(0, N, epoch_bars):
        o = bars[e]["o"]
        hi = lo = o
        done = False
        for i in range(e, min(e + epoch_bars, N)):
            a = atr[i]
            if a <= 0:
                continue
            hi, lo = max(hi, bars[i]["h"]), min(lo, bars[i]["l"])
            c = bars[i]["c"]
            dn, up = (o - lo) / a, (hi - o) / a
            d = 0
            if c > o and dn > 0:
                d = 1
            elif c < o and up > 0:
                d = -1
            if not d:
                continue
            exc = dn if d > 0 else up
            won, r = walk(bars, atr, i, d, a, a, max_bars)
            if won is None:
                continue
            arms["any"].append((exc, r))
            if exc >= shake:
                arms["deep"].append((exc, r))
            elif exc < shallow:
                arms["shallow"].append((exc, r))
            if exc >= shake:
                done = True
            if done:
                break

    print(f"--- BTC {tf}  epoch={epoch_bars} bars  max_hold={max_bars}  "
          f"target=stop=1 ATR  shake>= {shake}")
    for name, xs in arms.items():
        if len(xs) < 20:
            print(f"  {name:8s}: n={len(xs)} too few")
            continue
        rs = [r for _, r in xs]
        mu = st.mean(rs)
        se = st.pstdev(rs) / (len(rs) ** 0.5)
        print("  %-8s n=%-6d mean R %+0.4f (se %.4f, t=%+.2f)  win%% %.1f  "
              "median excursion %.2f ATR"
              % (name, len(rs), mu, se, mu / se if se else 0,
                 100 * sum(1 for r in rs if r > 0) / len(rs),
                 st.median([e for e, _ in xs])))


if __name__ == "__main__":
    for tf, ep in (("15", 16), ("15", 96), ("30", 8), ("60", 4)):
        probe(tf, epoch_bars=ep)
