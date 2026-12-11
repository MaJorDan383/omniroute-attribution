"""Freeze the cost model so measurements stay comparable.

The problem this solves: the agent has spent the day improving cost fidelity - spread
from the tick grid, funding proxy error, the grade's gross/net basis. Each change is
defensible; together they mean a row measured at 12:00 and a row measured at 16:00 are
not strictly comparable, and no verdict can be trusted across the boundary.

The fix is a versioned yardstick:
  * `COST_MODEL_VERSION` names the current definition;
  * every measurement stamps it (`stats["venue"]["cost_model"]`);
  * the registry reports how many rows sit in each epoch, so "is this number current?"
    is answerable rather than guessed at;
  * changing the model is a deliberate act that bumps the version, and rows from before
    it stay legible as history rather than being silently mixed in.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "costmodel.py"

ADDITION = '''

# ------------------------------------------------------------------- versioning
# Bump this whenever a cost CHANGES: a fee, a funding basis, a spread rule, or which
# gross basis a grade reads. Rows carry the value, so a comparison across epochs is
# visible instead of silent. Adding a field that does not change any number does not
# need a bump.
COST_MODEL_VERSION = "2026-12-02.2"


def version() -> str:
    """The cost model's identity, stamped on every measurement."""
    return COST_MODEL_VERSION
'''

ANCHOR = 'EMPTY = Book([])'


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "COST_MODEL_VERSION" in src:
        print("already versioned")
        return 0
    if ANCHOR not in src:
        print("ANCHOR NOT FOUND")
        return 1
    src = src.replace(ANCHOR, ANCHOR + ADDITION, 1)
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("versioned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
