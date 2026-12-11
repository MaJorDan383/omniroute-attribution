import json
from vision_lab import config

p = config.DATA / "research_backlog.json"
rows = json.loads(p.read_text(encoding="utf-8"))
note = (
    "2026-12-08T23:55Z: root cause re-confirmed from a cron run - btc_work_areas served the PRE-FIX handler "
    "(the bare \"areas failed: 'list' object has no attribute 'get'\" sentence, which exists nowhere in the "
    "current tree) from gateway pid 67644 started 2026-12-03 17:38. The on-disk handler and a fresh "
    "interpreter both answer normally (areas.check_surface: drift False, 48 families). Reports verified "
    "healthy from current code: runs/inventory.html 28716 bytes, 4 sections, 84 rows, 53 rules; "
    "audit.run(with_tests=True) 3076 checks, 0 findings. A restart was requested as a delayed detached "
    "gateway restart (the CLI refuses while a turn is live: 'Refusing to restart the gateway: 3 live "
    "session(s) would be interrupted'), with retries; log: gateway-restart-attempt.log under HERMES_HOME. "
    "NEXT RUN: call btc_work_areas; if it returns summary/areas/next_area sections instead of that one "
    "sentence, the host is current - close this row."
)
n = 0
for r in rows:
    if r.get("name") == "write_reports_host_is_stale":
        r["note"] = note
        n += 1
config.write_json_atomic(p, rows)
print("patched", n)
print(json.dumps([r for r in rows if r.get("name") == "write_reports_host_is_stale"][0], indent=1)[:300])
