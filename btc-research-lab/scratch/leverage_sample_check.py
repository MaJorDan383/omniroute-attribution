"""Is the 10x/5xATR drawdown genuinely lower, or is it a smaller sample?

The table showed 1x/5xATR at 141 trades and 36.3% drawdown, and 10x/5xATR at 134 trades
and 31.4%. Crediting leverage for the difference would be wrong if the 7 missing trades
are simply the ones that lost - a cell that trades less can always look calmer.

So: identify the trades each cell took, check whether 10x's set is a subset of 1x's, and if
so report what those 7 dropped trades actually did.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

RULE, TF = "ha_trend", "120"
bars, _ = research._bars(TF, 1500)


def cell(lev, stop):
    margin_pct = 100.0 / lev            # notional held at 1x the account
    s = families.run(bars, RULE, params={"n": 3}, stop_atr=stop,
                     size_mode="margin", margin_pct=margin_pct, max_leverage=lev)
    m = ((s.get("scalp") or {}).get("metrics")) or {}
    trades = s.get("trade_list") or []
    # a trade is identified by where it entered; the fee/R differs, the entry does not
    keys = [(t.get("entry_bar"), t.get("dir")) for t in trades]
    return {
        "n": m.get("trades") or 0, "dd": s.get("max_dd_pct"),
        "total": (m.get("net_usd") or 0) / 10.0,
        "per": m.get("net_per_trade_usd") or 0,
        "trades": trades, "keys": keys,
        "refused_wide": s.get("too_wide") or 0,
        "unfilled": s.get("unfilled") or 0,
        "dust": s.get("skipped_small") or 0,
    }


a = cell(1, 5.0)
b = cell(10, 5.0)

print("1x  /5xATR : %3d trades  %.1f%% maxDD  %+.1f%% total  %+.3f/trade"
      % (a["n"], a["dd"] or 0, a["total"], a["per"]))
print("10x /5xATR : %3d trades  %.1f%% maxDD  %+.1f%% total  %+.3f/trade"
      % (b["n"], b["dd"] or 0, b["total"], b["per"]))
print()
print("refusals  1x: too_wide %d unfilled %d dust %d" %
      (a["refused_wide"], a["unfilled"], a["dust"]))
print("refusals 10x: too_wide %d unfilled %d dust %d" %
      (b["refused_wide"], b["unfilled"], b["dust"]))
print()

ka, kb = set(a["keys"]), set(b["keys"])
only_a = ka - kb
only_b = kb - ka
print("trades only 1x took : %d" % len(only_a))
print("trades only 10x took: %d" % len(only_b))

# what did the missing trades earn in the 1x run?
if only_a:
    by_key = {(t.get("entry_bar"), t.get("dir")): t for t in a["trades"]}
    lost = [by_key[k] for k in only_a if k in by_key]
    vals = [t.get("net_usd") or 0 for t in lost]
    print()
    print("the trades 10x did NOT take, in the 1x run:")
    print("  count %d  sum %+.2f  worst %+.2f  best %+.2f"
          % (len(vals), sum(vals), min(vals), max(vals)))
    print("  -> if this sum is positive, 10x's calmer drawdown is a smaller sample,")
    print("     not a better risk profile")
