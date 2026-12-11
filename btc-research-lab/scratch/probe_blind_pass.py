"""Count configs whose surface verdict is currently a PASS produced by a probe
that never moved a single one of the family's own knobs.

Cheap proxy first: which (family, params) cells read plateau=True today, and is
the probe blind? Run only for cells whose owner value falls off the declared grid
(the 270 found) plus the four axis-less families, on the timeframe they were
measured at, because a full sweep of 1,131 configs is not affordable here."""
import sys, json
sys.path.insert(0, '.')
from vision_lab import wf, loop, families, data

rows = [json.loads(l) for l in open('data/research_registry.jsonl', encoding='utf-8') if l.strip()]
WANT = (("ha_trend", ["1", "8", "10", "13", "21"]),
        ("bb_walk", None),
        ("liquidity_sweep", None), ("grid_fade", None))
seen, todo = set(), []
for r in rows:
    fam = r.get("family")
    if fam not in ("ha_trend", "bb_walk", "liquidity_sweep", "grid_fade"):
        continue
    res = loop.resolved(fam, r.get("params"))
    key = (fam, str(r["timeframe"]), json.dumps(res, sort_keys=True))
    if key in seen:
        continue
    seen.add(key)
    if fam == "ha_trend" and str(res.get("n")) not in ("1", "8", "10", "13", "21"):
        continue
    todo.append({"fam": fam, "tf": str(r["timeframe"]), "params": res,
                 "stop": float(r.get("stop_atr") or 3.0)})
print("cells to probe:", len(todo))

cache = {}
for c in todo:
    tf = c["tf"]
    if tf in ("D", "W", "M", "1"):
        continue
    if tf not in cache:
        cache[tf] = data.load_csv(data.fetch("BTCUSDT", tf, 400))
    bars = cache[tf]
    s = wf.surface(bars, c["fam"], c["params"], c["stop"])
    walked = sorted({p["axis"] for p in s.get("points") or []})
    blind = not any(a != "stop_atr" for a in walked)
    if s.get("plateau") is True:
        print("PASS  %-15s %-3s %-42s blind=%-5s walked=%s support=%s retention=%s"
              % (c["fam"], tf, json.dumps(c["params"]), blind, walked,
                 s.get("support"), s.get("retention")))
