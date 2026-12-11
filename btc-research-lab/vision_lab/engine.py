"""Drive the PineForge runtime and parse its trade list."""
from __future__ import annotations

import csv
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import config


def _serialise(value):
    """Engine parses booleans as 'true'/'false' (Python's 'True' is rejected)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    return str(value)


def run(dll_dir: Path, template: str, ohlcv: Path, inputs: dict, out_csv: Path) -> dict:
    """Run one strategy build with the given inputs; returns parsed trades."""
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    inputs_json = out_csv.with_suffix(".inputs.json")
    payload = {k: _serialise(v) for k, v in inputs.items()}
    inputs_json.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    cmd = [str(config.VENV_PY), str(Path(__file__).with_name("runner.py")),
           str(dll_dir), str(ohlcv), f"{template}.dll", str(out_csv), str(inputs_json)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"engine run failed:\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
    summary = ""
    for line in proc.stdout.splitlines():
        if "trades," in line or re.search(r"\d+ trades", line):
            summary = line.strip()
    return {"trades": parse_trades(out_csv), "summary": summary, "csv": str(out_csv)}


def _ts(text: str) -> int:
    dt = datetime.strptime(text.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def parse_trades(csv_path: Path) -> list[dict]:
    """Group the engine's entry/exit rows into closed trades (oldest first)."""
    groups: dict[int, dict] = {}
    with Path(csv_path).open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            try:
                tid = int(row["Trade #"])
            except (KeyError, TypeError, ValueError):
                continue
            g = groups.setdefault(tid, {"entry": None, "exits": [], "cum": 0.0})
            kind = (row.get("Type") or "").strip()
            price = float(row["Price"])
            qty = abs(float(row["Qty"]))
            cum = float(row["Cumulative PnL"])
            g["cum"] = cum
            if kind.lower().startswith("entry"):
                g["entry"] = {"t": _ts(row["Date and time"]), "px": price, "qty": qty,
                              "dir": 1 if "long" in kind.lower() else -1}
            elif kind.lower().startswith("exit"):
                g["exits"].append({"t": _ts(row["Date and time"]), "px": price, "qty": qty})

    ordered = [groups[k] for k in sorted(groups)]
    trades = []
    prev_cum = 0.0
    for g in ordered:
        if not g["entry"] or not g["exits"]:
            continue
        pnl = g["cum"] - prev_cum
        prev_cum = g["cum"]
        qty = g["entry"]["qty"] or sum(e["qty"] for e in g["exits"])
        wavg = (sum(e["px"] * e["qty"] for e in g["exits"]) /
                (sum(e["qty"] for e in g["exits"]) or 1))
        trades.append({
            "entry_t": g["entry"]["t"], "entry_px": g["entry"]["px"],
            "exit_t": max(e["t"] for e in g["exits"]), "exit_px": wavg,
            "qty": qty, "dir": g["entry"]["dir"], "pnl": pnl,
            "exit_kind": None,
        })
    # One position can be split across several TP legs; the engine writes one
    # trade row per leg. Merge legs that share an entry into a single position so
    # R is measured on the position, not triple-counted.
    merged: list[dict] = []
    for t in sorted(trades, key=lambda x: (x["entry_t"], x["exit_t"])):
        if (merged and merged[-1]["entry_t"] == t["entry_t"]
                and abs(merged[-1]["entry_px"] - t["entry_px"]) < 1e-6
                and merged[-1]["dir"] == t["dir"]):
            m = merged[-1]
            total_qty = m["qty"] + t["qty"]
            m["exit_px"] = (m["exit_px"] * m["qty"] + t["exit_px"] * t["qty"]) / (total_qty or 1)
            m["qty"] = total_qty
            m["pnl"] += t["pnl"]
            m["exit_t"] = max(m["exit_t"], t["exit_t"])
        else:
            merged.append(dict(t))
    return merged
