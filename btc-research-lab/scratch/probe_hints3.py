"""Count what the old pick rule offered vs the fixed one, by category.

Categories are decided by path alone (not by the new filter), so this is not
circular: a file under alembic/versions is a migration, under tests/ is a test,
under scripts/ is a release/CI script.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from vision_lab import sources

OLD = sources.re.compile(
    r"(strategy|signal|entry|backtest|scalp|breakout|mean.?revers|momentum|ema|rsi|vwap)",
    sources.re.IGNORECASE)

REPOS = [("sanmaxdev/twingrid-binance", "master"),
         ("pineforge-4pass/pineforge-engine", "main"),
         ("byttrade/free-crypto-trading-bot", "main"),
         ("tfrmma/gamma-scalper", "main"),
         ("jesse-ai/jesse", "master"),
         ("freqtrade/freqtrade-strategies", "main")]


def kind(p: str) -> str:
    s = "/" + p.lower()
    if "/alembic/versions/" in s or "/migrations/" in s:
        return "migration"
    if "/tests/" in s or "/test/" in s or os.path.basename(p).startswith("test_"):
        return "test"
    if "/scripts/" in s or "/benchmarks/" in s:
        return "build-script"
    return "rule-or-lib"


from collections import Counter
old_c, new_c = Counter(), Counter()
for full, br in REPOS:
    paths = sources.repo_tree(full, br)
    old = [p for p in paths if OLD.search(p)]
    new = [p for p in paths if sources.looks_like_strategy(p)]
    old_c.update(kind(p) for p in old)
    new_c.update(kind(p) for p in new)

print("old picks:", dict(old_c), "total", sum(old_c.values()))
print("new picks:", dict(new_c), "total", sum(new_c.values()))
junk_old = old_c["migration"] + old_c["test"] + old_c["build-script"]
junk_new = new_c["migration"] + new_c["test"] + new_c["build-script"]
print("non-rule files offered: old %d (%.0f%%) -> new %d" %
      (junk_old, 100.0 * junk_old / max(1, sum(old_c.values())), junk_new))
