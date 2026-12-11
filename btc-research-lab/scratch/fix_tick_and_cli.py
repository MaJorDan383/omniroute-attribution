"""Two fixes.

1. The tick crashed on `SyntaxError: no binding for nonlocal` and on a missing
   `costmodel.spread_cost_r`, because the agent was mid-edit on families.py when cron
   fired. A scheduled job must never execute a half-written module: the tick now checks
   that the modules it imports still COMPILE before doing any work, and skips with a
   one-line explanation instead of a traceback.

2. `lab.py inventory` prints what has actually been tested - the report the owner kept
   asking for.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TICK = ROOT / "vision_lab" / "tick.py"
CLI = ROOT / "vision_lab" / "cli.py"

GUARD = '''def _modules_intact() -> tuple[bool, str]:
    """Refuse to run on a half-written module.

    A cron fire can land while the agent is mid-edit: on 2026-12-02 the tick died with
    `SyntaxError: no binding for nonlocal` and a missing costmodel attribute, then ran
    cleanly minutes later once the edit finished. Checking that the core modules still
    COMPILE costs milliseconds and turns a traceback into a one-line status.
    """
    import py_compile
    core = ("families.py", "research.py", "costmodel.py", "loop.py", "scalp.py",
            "venue.py", "data.py", "wf.py")
    base = Path(__file__).resolve().parent
    broken = []
    for name in core:
        path = base / name
        if not path.exists():
            broken.append("%s (missing)" % name)
            continue
        try:
            py_compile.compile(str(path), doraise=True, cfile=str(base / "__pycache__"
                                                                  / (name + "c")))
        except py_compile.PyCompileError as exc:
            first = str(exc).strip().splitlines()[-1][:120]
            broken.append("%s (%s)" % (name, first))
    return (not broken), "; ".join(broken)


'''


def main() -> int:
    tick = TICK.read_text(encoding="utf-8")
    if "_modules_intact" in tick:
        print("tick already guarded")
    else:
        tick = tick.replace("def main() -> int:", GUARD + "def main() -> int:", 1)
        tick = tick.replace(
            "    cfg = settings.get()\n    lines: list[str] = []",
            "    ok, why = _modules_intact()\n"
            "    if not ok:\n"
            "        # a half-written module is not a research result: say so and stop\n"
            "        print(\"skipped this tick: a module is mid-edit -> %s\" % why)\n"
            "        return 0\n\n"
            "    cfg = settings.get()\n    lines: list[str] = []", 1)
        TICK.write_text(tick, encoding="utf-8", newline="")
        print("tick guarded")

    cli = CLI.read_text(encoding="utf-8")
    if "cmd_inventory" not in cli:
        cli = cli.replace("def cmd_report(args) -> int:", '''def cmd_inventory(args) -> int:
    """What has actually been tested, and what it measured."""
    from . import config, inventory
    if args.html:
        path = config.RUNS / "inventory.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(inventory.board(), encoding="utf-8")
        print("inventory report: %s" % path)
        return 0
    print(inventory.text_report())
    return 0


def cmd_report(args) -> int:''', 1)
        cli = cli.replace('''    rp = sub.add_parser("report", help="write the research report to HTML")''',
                          '''    iv = sub.add_parser("inventory", help="what has been tested and what it measured")
    iv.add_argument("--html", action="store_true", help="write an HTML report")
    iv.set_defaults(func=cmd_inventory)

    rp = sub.add_parser("report", help="write the research report to HTML")''', 1)
        CLI.write_text(cli, encoding="utf-8", newline="")
        print("cli inventory added")
    else:
        print("cli already has inventory")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
