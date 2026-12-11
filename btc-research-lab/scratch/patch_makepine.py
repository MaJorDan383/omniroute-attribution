"""Patch lab_tools.make_pine to measure through specmeasure, and keep Pine for what it
does well (compiler validation + a script a human can open on a chart).

PineForge's fill gate silently refuses positions it cannot fund: the same generated
script produced 2,716 trades in one run and 0 in the next, across leverage 1, 3 and 10.
families.run has no such problem and produced every trustworthy number this plugin has.
So the tool now returns both: a VALIDATED Pine script, and a MEASURED result from the
harness - with the label on each saying which is which.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "lab_tools.py"

OLD = '''        path = genstrategy.save(spec, source, validation)
        payload = {"ok": True, "compiled": True, "source": source, "saved": str(path)}
        if args.get("run", True):
            payload["backtest"] = genstrategy.build_and_run(
                spec, source, timeframe=str(spec.get("timeframe") or "15"))
        return _json(payload)'''

NEW = '''        path = genstrategy.save(spec, source, validation)
        payload = {"ok": True, "compiled": True, "source": source, "saved": str(path),
                   "validation": {"compiler": "TradingView (pine_check)",
                                  "control_ok": validation.get("control_ok")}}
        if args.get("run", True):
            # Measured by the family harness, NOT by replaying the Pine. PineForge's
            # fill gate silently drops positions it cannot fund, so a generated
            # script's backtest is not trustworthy; families.run sizes, fills and
            # charges costs explicitly and produced every reliable number here.
            payload["measured"] = specmeasure.measure(
                spec, timeframe=str(spec.get("timeframe") or "15"))
            payload["measured_by"] = "families.run (family harness)"
        return _json(payload)'''

IMPORT_OLD = '''from vision_lab import (areas, config, doctrine, families, genstrategy, loop,
                        pine_ingest, research, review,
                        selfdev as selfdev_mod, showcase, sources, watch)  # noqa: E402'''

IMPORT_NEW = '''from vision_lab import (areas, config, doctrine, families, genstrategy, loop,
                        pine_ingest, research, review, specmeasure,
                        selfdev as selfdev_mod, showcase, sources, watch)  # noqa: E402'''


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "specmeasure.measure" in src:
        print("already patched")
        return 0
    if OLD not in src:
        print("ANCHOR NOT FOUND in make_pine - aborting")
        return 1
    src = src.replace(OLD, NEW, 1)
    if IMPORT_OLD in src:
        src = src.replace(IMPORT_OLD, IMPORT_NEW, 1)
    else:
        print("WARNING: import line not matched; adding a local import")
        src = src.replace("def make_pine(args: dict, **_) -> str:\n",
                          "def make_pine(args: dict, **_) -> str:\n"
                          "    from vision_lab import specmeasure\n", 1)
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("patched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
