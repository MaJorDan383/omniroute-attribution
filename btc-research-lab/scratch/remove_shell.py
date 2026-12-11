"""Remove shell_source: it produced unreliable backtests and nothing calls it.

The shell experiment proved valuable as an investigation (it isolated the PineForge fill
gate) but its output cannot be trusted for measurement, and leaving a misleading code
path in place invites it being used later. pine_source stays for the validated-Pine
artefact; specmeasure is the measurement path.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "genstrategy.py"


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "def shell_source" not in src:
        print("already removed")
        return 0
    start = src.index("SHELL_TEMPLATE = config.TEMPLATES")
    end = src.index("def pine_source(spec: dict) -> str:")
    removed = src[start:end]
    src = src[:start] + src[end:]
    # keep the lesson as a note where the reader will look
    note = '''# NOTE (2026-12-02): a `shell_source` generator used to live here, building a strategy
# on the plan_premise template to reuse its proven execution. It was removed because
# PineForge's fill gate silently drops a position it cannot fund, so its backtests were
# not reproducible (2,716 trades in one run, 0 in the next, at 1x/3x/10x). Generated
# strategies are MEASURED by specmeasure.measure (families.run) and PUBLISHED as Pine via
# pine_source, which is validated on TradingView's real compiler.

'''
    src = src.replace("def pine_source(spec: dict) -> str:", note + "def pine_source(spec: dict) -> str:", 1)
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("removed %d chars" % len(removed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
