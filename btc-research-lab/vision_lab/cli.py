"""vision-lab CLI: chart read -> Pine -> compiler check -> PineForge -> verdict.

Run with the engine interpreter (it carries pineforge-codegen):
  C:\\Users\\MaJor\\pineforge-engine\\.venv\\Scripts\\python.exe -m vision_lab.cli run <hyp.json>
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import (build, charts, config, data, engine, metrics, pine, report, research,
               review, schema, score, validate)

TEMPLATES = ("plan_absolute", "plan_premise")


# ------------------------------------------------------------------ helpers
def _ts(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")


def _ensure_feed(hyp: dict, days: int) -> tuple[Path, list[dict]]:
    csv_path = data.fetch(hyp["symbol"], hyp["interval"], days)
    bars = data.load_csv(csv_path)
    if len(bars) < 300:
        raise RuntimeError(f"only {len(bars)} bars in {csv_path}; widen --days")
    return csv_path, bars


def _validation_cache(source: str, cache_file: Path) -> dict:
    import hashlib
    digest = hashlib.sha256(source.encode()).hexdigest()
    if cache_file.exists():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        if cached.get("digest") == digest:
            cached["cached"] = True
            return cached
    result = validate.validate_source(source)
    result["digest"] = digest
    cache_file.write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


# ------------------------------------------------------------------ commands
def cmd_copytrade(args) -> int:
    """Wallets whose trades are worth mirroring, screened and measured.

    Shows the leaderboard's claim beside the ledger's answer, because they disagree: the
    wallet that prompted this module read +496% for the month on the leaderboard while its
    own 889 fills summed to -$21,954.
    """
    from vision_lab import copytrade

    if args.wallet:
        verdict = copytrade.screen(args.wallet.lower())
        rec = verdict.get("record") or {}
        print("WALLET %s" % verdict["address"])
        print("  history        %s days" % verdict["history_days"])
        cap = verdict.get("capital")
        print("  capital        %s" % (("%.0f" % cap) if cap else "unknown"))
        rr = verdict.get("realised_return")
        print("  realised return%s"
              % ((" %+.0f%%" % (rr * 100)) if rr is not None else " unmeasurable"))
        print("  drawdown       %s%%" % (round((verdict.get("alltime_drawdown") or 0) * 100)))
        print("  closed trades  %s" % rec.get("trades"))
        print("  win rate       %s%%" % round((rec.get("win_rate") or 0) * 100))
        print("  net after fees %+.0f" % (rec.get("pnl_after_fees") or 0))
        print("  verdict        %s" % ("PASSES the screen" if verdict["passes"]
                                       else "does not pass"))
        for why in verdict.get("reasons") or []:
            print("    - %s" % why)
        return 0

    res = copytrade.candidates(top=args.top, want=args.want)
    print("COPY-TRADE SCREEN (%s)" % res["checked"])
    print("  leaderboard rows %d | eligible %d | probed %d | kept %d"
          % (res["leaderboard_rows"], res["eligible"], res["probed"], res["kept"]))
    if not res["candidates"]:
        print()
        print("  none passed: a year of history, a realised profit after fees, and a")
        print("  drawdown under %.0f%%. That is the honest answer today, not a failure."
              % (copytrade.MAX_DRAWDOWN * 100))
        return 0
    print()
    print("  %-14s %6s %9s %10s %7s %6s %12s %6s"
          % ("address", "days", "real_ret", "capital", "trades", "win%", "net_after_fee", "dd%"))
    for c in res["candidates"]:
        r = c.get("record") or {}
        print("  %-14s %6.0f %8.0f%% %10.0f %7d %5.0f%% %12.0f %5.0f%%"
              % (c["address"][:12], c["history_days"],
                 (c.get("realised_return") or 0) * 100, c.get("capital") or 0,
                 r.get("trades") or 0, (r.get("win_rate") or 0) * 100,
                 r.get("pnl_after_fees") or 0,
                 (c.get("alltime_drawdown") or 0) * 100))
    print()
    print("  realised_return is PnL over the capital actually committed, so a deposit")
    print("  cannot inflate it. A mirror pays the round trip and one bar of lag on top.")
    return 0


def cmd_catalogue(args) -> int:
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
            print("  %-22s leads %3d tested %3d survivors %2d yield %s"
                  % (r["name"], r["leads"], r.get("tested", 0), r["survivors"],
                     "n/a" if r["yield"] is None else "%.3f" % r["yield"]))
        return 0
    st = methodology.status()
    print("sources %d | methods %d | beliefs %d | updated %s"
          % (st["sources"], st["methods"], st["beliefs"], st["updated"] or "never"))
    if st["ranking"]:
        print("  %-16s %5s %6s %9s %7s" % ("source", "leads", "tested", "survivors", "yield"))
        for r in st["ranking"]:
            print("  %-16s %5d %6d %9d %7s"
                  % (r["name"], r["leads"], r.get("tested", 0), r["survivors"],
                     "n/a" if r["yield"] is None else "%.3f" % r["yield"]))
    print()
    for i, s in enumerate(st["plan"], 1):
        print("  plan %d: %-16s %-10s %s" % (i, s["source"], s["action"], s["why"]))
    return 0


def cmd_data(args) -> int:
    csv_path = data.fetch(args.symbol, args.interval, args.days)
    bars = data.load_csv(csv_path)
    print(f"{csv_path.name}: {len(bars)} bars  {_ts(bars[0]['t'])} -> {_ts(bars[-1]['t'])}")
    return 0


def cmd_new(args) -> int:
    csv_path, bars = _ensure_feed({"symbol": args.symbol, "interval": args.interval}, args.days)
    hyp = {"id": args.id or f"{data.perp_symbol(args.symbol).lower()}-{args.interval}-{args.as_of[:10]}",
           "symbol": args.symbol, "interval": args.interval, "as_of": args.as_of,
           "chart_image": args.chart_image or "", "notes": "",
           "plans": [{"name": "plan-1", "direction": "long", "entry_zone": [0, 0],
                      "stop": 0, "targets": [0, 0], "max_bars": 96}]}
    out = Path(args.out)

    # step 1 of the pipeline: capture the picture the read is made from
    if not args.no_chart and not hyp["chart_image"]:
        try:
            info = charts.capture(args.symbol, args.interval, out.with_suffix(".png"))
            hyp["chart_image"] = info["path"]
            print(f"[chart] {info['path']} ({info['bytes'] // 1024} KB)")
        except Exception as exc:  # capture must not block the scaffold
            print(f"[chart] capture failed ({exc}); fill chart_image by hand")

    ctx = schema.signal_context(hyp, bars)
    out.write_text(json.dumps(hyp, indent=1), encoding="utf-8")
    print(f"scaffold -> {out}")
    print(f"context @ {hyp['as_of']}: close {ctx['close']:.1f} ATR {ctx['atr']:.1f} "
          f"RSI {ctx['rsi']:.1f} EMA20 {ctx['ema20']:.1f} EMA50 {ctx['ema50']:.1f} "
          f"EMA200 {ctx['ema200']:.1f} rangePos {ctx['range_pos']:.2f}")
    print("Next: read the chart, fill direction/entry_zone/stop/targets, then `run`.")
    return 0


def cmd_chart(args) -> int:
    out = Path(args.out)
    info = charts.capture(args.symbol, args.interval, out)
    print(f"{info['path']}  {info['bytes'] // 1024} KB  {info['symbol']} {info['interval']}")
    return 0


def run_hypothesis(hyp_path: str, days: int = 720, do_validate: bool = True) -> dict:
    t0 = time.time()
    hyp = schema.load(hyp_path)
    fp = schema.fingerprint(hyp)
    run_dir = config.RUNS / f"{hyp['id']}-{fp}"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "hypothesis.json").write_text(json.dumps(hyp, indent=1), encoding="utf-8")

    csv_path, bars = _ensure_feed(hyp, days)
    ctx = schema.signal_context(hyp, bars)
    print(f"[1/4] data   {csv_path.name}  {len(bars)} bars  signal bar {_ts(ctx['bar_time'])}  "
          f"close {ctx['close']:.1f} ATR {ctx['atr']:.1f}")

    builds = {name: build.build(name) for name in TEMPLATES}
    print(f"[2/4] engine {', '.join(f'{k}={v.name}' for k, v in builds.items())}")

    validation: dict = {}
    if do_validate:
        source = pine.archive_source(hyp, "plan_premise")
        validation = _validation_cache(source, config.BUILDS / "pine_check.json")
        chk = validation.get("check", {})
        ctrl = validation.get("negative_control", {})
        print(f"[3/4] pine   compiled={chk.get('compiled')} errors={chk.get('error_count')} "
              f"negative-control={'ok' if ctrl.get('ok') else 'FAILED'}"
              f"{' (cached)' if validation.get('cached') else ''}")
        (run_dir / "pine").mkdir(exist_ok=True)
        (run_dir / "pine" / "plan_premise.pine").write_text(source, encoding="utf-8")
        if not chk.get("compiled"):
            raise RuntimeError(f"generated Pine does not compile: {chk.get('errors')}")
    else:
        print("[3/4] pine   skipped (--no-validate)")

    variants: list[dict] = []
    for plan in hyp["plans"]:
        geo = schema.geometry(plan, ctx)
        prem = schema.premise_of(hyp, plan, ctx)
        stem = plan["name"].replace(" ", "_")

        abs_inputs = pine.absolute_inputs({**plan, "_interval": hyp["interval"]}, ctx)
        abs_run = engine.run(builds["plan_absolute"], "plan_absolute", csv_path,
                             abs_inputs, run_dir / f"{stem}_absolute.csv")
        abs_trades = metrics.annotate_r(abs_run["trades"], bars, {"stop_px": plan["stop"]}, "absolute")
        abs_stats = metrics.stats(abs_trades)
        variants.append({"plan": plan["name"], "variant": "this exact trade",
                         "note": "the levels taken once, as called", **abs_stats})

        pre_inputs = pine.premise_inputs(plan, ctx, geo, prem, use_filters=True)
        pre_run = engine.run(builds["plan_premise"], "plan_premise", csv_path,
                             pre_inputs, run_dir / f"{stem}_premise.csv")
        pre_trades = metrics.annotate_r(pre_run["trades"], bars, {"stop_atr": geo["stop_atr"]}, "premise")
        pre_stats = metrics.stats(pre_trades)
        variants.append({"plan": plan["name"], "variant": "this setup, over history",
                         "note": f"{sum(1 for f in pre_stats.get('folds', []) if f['sum_r'] > 0)}"
                                 f"/{len(pre_stats.get('folds', []))} folds positive",
                         **pre_stats})

        null_inputs = pine.premise_inputs(plan, ctx, geo, prem, use_filters=False)
        null_run = engine.run(builds["plan_premise"], "plan_premise", csv_path,
                              null_inputs, run_dir / f"{stem}_null.csv")
        null_trades = metrics.annotate_r(null_run["trades"], bars, {"stop_atr": geo["stop_atr"]}, "premise")
        null_stats = metrics.stats(null_trades)
        variants.append({"plan": plan["name"], "variant": "random timing (control)",
                         "note": "same stop and targets, random entry", **null_stats})

        variants[-2]["note"] = metrics.compare(pre_stats, null_stats)
        if abs_stats.get("trades"):
            variants[-3]["note"] = (f"{abs_stats['sum_r']:+.2f}R on the called trade ({_ts(abs_trades[0]['entry_t'])})")

        (run_dir / f"{stem}_premise_trades.json").write_text(
            json.dumps(pre_trades[:400], indent=1), encoding="utf-8")

    primary = next((v for v in variants if v["variant"] == "this setup, over history"), variants[0])
    t_range = (bars[0]["t"], bars[-1]["t"])
    bh = metrics.buy_and_hold(bars, *t_range)

    elapsed = time.time() - t0
    result = {
        "hypothesis": {k: v for k, v in hyp.items() if not k.startswith("_")},
        "fingerprint": fp,
        "context": ctx,
        "variants": variants,
        "primary": primary,
        "validation": validation,
        "data": {"source": csv_path.name, "bars": len(bars), "venue": config.PROXY_VENUE,
                 "start": _ts(bars[0]["t"]), "end": _ts(bars[-1]["t"]),
                 "buy_hold_pct": bh.get("return_pct")},
        "costs": {"taker_pct": config.TAKER_FEE_PCT, "capital": config.INITIAL_CAPITAL,
                  "margin": config.MARGIN_PCT},
        "elapsed": f"{elapsed:.1f}s",
    }
    (run_dir / "metrics.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    report.write(result, run_dir / "report.html")

    for v in variants:
        score.append({
            "id": hyp["id"], "fingerprint": fp, "plan": v["plan"], "variant": v["variant"],
            "symbol": hyp["symbol"], "interval": hyp["interval"], "as_of": hyp["as_of"],
            "trades": v.get("trades", 0), "expectancy_r": v.get("expectancy_r"),
            "win_rate": v.get("win_rate"), "sum_r": v.get("sum_r"),
            "profit_factor": v.get("profit_factor"), "max_dd_pct": v.get("max_dd_pct"),
            "folds": v.get("folds"), "run_dir": str(run_dir),
        })

    print(f"[4/4] done   {run_dir}")
    _print_table(hyp, variants, result)
    return result


def _print_table(hyp: dict, variants: list[dict], result: dict) -> None:
    print()
    print(f"{'plan':22s} {'variant':24s} {'n':>5s} {'win%':>6s} {'expR':>7s} "
          f"{'PF':>6s} {'sumR':>7s} {'DD%':>6s}  read")
    for v in variants:
        pf = v.get("profit_factor")
        print(f"{v['plan'][:22]:22s} {v['variant'][:24]:24s} {v.get('trades', 0):5d} "
              f"{v.get('win_rate', 0):6.1f} {v.get('expectancy_r', 0):+7.3f} "
              f"{(f'{pf:.2f}' if pf else '  -'):>6s} {v.get('sum_r', 0):+7.2f} "
              f"{v.get('max_dd_pct', 0):6.1f}  {v.get('note', '')[:52]}")
    d = result["data"]
    print(f"\ndata {d['source']} · {d['bars']} bars · {d['start']} → {d['end']} · "
          f"buy&hold {d['buy_hold_pct']}%")
    print(f"costs: taker {result['costs']['taker_pct']}% both legs, 1x exposure, $"
          f"{result['costs']['capital']:.0f} book · {result['elapsed']}")


def cmd_run(args) -> int:
    run_hypothesis(args.hypothesis, days=args.days, do_validate=not args.no_validate)
    return 0


def cmd_idea(args) -> int:
    """Record a researched idea (paper, blog, trader) into the backlog."""
    entry = research.add_idea(args.name, args.why, args.source)
    print("recorded idea: %s (%s) — backlog now %d"
          % (entry["name"], entry["status"], len(research.backlog())))
    return 0


def cmd_pine(args) -> int:
    """Generate, validate, build and run a Pine strategy from a JSON spec."""
    from . import genstrategy, plain, tvreport
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8")) if args.spec else {}
    if args.name:
        spec["name"] = args.name
    if not spec.get("entry"):
        print("a spec needs at least one entry condition; try --list")
        return 1
    source = genstrategy.pine_source(spec)
    v = genstrategy.validate_stages(source)
    print("TradingView compiler: compiled=%s errors=%s (control %s)"
          % (v.get("compiled"), v.get("errors"), v.get("control_ok")))
    if not v.get("compiled"):
        errs = (v.get("check") or {}).get("errors") or []
        for e in errs[:5]:
            print("  line %s: %s" % (e.get("line"), e.get("message")))
        return 1
    path = genstrategy.save(spec, source, v)
    print("saved: %s" % path)
    if args.no_run:
        return 0
    res = genstrategy.build_and_run(spec, source, timeframe=args.timeframe, days=args.days)
    print(json.dumps({k: res.get(k) for k in ("ok", "trades", "net", "win_rate",
                                              "avg_trade", "error")}, indent=1))
    return 0


def cmd_discover(args) -> int:
    """Walk GitHub / TradingView / papers / subtitles for new strategy ideas."""
    from . import plain, sources
    if args.status:
        print(json.dumps(sources.status(), indent=1))
        return 0
    out = sources.digest(max_new=args.max_new, hours=(0 if args.force else None))
    if out.get("throttled"):
        print("swept recently (%s); --force to sweep anyway" % out["throttled"])
        return 0
    for q in out.get("queued") or []:
        print("found: %s  <- %s" % (q["name"], q["source"]))
    for skip in out.get("skipped") or []:
        print("skipped: %s — %s" % (skip["what"], skip["why"]))
    for name, why in (out.get("unavailable") or {}).items():
        print("could not read %s: %s" % (name, why))
    if not out.get("queued"):
        print("nothing new this sweep")
    return 0



def cmd_confirm(args) -> int:
    """Measure a rule with and without higher-timeframe confirmation."""
    from . import confirm as confirm_mod, plain
    fam = args.family
    tf = str(args.timeframe)
    frames = [args.confirm] if args.confirm else list(confirm_mod.allowed_confirmations(tf))
    if not frames:
        print("%s cannot be confirmed: no slower timeframe is available" % tf)
        return 1
    for frame in frames:
        r = confirm_mod.measure(fam, tf, frame, ema_len=args.ema)
        if not r.get("ok"):
            print("%-10s +%-4s skipped: %s" % (fam, frame, r.get("why")))
            continue
        u, k = r["unfiltered"], r["confirmed"]
        print("%-10s %-3s confirmed by %-4s  %5d trades %s  ->  %5d trades %s  (kept %.0f%%)"
              % (fam, tf, frame, u["trades"], plain.per_trade(u["net_per_trade_usd"]),
                 k["trades"], plain.per_trade(k["net_per_trade_usd"]),
                 r["traded_share"] * 100))
    return 0




def cmd_trail(args) -> int:
    """Tune a rule's trailing stop and target on the cached bars."""
    from . import plain, research, trailer
    bars, _ = research._bars(str(args.timeframe), research.TIMEFRAMES.get(str(args.timeframe), 1500))
    import vision_lab.families as fam
    if args.family not in fam.FAMILIES:
        print("unknown rule %r; try: %s" % (args.family, ", ".join(sorted(fam.FAMILIES))))
        return 1
    fn, defaults = fam.FAMILIES[args.family]
    target = fn(bars, **defaults)
    fixed = trailer.simulate(bars, target, stop_atr=args.stop)
    print("%-14s %-4s  no trailer: %d trades, %s" % (
        args.family, args.timeframe, fixed["n"],
        plain.per_trade(fixed["net_usd"] / max(fixed["n"], 1))))
    tuned = trailer.tune(bars, target, stop_atr=args.stop)
    if not tuned.get("ok"):
        print("tuning failed: %s" % tuned.get("why"))
        return 1
    best = tuned["best"]
    print("best trailer (%d configurations tried): %s" % (tuned["tried"], best["cfg"]))
    print("  %d trades, won %.1f%%, %s" % (
        best["n"], best["win_rate"], plain.per_trade(best["net_per_trade"])))
    if tuned.get("runner_up"):
        print("  runner-up made %s — margin %+.3f" % (
            plain.per_trade(tuned["runner_up"]["net_per_trade"]),
            tuned["margin_over_runner_up"]))
    trailer.remember("%s:%s" % (args.family, args.timeframe), tuned)
    return 0


def cmd_sources(args) -> int:
    """Every rule by where the idea came from, and what it earned."""
    from . import config, sources_report
    if args.html:
        path = config.RUNS / "sources.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sources_report.board(), encoding="utf-8")
        print("sources report: %s" % path)
        return 0
    print(sources_report.text_report())
    return 0


def cmd_inventory(args) -> int:
    """What has actually been tested, and what it measured."""
    from . import config, inventory
    if args.html:
        path = config.RUNS / "inventory.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(inventory.board(), encoding="utf-8")
        print("inventory report: %s" % path)
        return 0
    print(inventory.text_report())
    return 0


def cmd_report(args) -> int:
    """Write the research report to HTML and say where it is."""
    from . import config, plain, showcase, sources
    rows = research.load()
    # Not a raw sort on money per trade: that ranking has no sample floor, so a
    # daily rule that placed ONE trade in six years once headlined the report at
    # "$41.89 a trade" while the nearest real reading had thousands of trades
    # (2026-12-03). showcase.closest applies the sample floor and the scalp shape
    # so this text, the dashboard and the board cannot disagree.
    pick = showcase.closest(rows)
    board = showcase.board(rows, sources.status())
    (config.RUNS / "board.html").write_text(board, encoding="utf-8")
    print("report: %s" % (config.RUNS / "board.html"))
    if pick["entry"] is not None:
        path = config.RUNS / "best.html"
        path.write_text(showcase.render(pick["entry"]), encoding="utf-8")
        print("closest to working (%s, %d trades behind it): %s"
              % (pick["basis"], pick["trades"], path))
        print(plain.verdict(pick["entry"]))
    else:
        print("no rule has been measured yet")
    return 0


def cmd_youtube(args) -> int:
    """Mine trading-channel subtitles for leads (never evidence)."""
    from . import youtube
    if args.status:
        print(json.dumps(youtube.status(), indent=1))
        return 0
    rows = youtube.digest(per_channel=args.per_channel,
                          hours=(0 if args.force else None))
    if not rows:
        print("no new leads (throttled, or the clip had no transcript)")
        return 0
    for r in rows:
        print("%s  <- %s" % (r["name"], r["source"]))
        print("   %s" % r["why"][:200])
    return 0


def cmd_wake(args) -> int:
    """Ask the cron monitor for an agent run on the next tick."""
    from . import monitor as monitor_mod
    nonce = monitor_mod.request_wake(args.reason or "cli")
    print("wake requested (nonce %d): the next cron tick will run the agent" % nonce)
    return 0


def cmd_work(args) -> int:
    """What the lab is doing now: live run, last changes, commits, queue."""
    from . import worklog
    return worklog.main(as_json=bool(getattr(args, "json", False)))


def cmd_monitor(args) -> int:
    """Print the cron monitor signature (see vision_lab/monitor.py)."""
    from . import monitor as monitor_mod
    return monitor_mod.main()


def cmd_tick(args) -> int:
    """One combined tick: live watcher + research work units (cron entry)."""
    from . import tick as tick_mod
    return tick_mod.main()


def cmd_watch(args) -> int:
    """Run the live watcher (silent unless a fresh signal fires)."""
    from . import watch as watch_mod
    argv = []
    if getattr(args, "status", False):
        argv.append("--status")
    if getattr(args, "force", False):
        argv.append("--force")
    return watch_mod.main(argv)


def cmd_loop(args) -> int:
    """Continuous research loop: one cheap tick (or several units per tick)."""
    import json
    from . import loop
    if args.pause:
        loop.pause(args.reason or "")
        print("research loop PAUSED (%s)" % (args.reason or "no reason given"))
        return 0
    if args.resume:
        loop.resume()
        print("research loop RESUMED")
        return 0
    if args.status:
        print(json.dumps(loop.status(), indent=1))
        return 0
    lines = []
    for _ in range(max(1, args.n)):
        state = loop.tick(autoship=False if args.no_autoship else None)
        line = loop.report(state)
        if line:
            lines.append(line)
        if state.get("skipped") or state.get("needs_idea") or state.get("candidate"):
            break
    print("\n".join(lines))
    return 0


def cmd_experiment(args) -> int:
    """Run one family/timeframe experiment and record it in the registry."""
    params = {}
    if args.params:
        for chunk in args.params.split(","):
            k, _, v = chunk.partition("=")
            try:
                v = int(v)
            except ValueError:
                try:
                    v = float(v)
                except ValueError:
                    v = v.strip()
            params[k.strip()] = v
    entry = research.run_one(args.family, args.timeframe, params or None,
                             stop_atr=args.stop_atr, days=args.days)
    if not entry.get("trades"):
        print(f"{args.family} {args.timeframe}: no trades — nothing recorded as a candidate")
        return 0
    print(f"{entry['verdict'].upper()}: {entry['family']} {entry['timeframe']}m "
          f"{entry['params']} stop {entry['stop_atr']}xATR")
    print(f"  {entry['trades']} trades · win {entry['win_rate']}% · avg {entry['avg_r']:+.3f}R · "
          f"PF {entry['profit_factor']} · net {entry['net_pct']}% · DD {entry['max_dd_pct']}% · "
          f"folds {entry['folds_positive']}/{entry['folds_total']} · worst {entry['worst_fold_r']:+.2f}R")
    return 0


def cmd_crossval(args) -> int:
    """Measure one rule config on independent symbols and grade the breadth."""
    from . import crossval
    params = {}
    if getattr(args, "params", ""):
        for chunk in args.params.split(","):
            k, _, v = chunk.partition("=")
            try:
                v = int(v)
            except ValueError:
                try:
                    v = float(v)
                except ValueError:
                    v = v.strip()
            params[k.strip()] = v
    res = crossval.validate(args.family, args.timeframe, params or None,
                            stop_atr=args.stop_atr, days=args.days)
    print(f"{res['label']}: {args.family} {args.timeframe}m {res['params']} "
          f"stop {res['stop_atr']}x")
    print(f"{'symbol':10s} {'n':>5s} {'win%':>6s} {'avgR':>7s} {'PF':>5s} {'folds':>7s} "
          f"{'worstR':>7s} {'net%':>8s}")
    for sym, r in res["symbols"].items():
        if not r.get("trades"):
            print(f"{sym:10s} {'0':>5s}  no trades")
            continue
        pf = r.get("profit_factor")
        folds = f"{r['folds_positive']}/{r['folds_total']}"
        print(f"{sym:10s} {r['trades']:5d} {r.get('win_rate', 0):6.1f} {r['avg_r']:+7.3f} "
              f"{(f'{pf:.2f}' if pf else '-'):>5s} {folds:>7s} "
              f"{r['worst_fold_r']:+7.2f} {r['net_pct']:8.1f}")
    print(f"\n{res['basis']['criteria']}")
    return 0


def cmd_research(args) -> int:
    """Show what has been measured, what to try next, and ask the model if wired."""
    payload = research.brief(limit=args.limit)
    rows = research.leaderboard()
    if rows:
        print("%-14s %4s %5s %7s %5s %8s %6s %6s %7s"
              % ('family', 'tf', 'n', 'avgR', 'PF', 'net%', 'DD%', 'folds', 'worst'))
        for r in rows[:args.top]:
            pf = r['profit_factor'] if r['profit_factor'] is not None else '-'
            print("%-14s %4s %5d %+7.3f %5s %8.1f %6.1f %7s %+7.2f"
                  % (r['family'], r['timeframe'], r['trades'], r['avg_r'], pf,
                     r['net_pct'], r['max_dd_pct'],
                     '%d/%d' % (r['folds_positive'], r['folds_total']),
                     r['worst_fold_r']))
    else:
        print("registry empty — run an experiment first")
    print("")
    print("measured: %d experiments" % payload["measured"])
    if payload["untested"]:
        print("next untested:")
        for t in payload["untested"]:
            print("  · %s" % t["why"])
            print("      %s" % t["cmd"])
    if payload["refinements"]:
        print("refine the current best:")
        for t in payload["refinements"]:
            print("  · %s" % t["why"])
            print("      %s" % t["cmd"])
    if payload.get("ideas"):
        print("structural ideas not yet implemented:")
        for i in payload["ideas"]:
            print("  · %s — %s" % (i["name"], i["why"]))
            print("      %s" % i["how"])
    proposal = research.model_proposal(payload)
    if proposal:
        print("")
        print("model proposal:")
        print(proposal)
    return 0


def cmd_review(args) -> int:
    """Re-fit the live rule on fresh history and re-ship its calibration."""
    import json
    from . import review as review_mod
    live_path = config.DATA / "live_config.json"
    old = json.loads(live_path.read_text(encoding="utf-8")) if live_path.exists() else {}
    family = args.family or (old.get("family") if old.get("strategy") == "family" else None)
    if family:
        timeframe = args.timeframe or (old.get("interval") if old.get("family") == family else "120")
        new = review_mod.build_family(
            family, timeframe,
            params=None if args.family else (old.get("params") or None),
            stop_atr=old.get("stop_atr", 3.0) if not args.family else 3.0,
            equity=args.equity, risk_pct=args.risk)
    else:
        new = review_mod.build(interval=args.interval, days=args.days,
                               equity=args.equity, risk_pct=args.risk)
    review_mod.write(new)
    identity = lambda d: (d.get("family"), d.get("params"), d.get("stop_atr"),
                          d.get("cfg"), d.get("interval"))
    changed = ((not old) or identity(old) != identity(new)
               or old.get("backtest", {}).get("folds_positive")
               != new["backtest"]["folds_positive"])
    bt = new["backtest"]
    if args.quiet and not changed:
        return 0
    head = "LIVE RULE CHANGED" if changed and old else "live rule re-fitted"
    desc = new.get("rule_text") or new.get("cfg")
    print(f"{head}: {desc}")
    print(f"  {new['symbol']} {new['interval']}m · {new['data']['start']} → {new['data']['end']} "
          f"· {new['data']['bars']} bars")
    print(f"  {bt['trades']} trades · win {bt['win_rate']}% · avg {bt['avg_r']:+.2f}R · "
          f"PF {bt['profit_factor']} · net {bt['net_pct']}% · DD {bt['max_dd_pct']}% · "
          f"fold-positive {bt['folds_positive']}/{bt['folds_total']} · worst fold {bt['worst_fold_r']:+.2f}R")
    conf = new.get("confidence") or {}
    if conf.get("label"):
        print(f"  confidence: {conf['label']}")
        for sym, r in (conf.get("cross_asset") or {}).items():
            if r.get("trades"):
                print(f"    {sym:10s} n={r['trades']:4d} avgR {r.get('avg_r', 0):+.3f} "
                      f"folds {r.get('folds_positive')}/{r.get('folds_total')}")
    if new.get("grid"):
        print(f"  grid: {new['grid']['configs']} configs, {new['grid']['all_fold_positive']} "
              f"positive in every fold, median avgR {new['grid']['median_avg_r']:+.3f}")
    for b in (new.get("calibration") or {}).get("buckets", []):
        print(f"    bucket {b['bucket']:30s} n={b['trades']:3d} win {b['win_rate']:5.1f}% "
              f"avgR {b['avg_r']:+.2f}" + ("" if b["reliable"] else "  (too few to trust)"))
    return 0


def cmd_score(args) -> int:
    rows = score.leaderboard()
    if not rows:
        print("scoreboard empty")
        return 0
    print(f"{'id':26s} {'plan':20s} {'variant':22s} {'n':>5s} {'expR':>7s} {'worstFold':>9s}")
    for r in rows[: args.limit]:
        worst = r.get("worst_fold_r")
        print(f"{r['id'][:26]:26s} {r['plan'][:20]:20s} {r['variant'][:22]:22s} "
              f"{r.get('trades', 0):5d} {(r.get('expectancy_r') or 0):+7.3f} "
              f"{(f'{worst:+.2f}' if worst is not None else '   -'):>9s}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vision-lab", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("data", help="fetch/cache OHLCV")
    d.add_argument("--symbol", default="PIONEX:BTCUSDT.P")
    d.add_argument("--interval", default="60")
    d.add_argument("--days", type=int, default=720)
    d.set_defaults(func=cmd_data)

    n = sub.add_parser("new", help="scaffold a hypothesis from live context")
    n.add_argument("--symbol", default="PIONEX:BTCUSDT.P")
    n.add_argument("--interval", default="60")
    n.add_argument("--as-of", default=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    n.add_argument("--chart-image", default="")
    n.add_argument("--id", default=None)
    n.add_argument("--days", type=int, default=720)
    n.add_argument("--out", default="hypothesis.json")
    n.add_argument("--no-chart", action="store_true",
                   help="skip the TradingView screenshot (reuse an existing image)")
    n.set_defaults(func=cmd_new)

    c = sub.add_parser("chart", help="capture the chart image only")
    c.add_argument("--symbol", default="PIONEX:BTCUSDT.P")
    c.add_argument("--interval", default="60")
    c.add_argument("--out", default="chart.png")
    c.set_defaults(func=cmd_chart)

    r = sub.add_parser("run", help="validate + backtest a hypothesis end to end")
    r.add_argument("hypothesis")
    r.add_argument("--days", type=int, default=720)
    r.add_argument("--no-validate", action="store_true")
    r.set_defaults(func=cmd_run)

    idp = sub.add_parser("idea", help="record a researched idea into the backlog")
    idp.add_argument("--name", required=True, help="short slug, e.g. keltner_squeeze")
    idp.add_argument("--why", required=True, help="the claim and why it might work")
    idp.add_argument("--source", default="", help="URL or citation")
    idp.set_defaults(func=cmd_idea)

    wr = sub.add_parser("work", help="what the lab is doing now")
    wr.add_argument("--json", action="store_true")
    wr.set_defaults(func=cmd_work)

    pn = sub.add_parser("pine", help="generate + validate + backtest a Pine strategy")
    pn.add_argument("--spec", default=None, help="JSON spec file")
    pn.add_argument("--name", default=None)
    pn.add_argument("--timeframe", default="15")
    pn.add_argument("--days", type=int, default=400)
    pn.add_argument("--no-run", action="store_true")
    pn.set_defaults(func=cmd_pine)

    dc = sub.add_parser("discover", help="walk GitHub/TradingView/papers/subtitles for ideas")
    dc.add_argument("--status", action="store_true")
    dc.add_argument("--force", action="store_true", help="ignore the sweep interval")
    dc.add_argument("--max-new", type=int, default=4)
    dc.set_defaults(func=cmd_discover)

    cf = sub.add_parser("confirm", help="measure a rule with and without higher-timeframe confirmation")
    cf.add_argument("--family", required=True)
    cf.add_argument("--timeframe", default="15")
    cf.add_argument("--confirm", default=None, help="240, D, W or M (default: all allowed)")
    cf.add_argument("--ema", type=int, default=50)
    cf.set_defaults(func=cmd_confirm)

    tr = sub.add_parser("trail", help="tune trailing stop and trailing target for a rule")
    tr.add_argument("--family", required=True)
    tr.add_argument("--timeframe", default="120")
    tr.add_argument("--stop", type=float, default=3.0)
    tr.set_defaults(func=cmd_trail)

    sr = sub.add_parser("sources", help="what each rule earned, by where the idea came from")
    sr.add_argument("--html", action="store_true")
    sr.set_defaults(func=cmd_sources)

    iv = sub.add_parser("inventory", help="what has been tested and what it measured")
    iv.add_argument("--html", action="store_true", help="write an HTML report")
    iv.set_defaults(func=cmd_inventory)

    rp = sub.add_parser("report", help="write the research report to HTML")
    rp.set_defaults(func=cmd_report)

    yt = sub.add_parser("youtube", help="mine trading-channel subtitles for leads")
    yt.add_argument("--status", action="store_true", help="channels, clips read, last run")
    yt.add_argument("--force", action="store_true", help="ignore the interval")
    yt.add_argument("--per-channel", type=int, default=1)
    yt.set_defaults(func=cmd_youtube)

    wk = sub.add_parser("wake", help="ask the cron monitor for an agent run now")
    wk.add_argument("--reason", default="")
    wk.set_defaults(func=cmd_wake)

    mn = sub.add_parser("monitor", help="print the cron monitor signature")
    mn.set_defaults(func=cmd_monitor)

    tk = sub.add_parser("tick", help="one combined tick: watcher + research units")
    tk.set_defaults(func=cmd_tick)

    wt = sub.add_parser("watch", help="evaluate the live rule now (silent without a signal)")
    wt.add_argument("--status", action="store_true")
    wt.add_argument("--force", action="store_true")
    wt.set_defaults(func=cmd_watch)

    lp = sub.add_parser("loop", help="continuous research loop (tick / status / pause / resume)")
    lp.add_argument("--tick", action="store_true", help="run work units (default action)")
    lp.add_argument("--status", action="store_true")
    lp.add_argument("--pause", action="store_true")
    lp.add_argument("--resume", action="store_true")
    lp.add_argument("--reason", default="")
    lp.add_argument("-n", type=int, default=3, help="work units per tick (default 3)")
    lp.add_argument("--no-autoship", action="store_true")
    lp.set_defaults(func=cmd_loop)

    ex = sub.add_parser("experiment", help="run one family experiment and record it")
    ex.add_argument("--family", required=True, choices=sorted(research.families.FAMILIES))
    ex.add_argument("--timeframe", default="240")
    ex.add_argument("--params", default="", help="k=v,k=v")
    ex.add_argument("--stop-atr", type=float, default=3.0)
    ex.add_argument("--days", type=int, default=2000)
    ex.set_defaults(func=cmd_experiment)

    xv = sub.add_parser("crossval", help="measure a rule on BTC/ETH/SOL and grade its breadth")
    xv.add_argument("--family", required=True, choices=sorted(research.families.FAMILIES))
    xv.add_argument("--timeframe", default="120")
    xv.add_argument("--params", default="", help="k=v,k=v")
    xv.add_argument("--stop-atr", type=float, default=3.0)
    xv.add_argument("--days", type=int, default=None)
    xv.set_defaults(func=cmd_crossval)

    rs = sub.add_parser("research", help="leaderboard + next experiments (+ model hook)")
    rs.add_argument("--limit", type=int, default=8)
    rs.add_argument("--top", type=int, default=12)
    rs.set_defaults(func=cmd_research)

    rv = sub.add_parser("review", help="re-fit the live rule and re-ship calibration")
    rv.add_argument("--interval", default="240")
    rv.add_argument("--days", type=int, default=2000)
    rv.add_argument("--equity", type=float, default=1000.0)
    rv.add_argument("--risk", type=float, default=1.0)
    rv.add_argument("--quiet", action="store_true", help="print only when the rule changes")
    rv.add_argument("--family", default=None, help="ship this family instead of re-fitting the current rule")
    rv.add_argument("--timeframe", default=None)
    rv.set_defaults(func=cmd_review)

    s = sub.add_parser("score", help="show the vision scoreboard")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=cmd_score)

    qp = sub.add_parser("catalogue",
                        help="screened published strategies, by evidence quality")
    qp.add_argument("--refresh", action="store_true", help="re-fetch from Quantpedia")
    qp.add_argument("--limit", type=int, default=10)
    qp.add_argument("--min-sharpe", type=float, default=0.8)
    qp.set_defaults(func=cmd_catalogue)

    ct = sub.add_parser("copytrade",
                        help="wallets worth mirroring, screened on their own fills")
    ct.add_argument("--top", type=int, default=25,
                    help="how many leaderboard wallets to probe")
    ct.add_argument("--want", type=int, default=6, help="stop after this many pass")
    ct.add_argument("--wallet", default="",
                    help="judge one address instead of searching")
    ct.set_defaults(func=cmd_copytrade)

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

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
