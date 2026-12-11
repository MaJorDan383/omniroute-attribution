"""Add a check that the session-lease gate actually fires.

Isolating the monitor tests from `foreign_turn` risks silently disabling the very gate
that caught a desktop session writing this tree while a cron fire held it. This test
proves the path still reports `busy other-...` when a lease exists, using its own
fixture database rather than the live one.
"""
from pathlib import Path

P = Path("tests_regress.py")
s = P.read_text(encoding="utf-8")

ANCHOR = "# ------------------------------------------------------------- 5f busy gate"
if ANCHOR not in s:
    raise SystemExit("anchor not found")

BLOCK = '''# ------------------------------------------------- 5e2 foreign session lease
def test_foreign_turn(tmp: Path) -> None:
    """A desktop/CLI session mid-turn must shut the gate, and must not wedge it.

    Exists because the monitor tests now silence `foreign_turn` for isolation. Without
    this, silencing it could quietly disable the check that caught a desktop session
    committing this tree while a cron fire held the gate (2026-12-04).
    """
    import sqlite3
    import time as _t
    from vision_lab import monitor

    db = tmp / "state.db"
    conn = sqlite3.connect(db)
    conn.execute("create table session_turn_leases(conversation_id text, holder text,"
                 " acquired_at real, expires_at real)")
    conn.commit()
    conn.close()

    original = monitor.STATE_DB
    monitor.STATE_DB = db
    try:
        # no lease -> nothing foreign
        check("foreign:none", monitor.foreign_turn() is None)

        now = _t.time()
        conn = sqlite3.connect(db)
        conn.execute("insert into session_turn_leases values('local-abcdef123','desk',?,?)",
                     (now, now + 600))
        conn.commit()
        conn.close()
        got = monitor.foreign_turn()
        check("foreign:detects-live-lease", bool(got) and got["id"].startswith("local-"),
              str(got))

        # an expired lease must not wedge the lab forever
        conn = sqlite3.connect(db)
        conn.execute("delete from session_turn_leases")
        conn.execute("insert into session_turn_leases values('local-old','desk',?,?)",
                     (now - 9000, now - 3000))
        conn.commit()
        conn.close()
        check("foreign:ignores-expired", monitor.foreign_turn() is None,
              "a dead gateway's lease would suppress the agent permanently")

        # an unreadable database must not be reported as a competing writer
        conn = sqlite3.connect(db)
        conn.execute("delete from session_turn_leases")
        conn.commit()
        conn.close()
        check("foreign:empty-table", monitor.foreign_turn() is None)
    finally:
        monitor.STATE_DB = original


'''

s = s.replace(ANCHOR, BLOCK + ANCHOR, 1)

# register it next to the other monitor tests
CALL_ANCHOR = "    test_busy_gate(tmp)"
if CALL_ANCHOR in s:
    s = s.replace(CALL_ANCHOR, "    test_foreign_turn(tmp)\n" + CALL_ANCHOR, 1)
else:
    raise SystemExit("call site not found")

P.write_text(s, encoding="utf-8", newline="")
print("foreign turn test added")
