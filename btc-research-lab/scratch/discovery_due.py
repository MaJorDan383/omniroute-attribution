"""Only reserve discovery budget on ticks where discovery can actually use it.

Measured 2026-12-09 after the reserve fix:

    last 30 fires: "stopped measuring" line in 0, "sweep not due" in 29
    a live tick finished in 86s of a 210s budget -> 124s UNUSED

The reserve worked - measurement stops early and discovery never starves - but it over-
corrected. The sweep is due every 2 hours and the tick fires every 2 minutes, so 29 fires in
30 cannot sweep at all. On those fires the 100s reserve is held back for a pass that will
not run, and the tick ends with a fifth of a minute to spare. That is measurement capacity
thrown away on every tick: with UNIT_COST_S=45 the tick could have measured two more cells.

The fix is a precondition, not a smaller reserve. The reserve is now set only when a source
is genuinely due this fire:

  * the sweep is due when `last_digest` is older than `sources_interval_h`
  * the subtitles are due when `last_run` is older than `youtube_interval_h`

Both checks are a JSON read of state the tick already touches, so asking costs nothing. When
neither is due the tick measures until the ordinary 25s floor and reports what it spent; when
either is due it keeps the full reserve exactly as before.

`_due()` is deliberately generous: an unreadable or missing state counts as due, because
skipping discovery on a corrupted state file would be the worse failure.
"""
from pathlib import Path

P = Path("vision_lab/sources.py")
s = P.read_text(encoding="utf-8")

# --- sources: an honest "is a sweep due right now" answer
ANCHOR = "def status() -> dict:"
assert ANCHOR in s, "status() not found"

HELPER = '''def due(interval_h: float = 2.0) -> bool:
    """Will a sweep actually run if the tick gives it the budget?

    The tick needs to know this BEFORE it decides how much to keep back. Without it the
    reserve was held on every fire while the sweep ran on one in thirty - measured
    2026-12-09: 124s of a 210s tick left unused.

    An unreadable or missing timestamp counts as due: refusing to spend on discovery because
    the state file is corrupt is a worse failure than a wasted reserve.
    """
    try:
        st = _state()
        last = st.get("last_digest")
        if not last:
            return True
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(last)).total_seconds() / 3600.0
        return age >= float(interval_h)
    except Exception:
        return True


'''
s = s.replace(ANCHOR, HELPER + ANCHOR, 1)
P.write_text(s, encoding="utf-8", newline="")
print("sources.due() added")

# --- youtube: the same question for the subtitle pass
Y = Path("vision_lab/youtube.py")
y = Y.read_text(encoding="utf-8")
if "def due(" not in y:
    anchor = "def status() -> dict:"
    assert anchor in y, "youtube.status not found"
    helper = '''def due(interval_h: float = 6.0) -> bool:
    """Will the subtitle pass actually run if the tick keeps budget for it?

    Same reason as sources.due(): the tick was reserving for a pass that runs once every
    six hours, on fires two minutes apart. Unknown state counts as due.
    """
    try:
        last = _state().get("last_run")
        if not last:
            return True
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(last)).total_seconds() / 3600.0
        return age >= float(interval_h)
    except Exception:
        return True


'''
    y = y.replace(anchor, helper + anchor, 1)
    Y.write_text(y, encoding="utf-8", newline="")
    print("youtube.due() added")
else:
    print("youtube.due() already present")
