"""Step 1 of the pipeline: capture the chart image the read is made from."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import config

WORKER = Path(__file__).with_name("capture_worker.py")


def capture(symbol: str, interval: str, out_png: Path, timeout: float = 300.0) -> dict:
    """Screenshot the TradingView chart for `symbol`/`interval` into out_png.

    Runs the chart repo's own scraper under its interpreter (~45-60 s per chart:
    a fresh headless Chrome is launched and the chart allowed to render).
    """
    out_png = Path(out_png)
    cmd = [str(config.CHART_PY), str(WORKER), symbol, str(interval), str(out_png)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    payload = None
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            break
    if proc.returncode != 0 or not payload or payload.get("error"):
        detail = (payload or {}).get("error") or (proc.stderr or proc.stdout or "")[-600:]
        raise RuntimeError(f"chart capture failed: {detail}")
    return payload
