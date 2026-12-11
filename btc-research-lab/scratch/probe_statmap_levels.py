"""The lead's own routine, priced: enter at the epoch open, take the median
'distribution' distance as the target, the median 'manipulation' distance as the
stop, abandon at the epoch's end.

This is the form the script actually recommends ("use the median distribution
line as a first target"). It is also the only version whose arithmetic could
work: the two levels are asymmetric by about 3:1, so a coin-flip entry would be
profitable gross. The stop and target are taken from the *trailing* distribution
of the same symbol, never from the epoch being traded.
"""
import statistics as st
import sys

sys.path.insert(0, r"C:/Users/MaJor/AppData/Local/hermes/plugins/btc-research-lab")
from vision_lab import alpha, research


def q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def probe(tf="15", epoch_bars=16, days=2000, look=500):
    bars, _ = research._bars(tf, days)
    atr = alpha._atr(bars, 14)
    N = len(bars)
    # Trailing reference levels, in percent of price, from the last `look` epochs.
    hist_m, hist_d = [], []
    epochs = list(range(0, N, epoch_bars))
    rs, wins, hits = [], 0, 0
    for k, e in enumerate(epochs):
        o = bars[e]["o"]
        if k >= 20 and len(hist_m) >= 20:
            tgt = q(hist_d, .5) / 100.0 * o
            stp = q(hist_m, .5) / 100.0 * o
            d = 1 if k % 2 == 0 else 1     # always long: the open is a fair coin
            end = min(e + epoch_bars, N)
            t_px, s_px = o + d * tgt, o - d * stp
            out = None
            for j in range(e + 1, end):
                if bars[j]["l"] <= s_px:
                    out = -1.0
                    break
                if bars[j]["h"] >= t_px:
                    out = tgt / stp
                    break
            if out is None:
                out = d * (bars[end - 1]["c"] - o) / stp
            rs.append(out)
            hits += 1 if out > 0 else 0
        # record this epoch's own geometry into the trailing history (causal:
        # appended only after the epoch has finished)
        hi = max(b["h"] for b in bars[e:min(e + epoch_bars, N)])
        lo = min(b["l"] for b in bars[e:min(e + epoch_bars, N)])
        c = bars[min(e + epoch_bars, N) - 1]["c"]
        up = c >= o
        m = ((o - lo) if up else (hi - o)) / o * 100.0
        dd = ((hi - o) if up else (o - lo)) / o * 100.0
        hist_m.append(m)
        hist_d.append(dd)
        if len(hist_m) > look:
            hist_m.pop(0)
            hist_d.pop(0)

    if len(rs) < 20:
        print(f"--- BTC {tf}: n={len(rs)} too few")
        return
    mu = st.mean(rs)
    se = st.pstdev(rs) / (len(rs) ** 0.5)
    print("--- BTC %s  epoch=%d bars  n=%d  mean %+0.4f R (se %.4f, t=%+.2f)  "
          "win%% %.1f  target/stop %.2f"
          % (tf, epoch_bars, len(rs), mu, se, mu / se if se else 0,
             100 * hits / len(rs), st.mean([x for x in rs if x > 0]) if hits else 0)) 
    print("    (gross R; a long-only book at 1 ATR of risk loses 0.10%%/0.20%% of "
          "price per round trip to the toll)")


if __name__ == "__main__":
    for tf, ep in (("15", 16), ("15", 96), ("30", 8), ("60", 4)):
        probe(tf, epoch_bars=ep)
