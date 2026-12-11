"""Patch: declare the supertrend helper when a premise references it."""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "genstrategy.py"

ANCHOR = '''        "vol_mult": 'input.float(1.5, "Volume multiple")',
    }'''

ADDITION = '''        "vol_mult": 'input.float(1.5, "Volume multiple")',
    }
    # supertrend is a two-value tuple, so it is declared separately
    if re.search(r"\\bst_dir\\b", premise_line) and not re.search(
            r"^\\[st_val, st_dir\\]\\s*=", text, re.MULTILINE):
        decls.append(_SUPERTREND.strip())'''


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "supertrend is a two-value tuple" in src:
        print("already patched")
        return 0
    if ANCHOR not in src:
        print("ANCHOR NOT FOUND")
        return 1
    src = src.replace(ANCHOR, ADDITION, 1)
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("patched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
