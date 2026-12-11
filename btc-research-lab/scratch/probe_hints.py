"""Probe: what the discovery filename filter actually picks, and how much of it
cannot be a trading rule. Read-only against GitHub."""
import sys, os, re, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from vision_lab import sources

REPOS = [
    ("sanmaxdev/twingrid-binance", "master"),
    ("pineforge-4pass/pineforge-engine", "main"),
    ("byttrade/free-crypto-trading-bot", "main"),
    ("tfrmma/gamma-scalper", "main"),
    ("jesse-ai/jesse", "master"),
    ("freqtrade/freqtrade-strategies", "main"),
]

for full, branch in REPOS:
    paths = sources.repo_tree(full, branch)
    if not paths:
        print("%-40s tree unavailable" % full)
        continue
    picks = [p for p in paths if sources.STRATEGY_HINTS.search(p)]
    print("\n== %s  (%d code files, %d picked by the current filter)"
          % (full, len(paths), len(picks)))
    for p in picks[:12]:
        print("   pick:", p)
    print("   ... %d more picks" % max(0, len(picks) - 12))
