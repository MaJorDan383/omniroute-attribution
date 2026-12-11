"""Expose btc_audit to the agent, and have the tick keep the reports current."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "lab_tools.py"
TICK = ROOT / "vision_lab" / "tick.py"
YAML = ROOT / "plugin.yaml"

HANDLER = '''
def self_audit(args: dict, **_) -> str:
    """Run the checks a reviewer would run, and return findings to fix.

    This exists because the agent kept shipping reports with a typo, a sentence with no
    meaning, and a missing deliverable, and a human was finding them instead. Run it
    before finishing a unit of work in the reporting, scheduling or validation areas.
    """
    try:
        from vision_lab import audit
        return _json(audit.run(with_tests=bool(args.get("with_tests", True))))
    except Exception as exc:
        return tool_error("audit failed: %s" % exc)


def write_reports(args: dict, **_) -> str:
    """Write the reports the owner reads: what was tested, and how close it is."""
    try:
        from vision_lab import audit
        return _json({"ok": True, "written": audit.write_reports()})
    except Exception as exc:
        return tool_error("report write failed: %s" % exc)

'''

SCHEMAS = '''    "btc_audit": _schema(
        "btc_audit",
        "Audit your own work the way a reviewer would: do the modules compile, would the "
        "tick skip, does every report render without internal shorthand or unformatted "
        "placeholders, does the regression suite pass. Returns findings tagged with the "
        "area that owns each one. Run this before you finish a unit of work.",
        {"with_tests": {"type": "boolean",
                        "description": "Run the regression suite (default true, ~2-4 min)."}}),
    "btc_write_reports": _schema(
        "btc_write_reports",
        "Write the reports the owner actually reads: which strategies were tested against "
        "the data and what each measured. Returns the file paths."),
'''

HANDLER_MAP = '''    "btc_audit": self_audit,
    "btc_write_reports": write_reports,
'''

TICK_HOOK = '''
    # Keep the deliverable the owner reads current. Cheap (a JSON read and a render),
    # and it is the answer to "what has been tested" - never a maintenance note.
    try:
        from vision_lab import audit as _audit
        _audit.write_reports()
    except Exception as exc:
        lines.append("report refresh failed: %s" % exc)
'''


def main() -> int:
    src = TOOLS.read_text(encoding="utf-8")
    if "btc_audit" in src:
        print("tools already wired")
    else:
        src = src.replace("\ndef report(args: dict, **_) -> str:", HANDLER + "\ndef report(args: dict, **_) -> str:", 1)
        src = src.replace('    "btc_report": _schema(', SCHEMAS + '    "btc_report": _schema(', 1)
        src = src.replace('    "btc_report": report,\n}',
                          '    "btc_report": report,' + HANDLER_MAP + '}', 1)
        TOOLS.write_text(src, encoding="utf-8", newline="")
        print("tools wired")

    tick = TICK.read_text(encoding="utf-8")
    if "report refresh failed" in tick:
        print("tick already refreshes reports")
    else:
        anchor = "    # The main purpose: go find strategies."
        if anchor in tick:
            tick = tick.replace(anchor, TICK_HOOK + "\n" + anchor, 1)
            TICK.write_text(tick, encoding="utf-8", newline="")
            print("tick refreshes reports")
        else:
            print("TICK ANCHOR NOT FOUND")

    yaml = YAML.read_text(encoding="utf-8")
    if "btc_audit" not in yaml:
        yaml = yaml.replace("  - btc_report", "  - btc_report\n  - btc_audit\n  - btc_write_reports", 1)
        YAML.write_text(yaml, encoding="utf-8", newline="")
        print("yaml updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
