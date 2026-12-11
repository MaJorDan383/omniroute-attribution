"""Wire quantpedia + methodology into the CLI (subcommand pattern: parser + cmd_fn)."""
from pathlib import Path

CLI = Path("vision_lab/cli.py")
src = CLI.read_text(encoding="utf-8")

# --- 1. command functions, inserted before cmd_data
CMD_ANCHOR = "def cmd_data(args) -> int:"
if CMD_ANCHOR not in src:
    raise SystemExit("CMD ANCHOR NOT FOUND")

FUNCS = '''def cmd_catalogue(args) -> int:
    """Screened published strategies, showing who was dropped and why."""
    from vision_lab import quantpedia

    if args.refresh or not quantpedia.load().get("records"):
        got = quantpedia.fetch()
        if not got.get("ok"):
            print("fetch failed: %s (using the cached copy)" % got.get("why"))
    res = quantpedia.candidates(min_sharpe=args.min_sharpe, limit=args.limit)
    sc = res["screened"]
    if not sc["screened"]:
        print("no catalogue yet: run `lab.py catalogue --refresh`")
        return 1
    print("SCREENED FROM %d PUBLISHED STRATEGIES (fetched %s)"
          % (sc["screened"], res.get("fetched") or "unknown"))
    print("kept %d: Sharpe >= %.1f, costs included, %d+ years"
          % (sc["passed"], sc["bar"]["min_sharpe"], sc["bar"]["min_years"]))
    d = sc["dropped"]
    print("dropped %d (no Sharpe %d, Sharpe too low %d, costs excluded %d, too short %d)"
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


def cmd_method(args) -> int:
    """Which sources and methods actually produced survivors."""
    from vision_lab import methodology

    if args.what == "note":
        if not (args.source or args.method):
            print("a note needs --source or --method")
            return 2
        methodology.record(args.source, args.method or "", leads=args.leads,
                           tested=args.tested, survivors=args.survivors,
                           note=args.note)
        print("recorded: %s / %s  leads %d survivors %d"
              % (args.source or "-", args.method or "-", args.leads, args.survivors))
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
            print("%-56s conf %.2f  (%d samples)" % (b["claim"][:56],
                                                    b["confidence"] or 0,
                                                    b["samples"] or 0))
            print("    %s" % (b["evidence"] or "")[:110])
        return 0
    if args.what == "methods":
        rows = methodology.ranking("methods")
        if not rows:
            print("no methods judged yet")
        for r in rows:
            print("  %-22s leads %3d survivors %2d yield %s"
                  % (r["name"], r["leads"], r["survivors"],
                     "n/a" if r["yield"] is None else "%.3f" % r["yield"]))
        return 0
    st = methodology.status()
    print("sources %d | methods %d | beliefs %d | updated %s"
          % (st["sources"], st["methods"], st["beliefs"], st["updated"] or "never"))
    for r in st["ranking"]:
        print("  %-16s leads %3d survivors %2d yield %s"
              % (r["name"], r["leads"], r["survivors"],
                 "n/a" if r["yield"] is None else "%.3f" % r["yield"]))
    print()
    for i, s in enumerate(st["plan"], 1):
        print("  plan %d: %-16s %-10s %s" % (i, s["source"], s["action"], s["why"]))
    return 0


'''
src = src.replace(CMD_ANCHOR, FUNCS + CMD_ANCHOR, 1)

# --- 2. parsers, before the final parse_args
PARSE_ANCHOR = "    args = ap.parse_args(argv)"
PARSERS = '''    qp = sub.add_parser("catalogue",
                        help="screened published strategies, by evidence quality")
    qp.add_argument("--refresh", action="store_true", help="re-fetch from Quantpedia")
    qp.add_argument("--limit", type=int, default=10)
    qp.add_argument("--min-sharpe", type=float, default=0.8)
    qp.set_defaults(func=cmd_catalogue)

    mt = sub.add_parser("method", help="which sources and methods actually pay")
    mt.add_argument("what", nargs="?", default="status",
                    choices=("status", "plan", "sources", "methods", "beliefs", "note"))
    mt.add_argument("--source", default="")
    mt.add_argument("--method", default="")
    mt.add_argument("--leads", type=int, default=0)
    mt.add_argument("--tested", type=int, default=0)
    mt.add_argument("--survivors", type=int, default=0)
    mt.add_argument("--note", default="")
    mt.set_defaults(func=cmd_method)

'''
if PARSE_ANCHOR not in src:
    raise SystemExit("PARSE ANCHOR NOT FOUND")
src = src.replace(PARSE_ANCHOR, PARSERS + PARSE_ANCHOR, 1)

CLI.write_text(src, encoding="utf-8", newline="")
print("cli wired")
