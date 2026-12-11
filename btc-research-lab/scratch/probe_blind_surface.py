"""How often does a 'plateau' verdict come from a probe that never walked the
family's own knob? Enumerate every distinct measured config, ask the surface two
questions (what it says now, and what it says once its declared grid is made to
contain the value the queue actually proposed), and count tier changes."""
import sys, json
sys.path.insert(0, '.')
from vision_lab import wf, loop, families

QUEUE = {"ha_trend": [1, 2, 3, 4, 5, 6, 8, 10, 13, 21],
         "bb_walk": None, "sma_cross": None, "ao_cross": None, "rsi_reversion": None}

rows = [json.loads(l) for l in open('data/research_registry.jsonl', encoding='utf-8') if l.strip()]
seen, out = set(), []
for r in rows:
    fam = r.get("family")
    if fam not in families.FAMILIES:
        continue
    res = loop.resolved(fam, r.get("params"))
    tf = str(r.get("timeframe"))
    k = (fam, tf, json.dumps(res, sort_keys=True), float(r.get("stop_atr") or 3.0))
    if k in seen:
        continue
    seen.add(k)
    axes = wf.PARAM_AXES.get(fam) or {}
    refused = {a: res.get(a) for a in axes
               if res.get(a) is not None and res.get(a) not in axes[a]}
    probe = wf.neighbours(fam, res, float(r.get("stop_atr") or 3.0))
    walked = sorted({p["axis"] for p in probe if "params" in p})
    out.append({"fam": fam, "tf": tf, "params": res, "stop": r.get("stop_atr"),
                "refused": refused, "walked": walked,
                "own_knob": any(a != "stop_atr" for a in walked)})
blind = [o for o in out if not o["own_knob"]]
print("distinct configs:", len(out), " blind (no own knob walked):", len(blind))
byfam = {}
for o in blind:
    byfam.setdefault(o["fam"], {"n": 0, "refused": set(), "tfs": set()})
    byfam[o["fam"]]["n"] += 1
    byfam[o["fam"]]["tfs"] |= {o["tf"]}
    for a, v in o["refused"].items():
        byfam[o["fam"]]["refused"].add((a, v))
for f, v in sorted(byfam.items(), key=lambda kv: -kv[1]["n"]):
    print("  %-16s %4d configs  declared=%s" % (f, v["n"], wf.PARAM_AXES.get(f)))
    print("      own values not on the grid: %s" % sorted(v["refused"])[:10] if v["refused"] else "      no axis declared at all")
json.dump(out, open('scratch/blind_surface.json', 'w'), indent=1)
