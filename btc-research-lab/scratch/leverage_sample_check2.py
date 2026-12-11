"""Why 10x/5xATR takes 134 trades where 1x takes 141, and what the 7 cost.

The first attempt keyed trades on `entry_bar`, which does not exist - the field is
`entry_i` - so every key collapsed to (None, dir) and both sets looked identical while
the counts disagreed. A silent collision, not an answer.

This keys on the real field and reports what the trades only the 1x run took actually
earned. If they sum positive, then 10x's lower drawdown is a smaller sample rather than a
better risk profile, and crediting leverage for it would be wrong.
"""
import sys

sys.path.insert(0, ".")

from vision_lab import families, research

bars, _ = research._bars("120", 1500)


def cell(lev, stop=5.0):
    s = families.run(bars, "ha_trend", params={"n": 3}, stop_atr=stop,
                     size_mode="margin", margin_pct=100.0 / lev, max_leverage=lev)
    m = ((s.get("scalp") or {}).get("metrics")) or {}
    trades = s.get("trade_list") or []
    return {
        "n": m.get("trades") or 0, "dd": s.get("max_dd_pct") or 0,
        "total": (m.get("net_usd") or 0) / 10.0,
        "per": m.get("net_per_trade_usd") or 0,
        "win": s.get("win_rate") or 0,
        "trades": trades,
        # entry_i + dir is the identity of a trade; entry PnL differs by size only
        "by_key": {(t["entry_i"], t["dir"]): t for t in trades},
    }


a = cell(1.0)
b = cell(10.0)

print("%-6s %3s %8s %10s %10s %8s %14s" % (
    "lev", "n", "win%", "total", "$/trade", "maxDD", "avg notional"))
for name, c in (("1x", a), ("10x", b)):
    notionals = [t.get("notional") or 0 for t in c["trades"]] or [0]
    print("%-6s %3d %7.1f%% %+9.1f%% %+10.3f %7.1f%% %14.1f"
          % (name, c["n"], c["win"], c["total"], c["per"], c["dd"],
             sum(notionals) / len(notionals)))

only_1x = set(a["by_key"]) - set(b["by_key"])
only_10x = set(b["by_key"]) - set(a["by_key"])
print()
print("only 1x took:  %d   only 10x took: %d   shared: %d"
      % (len(only_1x), len(only_10x), len(set(a["by_key"]) & set(b["by_key"]))))

if only_1x:
    vals = [a["by_key"][k]["pnl"] for k in only_1x]
    print()
    print("what the %d trades 10x did not take earned at 1x:" % len(vals))
    print("  sum   %+9.2f" % sum(vals))
    print("  mean  %+9.2f" % (sum(vals) / len(vals)))
    print("  worst %+9.2f   best %+9.2f" % (min(vals), max(vals)))
    print()
    if sum(vals) > 0:
        print("  -> those trades MADE money, so 10x did not dodge losers: its lower")
        print("     drawdown comes with a smaller sample, and the extra profit is")
        print("     partly the trades it never saw. Crediting leverage is wrong.")
    else:
        print("  -> those trades LOST money, so 10x genuinely skipped losses and its")
        print("     lower drawdown with higher return is a real effect, not a sample.")
