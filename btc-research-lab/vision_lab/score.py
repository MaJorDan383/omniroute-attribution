"""Append-only scoreboard: every run becomes a comparable record."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import config


def append(record: dict) -> None:
    record = dict(record)
    record.setdefault("created", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    with config.SCOREBOARD.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def load() -> list[dict]:
    if not config.SCOREBOARD.exists():
        return []
    out = []
    for line in config.SCOREBOARD.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def leaderboard(rows: list[dict] | None = None) -> list[dict]:
    """Rank by worst-fold R sum, then expectancy — fold consistency first.

    Re-running a hypothesis appends a new record; the board shows only the
    latest record per (fingerprint, plan, variant) so a fixed bug replaces its
    own stale result instead of competing with it.
    """
    rows = rows if rows is not None else load()
    latest: dict[tuple, dict] = {}
    for r in rows:
        key = (r.get("fingerprint"), r.get("plan"), r.get("variant"))
        if key not in latest or str(r.get("created")) >= str(latest[key].get("created")):
            latest[key] = r
    rows = list(latest.values())
    ranked = []
    for r in rows:
        folds = r.get("folds") or []
        worst = min((f.get("sum_r", 0.0) for f in folds), default=None)
        ranked.append({**r, "worst_fold_r": worst})
    ranked.sort(key=lambda r: (r.get("worst_fold_r") is None,
                               -(r.get("worst_fold_r") or 0),
                               -(r.get("expectancy_r") or 0)))
    return ranked
