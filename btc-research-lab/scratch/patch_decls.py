"""Patch: declare the short input names the condition vocabulary needs.

The plan_premise shell declares the template's own inputs (emaFastLen, rsiLen,
emaSlowLen...). The generated premise uses a different vocabulary (fast, slow,
rsi_len, bb_k, don_len, vol_mult). Pine has no forward references, so those must be
declared before the premise line uses them, and only when actually referenced.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vision_lab" / "genstrategy.py"

ANCHOR = '    text = "\\n".join(lines)'

ADDITION = '''
    # Inputs the condition vocabulary references but the shell does not declare.
    # Pine has no forward references, so they must be declared before the premise line
    # that uses them, and only when that premise actually mentions them.
    needed = {
        "fast": 'input.int(9, "Fast")',
        "slow": 'input.int(21, "Slow")',
        "rsi_len": 'input.int(14, "RSI length")',
        "rsi_low": 'input.int(30, "RSI low")',
        "rsi_high": 'input.int(70, "RSI high")',
        "bb_len": 'input.int(20, "Bands length")',
        "bb_k": 'input.float(2.0, "Bands width")',
        "don_len": 'input.int(20, "Channel length")',
        "vol_len": 'input.int(20, "Volume average")',
        "vol_mult": 'input.float(1.5, "Volume multiple")',
    }
    premise_line = next((ln for ln in lines if ln.startswith("premise = ")), "")
    decls = []
    for var, expr in needed.items():
        if re.search(r"\\b%s\\b" % var, premise_line) and not re.search(
                r"^%s\\s*=" % var, text, re.MULTILINE):
            decls.append("%s = %s" % (var, expr))
    if decls:
        text = text.replace("premise = ", "\\n".join(decls) + "\\n\\npremise = ", 1)
'''


def main() -> int:
    src = TARGET.read_text(encoding="utf-8")
    if "Inputs the condition vocabulary references" in src:
        print("already patched")
        return 0
    if ANCHOR not in src:
        print("ANCHOR NOT FOUND - aborting rather than guessing")
        return 1
    src = src.replace(ANCHOR, ANCHOR + ADDITION, 1)
    TARGET.write_text(src, encoding="utf-8", newline="")
    print("patched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
