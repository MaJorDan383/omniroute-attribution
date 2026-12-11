"""Prototype of fam_mtf_structure: HTF swing structure as a direction gate.

Answers the queued lead: does the Neutral reading (trend broken, no new trend
confirmed) mark a worse tape than an aligned one? Base signal is the lab's best
rule (supertrend ratchet state) so the gate is measured cell-for-cell against a
number we already trust, and arm="off" must reproduce it exactly.
"""
import sys
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import families, research, wf

FRAME_MS = {"1": 60_000, "5": 300_000, "15": 900_000, "30": 1_800_000,
            "60": 3_600_000, "120": 7_200_000, "240": 14_400_000,
            "D": 86_400_000, "W": 604_800_000, "M": 2_592_000_000}


def frame_of(bars):
    if len(bars) < 2:
        return None
    step = bars[1]["t"] - bars[0]["t"]
    best = min(FRAME_MS, key=lambda k: abs(FRAME_MS[k] - step))
    return best if abs(FRAME_MS[best] - step) <= step * 0.25 else None


def resample(bars, dst_ms):
    out, cur = [], None
    for b in bars:
        bucket = (int(b["t"]) // dst_ms) * dst_ms
        if cur is None or cur["t"] != bucket:
            if cur is not None:
                cur["close_t"] = cur["t"] + dst_ms
                out.append(cur)
            cur = {"t": bucket, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
        else:
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
    if cur is not None:
        cur["close_t"] = cur["t"] + dst_ms
        out.append(cur)
    return out


def structure_state(htf, pivot=5, three=True):
    n = len(htf)
    out = [0] * n
    last_hi = last_lo = None
    for j in range(n):
        k = j - pivot
        if k >= pivot and k + pivot < n:
            left, right = htf[k - pivot:k], htf[k + 1:k + pivot + 1]
            if htf[k]["h"] > max(x["h"] for x in left) and \
                    htf[k]["h"] >= max(x["h"] for x in right):
                last_hi = htf[k]["h"]
            if htf[k]["l"] < min(x["l"] for x in left) and \
                    htf[k]["l"] <= min(x["l"] for x in right):
                last_lo = htf[k]["l"]
        c = htf[j]["c"]
        prev = out[j - 1] if j else 0
        broke = ((prev == 1 and last_lo is not None and c < last_lo) or
                 (prev == -1 and last_hi is not None and c > last_hi))
        if prev == 1:
            out[j] = (0 if three else -1) if broke else 1
        elif prev == -1:
            out[j] = (0 if three else 1) if broke else -1
        else:
            if last_hi is not None and c > last_hi:
                out[j] = 1
            elif last_lo is not None and c < last_lo:
                out[j] = -1
            else:
                out[j] = 0
    return out


def align(bars, htf, state):
    out, j = [], -1
    for b in bars:
        t = int(b["t"])
        while j + 1 < len(htf) and htf[j + 1]["close_t"] <= t:
            j += 1
        out.append(state[j] if j >= 0 else 0)
    return out


def gate(signal, mask, arm):
    pos = [0] * len(signal)
    side = 0
    for i, d in enumerate(signal):
        if d == 0:
            side = 0
            pos[i] = 0
            continue
        if d != side:
            if arm == "off":
                ok = True
            elif arm == "aligned":
                ok = mask[i] != 0 and d == mask[i]
            elif arm == "counter":
                ok = mask[i] != 0 and d == -mask[i]
            elif arm == "neutral":
                ok = mask[i] == 0
            else:
                raise ValueError(arm)
            side = d if ok else 0
        pos[i] = side
    return pos


def fam(bars, htf="240", pivot=5, arm="aligned", base_mult=6.0, base_n=10,
        three=True, **_):
    N = len(bars)
    if N < 50:
        return [0] * N
    src = frame_of(bars)
    dst = FRAME_MS[str(htf)]
    if src is None or dst <= FRAME_MS[src]:
        return [0] * N
    base = families.fam_supertrend(bars, mult=base_mult, n=base_n,
                                  arm="supertrend", max_bars=0)
    if arm == "off":
        return base
    h = resample(bars, dst)
    if len(h) < 2 * pivot + 3:
        return [0] * N
    return gate(base, align(bars, h, structure_state(h, pivot, three)), arm)


def show(name, s, folds):
    m = (s.get("scalp") or {}).get("metrics") or {}
    tl = s.get("trade_list") or []
    per = []
    for a, b in folds:
        seg = [t for t in tl if a <= t["entry_i"] < b]
        net = sum(t["pnl"] - t.get("fee", 0.0) - t.get("funding", 0.0) for t in seg)
        per.append(net / len(seg) if seg else 0.0)
    pos = sum(1 for p in per if p > 0)
    print(f"  {name:9s} n={s.get('trades'):5d} win={s.get('win_rate'):5.1f}% "
          f"avgR={s.get('avg_r'):+.3f} net%={s.get('net_pct'):+7.1f} "
          f"$pt={m.get('net_per_trade_usd'):+.3f} /week={m.get('trades_per_day', 0)*7:.2f} "
          f"stretches={pos}/{len(folds)} per-trade:" +
          " ".join("$%+.2f" % p for p in per))


if __name__ == "__main__":
    for tf in ("15", "30", "60", "120", "240"):
        bars, folds = research._bars(tf, research.TIMEFRAMES[tf])
        print(f"=== frame {tf} ({len(bars)} bars, {frame_of(bars)})")
        for htf in ("240", "D"):
            for arm in ("off", "aligned", "counter", "neutral"):
                pos = fam(bars, htf=htf, arm=arm)
                shadow = families.FAMILIES["supertrend"]
                families.FAMILIES["_p"] = (lambda _b, **_kw: pos, shadow[1])
                try:
                    s = families.run(bars, "_p", params={}, stop_atr=5.0,
                                     entry_fill="maker", exit_fill="taker")
                finally:
                    del families.FAMILIES["_p"]
                show(f"{htf}/{arm}", s, folds)
