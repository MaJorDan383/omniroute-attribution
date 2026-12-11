"""Report which cost-model epoch each measurement belongs to.

A number is only comparable with numbers from the same yardstick. This makes the
boundary visible in the report the owner reads, instead of leaving silent mixing.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "inventory.py"

ADDITION = '''

def epochs(rows: list[dict] | None = None) -> dict:
    """How many distinct measurements sit in each cost-model epoch.

    Rows written before the model was versioned carry no stamp. They are reported as
    "unversioned" rather than being assumed to match the current definition.
    """
    from . import costmodel
    rows = research.load() if rows is None else rows
    counts: dict[str, int] = {}
    for r in rows:
        v = ((r.get("venue") or {}).get("cost_model")) or "unversioned"
        counts[v] = counts.get(v, 0) + 1
    current = costmodel.version()
    in_current = counts.get(current, 0)
    total = sum(counts.values()) or 1
    return {"current": current, "by_epoch": counts, "in_current": in_current,
            "total": sum(counts.values()),
            "share_current": round(in_current / total, 3),
            "mixed": len(counts) > 1}


def epoch_note(rows: list[dict] | None = None) -> str:
    """One plain sentence about comparability, for the top of a report."""
    e = epochs(rows)
    if not e["mixed"]:
        return ("Every measurement uses cost model %s, so the numbers in this report are "
                "directly comparable with each other." % e["current"])
    parts = ", ".join("%s: %d" % (k, v) for k, v in sorted(e["by_epoch"].items()))
    return ("Measurements span more than one cost definition (%s). Only the %d rows on "
            "%s are directly comparable with each other; the rest were measured before "
            "the model changed." % (parts, e["in_current"], e["current"]))
'''


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "def epochs(" in src:
        print("already reports epochs")
        return 0
    src = src.rstrip("\n") + "\n" + ADDITION
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("epoch reporting added")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
