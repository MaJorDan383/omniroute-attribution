"""Subprocess wrapper around pineforge-engine/scripts/run_strategy.py.

The upstream runner bootstraps corpus feeds via git-LFS (`ensure_derived`) and
trims output to a reference window; vision-lab always supplies its own OHLCV,
so both behaviours are disabled here (--no-trim-output + patched derive).
"""
import sys
from pathlib import Path

ENGINE = Path(r"C:\Users\MaJor\pineforge-engine")
sys.path.insert(0, str(ENGINE / "scripts"))

import run_strategy  # noqa: E402

run_strategy.ensure_derived = lambda *a, **k: None

if __name__ == "__main__":
    argv = ["run_strategy.py", sys.argv[1], "--ohlcv", sys.argv[2],
            "--so-name", sys.argv[3], "--no-trim-output",
            "-o", sys.argv[4]]
    if len(sys.argv) > 5:
        argv += ["--inputs-json", sys.argv[5]]
    sys.argv = argv
    raise SystemExit(run_strategy.main())
