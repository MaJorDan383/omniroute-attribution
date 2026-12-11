import glob, json, os
root = r"C:\Users\MaJor\AppData\Local\hermes\plugins\btc-research-lab\data"
rows = []
for p in sorted(glob.glob(os.path.join(root, "*.meta.json"))):
    m = json.loads(open(p, encoding="utf-8").read())
    pi = m.get("pionex") or {}
    rows.append({
        "file": os.path.basename(p).replace(".meta.json", ""),
        "spliced": pi.get("spliced"),
        "rows": pi.get("rows"),
        "overlap_bars": pi.get("overlap_bars"),
        "overlap_diff_pct": pi.get("overlap_diff_pct"),
        "covers_days": pi.get("covers_days"),
        "updated": m.get("updated"),
        "reason": pi.get("reason"),
    })
for r in rows:
    print(f"{r['file'][:34]:34s} spliced={str(r['spliced']):5s} n={str(r['overlap_bars']):5s} "
          f"diff={str(r['overlap_diff_pct']):8s} cov={str(r['covers_days']):7s} {r['updated']} {r['reason'] or ''}")
print()
print("count:", len(rows),
      "spliced:", sum(1 for r in rows if r["spliced"]),
      "refused:", sum(1 for r in rows if r["spliced"] is False))
