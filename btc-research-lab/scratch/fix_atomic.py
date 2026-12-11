"""Make the atomic JSON write survive Windows file locking.

The tick and the agent both persist state. On Windows, `os.replace` is not atomic against
a handle another process holds - the error observed was
    PermissionError: [WinError 5] Access is denied: 'loop_state.json.tmp' -> 'loop_state.json'
which killed three consecutive cron fires. Windows gives no clean rename against an open
handle: Explorer, antivirus and the other process's own read can all hold one briefly.

The fix is a short bounded retry with jitter, a unique temp name so two writers cannot
fight over the same .tmp, and - if the rename still cannot happen - a direct write as a
last resort, because stale-but-present state beats a crashed tick that measured nothing.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "config.py"

OLD = '''    target = _Path(path)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(_json.dumps(obj, indent=1), encoding="utf-8")
    _os.replace(tmp, target)'''

NEW = '''    target = _Path(path)
    # A unique temp name: two writers (the tick and the agent) must never share one, or
    # each can delete the other's pending rename.
    tmp = target.with_name("%s.%d.tmp" % (target.name, _os.getpid()))
    payload = _json.dumps(obj, indent=1)
    tmp.write_text(payload, encoding="utf-8")
    last = None
    for attempt in range(6):
        try:
            _os.replace(tmp, target)
            return
        except PermissionError as exc:          # Windows: a handle held elsewhere
            last = exc
            import random
            import time as _t
            _t.sleep(0.05 + random.random() * 0.15 * (attempt + 1))
    # The rename never won. Write in place rather than kill the caller: state that is
    # momentarily unreadable by a concurrent reader is recoverable; a crashed tick that
    # threw away its measurements is not.
    try:
        target.write_text(payload, encoding="utf-8")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass'''

ANCHOR = '''def write_json_atomic(path, obj) -> None:'''


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "unique temp name" in src:
        print("already hardened")
        return 0
    if OLD not in src:
        print("ANCHOR NOT FOUND")
        return 1
    src = src.replace(OLD, NEW, 1)
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("hardened")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
