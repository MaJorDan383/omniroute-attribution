"""Probe the StatMap tradeable core causally, before building a family.

Lead (lucymatos, OHLC StatMap): each candle's 'manipulation' distance is how far
price ran AGAINST its eventual direction from the open, and 'distribution' is how
far it then ran WITH it. The author's routine: treat a move to the manipulation
level as noise, use the median distribution level as the target.

The causal form of that (the eventual direction is unknowable at the time) is:

  price makes a DEEP excursion against the epoch open (>= the p90 manipulation
  distance, measured in ATR), then closes back on the far side of that open.

Question 1: after that, does price run on, and how far, in ATR?
Question 2: is the deep shake-out doing the work, or does a plain open reclaim
            (no deep excursion) do just as well? That is the control arm.

Everything is gross, in ATR multiples, before any cost, so the answer can be
compared with the toll directly.
"""
import statistics as st
import sys

sys.path.insert(0, r"C:/Users/MaJor/AppData/Local/hermes/plugins/btc-research-lab")
from vision_lab import alpha, research


def q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def probe(tf="15", epoch_bars=16, days=2000, horizon=8, shake=0.9):
    bars, _ = research._bars(tf, days)
    atr = alpha._atr(bars, 14)
    N = len(bars)
    # epoch opens: every `epoch_bars` bars (16 x 15m = 4 hours)
    opens = {}
    for i in range(N):
        if i % epoch_bars == 0:
            opens[i] = bars[i]["o"]

    def fwd(i, d):
        """Mean gross move in ATR over `horizon` bars in direction d."""
        if i + horizon >= N:
            return None
        return d * (bars[i + horizon]["c"] - bars[i]["c"]) / atr[i]

    deep, plain = [], []
    for e, o in opens.items():
        end = min(e + epoch_bars, N)
        hi = lo = o
        deep_taken = False
        for i in range(e, end):
            a = atr[i]
            if a <= 0:
                continue
            hi, lo = max(hi, bars[i]["h"]), min(lo, bars[i]["l"])
            up_so_far = (hi - o) >= (o - lo)
            # distance run against the CURRENT lean of the epoch
            against = (o - lo) if up_so_far else (hi - o)
            c = bars[i]["c"]
            # long arm: deep excursion BELOW the open, then close back above it
            if (o - lo) >= shake * a and c > o and not deep_taken:
                f = fwd(i, +1)
                if f is not None:
                    deep.append(f)
                    deep_taken = True
            elif (hi - o) >= shake * a and c < o and not deep_taken:
                f = fwd(i, -1)
                if f is not None:
                    deep.append(f)
                    deep_taken = True
            # control: reclaim the open with only a shallow excursion
            elif c > o and (o - lo) < 0.25 * a and (hi - o) < 0.25 * a:
                f = fwd(i, +1)
                if f is not None:
                    plain.append(f)

    print(f"--- BTC {tf}  epoch={epoch_bars} bars  horizon={horizon} bars  "
          f"deep-shakeout bar={shake}xATR")
    for name, xs in (("deep shakeout + reclaim", deep), ("plain open reclaim", plain)):
        if not xs:
            print(f"  {name}: no events")
            continue
        mu = st.mean(xs)
        sd = st.pstdev(xs) if len(xs) > 1 else 0
        se = sd / (len(xs) ** 0.5)
        print("  %-24s n=%-6d mean %+0.4f ATR (se %.4f, t=%.2f)  "
              "med %+0.4f  win%% %.1f"
              % (name, len(xs), mu, se, (mu / se if se else 0), q(xs, .5),
                 100 * sum(1 for x in xs if x > 0) / len(xs)))


if __name__ == "__main__":
    for epoch in (16, 96):     # 4 hours and 1 day on 15m
        probe("15", epoch_bars=epoch)
