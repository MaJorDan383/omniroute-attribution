"""Measure the discovery filename filter: what it picks now vs what it picked.

Read-only. Uses the same repos the producer read, plus two strategy repos that a
correct filter must keep.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from vision_lab import sources

OLD = sources.re.compile(
    r"(strategy|signal|entry|backtest|scalp|breakout|mean.?revers|momentum|ema|rsi|vwap)",
    sources.re.IGNORECASE)

REPOS = [
    ("sanmaxdev/twingrid-binance", "master"),
    ("pineforge-4pass/pineforge-engine", "main"),
    ("byttrade/free-crypto-trading-bot", "main"),
    ("tfrmma/gamma-scalper", "main"),
    ("jesse-ai/jesse", "master"),
    ("freqtrade/freqtrade-strategies", "main"),
]

total_old = total_new = junk_old = junk_new = 0
for full, branch in REPOS:
    paths = sources.repo_tree(full, branch)
    if not paths:
        print("%-42s tree unavailable" % full)
        continue
    old = [p for p in paths if OLD.search(p)]
    new = [p for p in paths if sources.looks_like_strategy(p)]
    new.sort(key=lambda p: (not sources.STRATEGY_PREFER.search(sources._as_words(p)), p))
    total_old += len(old); total_new += len(new)
    print("\n== %-40s old %3d -> new %3d" % (full, len(old), len(new)))
    print("   old first 4: %s" % old[:4])
    print("   new first 4: %s" % new[:4])
print("\nTOTAL picks  old %d -> new %d" % (total_old, total_new))
print("fingerprint", sources._filter_fingerprint())

# the two rows that were wrongly queued must now be refused
for p in ("sanmaxdev/twingrid-binance/backend/alembic/versions/0e9ba3c1ea8d_initial_schema.py",
          "pineforge-4pass/pineforge-engine/benchmarks/tests/test_run_strategy_feeds.py",
          "user_data/strategies/HourBasedStrategy.py",
          "jesse/strategies/SimpleMomentumStrategy/__init__.py"):
    print("%-70s %s" % (p.split("/")[-1], "PICK" if sources.looks_like_strategy(p) else "refuse"))
