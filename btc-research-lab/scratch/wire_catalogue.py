"""Wire quantpedia + methodology into the CLI so the loop can use them."""
from pathlib import Path

CLI = Path("vision_lab/cli.py")
src = CLI.read_text(encoding="utf-8")

# 1) new subcommands, inserted before the final dispatch
ANCHOR = '    ex = sub.add_parser("experiment", help="run one family experiment and record it")'
if ANCHOR not in src:
    raise SystemExit("ANCHOR NOT FOUND")

NEW = '''    qp = sub.add_parser("catalogue",
                        help="screened published strategies, by evidence quality")
    qp.add_argument("--refresh", action="store_true", help="re-fetch from Quantpedia")
    qp.add_argument("--limit", type=int, default=10)
    qp.add_argument("--min-sharpe", type=float, default=0.8)

    mt = sub.add_parser("method", help="which sources and methods actually pay")
    mt.add_argument("what", nargs="?", default="status",
                    choices=("status", "plan", "sources", "methods", "beliefs", "note"))
    mt.add_argument("--source", default="")
    mt.add_argument("--method", default="")
    mt.add_argument("--leads", type=int, default=0)
    mt.add_argument("--tested", type=int, default=0)
    mt.add_argument("--survivors", type=int, default=0)
    mt.add_argument("--note", default="")

'''
src = src.replace(ANCHOR, NEW + ANCHOR, 1)

# 2) dispatch
DISPATCH_ANCHOR = '    if args.cmd == "experiment":'
if DISPATCH_ANCHOR not in src:
    raise SystemExit("DISPATCH ANCHOR NOT FOUND")

DISPATCH = '''    if args.cmd == "catalogue":
        from vision_lab import quantpedia
        if args.refresh or not quantpedia.load().get("records"):
            got = quantpedia.fetch()
            if not got.get("ok"):
                print("fetch failed: %s" % got.get("why"))
        res = quantpedia.candidates(min_sharpe=args.min_sharpe, limit=args.limit)
        sc = res["screened"]
        print("SCREENED FROM %d PUBLISHED STRATEGIES" % sc["screened"])
        print("kept %d: Sharpe >= %.1f, costs included, %d+ years"
              % (sc["passed"], sc["bar"]["min_sharpe"], sc["bar"]["min_years"]))
        d = sc["dropped"]
        print("dropped %d (no Sharpe %d, too low %d, costs excluded %d, too short %d)"
              % (sum(d.values()), d["no_sharpe"], d["sharpe_too_low"],
                 d["costs_excluded"], d["too_short"]))
        print()
        for c in res["candidates"]:
            print("%-44s Sharpe %.2f  %5.1f%%/yr  DD %5.1f%%  %2dy  -> %s"
                  % ((c["name"] or "")[:44], c["sharpe"] or 0, c["per_year_pct"] or 0,
                     c["max_dd_pct"] or 0, c["years"] or 0, c["crypto_family"]))
        print()
        print("these are LEADS, not results: none has been measured on this venue yet")
        return 0

    if args.cmd == "method":
        from vision_lab import methodology
        if args.what == "note":
            if not (args.source or args.method):
                print("method note needs --source or --method")
                return 2
            methodology.record(args.source, args.method or "", leads=args.leads,
                               tested=args.tested, survivors=args.survivors,
                               note=args.note)
            print("recorded")
            return 0
        if args.what == "plan":
            for i, st in enumerate(methodology.plan(), 1):
                print("%d. %-18s %-10s %s" % (i, st["source"], st["action"], st["why"]))
            return 0
        if args.what == "beliefs":
            rows = methodology.beliefs()
            if not rows:
                print("no beliefs recorded yet")
            for b in rows:
                print("%-58s %.2f  (%d samples)" % (b["claim"][:58],
                                                   b["confidence"], b["samples"]))
                print("    %s" % b["evidence"][:110])
            return 0
        st = methodology.status()
        print("sources %d | methods %d | beliefs %d | updated %s"
              % (st["sources"], st["methods"], st["beliefs"], st["updated"]))
        for r in st["ranking"]:
            print("  %-16s leads %3d survivors %2d yield %s"
                  % (r["name"], r["leads"], r["survivors"],
                     "n/a" if r["yield"] is None else "%.3f" % r["yield"]))
        print()
        for i, s in enumerate(st["plan"], 1):
            print("  plan %d: %-16s %-10s %s" % (i, s["source"], s["action"], s["why"]))
        return 0

'''
src = src.replace(DISPATCH_ANCHOR, DISPATCH + DISPATCH_ANCHOR, 1)

CLI.write_text(src, encoding="utf-8", newline="")
print("cli wired")
