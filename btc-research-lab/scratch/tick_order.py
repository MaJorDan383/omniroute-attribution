"""Put discovery immediately after measurement, before the cosmetic steps.

Measured 2026-12-09: with a 100s reserve, measurement correctly stopped at 84s leaving
126s - and the sweep was still skipped with 48s left. The 78s in between went to model
failover, the served-surface check and the report refresh, none of which discovers a
strategy.

Those three are bookkeeping. Subtitle mining and the source sweep are the only steps that
find something new to measure, which is the entire purpose of the tick. Running discovery
last means it competes with the report render for whatever time is left, and loses.

So discovery now runs directly after measurement, and the bookkeeping follows it. The
budget checks stay on both, so a slow sweep still cannot stop the reports being written -
reports are a JSON read and a render, and they are the owner's deliverable.
"""
from pathlib import Path

P = Path("vision_lab/tick.py")
s = P.read_text(encoding="utf-8")

# --- lift the two discovery blocks out
YT_START = "    # Subtitle mining: network. Only with enough budget left to finish it."
SRC_END = "            except Exception as exc:\n                lines.append(\"source sweep failed: %s\" % exc)\n"
i = s.index(YT_START)
j = s.index(SRC_END, i) + len(SRC_END)
discovery = s[i:j]
s = s[:i] + s[j:]

# --- reinsert it right after the measurement block ends
MEASURE_END = '''    if spent:
        try:
            areas.touch("strategy", "%d unit(s) measured" % spent)
        except Exception:
            pass
'''
assert MEASURE_END in s, "measurement tail not found"

INSERT = '''
    # DISCOVERY SECOND, before the bookkeeping. The sweep and the subtitle pass are the
    # only steps that find something new to measure; the failover check, the served-surface
    # check and the report render are housekeeping. Running discovery last meant it spent
    # 78s of housekeeping before it got a turn, and it lost - 20 of 40 ticks skipped it.
''' + discovery

s = s.replace(MEASURE_END, MEASURE_END + INSERT, 1)
P.write_text(s, encoding="utf-8", newline="")
print("tick: discovery now runs before failover / surface / reports")
