"""Patch: move the supertrend check after premise_line is defined."""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "genstrategy.py"

BROKEN = '''    # supertrend is a two-value tuple, so it is declared separately
    if re.search(r"\\bst_dir\\b", premise_line) and not re.search(
            r"^\\[st_val, st_dir\\]\\s*=", text, re.MULTILINE):
        decls.append(_SUPERTREND.strip())
'''

FIXED_MARK = "    if decls:"


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if BROKEN not in src:
        print("broken block not found - inspecting")
        print("has st_dir check:", "st_dir" in src)
        return 1
    src = src.replace(BROKEN, "", 1)
    # re-insert immediately before the `if decls:` that consumes them
    fix = '''    # supertrend is a two-value tuple, declared separately (after premise_line exists)
    if re.search(r"\\bst_dir\\b", premise_line or "") and not re.search(
            r"^\\[st_val, st_dir\\]\\s*=", text, re.MULTILINE):
        decls.append(_SUPERTREND.strip())
'''
    src = src.replace(FIXED_MARK, fix + FIXED_MARK, 1)
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("moved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
