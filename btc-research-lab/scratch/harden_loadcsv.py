"""Harden CSV loading: one malformed row must not kill a tick.

Measured 2026-12-02: `load_csv` raised
    TypeError: float() argument must be ... not 'NoneType'
on `row["volume"]` and the whole cron tick exited 1. The file was being written by
another process at the time, so a reader caught a partial line - a race, not corruption.

Two behaviours, both deliberate:
  * a row that cannot be parsed is SKIPPED and counted, never guessed at;
  * if more than 5% of rows are unparseable the load is refused outright, because a file
    that is mostly broken is a different problem and silently using the good fifth would
    produce a plausible backtest on a fraction of the data.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "data.py"

OLD = '''def load_csv(path: Path) -> list[dict]:
    bars = []
    with Path(path).open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            bars.append({"t": int(row["timestamp"]), "o": float(row["open"]),
                         "h": float(row["high"]), "l": float(row["low"]),
                         "c": float(row["close"]), "v": float(row["volume"])})
    bars.sort(key=lambda b: b["t"])
    return bars'''

NEW = '''# A reader can catch a file mid-append. Above this share of unparseable rows the file is
# not "mostly fine with a torn last line", it is a different, broken file.
MAX_BAD_ROW_SHARE = 0.05


def load_csv(path: Path) -> list[dict]:
    """Load OHLCV, skipping - never guessing at - a row that is partial or malformed.

    The tick used to die with `float() argument must be ... not 'NoneType'` when it read
    a file another process was still appending to. A skipped row is one bar; a crashed
    tick is every measurement on the schedule.
    """
    bars: list[dict] = []
    bad = 0
    total = 0
    with Path(path).open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            total += 1
            try:
                bars.append({"t": int(row["timestamp"]), "o": float(row["open"]),
                             "h": float(row["high"]), "l": float(row["low"]),
                             "c": float(row["close"]), "v": float(row["volume"])})
            except (KeyError, TypeError, ValueError):
                bad += 1
    if total and bad / total > MAX_BAD_ROW_SHARE:
        raise ValueError("%s: %d of %d rows unparseable - refusing to load a broken file"
                         % (Path(path).name, bad, total))
    bars.sort(key=lambda b: b["t"])
    return bars'''


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "MAX_BAD_ROW_SHARE" in src:
        print("already hardened")
        return 0
    if OLD not in src:
        print("ANCHOR NOT FOUND")
        return 1
    TARGET.write_text(src.replace(OLD, NEW, 1), encoding="utf-8", newline="")
    print("hardened")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
