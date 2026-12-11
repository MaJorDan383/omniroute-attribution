# btc-research-lab

A self-contained Hermes plugin that researches, measures and ships BTC perpetual
strategy rules, then watches for live signals.

```
data (Binance USDM perp, 15m..1M)
   │
   ├─ families.py      8 rule families, one executor (next-open fills, 0.05% each way)
   ├─ research.py      registry, next-work brief, web backlog
   ├─ loop.py          one cheap work unit per tick, pausable, auto-ship gate
   ├─ review.py        ship a family as the live rule (with its fold record)
   ├─ watch.py         alert only on a fresh signal from a closed bar
   └─ lab_tools.py     7 Hermes tools
```

## Install

The plugin lives at `$HERMES_HOME/plugins/btc-research-lab` and is enabled with
`hermes plugins enable btc-research-lab`. Restart the gateway once so the tools
appear in the tool list.

Everything resolves inside the plugin directory. The optional external engines
are found by env var with defaults:

| env | default | needed for |
|---|---|---|
| `VISION_LAB_ENGINE` | `C:\Users\MaJor\pineforge-engine` | Pine/vision backtests |
| `VISION_LAB_PY` | `<engine>/.venv/Scripts/python.exe` | that engine's interpreter |
| `VISION_LAB_CHART_MCP` | `...\tradingview-chart-mcp` | chart screenshots |
| `VISION_LAB_BRIDGE` | `...\tradingview-mcp-bridge\src\server.js` | Pine compile check |

The trading loop itself needs none of them — Python 3.9+ and network access.

## Where ideas come from

GitHub repos (BTC/Pionex tooling, backtests), papers, TradingView/Pine via the
bridge, chart captures, community sentiment — and trading-channel subtitles. The tick
mines LuxAlgo, The Secret Mindset and PineTrades every 6 h by channel id, queues at
most 8 one-sentence leads with their video URL (`lab.py youtube --status`), and every
lead must be re-implemented in `families.py` and measured before it counts.

## One session at a time

The scheduler never overlaps its own fires of a job — a long run just delays the next
fire. A manual `hermes cron run` does not respect that, so the monitor reports `busy
<run-id>` while a run is in flight and refuses to open a second session, and shared
state files are written atomically. The fire that owns the monitor is excluded from
that check: its ledger row is already `running` when the monitor runs, so counting it
would lock the gate against itself forever.

## Pionex futures venue

Fills, fees and funding are the venue's: 0.02% maker / 0.05% taker, funding every
8h from Pionex's own rate history (Binance only for spans older than its window),
step 0.0001 and a 1 USDT minimum notional on BTC_USDT_PERP. `families.run` rounds to
the step, skips dust positions and stamps the venue on the result.

### Stop exits are priced from the tape, not from the level

A stop order triggers when its level trades and is filled from the book *after*
the trigger, so the level itself is the best case. `families.run(stop_fill="subbar",
stop_index=...)` reads the 1-minute feed inside the exit bar (`vision_lab/sim_stops.py`),
finds the minute that first traded the level and charges that minute's worse print
(open/close), counting any bar the tape cannot cover as `stops_unsampled` instead of
implying fidelity it does not have. `stop_fill="stop"` remains the default so every
earlier measurement stays reproducible. `sim_stops.audit(bars)` runs both readings
side by side and appends the delta to `data/stop_fill.jsonl`; `sim_fills.sweep(...,
stop_index=...)` carries the same block on the maker/taker comparison.

A `venue` block always balances: `stops_sampled + stops_unsampled == stops_exited`,
so no stop can go unaccounted. Asking for `subbar` without a tape no longer degrades
silently — the fills stay at the level, every stop is counted `stops_unsampled`,
`stop_slip_r` is `None` rather than a `0.0` that would read as "no slippage", and the
stamp says `stop(no-tape)` with `stop_fill_requested="subbar"` beside it. Before that,
eight 5m families reported 2446 stop exits as `sampled=0, unsampled=0, slip_r=0.0`:
no tape consulted, nothing flagged, and −243R of real slippage hidden behind a zero.

Measured on BTC 5m over the 90 days the 1-minute cache covers: 149–182 stop exits per
family give up 5–17R in total, moving net by −0.5% to −4.8% (per-trade avg R −0.012 to
−0.032). Small per stop, never in the rule's favour — and enough to matter on a frame
where the whole gross edge is a fraction of an ATR.

### The exit leg is priced too, and it was the bigger half

Fills were priced two ways on the entry leg and from the tape on the stop leg, but
every *signal* exit still crossed at the next open for 0.05% — and on a signal-driven
family most exits are the target going flat, not a stop. `families.run(exit_fill="maker")`
rests a limit at the decision bar's close (0.02% when a bar reaches it), holds until it
fills or `exit_limit_bars` bars pass, then cancels and crosses the remainder for 0.05%.
A reversal is never rested (a flip cannot wait for its own price), and neither is a stop.

The conservatism that matters: a bar that reaches the exit limit **and** trades through
the stop is not credited a maker fill — the bar cannot say which came first, so
`reject-by-default` gives it to the stop. Dropping that guard inflated the measured
saving roughly two-fold before it was added, which is exactly the kind of free money
this lab is built to refuse.

`python -m vision_lab.sim_fills --interval 60 --days 300 --funding auto` prices both
exit arms on identical bars and appends a row per family to `data/exit_model.jsonl`.

Measured on BTC at Pionex costs (300 days, `funding=auto`, 1m stop tape):

| frame | signal exits filled passively | cost ratio (taker → maker) | net |
|---|---|---|---|
| 5m | 99.3–99.7% | 0.59–0.68 → 0.48–0.53 | both arms −92..−100% |
| 15m | 99.8% | 0.21–0.31 → 0.18–0.24 | both arms −43..−99% |
| 60m | 99.2–100% | 0.10–0.19 → 0.09–0.15 | +22.0→+23.5, +43.9→+41.5, +40.5→+40.8, +22.8→+24.8 |

Median hold is **unchanged** by the passive exit (99%+ fill, so the rest nearly always
trades on the next bar); the saving is fee-only, not bought with a longer hold. The
cost ratio improves 15–25% on every frame — and still no 5m or 15m rule becomes
tradable, which is the honest result: the fee bill shrinks, the edge does not appear.
On 60m the change is within noise (one family gets worse), so the maker exit is not a
reason to ship anything.

### A rest fills on a trade *through* its price, not on a graze

Both maker arms credited a fill whenever a bar's low merely **equalled** the limit.
That is the optimistic side of the queue question: at a price the bar only touched, the
size resting there may never have been consumed, so our order sits behind it. The
strict reading is measurable on the same bars — `families.run(maker_fill="through")`
only credits a rest when the bar trades strictly beyond the limit; a graze is dropped
and counted in `venue["touches_rejected"]`. `maker_fill="touch"` stays the default so
every earlier measurement reproduces.

Is the distinction material? On BTC the answer is small but one-sided, and the sign is
what matters:

* **5m/15m** — the touch-only fills are 2–8% of the maker arm (`psar` 5m rejects 1036 of
  4239), and dropping them moves net by −6.5% to +8.5%: noise on a frame whose gross
  edge is already below the fee bill. No rule crosses zero either way.
* **60m** — where rules are actually profitable, the touch-only fills were worth
  +17.7% of net for `sma_cross` and +16.7% for `bb_walk` (per-trade net 0.44 → 0.29 and
  0.90 → 0.59). Those two rules were being paid, in part, by fills the queue may not
  have given them. `ao_cross` is the exception (+2.4%) and has the fewest rejected
  touches (10 of 842), which is the sanity check: less cancelled liquidity, less left
  unaccounted.

The per-trade cost of the strict arm is −0.15 to −0.31 USD at 60m and −0.005 to −0.05 at
5m/15m, so it is a haircut on the swing-ish cells and irrelevant at the scalp ones. Stops
themselves are a small part of the book on this tape: with the 90-day 1-minute cover,
only 82–182 of 5m stop exits can be sampled, and pricing them off the tape moves net by
−0.0% to −0.6% there (−5.3 to −16.7R per family), i.e. the stop-fill question is real
but second to the entry-queue one.

`python -m vision_lab.sim_fills --interval 60 --days 300 --funding auto --queue` prices
both queue arms on identical bars and appends a row per family to
`data/queue_model.jsonl`.

### The legs were measured one at a time, and the sum of them is a lie

Every fill decision above was measured **marginally**: one leg moved off its
baseline while the other three stayed put. That answers "is a maker entry worth
it", not "is the whole book worth it", and the second question is the one that
would pay. A maker entry fills at the decision close instead of the next open,
which moves the entry price, which moves the stop level, which changes whether a
bar stops out at all — so the exit leg's saving is not the same once the entry
leg is already on.

`sim_fills.compare_book(..., legs=("entry","exit","queue","stop"))` prices the
ladder jointly and reports three numbers per leg: the **marginal** (alone,
against an all-taker baseline — what the earlier modules measured), the
**incremental** (the full book minus the book without that leg), and their
**interaction**. `survival = joint / Σmarginal` is the honesty ratio, and a leg
whose marginal and incremental disagree in sign is flagged `flip`.

Measured on BTC at Pionex costs, `funding=auto`, full 1m stop tape:

| frame | best joint book | Σ marginal | survival | verdict |
|---|---|---|---|---|
| 5m | +0.168 USD/trade (`ha_trend`) | +0.133 | 1.27 | every cell still negative |
| 15m | +0.210 (`ha_trend`) | +0.278 | 0.76 | every cell still negative |
| 60m | +0.173 (`ao_cross`) | +0.274 | 0.63 | positive, but `bb_walk` goes **backwards** (−0.192, survival −1.41) |

**Survival is below 1.0 on 15 of 18 cells** (0.25–0.92 wherever the joint saving
is positive): the sum of the separately measured savings overstates the joint
saving by 8–75%. The four legs cut the *same* fee bill, so the second maker leg is
partly paid for by the first. On 60m `bb_walk` the composition actually loses
0.192 USD/trade where the marginals promised +0.136 (survival −1.41) — the strict
queue arm costs more than both maker legs save, and two of its legs flip sign in
company. Quoting the marginal sum there would have been a fabricated edge. The one
cell above 1.0 is 5m `ha_trend` (1.27), and it is still negative per trade, so the
extra is not a prize.

Two things follow, and both are the honest result: the joint book is the number
to quote, and **composing every fill improvement still leaves every 5m and 15m
cell losing per trade** — the fee bill shrinks by a third and the edge does not
appear, because the edge was never the fee's to give.

`python -m vision_lab.sim_fills --interval 60 --days 1500 --funding auto --book`
prices the joint book and appends a row per family to `data/fill_book.jsonl`.

### A stop never gaps on a 24/7 perp

The `slippage_model` backlog row asserted that a stop booked at its level is
"optimistic by a fraction of an ATR during cascades". Measured on every
timeframe (5m/15m/60m/120m/240m, all cached history, 6 families, 3,300+ stop
exits): **zero** of them opened beyond the stop level. A perp trades continuously,
so a bar's open *is* the previous close — there is no overnight gap to create gap
slippage, and the only real stop penalty is the intra-bar one `sim_stops` already
samples. The idea's stated mechanism does not exist on this venue; the sub-bar
tape is the whole of the stop question.

### Cost in the unit the rule is graded in: the fee hurdle

A fee bill in USD next to an expectancy in R is not a comparison, and the lab was
reading it as one. `costmodel.r_units` states the cost in **R** and `families.run`
attaches it to every run as `stats["cost_r"]` — `gross_r`, `fee_r`, `funding_r`,
`cost_r`, `net_r`, `cost_share_of_gross_r`, and the interval's **`hurdle_r`**:
`round_trip_pct/100 × price / (stop_atr × ATR)`, the per-trade R a rule must earn
before its own signal matters at all. The round trip is the two legs the arm
actually pays (0.10 taker+taker, 0.07 maker+taker, 0.04 maker+maker), so a passive
arm's lower floor is measured rather than credited.

The hurdle is why the objective has to be net, and why a faster frame is not free:
on BTC at 3xATR it is **0.23R at 5m, 0.10R at 15m, 0.054R at 1h, 0.033R at 2h**.
Measured 2026-12-01 across 24 family/interval cells: 21 earn a positive gross and
**13 lose money after fees** — every 5m and 15m cell with a positive gross is one of
them. `ha_trend` 5m earns +0.065R a trade and pays 0.39R for it; `psar` 15m earns
+0.003R and pays 0.12R. Those are not weak signals to be tuned, they are rules
trading far inside their own cost floor. `costmodel.audit()` writes one row per
(family, interval) to `data/cost_r.jsonl`, so the shape is a series.

## Model failover

If the cloud provider refuses for funds, the plugin pins its cron job to a local
Unsloth model (chat-capable, per the unsloth-lifecycle catalogue), says so once,
and probes the cloud again every 6 hours. It cannot change the main Hermes model —
only its own jobs.

## Scalping objective

The scoreboard is frequency and per-trade economics, not net over years:
trades/day, median hold in minutes, cost ratio (fees + funding over gross profit),
net per trade and per day. `vision_lab/scalp.py` computes it from the trade list and
every measurement carries it; a candidate failing it cannot ship.

First honest result on that scoreboard, 5m `ha_trend` over 300 days: 871 trades,
gross +$193.9, fees $1,143.71 → **net −$949.68**. The edge is there; the fee bill
is bigger. Maker fills and shorter holds are the open work.

### The two leads that were just measured, and what they cost

`vwap_reclaim` and `range_fade` are the first families built from the subtitle
leads rather than from an existing repo. Both are now real rules in `families.py`
and both are rejected on every frame, which is the least interesting and most
useful result this lab can produce:

| rule | frame | trades | gross R/trade | net R/trade | trades/day | median hold | costs / gross |
|---|---|---|---|---|---|---|---|
| `vwap_reclaim` | 5m | 1205 | −0.001 | **−0.29** | 4.01 | 15 min | 110% |
| `vwap_reclaim` | 15m | 4249 | −0.015 | **−0.15** | 2.13 | 45 min | 55% |
| `range_fade` | 5m | 2269 | +0.034 | **−0.24** | 7.55 | 75 min | 50% |
| `range_fade` | 15m | 4276 | −0.012 | **−0.13** | 2.14 | 225 min | 24% |

`vwap_reclaim` is the session-anchored VWAP reclaim: price closes beyond 1.5σ of
the session's own volume-weighted price, then the first close back through the
anchor is the entry. `range_fade` is the "acceptance" read: a poke out of an
N-bar range that closes back inside arms a fade at the broken level, targeting
the range height. Both fire often enough to be scalps by frequency; neither earns
enough per trade to pay 0.05%+0.05%. The gross column is the honest part — the
behaviour the videos describe is real and shows up as ~0R gross, not as a hidden
edge that needs the right parameter. Four video leads closed as `done` with this
evidence attached; the surface-axis gap they opened was closed in the validation
area on 2026-12-02 — both families now declare their own knobs in
`wf.PARAM_AXES` (dev/max_bars, n/confirm, from the loop's own grid), so the
plateau check walks 5 and 4 neighbours instead of the 2 the stop axis alone
gave. Re-reading both families on BTC 5m with the fuller probe: vwap_reclaim
centre −0.291R with 0/5 neighbours paying, range_fade −0.236R with 0/4 — the
negative verdict was not an artefact of the half-probe, it survives every one
of the nine configs around the two centres.

One defect surfaced while building them, and it is the reason the test suite has
a case per family now: `range_fade`'s first channel window included the poke bar
it was meant to test, so `high > channel` was arithmetically impossible and the
rule silently never traded. A "0 trades" row reads exactly like a measured
negative, so `range_fade:fires-on-failed-breakout` pins a synthetic failed
breakout that must produce a short.

## Data: Binance history + Pionex tail, incremental

`data.fetch` extends a per-(symbol, interval) cache instead of re-downloading:
Binance supplies history, Pionex replaces the newest ≤500 bars (20.8 days at 1h,
5.2 at 15m, 8.3 h at 1m — its hard cap), and a splice is refused when the venues
disagree by more than 0.5% on the overlap. `<cache>.meta.json` records the exact
coverage behind any result.

Coverage of the 1-minute tape is the one number that can flatter itself, so it is
read as a **run, not a span**: `sim_stops.Index.doc()["covers_days"]` is the
longest contiguous stretch of minute-spaced bars, with `span_days`, `runs` and
`out_of_run` beside it. The live cache shows why — `BINANCE_USDM_BTCUSDT_1m.csv`
holds 84 monthly bars from 2019 plus a real 90-day minute run, so a
`last - first` reading claims 2648 days of minute data where 90 exist. The same
cache also made `covers()` an endpoint test, which counted a bar with a missing
interior minute as sampled; it now requires every minute of the bar. Practical
consequence for the stop audit: on the 90-day window only 0–182 of each family's
stop exits can be priced from the tape (psar 5m/15m: 0 sampled of 238/602), and
the runs declare the rest as unsampled rather than inheriting the level fill
silently.

## Status-bar chip

`desktop/plugin.js` + `dashboard/plugin_api.py` add a chip (status bar, right) and a
menu: pause/resume the loop, run experiments now, re-fit the live rule, set risk per
trade (1/2/3% of the account), toggle auto-ship and signal watching, and pick which
model runs the research (or follow the main model). It reads `data/settings.json`,
which the loop and watcher also read, so a change lands on the next tick with no
restart.

Backend routes: `GET /status`, `GET /models`, `POST /settings`, `POST /loop`,
`POST /model`, `POST /review`, `GET /card`.

## Scheduling

Two cron jobs, not four:

| job | cadence | why cron |
|---|---|---|
| `BTC research tick` | 2 min | plugin idle tasks floor at **1 hour**, so a 2-minute loop cannot live there |
| `BTC lab agent` | 15 min, monitor-gated | needs an LLM session with tools; a plugin cannot start one |

The watcher runs inside the tick (same cadence, no extra job) and the weekly re-fit is
an **idle task** (`daily-refit`, interval 24 h) that runs when the agent is quiet:
`hermes plugins idle-tasks btc-research-lab` shows it, `--pause daily-refit` stops it.

## Command line

```bash
PY="C:/Users/MaJor/pineforge-engine/.venv/Scripts/python.exe"
LAB="$HERMES_HOME/plugins/btc-research-lab/scripts/lab.py"

$PY $LAB loop --status          # paused?, tested count, next work unit, backlog
$PY $LAB loop --pause --reason "why"
$PY $LAB loop --resume
$PY $LAB loop --tick -n 4       # run work units now
$PY $LAB research               # leaderboard + next tasks + ideas + web sources
$PY $LAB experiment --family ha_trend --timeframe 120 --stop-atr 2
$PY $LAB review --quiet         # re-measure and re-ship the live rule
$PY $LAB watch --status
$PY $LAB idea --name keltner --why "..." --source "https://..."
```

## Tests

```bash
$PY "$HERMES_HOME/plugins/btc-research-lab/tests_regress.py"
```

346 checks: causality (prefix invariance), fill-at-open, fee reconciliation, loop
queue, pause, backlog dedupe, CLI argv, tool schemas. Offline, synthetic bars.

## Rules the system enforces

- A rule ships only if it is positive in **all six** folds, has ≥40 trades and a
  better average R than the incumbent. Everything else is recorded and rejected.
- A fold is positive only if it **paid after both cost legs** (`wf.fold_mean_r`
  reads `mean_r_net`, and `folds_positive_count` / `fold_worst_r` / the boundary
  sweep / the walk-forward all go through the same reader). `r` is a price-move
  multiple — both simulators book `fee` and `funding` against equity, never
  against the trade's risk — so every fold statistic the gate read used to be
  gross. Measured on the 2026-12-01 registry: 64 of 162 gross-positive hypotheses
  lose money per trade once the legs are charged, 111 of 190 hypotheses changed
  fold count under the net grader, and hypotheses graded all-fold-positive drop
  from **9 to 4**. The live `ha_trend 120 n=3 2xATR` rule goes from a 6/6 with a
  worst fold of +0.029R to **5/6 at −0.010R**, and its forward walk's newest
  slice from +0.008R to **−0.047R**. The gross numbers stay on each fold row
  (`mean_r`, `sum_r`) and in `folds_positive_canonical` for the audit trail.
- "All six folds" is checked against a **moving boundary**, not one partition
  (`wf.fold_sweep`). The same trade list is re-graded under six boundary phases a
  fold-sixth apart; the recorded fold count is the worst phase for a rule that
  fails the sweep, and the canonical count only for one that survives it (a
  two-thirds supermajority of phases all-fold positive, median worst fold above
  zero). The flattering partition is kept as `folds_positive_canonical` so the
  difference stays auditable. Measured on this registry: 3 of 7 recorded
  candidates were 6/6 on the canonical cut alone — `bb_walk 120 k=1.5` drops to
  4/6 with a median worst fold of −2.48R, `sma_cross D` to 4/6 at −1.08R.
- **A fold count is also a count of trades, not just of stretches**
  (`wf.leave_best_out`). A stretch of history counts as won when its *average*
  trade paid after costs, and twenty trades can clear that bar with one
  outstanding fill in them. Each stretch is therefore re-graded with its best
  trades removed — a twentieth of them, never fewer than one and never the whole
  stretch — and a rule that stops paying in more than a third of its stretches
  is labelled **LUCKY**: the fold record is a few fills, not a rule. Measured
  2026-12-03 across the 16 distinct configurations that were positive in every
  stretch: six of them collapse without their best trades, and the two closest to
  a scalp fall hardest — a 15-minute band walk at an 8x stop goes from 6 of 6
  stretches to 2, its 8.9 cents a trade to 0.9, and the live 2-hour rule goes
  from 6 of 6 to 3, its 57 cents a trade to a 2-cent loss. On the board, six of
  the seventeen graded readings that had a verdict now read LUCKY instead of
  "the search explains it" or "one step off is worse".
- A Sharpe is deflated by the search that produced it (`metrics.deflate`): the
  best of N measured configurations is compared against the max a pure-noise
  search of the same size would be expected to produce. A candidate whose edge
  cannot be told apart from best-of-N noise is labelled **SELECTION-RISK**, not
  HIGH/MODERATE — the label then says so instead of printing confidence the
  numbers do not support. Trial counts come from the registry, both overall
  (every hypothesis that competed for the leaderboard) and within-cell, and they
  count **distinct configurations, not rows**: a re-run is not a new trial, and
  on 2026-12-01 the registry's 1486 rows were 203 hypotheses. Counting rows made
  the correction a function of loop activity — the same candidate's DSR fell every
  tick while its evidence did not. Correcting that moved the live candidate's DSR
  from 0.06 to 0.28 (still far below 0.95) and **no label changed**.
- **Folds do not grade a choice; a purged walk-forward does** (`wf.walk_forward`).
  The six folds grade a config that was picked by looking at all six. The forward
  walk re-chooses at four cut points using only trades that *closed* before the
  cut (minus a 14-bar purge gap, so a position open at the cut cannot leak its own
  outcome) and then scores the next slice. A rule must be positive out of sample,
  positive in most slices, and still keep at least half its own out-of-sample edge
  on the newest slice, or it is graded **FADED** and refused. Measured: all four
  `ha_trend 120 n=3` configs — the top of the leaderboard and the live rule —
  average +0.84R across the walk and earn +0.008R on the newest slice, 1% of it.
  `bb_walk` and `sma_cross D` pass on the same test.
- **A rule has to be a plateau, not a point** (`wf.surface`). Folds grade one
  config and the boundary sweep re-cuts one config; neither ever leaves it. So
  the graded config is re-measured one grid step away on each knob the queue
  itself searches (its parameters from `wf.PARAM_AXES`, and the stop grid), one
  axis at a time, every neighbour scored in the fold grade's own unit — per-trade
  R after both legs. A config is a plateau when at least 75% of its scorable
  neighbours still earn per trade **and** the worst of them keeps at least half
  the centre's edge; otherwise it is labelled **SPIKE** and refused, with the
  neighbour that broke it named. Measured on BTC, 120m–daily, 2026-12-01: of 22
  configs positive in every fold, **12 pay the boundary sweep and only 3 are
  both swept-robust and plateaus** — 9 are swept-robust but still spikes, 3 are
  plateaus that the sweep refuses, 7 fail both.
  The live `ha_trend 120 n=3 2xATR` is the clearest: +0.570R/trade at the centre,
  while its own neighbour at n=2 — the very next grid step — keeps +0.094R, 16%
  of it. `bb_walk 120 k=2.5` reads 5/6 at +0.134R and 3/6 at +0.056R one step
  over. A neighbour that never traded is counted as unscorable, never as a loss,
  and a neighbourhood that could not be simulated is `unproven` — never a pass.
- Signals decide on a closed bar and fill at the next open; no lookahead.
- Fees are recorded per trade, so `equity == start + Σpnl − Σfees` exactly.
- The watcher is silent unless a signal fires; the research tick is silent unless
  something changes.
