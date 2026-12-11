"""Entry point for the btc-research-lab plugin (cron, manual runs, cron wrappers).

    python <plugin>/scripts/lab.py loop --tick -n 4
    python <plugin>/scripts/lab.py watch --status
    python <plugin>/scripts/lab.py research
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision_lab.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
