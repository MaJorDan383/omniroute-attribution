"""Reserve the discovery budget instead of hoping it survives measurement.

Measured over the last 40 ticks (2026-12-09):
    source sweep skipped   20 of 40
    subtitles skipped      11 of 40
    ideas queued            0

The tick measures first with `tick_units=4`, then asks the clock before each optional step.
On a 210s budget the measurements had already spent it, so discovery was skipped on half the
fires and produced nothing on the rest. A lab whose whole purpose is "test as many promising
rules as it can find" was spending every tick measuring and never looking for anything to
measure.

The bug is the ORDER of the two decisions. The optional steps each check whether enough
budget remains, but nothing stops the measurement loop from consuming the budget the
discovery steps were going to need. A reservation has to be declared before the spending,
not tested after it.

So: measurement now stops at `budget - RESERVED_FOR_DISCOVERY_S`, leaving the sweep its full
90s and the subtitle pass its 60s. The reserve is a ceiling on measurement, not an
entitlement for discovery: if a fire still runs long, the existing per-step checks stay in
place as the second line.
"""
from pathlib import Path

P = Path("vision_lab/tick.py")
s = P.read_text(encoding="utf-8")

# ---------------------------------------------------------------- 1. the reserve
ANCHOR = "# --- time budget"
assert ANCHOR in s, "budget section not found"

RESERVE = '''# --- time budget -------------------------------------------------------------------
# Seconds kept back for discovery. The sweep needs 90s and the subtitle pass needs 60s,
# and both are checked AFTER measurement has run - which is why 20 of the last 40 ticks
# skipped the sweep and queued nothing. Measurement now stops before it can eat this.
#
# 100 rather than 150: the subtitle pass and the sweep are alternatives on most fires (both
# hit the network, and running both in one tick is what pushed the wrapper's 280s timeout
# before), so reserving for the sweep alone keeps measurement's share honest. A fire that
# wants both still finds its budget in the ordinary way.
RESERVED_FOR_DISCOVERY_S = 100.0

'''

s = s.replace(ANCHOR + " -------------------------------------------------------------------\n", RESERVE, 1)
if "RESERVED_FOR_DISCOVERY_S" not in s:
    # the header line differs; insert directly before the first def after the banner
    i = s.index("def _remaining")
    s = s[:i] + RESERVE + s[i:]

# --------------------------------------------------- 2. measurement respects it
OLD_LOOP = '''    for _ in range(units):
        if _remaining(started, budget) < 25:
            lines.append("stopped measuring early: %.0fs budget spent"
                         % (budget - _remaining(started, budget)))
            break'''
NEW_LOOP = '''    for _ in range(units):
        # Stop measurement while the discovery reserve is still intact. The old floor was
        # a bare 25s, which let measurement run until discovery had nothing left - the
        # reserve is what made "found 0 new ideas over 40 ticks" possible.
        keep = RESERVED_FOR_DISCOVERY_S if (cfg.get("sources_enabled", True)
                                            or cfg.get("youtube_enabled", True)) else 0.0
        if _remaining(started, budget) < max(25.0, keep):
            left = _remaining(started, budget)
            reason = ("budget spent" if left < 25
                      else "%.0fs left is reserved for discovery" % keep)
            lines.append("stopped measuring early: %.0fs used, %s"
                         % (budget - left, reason))
            break'''
assert OLD_LOOP in s, "measurement loop not found"
s = s.replace(OLD_LOOP, NEW_LOOP, 1)

P.write_text(s, encoding="utf-8", newline="")
print("tick: measurement now stops 100s early so discovery can run")
