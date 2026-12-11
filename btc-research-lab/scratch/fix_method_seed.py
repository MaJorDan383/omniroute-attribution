"""Correct the seeded method state: nothing has been measured on this venue yet.

The first seeds recorded tested=5 (quantpedia) and tested=18 (tradingview). Those numbers
were invented when the note was written - no catalogue strategy had been run through the
harness. A tracker whose own seed data is false is worse than no tracker.
"""
import json
from pathlib import Path

STATE = Path("data/method_state.json")
LOG = Path("data/method_log.jsonl")

st = json.loads(STATE.read_text(encoding="utf-8"))
for name, b in (st.get("sources") or {}).items():
    b["tested"] = 0          # nothing measured on this venue
    b["survivors"] = 0
for name, b in (st.get("methods") or {}).items():
    b["tested"] = 0
    b["survivors"] = 0
STATE.write_text(json.dumps(st, indent=1), encoding="utf-8", newline="")

# rewrite the log lines too, so the history does not carry the false counts
if LOG.exists():
    fixed = []
    for line in LOG.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        r["tested"] = 0
        r["survivors"] = 0
        r["note"] = (r.get("note") or "") + " [counts corrected: leads only, none tested]"
        fixed.append(json.dumps(r))
    LOG.write_text("\n".join(fixed) + "\n", encoding="utf-8", newline="")

print("corrected:", {k: (v["leads"], v["tested"]) for k, v in st["sources"].items()})
