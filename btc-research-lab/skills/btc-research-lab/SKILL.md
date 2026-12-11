---
name: btc-research-lab
description: "Run and improve the BTC strategy lab: loop, brief, ship, watch."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [trading, btc, research, backtest, cron, plugin]
    related_skills: [live-trade-watcher, vision-chart-lab, strategy-backtest-optimization]
---

# btc-research-lab

## When to Use

Any request to improve BTC signal detection, test a strategy idea, check what the live rule is doing, pause/resume research, or explain why a rule was rejected. The plugin owns the whole loop — no need to run scripts by hand.

## Tools

| tool | what it does |
|---|---|
| `btc_live_status` | the shipped rule, its backtest record, current position, last closed bar |
| `btc_research_brief` | leaderboard (ranked by fold consistency), next unmeasured work units, structural ideas, **web backlog + curated sources** |
| `btc_run_experiment` | measure one family on one timeframe, recorded in the registry |
| `btc_ship_rule` | make a family live — **refused** unless it is positive in every fold |
| `btc_loop_tick` | run N work units now (cheap, no model) |
| `btc_loop_control` | pause / resume / status |
| `btc_add_idea` | record a researched idea (with its source) into the backlog |

## How the loop works

Two cadences, split by cost:

- **compute** — a script cron ticks every 2 minutes, 4 experiments per tick. Silent unless it finds a candidate, ships one, or exhausts the queue.
- **inference** — an agent cron every 15 minutes, **monitor-gated**: it only wakes when the monitor's output changes (a new backlog idea, or the queue exhausted). A busy queue costs no tokens.

Auto-ship rule (the only way the live rule changes without you): ≥40 trades, positive in **all six** folds, still earning on the **newest forward-walk slice**, and average R better than the shipped rule. Anything else is recorded and ignored.

Pausing is one switch, honoured by both: `btc_loop_control(action="pause")`. The pause file is checked inside the loop, so it also stops the agent tick.

## Venue: Pionex futures

The orders land on Pionex USDT-margined perpetuals, so the measurement does too.

| item | value |
|---|---|
| fees (VIP 0, list) | **0.02% maker**, **0.05% taker** (`venue.FEES`) |
| funding | every 8h on notional; `costmodel` now prefers Pionex's own rate history and falls back to Binance for spans older than its ~166-day window (`source: pionex`, `binance+pionex`) |
| contract | `BTC_USDT_PERP`: step 0.0001, min notional 1 USDT, max order 500, liquidation fee 1.15% (`venue.specs`, cached in `data/pionex_specs.json`) |

`families.run` sizes to the base step, refuses a position the venue would reject as
dust (`skipped_dust` in the result) and stamps `stats["venue"]` so a row can never
be read as if it had been measured somewhere else. Defaults stay on **taker** fees;
maker fills are an assumption to be *proven* (see the `maker_vs_taker` idea), not
silently credited.

## Model failover

If the paid model refuses for funds, the plugin pins its own cron job to a local
model instead of stalling: `failover.evaluate()` reads the job's execution ledger,
classifies the refusal (`insufficient_funds` / `rate_limit` / `auth`), pins
`unsloth` + a **chat-capable** model through the unsloth-lifecycle catalogue
(`unsloth_catalog.is_chat_model`, so embedding/STT/TTS ids are never chosen),
prefers the model Studio already has resident, and reports it once from the tick.
After `PROBE_HOURS` (6) it unpins for one run; if the cloud still refuses, the next
evaluation pins local again. Toggle with `failover_enabled` in `data/settings.json`.

It cannot change the *main* Hermes model — only its own jobs can be pinned.

## Tool surface

Toolset `btc_research_lab`, 17 tools. The five that matter most, and the reason the
lab is worth anything:

| tool | what it is for |
|---|---|
| `btc_discover` | walk GitHub / TradingView library / arXiv / subtitles for ideas |
| `btc_condition_list` | the spec vocabulary — read before writing one |
| `btc_make_pine` | write Pine, validate on TradingView's compiler, backtest it |
| `btc_ingest_pine` | accept a found script, refusing anything that does not compile |
| `btc_capture_chart` | screenshot the chart so a vision model can read structure |
| `btc_propose` | record a reasoned hypothesis as a measured work order |
| `btc_report` | write the reader-facing report |

**A capability the agent cannot call does not exist.** The cron job's
`enabled_toolsets` must include `btc_research_lab`, and `tests_regress` fails if it
does not — this was silently false on 2026-12-02, which is why fifteen tools sat
unused for a day.

## The purpose, in order

1. **Find rules, then prove them.** `sources.py` walks GitHub repo search, the
   TradingView script library (via the local bridge), arXiv and the three YouTube
   channels on a 6-hour clock from the 2-minute tick. Found code is stored; Pine goes
   through `pine_ingest`, which compiles it with TradingView's real compiler and
   refuses anything that does not build. `build.build(source=...)` then compiles an
   arbitrary Pine script to a DLL and `engine.run()` replays it on the cached bars —
   so a strategy found in the wild is measured as written, not approximated.
2. **Improve the lab itself.** Bug fixes, efficiency, new capability, and especially
   the report. Areas `scheduling`, `validation`, `reporting`, `discovery`.
3. **Report in plain English.** See below.

Sources that are unavailable must say so (a closed TradingView desktop, an arXiv
refusal) — never be reported as "nothing found".

## Reporting: plain English

Everything a person reads goes through `vision_lab/plain.py`. State money in dollars
("it made $0.38 a trade before fees, lost $0.60 after"), frequency as habits
("about 9 trades a day, holding 11 minutes each"), and quality as a comparison
("the stop was three times a typical five-minute swing"). Never `R`, `PF`, `folds`,
`ATR`, `DSR`, `tpd`, `cost_ratio`, or a parameter dump.

`lab.py work` prints sentences; `lab.py work --json` keeps the raw snapshot for
debugging. `loop.report` is what the cron job says in chat. The agent's closing lines
follow the same rule (doctrine `plain-language`).

## Turning a lead into a rule

Area `families` (agent-owned). A lead is dead until it becomes a function in
`families.py`: implement the condition, register it in `FAMILIES` with its defaults,
add its bounded grid to `loop.PARAM_GRID`, and let the 2-minute tick measure it. The
area may touch `loop.py` and `research.py` for exactly that wiring — a family that
cannot enter the queue is dead code.

Backlog routing matters: the trigger gate only counts `kind: "plugin"` rows, so a
lead recorded as `kind: "strategy"` is accepted and then consumed by nobody.
Subtitle leads land as `kind: plugin, area: families` for that reason.

Report the result in a trader's words (doctrine `plain-language`): what the rule does,
one number from the run, one caveat.

## Where ideas come from

Doctrine `research-the-sources` / `leads-are-not-evidence`. Read the world before
inventing, in this order:

1. a queued backlog row for your area (including `yt_*` leads)
2. open-source GitHub code for BTC/Pionex tooling or backtests, papers, TradingView
   and Pine scripts via the bridge, chart captures, community sentiment

**Subtitle mining** (`youtube.py`, Hermes `youtube-content` skill for the fetch):
LuxAlgo · The Secret Mindset · PineTrades, addressed by channel id so a rename cannot
silently swap the source. The 2-minute tick runs one digest at most every
`youtube_interval_h` (6 h), reads one new clip per channel (~6 s), and queues at most
`youtube_max_queued` (8) unmeasured leads; every row carries the video URL, one
sentence, and `status: queued`. Clips under 1,500 transcript characters are skipped
promos. `lab.py youtube --status | --force`.

**A lead is never evidence.** A video or a talk never becomes a number: re-implement
the rule in `families.py` and measure it on BTC at Pionex costs like any other idea.

## One session at a time

The scheduler already refuses to overlap its own fires of the same job (a 33-minute
run simply pushes the next fire past its finish), but a **manual** `hermes cron run`
or `hermes cron tick` does not, and two agent sessions editing the same plugin is how
a change gets rolled back under another change's feet. Two guards:

- `monitor.signature()` returns `busy <run-id>` while the job's ledger shows a run in
  flight, so the gate cannot open a second session — the gate is consulted *before*
  the session starts, which makes it the cheapest lock available. The fire that
  *owns* the monitor is excluded (its row is claimed seconds before the monitor
  runs, from this process's own process tree); otherwise the gate would report
  itself busy forever and never open again.
- state written by both processes (`loop_state.json`, `research_backlog.json`) goes
  through `config.write_json_atomic`, so a reader never sees a half-written file.

Never fire this job by hand while it is scheduled; use `lab.py wake` instead, which
asks the gate rather than stealing the claim.

### Recovering a run killed mid-protocol

A gateway restart marks the in-flight cron execution `interrupted` and kills the session
wherever it was (`logs/agent.log` shows the fresh boot; `cron.scheduler_provider` logs
"Marked 1 interrupted cron execution"). The compute tick is unaffected. The dead run often
leaves the tree holding real work — a family measured and in the registry, but no CHANGELOG
entry and no commit, because `selfdev.log` stopped at the log step. Do not assume it was
lost: `git status -- vision_lab tests_regress.py CHANGELOG.md` shows what is unfinished, and
`btc_selfdev(action="log")` returns `committed: false` with `held_back` when it declines to
commit across another live session. Recovery order: read the diff, run the suite directly
(`python tests_regress.py`, ~42 min here — far beyond `verify`'s 900s cap), `btc_audit`, then
commit **explicitly** (`git add <code files> CHANGELOG.md data/selfdev_log.jsonl`); a
`git add -A` sweeps registry and backlog rows the 4-minute tick is writing at that moment.
`Fire claim lost; execution was not started` on the next hourly slot means the monitor fired
early and is not a second failure.

### Quoting a cell in a report

Take `family`, `timeframe`, `params` and the stake **from the row you actually read**, and
paste them — do not retype them from memory. Measured 2026-12-10: a report quoted
`trap_share` at 1 hour with $6.60 gross / $7.49 fees / −$0.97 kept; those are the exact
numbers of the **2-hour** cell at 50%/10x (1,029 trades). Every figure was right and the
label was wrong, which is the hardest kind of error to notice and the easiest to avoid.

Two arithmetic traps in that same table format:

- **Funding can be a credit.** `funding_fade` on 4h: gross $5.87 − commission+spread $5.26
  **+ funding received $1.60** = $2.21 kept. So "earned − fees = kept" only holds when the
  rule pays funding; for a funding-collecting rule the toll column and the kept column do
  not subtract, and the credit is the whole reason it is the one positive cell in the book.
  When a report footnote says "fees is the whole toll", check `costs_usd/trades` against
  `fees_usd/trades` before repeating it.
- **Win-in-every-stretch has two flavours.** `folds_positive` is R-based and
  `folds_positive_money` is dollars. At margin sizing on 2026-12-10: 18 cells cleared the R
  test with ≥40 trades and **zero** cleared the money test. Say which one a cell passed.

## Objective: scalping

A rule earns its place by trading often enough to matter and by earning per trade
after both cost legs. "It made 200% over four years" is not a result here.

`vision_lab/scalp.py` derives the scoreboard from the trade list — `trades_per_day`,
`median_hold_minutes`, `fees_usd`, `funding_usd`, `cost_ratio` (costs / gross
profit), `net_per_trade_usd`, `net_per_day_usd` — and every `families.run()`
attaches it as `stats["scalp"]`, so the registry row carries it. Defaults:
**≥2 trades/day**, **median hold ≤240 min**, **costs ≤50% of gross**, **positive
net per trade**. A candidate that fails any of those cannot ship (`loop.tick`'s
candidate rule and `btc_ship_rule` both refuse, with the reasons).

**The live card measures it too** (`card.py`). `live_config.json` stores no scalp
block, so the card re-runs the live rule through `families.run` at render time and
prints frequency, hold, cost ratio and net-per-trade next to the return — and says
"is not a scalp" in as many words when the rule fails. The measurement is memoised
on rule identity **and** the last bar (`runs/live_card_scalp.json`), and a cache hit
is resolved from the cache sidecar, so the dashboard's 5-second `/status` poll costs
~6 ms instead of a 24k-row pass. `/status` exposes it as `live.scalp`, which the
desktop chip prints. As of 2026-12-01 the shipped rule (`ha_trend` 120m) reads
**0.11 trades/day, 42 h median hold** — a swing rule, and the card now says so
instead of headlining `+205.2%`.

Worked example, 5m `ha_trend`, 300 days: gross +$193.9, fees $1,143.71, cost ratio
0.59, net −$949.68 (−$1.09/trade, −$3.18/day) — the gross edge exists and the fee
bill eats it. That is the shape of the problem this lab is for.

## Data: venue-faithful and incremental

`data.fetch` extends a cache; it never rebuilds one. One file per
(symbol, interval): Binance USDM supplies the years of history, Pionex replaces the
newest **≤500 bars** — its hard cap, which is ~20.8 days at 1h, 5.2 at 15m and 8.3
hours at 1m — and the splice is refused when the venues disagree by more than 0.5%
(median close over the overlap). The sidecar `<cache>.meta.json` records
`first/last/rows`, the splice window, `overlap_diff_pct` and `covers_days`; quote it
whenever a result's data coverage matters.

Legacy `..._720d.csv` caches are adopted, not re-downloaded. Pionex has no series
for 2h/3m/6h/8h/12h/3d, so those intervals keep Binance for the tail and the sidecar
says `no pionex series for this interval`.

## Areas of work (isolation)

Work is partitioned, and a change may touch **one** area. `btc_work_areas` lists the
registry; `btc_selfdev(verify, area=...)` enforces it and refuses a diff that strays
outside the area's declared files (tests and docs are always allowed; `data/`, `build/`,
`runs/` never count).

| area | owns | owner |
|---|---|---|
| `strategy` | rule families and their entry/exit logic | loop (cheap) |
| `execution-model` | fills, fees, slippage, funding, sizing | agent |
| `validation` | folds, cross-asset breadth, leakage, multiple-testing | agent |
| `confidence` | what a confidence label is allowed to mean | agent |
| `reporting` | card, reports, dashboard surface | agent |
| `scheduling` | the loop, cadences, budgets, the area registry | agent |
| `alerting` | what reaches the user, and how late | agent |
| `doctrine` | the principles themselves | agent |

`card.py` (reporting) is also the source of the scalp numbers the dashboard prints,
so a reporting change can make a *true* number visible without touching the gate
that produces it.

`next_area()` rotates over the agent areas least-recently worked, so one area cannot
monopolise the agent's attention. Cadence and budget per area are declared in
`vision_lab/areas.py`; the 2-minute tick only ever spends on `strategy`, which is why a
continuous loop costs no tokens.

## Doctrine

`btc_doctrine` returns the principles the system holds itself to — each with the failure
it prevents and the code that enforces it (evidence over opinion, costs first, no
lookahead, breadth over size, reject by default, one variable per change, keep the
failures, delete before adding, isolate areas, verify then report, measure the machine,
cheap by default). The agent applies them and may **amend** the list (area `doctrine`)
when a lesson is not yet captured; amendments are dated in
`data/doctrine_amendments.json`.

## Improving itself

The plugin may change its own code, not just its strategies. That is gated by `btc_selfdev`:

```
begin(note) -> edit inside the plugin -> verify() -> log(note)
                      ^                     |
                      +---- rollback() <----+  (verify failed)
```

`verify()` runs `tests_regress.py` **and** `hermes plugins validate`, and refuses success
when the suite got weaker than the recorded baseline (`data/selfdev_baseline.json`) - a
change that passes by deleting its own tests is not a fix. `rollback()` restores the last
checkpoint with `git checkout -- .` plus a clean that spares `data/`, `build/` and `runs/`.

Self-improvement candidates seeded in the backlog (`kind=plugin`): perp **funding costs** in
the simulator, a **slippage model** (stops currently fill at the stop price), **per-bucket
confidence calibration**, a **cross-asset check** on ETH/SOL, **rolling walk-forward**
instead of six fixed folds, and exposing the **live card** as a tool.

### Authority

The operator model has full control of this system: strategies, plugin code,
research method, schedules and the cron jobs themselves (create, edit, pause,
delete — including the job that launched it, via `hermes cron ...`). Removing
something that is not earning its keep is a legitimate action.

The obligations below are quality gates, not permissions:

- every code change goes through `begin → edit → verify → log`, and `rollback`
  on a failed verify;
- every number is produced by a run that can be re-executed; nothing is asserted;
- every change to a cron job or schedule is named explicitly in the report;
- signals are produced, orders are not placed — execution stays with the user.

## Web research protocol

When `btc_research_brief` shows the queue exhausted (or the backlog empty), do this before inventing anything:

1. Read `web_sources` from the brief (arXiv q-fin, Quantpedia, Rob Carver, AQR, BIS, SSRN).
2. Fetch one or two pages with the web tools and extract **one testable claim** — a specific rule with a stated edge, not a topic.
3. Record it: `btc_add_idea(name="keltner_squeeze", why="...", source="<url>")`.
4. Implement it as a family returning a target position per bar (-1/0/+1), decided on that bar's close.
5. Measure it on the timeframes the claim implies; a claim about intraday behaviour gets tested at 15m/30m *and* 1h, because fees decide those.
6. Judge on folds: a rule that is not positive in every fold is rejected, however good the headline.
7. Judge again on the **forward walk** (`wf.walk_forward`): re-choose the config at each cut from trades that closed before it (14-bar purge), score the next slice, and refuse a rule that is not still earning at least half its edge on the newest slice. A 6/6 on one partition plus +0.008R on the latest slice is a fit, not an edge — that is exactly what `ha_trend 120` measured.

Reject most things. The registry already holds the negative results — re-testing a rejected family wastes the queue.

## Families that exist

`sma_cross`, `ao_cross`, `bb_walk` (walking-the-band), `rsi_reversion` (30/70), `ha_trend` (Heikin-Ashi), `psar`. Ported from je-suis-tm/quant-trading and checked against aceri/tradingview_pinescript definitions.

## Pricing the fills together, not one leg at a time

Four fill decisions exist — taker vs maker entry, taker vs maker exit, touch vs
through on a rest, and the stop level vs the 1-minute tape. Each was measured
with the other three at baseline (`fill_model`, `exit_model`, `queue_model`,
`stop_fill`). **The sum of those four deltas is not the book's value**, because a
maker entry moves the entry price, which moves the stop level, which changes
whether a bar stops out at all.

`sim_fills.compare_book(..., legs=(...))` prices the ladder jointly and reports
per leg a **marginal** (alone), an **incremental** (full book minus the book
without it) and their **interaction**; `survival = joint / Σmarginal` is the
honesty ratio, and a leg whose two readings disagree in sign is flagged `flip`.
Recorded in `data/fill_book.jsonl`.

Measured on BTC (Pionex costs, `funding=auto`, 1m stop tape): **survival is below
1.0 on 15 of 18 cells** — 0.25–0.92 — so the marginal sum overstates the joint
saving by 8–75%. On 60m `bb_walk` the joint book *loses* 0.192 USD/trade where
the marginals promised +0.136 (survival −1.41): the strict queue arm costs more
than both maker legs save. Quote the joint number. And the joint result on every
5m/15m cell is still **negative per trade** — composing all four improvements
shrinks the fee bill by a third and does not create an edge.

One assumption can be closed rather than refined: **a stop never gaps on a 24/7
perp.** Measured across 5m/15m/60m/120m/240m and all history (3,300+ stop exits,
and 2,701 of them priced minute-by-minute once the tape covered 300 days), zero
trigger minutes opened beyond the stop level. Gap slippage does not exist on this
venue; the sub-bar tape is the whole stop question.

It also has a **coverage floor, and the ledger now names it.** The 1-minute cache
used to hold 90 days, which priced 23% of the 5m stop population and 0% of
`psar`'s (its last trade predates that window) — so `data/stop_fill.jsonl` carried
rows reading `sampled=0, net_delta=0.0`, indistinguishable from a measured "stops
fill at the level". The tape is now 300 contiguous days (one run, no monthly bars
mixed in) and every row carries `sampled_share` plus a `verdict` —
`measured` / `thin` / `unmeasured` / `no-stops`. On the full tape the 5m cells are
`measured` (99–100% sampled) and the honest fill costs **-0.002 to -0.017 USD per
trade (-0.7% to -3.8% of net)**; 15m and 60m stay `thin` (6–19%) because their
caches reach back 1,500–2,000 days and only the newest 300 have tape, so those
rows are reported as partly unmeasured rather than as zero.

## Cost in the graded unit: the fee hurdle

A fee bill in USD cannot be compared with an expectancy in R, and comparing the two
is what let a quarter of this lab's record read as "positive". `costmodel.r_units`
writes the cost in **R**, and `families.run` attaches it to every run as
`stats["cost_r"]`: `gross_r`, `fee_r`, `funding_r`, `cost_r`, `net_r`,
`cost_share_of_gross_r`, and the interval's **`hurdle_r`** — the per-trade R a rule
must earn before its own signal matters, `round_trip_pct/100 * price / (stop_atr *
ATR)`, derived from the tape and the two legs the arm actually pays (0.10 taker+taker,
0.07 maker+taker, 0.04 maker+maker).

The hurdle is the reason the objective has to be net: on BTC at 3xATR it is
**0.23R at 5m, 0.10R at 15m, 0.054R at 1h, 0.033R at 2h** — the same 5bp is seven
times the drag on the fastest frame. Measured 2026-12-01 over 24 family/interval
cells: 21 earn a positive gross, and **13 lose money after fees** — every 5m and
15m cell with a positive gross is one of them (`ha_trend` 5m +0.065R gross, 0.39R of
fees, −0.33R net; `psar` 15m +0.003R gross, −0.11R net). A rule whose gross sits
under its own hurdle cannot be fixed by a better signal. `costmodel.audit(...)`
appends those rows to `data/cost_r.jsonl` so the pattern is a series, not an anecdote.

## Bugs this plugin already had (do not reintroduce)

- **A module named `tools.py` shadows Hermes' `tools` package** and breaks the plugin on import. The tool module is `lab_tools.py`.
- **`watch` sub-command passing `None` to argparse** made it parse the parent's `sys.argv` and fail with "unrecognized arguments: watch". Always pass an explicit list.
- **Unrecorded fees** made the equity curve unreconcilable with the trade list; every trade now carries its `fee`, and an open position is closed at the last bar (`open_at_end`) so `equity == start + Σpnl − Σfees` exactly.
- **`ta.atr()` / `ta.tr(true)` do not compile** against the installed PineForge runtime headers; compute true range manually with `ta.rma`.
- **`pineforge-codegen` must stay 0.10.4** — 1.x emits headers the installed runtime lacks.

## Verification

`python plugins/btc-research-lab/tests_regress.py` — **505 checks**. The core set covers causality (a family's decision on bar *i* cannot change when future bars are removed), next-open fills, fee and funding reconciliation, the loop's no-repeat queue, pause, backlog dedupe, data-integrity refusals, the busy gate and the CLI argv bug; the 2026-12-01 additions cover the live card's scalp measurement (it must print frequency, hold, cost ratio and net-per-trade, must call a failing rule "not a scalp", and must refuse rather than invent a scoreboard for a rule it cannot measure) and its cache keys, the cost-in-R book (`costr:*`: the `net_r == gross_r − cost_r` identity, the fee hurdle's closed form and its fall with the stop distance, risk recovered from `pnl/r` on legacy rows, a row with no risk declared rather than guessed, and the gross-positive/net-negative flag), and the stop-tape honesty set (`stopfill:audit-verdict-*`, `stopfill:verdict-words`, `stopfill:tape-window-covers-the-cache`: an unsampled stop population must not read as measured zero slippage, and the tape must cover the 5m cache it grades). Run it after any change to `families.py`, `alpha.py`, `costmodel.py`, `loop.py` or `card.py`.
