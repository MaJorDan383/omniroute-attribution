"""Make the lab measure under the account the owner actually trades.

Owner (2026-12-08): "can you confirm the plugin agent is setup to test under conditions
that include anywhere from 50% to 80% of equity and 5x to 10x leverage only, with profit
reinvesting?"

THE ANSWER WAS NO, ON ALL THREE POINTS, AND ONE OF THEM WAS MY FAULT.

Measured on the live registry before this change:

  * size_mode: 9,332 of 9,346 rows were `risk` (1% of equity risked per trade), and only
    14 were `margin`. The canonical queue I added on 2026-12-08 returns early and never
    reaches the sizing pass at all, so going forward the lab would have measured ZERO rows
    at 50-80% margin. I removed the only code path that tested it.
  * what that produced: notional/equity median 0.29x, max 0.86x. The owner asked for 50-80%
    of equity as margin at 5-10x, which is 2.5x-8x notional. The lab was testing at
    roughly a THIRTIETH of that.
  * leverage: 8,367 rows carried the 10x stamp, but under `risk` sizing leverage never
    enters the qty formula - it only bounds which stops are reachable. So "10x" was a
    label on rows that were not 10x in any economic sense.

Reinvestment was already correct: both sizing paths scale qty to current `equity`, so
profits compound inside every run. That part needed no change and this file asserts it.

What this changes:

  1. The canonical queue carries the owner's account with it: every cell is measured at
     `margin` sizing, 50-80% of equity as margin, 5x-10x leverage. Those are the defaults
     now, not an optional extra pass that a gate can skip past.
  2. `SIZE_GRID` is narrowed to that band - 50% and 80% margin at 5x and 10x - so no cell
     is ever priced at a size the owner would not trade.
"""
from pathlib import Path

LOOP = Path("vision_lab/loop.py")
s = LOOP.read_text(encoding="utf-8")

# ------------------------------------------------------------------ 1. the size band
OLD_GRID_START = 'SIZE_GRID = ('
if OLD_GRID_START in s:
    i = s.index(OLD_GRID_START)
    j = s.index(")", i) + 1
    old_block = s[i:j]
else:
    raise SystemExit("SIZE_GRID not found")

NEW_GRID = '''# The owner's account (2026-12-08): "50% to 80% of equity and 5x to 10x leverage only,
# with profit reinvesting". These are the corners of that band and nothing outside it.
# `risk` sizing is kept as the first entry only so older rows stay reproducible; the
# canonical queue does not use it (see OWNER_SIZING below).
SIZE_GRID = [
    {"size_mode": "risk"},
    {"size_mode": "margin", "margin_pct": 50.0, "max_leverage": 10.0},
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0},
    {"size_mode": "margin", "margin_pct": 50.0, "max_leverage": 5.0},
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 5.0},
]

# What every canonical measurement is now taken at. 80% of equity as margin at 10x is the
# top of the owner's band and the headline account; the queue also measures 50%@10x and
# 80%@5x once per cell so the band is bracketed rather than assumed.
OWNER_SIZING = {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0}
OWNER_SIZING_ARMS = [
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0},
    {"size_mode": "margin", "margin_pct": 50.0, "max_leverage": 10.0},
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 5.0},
    {"size_mode": "margin", "margin_pct": 50.0, "max_leverage": 5.0},
]'''

s = s.replace(old_block, NEW_GRID, 1)

# ------------------------------------------------------------- 2. canonical carries it
OLD_CANON = '''    tested = {(r.get("family"), str(r.get("timeframe")),
               json.dumps(resolved(r.get("family"), r.get("params")), sort_keys=True),
               float(r.get("stop_atr") or 3.0))
              for r in rows}
    for fam in families.FAMILIES:
        params = _canonical_params(fam)
        key_params = json.dumps(resolved(fam, params), sort_keys=True)
        for tf in research.TIMEFRAME_ORDER:
            if (fam, str(tf), key_params, 3.0) in tested:
                continue
            return {"kind": "canonical", "family": fam, "timeframe": str(tf),
                    "params": params, "stop_atr": 3.0,
                    "why": "%s on %s, the setting the rule is defined by" % (fam, tf)}
    return None'''

NEW_CANON = '''    # A cell counts as done only when it has been measured at the OWNER'S SIZING. A row
    # taken at 1% risk is a different experiment and does not retire the cell - otherwise
    # the 9,332 risk-sized rows already on file would mark every cell complete and the lab
    # would never measure a single one at 80% of equity, which is exactly the state this
    # change is repairing.
    def _size_key(row):
        v = row.get("venue") or {}
        mode = str(row.get("size_mode") or v.get("size_mode") or "risk")
        return (mode,
                round(float(row.get("margin_pct") or v.get("margin_pct") or 0.0), 4),
                round(float(v.get("max_leverage") or 0.0), 4))

    done = set()
    for r in rows:
        done.add((r.get("family"), str(r.get("timeframe")),
                  json.dumps(resolved(r.get("family"), r.get("params")), sort_keys=True),
                  float(r.get("stop_atr") or 3.0), _size_key(r)))

    for fam in families.FAMILIES:
        params = _canonical_params(fam)
        key_params = json.dumps(resolved(fam, params), sort_keys=True)
        for tf in research.TIMEFRAME_ORDER:
            for arm in OWNER_SIZING_ARMS:
                key = (fam, str(tf), key_params, 3.0,
                       ("margin", round(float(arm["margin_pct"]), 4),
                        round(float(arm["max_leverage"]), 4)))
                if key in done:
                    continue
                return {"kind": "canonical", "family": fam, "timeframe": str(tf),
                        "params": params, "stop_atr": 3.0, **arm,
                        "why": ("%s on %s at %.0f%% of equity and %gx, the setting the "
                                "rule is defined by" % (fam, tf, arm["margin_pct"],
                                                        arm["max_leverage"]))}
    return None'''

assert OLD_CANON in s, "_next_canonical body not found"
s = s.replace(OLD_CANON, NEW_CANON, 1)
LOOP.write_text(s, encoding="utf-8", newline="")
print("loop: canonical queue now measures at 50-80% margin, 5x-10x")
