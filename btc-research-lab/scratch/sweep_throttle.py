"""A throttled sweep must say so, and the interval must be the owner's to set.

Two findings on 2026-12-09, both of which made the tick look broken when it was not:

  1. `sources.digest()` throttles to one sweep every 6 HOURS (`interval = 6.0`). The tick
     fires every 2 minutes, so at most 1 fire in 180 can sweep. Over the last 40 fires that
     is zero sweeps by construction - "found 0 new ideas" was arithmetic, not failure.
  2. When throttled, `digest` returns `{"throttled": ...}` and the tick only prints on
     `queued`, so the state was indistinguishable from a sweep that ran and found nothing.
     Silence read as failure.

The owner's goal is "test as many promising rules as it can find", so the interval belongs
in settings next to the other discovery knobs - and a throttled pass reports itself, so the
next time the sweep produces nothing the log says which reason it was.
"""
from pathlib import Path

S = Path("vision_lab/settings.py")
s = S.read_text(encoding="utf-8")
old = '''    "sources_max_new": 4,        # new candidates queued per sweep'''
new = '''    "sources_max_new": 4,        # new candidates queued per sweep
    # How often a full sweep may run. GitHub's unauthenticated search allows 10 requests a
    # minute and a sweep can spend all of them, so a floor matters - but 6h (the old
    # hardcoded value) meant 1 fire in 180 could sweep while the tick fires every 2 minutes.
    # 2h keeps the rate limit safe and still looks for something new on a human timescale.
    "sources_interval_h": 2.0,'''
assert old in s
s = s.replace(old, new, 1)
s = s.replace('''_BOUNDS = {
    "risk_pct": (0.1, 5.0),''', '''_BOUNDS = {
    "risk_pct": (0.1, 5.0),
    "sources_interval_h": (0.5, 24.0),''', 1)
S.write_text(s, encoding="utf-8", newline="")
print("settings: sources_interval_h (0.5-24h, default 2h)")

# --- the tick must pass it through and report a throttled pass
T = Path("vision_lab/tick.py")
t = T.read_text(encoding="utf-8")
old_call = '''                found = sources.digest(max_new=int(cfg.get("sources_max_new", 4) or 4))'''
new_call = '''                found = sources.digest(
                    max_new=int(cfg.get("sources_max_new", 4) or 4),
                    hours=float(cfg.get("sources_interval_h") or 2.0))'''
assert old_call in t
t = t.replace(old_call, new_call, 1)

old_report = '''                for why in (found.get("unavailable") or {}).items():
                    lines.append("could not read %s: %s" % why)'''
new_report = '''                for why in (found.get("unavailable") or {}).items():
                    lines.append("could not read %s: %s" % why)
                # A throttled pass is not a failed search. Without this line "no ideas" was
                # ambiguous between "nothing new exists" and "not due yet", and 40 silent
                # ticks were read as the former when almost all were the latter.
                if found.get("throttled") and not found.get("queued"):
                    lines.append("source sweep not due yet: %s" % found["throttled"])'''
assert old_report in t
t = t.replace(old_report, new_report, 1)
T.write_text(t, encoding="utf-8", newline="")
print("tick: passes the interval, and reports a throttled sweep")
