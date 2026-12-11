"""Isolate the monitor tests from the live gateway's session leases.

The tests swap JOBS/EXECUTIONS for temp fixtures but left `foreign_turn()` reading the
real `state.db`. Any session mid-turn in this gateway - including the agent running the
suite - therefore returned "busy other-..." and sixteen monitor checks failed depending
on wall-clock luck. A test that passes only when nobody is using the machine is not a
test.

Each monitor test now neutralises `foreign_turn` explicitly, and a dedicated check
proves the lease path is still consulted (with its own fixture database) so silencing it
here cannot silently disable the gate itself.
"""
from pathlib import Path

P = Path("tests_regress.py")
s = P.read_text(encoding="utf-8")

# --- test_monitor: neutralise the leases alongside the ledger paths
OLD = '''    original_cfg, original_load = monitor.config, areas.load
    original_paths = (monitor.JOBS, monitor.EXECUTIONS)
    monitor.config = SimpleNamespace(DATA=cfg_dir)
    # no live run in this fixture: the busy gate is tested separately
    monitor.JOBS = cfg_dir / "jobs.json"
    monitor.EXECUTIONS = cfg_dir / "exec.db"'''
NEW = '''    original_cfg, original_load = monitor.config, areas.load
    original_paths = (monitor.JOBS, monitor.EXECUTIONS)
    original_foreign = monitor.foreign_turn
    monitor.config = SimpleNamespace(DATA=cfg_dir)
    # no live run in this fixture: the busy gate is tested separately
    monitor.JOBS = cfg_dir / "jobs.json"
    monitor.EXECUTIONS = cfg_dir / "exec.db"
    # A session mid-turn anywhere in this gateway (the agent running these very tests
    # included) holds a lease and would answer "busy other-...". The gate itself is
    # exercised by test_foreign_turn; here it must not depend on who is at the keyboard.
    monitor.foreign_turn = lambda: None'''
assert OLD in s, "monitor fixture anchor not found"
s = s.replace(OLD, NEW, 1)

# restore it in the finally block that already restores the other two
OLD_RESTORE = '''        monitor.JOBS, monitor.EXECUTIONS = original_paths'''
NEW_RESTORE = '''        monitor.JOBS, monitor.EXECUTIONS = original_paths
        monitor.foreign_turn = original_foreign'''
assert OLD_RESTORE in s, "monitor restore anchor not found"
s = s.replace(OLD_RESTORE, NEW_RESTORE, 1)

# --- test_busy_gate: same treatment
OLD_BUSY = '''    original = (monitor.JOBS, monitor.EXECUTIONS)
    monitor.JOBS, monitor.EXECUTIONS = jobs, db
    try:
        live = monitor.running_run()'''
NEW_BUSY = '''    original = (monitor.JOBS, monitor.EXECUTIONS)
    original_foreign = monitor.foreign_turn
    monitor.JOBS, monitor.EXECUTIONS = jobs, db
    monitor.foreign_turn = lambda: None
    try:
        live = monitor.running_run()'''
assert OLD_BUSY in s, "busy gate anchor not found"
s = s.replace(OLD_BUSY, NEW_BUSY, 1)

OLD_BUSY_RESTORE = '''        monitor.JOBS, monitor.EXECUTIONS = original
    except Exception'''
NEW_BUSY_RESTORE = '''        monitor.JOBS, monitor.EXECUTIONS = original
        monitor.foreign_turn = original_foreign
    except Exception'''
if OLD_BUSY_RESTORE in s:
    s = s.replace(OLD_BUSY_RESTORE, NEW_BUSY_RESTORE, 1)

P.write_text(s, encoding="utf-8", newline="")
print("monitor tests isolated from live session leases")
