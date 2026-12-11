"""Pin the cost-model freeze, the tick budget, and the epoch report."""
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "tests_regress.py"

TEST = '''# ------------- 5t the yardstick is versioned, the tick is budgeted, epochs are visible
def test_cost_model_and_budget() -> None:
    """A changing ruler and an unbudgeted tick are the two ways this lab loses trust.

    * the cost model must carry a version and every row must be stamped, or results
      measured hours apart are silently incomparable;
    * the tick must finish inside the wrapper's timeout, or it is killed mid-write and
      loses the measurements it had already made.
    """
    import inspect
    import time as _time

    from vision_lab import costmodel, families, inventory, tick

    check("cost:versioned", isinstance(costmodel.version(), str) and costmodel.version(),
          "the cost model has no version")
    fam_src = inspect.getsource(families.run)
    check("cost:stamps-version", '"cost_model": costmodel.version()' in fam_src,
          "measurements do not record which cost model produced them")

    e = inventory.epochs()
    check("cost:epoch-report", "current" in e and "by_epoch" in e,
          "the registry cannot report which epochs its rows belong to")
    check("cost:epoch-note-is-sentence", "cost definition" in inventory.epoch_note()
          or "cost model" in inventory.epoch_note(),
          "the epoch note is not readable: %r" % inventory.epoch_note()[:80])

    # the tick must be budgeted and must do measurement first
    tick_src = inspect.getsource(tick.main)
    check("tick:has-budget", "_remaining(" in tick_src, "the tick has no time budget")
    check("tick:measures-before-network",
          tick_src.index("loop.tick(") < tick_src.index("sources.digest("),
          "network work runs before measurement, so it can starve it")
    check("tick:skips-when-late", "skipped source sweep" in tick_src
          or "skipped subtitle mining" in tick_src,
          "optional work does not check the clock")

    # and it must actually finish comfortably inside the wrapper's limit
    wrapper = Path.home() / "AppData" / "Local" / "hermes" / "scripts" / "btc_loop_tick.py"
    if wrapper.exists():
        text = wrapper.read_text(encoding="utf-8")
        check("tick:wrapper-has-headroom", "timeout=275" in text,
              "the wrapper timeout was not raised above the tick's own budget")


'''

ANCHOR = "# ---------------- 5q a spec is measured by the harness"
REGISTER = "        test_timeframe_policy()"


def main() -> int:
    src = TESTS.read_text(encoding="utf-8")
    if "test_cost_model_and_budget" in src:
        print("already pinned")
        return 0
    src = src.replace(ANCHOR, TEST + ANCHOR, 1)
    src = src.replace(REGISTER, REGISTER + "\n        test_cost_model_and_budget()", 1)
    TESTS.write_text(src, encoding="utf-8", newline="")
    print("pinned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
