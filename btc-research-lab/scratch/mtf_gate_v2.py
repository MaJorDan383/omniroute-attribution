"""Prototype: HTF structure as a direction gate on the supertrend signal.

Measurement probe only - not a plugin edit. Mirrors what a fam_mtf gate would do,
charged on the same venue arm as the recorded supertrend cell (maker entry).
"""
import sys, json
sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import families, research

FRAME_MS = {"15": 900_000, "30": 1_800_000, "60": 3_600_000, "120": 7_200_000,
            "240": 14_400_000, "D": 86_400_000}


def htf_bars(bars, src_tf, dst_tf):
    src, dst = FRAME_MS[src_tf], FRAME_MS[dst_tf]
    out, cur = [], None
    for b in bars:
        bucket = (int(b["t"]) // dst) * dst
        if cur is None or cur["t"] != bucket:
            if cur is not None:
                cur["close_t"] = cur["t"] + dst
                out.append(cur)
            cur = {"t": bucket, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
        else:
            cur["h"] = max(cur["h"], b["h"]); cur["l"] = min(cur["l"], b["l"]); cur["c"] = b["c"]
    if cur is not None:
        cur["close_t"] = cur["t"] + dst
        out.append(cur)
    return out


def htf_state(htf, pivot=5):
    n = len(htf)
    out = [0] * n
    last_hi = last_lo = None
    for j in range(n):
        k = j - pivot
        if k >= pivot and k + pivot < n:
            left, right = htf[k - pivot:k], htf[k + 1:k + pivot + 1]
            if htf[k]["h"] > max(x["h"] for x in left) and htf[k]["h"] >= max(x["h"] for x in right):
                last_hi = htf[k]["h"]
            if htf[k]["l"] < min(x["l"] for x in left) and htf[k]["l"] <= min(x["l"] for x in right):
                last_lo = htf[k]["l"]
        c = htf[j]["c"]
        prev = out[j - 1] if j else 0
        if prev == 1:
            out[j] = 0 if (last_lo is not None and c < last_lo) else 1
        elif prev == -1:
            out[j] = 0 if (last_hi is not None and c > last_hi) else -1
        else:
            if last_hi is not None and c > last_hi:
                out[j] = 1
            elif last_lo is not None and c < last_lo:
                out[j] = -1
            else:
                out[j] = 0
    return out


def mask_for(bars, htf, state):
    out, j = [], -1
    for b in bars:
        t = int(b["t"])
        while j + 1 < len(htf) and htf[j + 1]["close_t"] <= t:
            j += 1
        out.append(state[j] if j >= 0 else 0)
    return out


def gate(signal, mask, arm):
    """arm: off | aligned | counter | neutral"""
    pos = [0] * len(signal)
    side = 0
    for i, d in enumerate(signal):
        if d == 0:
            side = 0
            pos[i] = 0
            continue
        if d != side:
            ok = {"off": True,
                  "aligned": (d == mask[i] and mask[i] != 0),
                  "counter": (d == -mask[i]),
                  "neutral": (mask[i] == 0)}[arm]
            side = d if ok else 0
        pos[i] = side
    return pos


def folds_of(stats, folds):
    """Per-fold trade count, net dollars per trade, net dollars total."""
    tl = stats.get("trade_list") or []
    out = []
    for a, b in folds:
        seg = [t for t in tl if a <= t["entry_i"] < b]
        net = sum(t["pnl"] - t.get("fee", 0.0) - t.get("funding", 0.0) for t in seg)
        out.append((len(seg), net / len(seg) if seg else 0.0, net))
    return out


def run_variant(bars, arm, mult, stop, htf_tf="240", pivot=5, src="15",
                entry_fill="maker", exit_fill="taker"):
    sig = families.fam_supertrend(bars, mult=mult, n=10, arm="supertrend", max_bars=0)
    if arm == "off":
        pos = sig
    else:
        h = htf_bars(bars, src, htf_tf)
        st = htf_state(h, pivot)
        pos = gate(sig, mask_for(bars, h, st), arm)
    shadow = families.FAMILIES["supertrend"]
    families.FAMILIES["_probe"] = (lambda _b, **_kw: pos, shadow[1])
    try:
        return families.run(bars, "_probe", params={}, stop_atr=stop,
                            entry_fill=entry_fill, exit_fill=exit_fill)
    finally:
        del families.FAMILIES["_probe"]


def show(name, s, folds):
    m = (s.get("scalp") or {}).get("metrics") or {}
    fo = folds_of(s, folds)
    pos = sum(1 for n, _, net in fo if net > 0)
    per = " ".join("$%+.2f" % p for _, p, _ in fo)
    print(f"{name:8s} n={s.get('trades'):5d} win={s.get('win_rate'):5.1f}% "
          f"avgR={s.get('avg_r'):+.3f} net%={s.get('net_pct'):+7.1f} "
          f"$pt={m.get('net_per_trade_usd'):+.3f} tpd={m.get('trades_per_day'):.3f} "
          f"stretches={pos}/{len(fo)} per-trade: {per}")


if __name__ == "__main__":
    bars, folds = research._bars("15", research.TIMEFRAMES["15"])
    print("bars", len(bars), "folds", folds)
    for htf_tf in ("240", "D"):
        for mult, stop in ((6.0, 5.0), (4.0, 5.0)):
            print(f"=== htf={htf_tf} mult={mult} stop={stop}x (maker entry)")
            for arm in ("off", "aligned", "counter", "neutral"):
                s = run_variant(bars, arm, mult, stop, htf_tf=htf_tf, src="15")
                show(arm, s, folds)
