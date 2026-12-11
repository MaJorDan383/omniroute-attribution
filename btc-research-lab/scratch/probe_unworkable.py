"""Would selfdev.verify refuse the work the queue handed execution-model?"""
import sys

sys.path.insert(0, r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab")
from vision_lab import areas

CASES = {
    "pionex_splice_audit (queued, execution-model)": ["vision_lab/venue.py"],
    "stopfill_in_registry (queued, execution-model)": ["vision_lab/research.py"],
    "splice fix, as execution-model would write it": ["vision_lab/venue.py",
                                                      "tests_regress.py",
                                                      "CHANGELOG.md"],
}

for label, files in CASES.items():
    r = areas.check_isolation("execution-model", files)
    print(f"{label:46s} ok={r['ok']}  violations={r['violations']}")

print()
print("documented by the lab itself (backlog note, 2026-12-01):")
print('  "The blocker is ownership: run_one lives in research.py, outside execution-model."')
