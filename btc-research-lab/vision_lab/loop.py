"""The research loop: one work unit per tick, no repeats, pausable.

Design: the *tick* is cheap and script-only (seconds, no model). It always knows
the next unmeasured thing to run, because the queue is derived from the registry
rather than authored by hand. When the queue runs out of measurable work it sets
a flag asking for a new idea — that is the only moment a model needs to think.
"""
from __future__ import annotations

import itertools
import json
from datetime import datetime, timezone
from pathlib import Path

from . import config, crossval, families, research

PAUSE = config.DATA / "PAUSE"
STATE = config.DATA / "loop_state.json"
NEEDS_IDEA = config.DATA / "loop_needs_idea.json"
AUTOSHIP = config.DATA / "loop_autoship"

# bounded parameter neighbourhoods, so the loop cannot wander forever
# How much of a family's own variable space gets walked. The user's standing
# instruction is to sweep the relevant script variables, and the old grids did not:
# sma_cross and ao_cross had 4 pairs each out of hundreds, ha_trend 4 values,
# rsi_reversion 4. A best reading that happened to sit inside a 4-point grid is a
# coincidence, not a finding. Wide but bounded — a 5m cell costs about 2 seconds.
_FIB = (1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233)

PARAM_GRID = {
    # Added 2026-12-10 with the family itself (the Dual Thrust lead). The first row
    # is the rule as the lead declares it - a four-day mixed-extreme range, half of
    # it either side of the session open, flat at the day boundary. The neighbours
    # walk the two knobs the claim names plus the family's own control: `carry`
    # holds the position through the level reset, which is the arm that separates
    # "the open is a good reference" from "the day-end exit is the good part".
    "dual_thrust": [{"look_days": 4, "k": 0.5, "carry": False}]
                   + [{"k": v} for v in (0.3, 0.8)]
                   + [{"look_days": n} for n in (2, 8)]
                   + [{"carry": True}],
    # Four families added 2026-12-09 from that day's discovery sweep. The first
    # entry of each grid is the setting the lead itself declares, and it is the one
    # the canonical queue measures; the neighbours exist so the stability surface
    # can bracket that exact cell rather than judging it alone.
    "macd_divergence": [{"fast": 12, "slow": 26, "signal": 9, "lbL": 7, "lbR": 2,
                         "ma_fast": 150, "ma_slow": 600, "zero_gate": True,
                         "max_bars": 24, "arm": "both"}]
                       + [{"lbL": n} for n in (5, 9)]
                       + [{"max_bars": m} for m in (12, 48)]
                       + [{"zero_gate": False}, {"arm": "long"}],
    "flipflop_level": [{"look": 20, "arm": "both", "max_bars": 0}]
                      + [{"look": n} for n in (10, 40)]
                      + [{"max_bars": 24}],
    "trail_pilot": [{"trail_atr": 2.0, "atr_n": 10, "vol_q": 0.75, "trend_len": 200,
                     "max_bars": 0, "arm": "long"}]
                   + [{"trail_atr": t} for t in (1.5, 2.5)]
                   + [{"arm": "both"}, {"trend_len": 0}, {"vol_q": 1.0}],
    "corridor_rebound": [{"windows": [50, 100, 200], "r2_min": 0.35, "band": 1.5,
                          "dip": 1.0, "reclaim": 0.5, "setup_memory": 5,
                          "max_bars": 30, "arm": "both"}]
                        + [{"band": b} for b in (1.0, 2.0)]
                        + [{"r2_min": r} for r in (0.25, 0.5)]
                        + [{"max_bars": m} for m in (15, 60)],
    # Six families added 2026-12-08. Each grid walks only the knob its own claim
    # names, plus the default value so `wf.axes_for` can bracket it exactly (a cell
    # that resolves to an already-measured config costs nothing — the queue's
    # `_tested_configs` skips it — but its VALUE is what makes the neighbours
    # checkable, which is why a bare "the default is implicit" grid is worse than
    # this one).
    "keltner_break": [{"mult": m} for m in (1.5, 2.0, 2.5)]
                     + [{"n": n} for n in (20, 50)],
    "macd_hist": [{"arm": a} for a in ("long", "both")]
                 + [{"fast": 8, "slow": 21}],
    "donchian_trail": [{"n": n} for n in (10, 20, 40)]
                      + [{"trail_atr": t} for t in (2.0, 3.0, 4.0)],
    "zscore_reversion": [{"z": z} for z in (1.5, 2.0, 2.5)]
                        + [{"n": n} for n in (24, 48, 96)],
    "shooting_star": [{"wick": w} for w in (1.5, 2.0, 3.0)]
                     + [{"max_bars": m} for m in (2, 4, 8)]
                     + [{"arm": a} for a in ("short", "both")],
    "vwap_dev": [{"dev": d} for d in (1.5, 2.0, 2.5)]
                + [{"max_bars": m} for m in (24, 48)],
    # Added 2026-12-09 with the family itself. `share` is how much of the day is
    # held and `look` the window the hours are ranked on — the two knobs the claim
    # names. The default pair (0.125, 21) is included so `wf.axes_for` brackets the
    # canonical cell instead of walking a grid that does not contain it.
    "hour_drift": [{"share": s} for s in (0.04, 0.125, 0.25)]
                  + [{"look": n} for n in (7, 21, 63)],
    # Added 2026-12-09 with the family itself. `low`/`high` are where inside the
    # bar's own range a close has to land to count; `n` is the mean the trend
    # filter leans on and `max_bars` the fixed hold. The default row is first so
    # the canonical cell is the setting the docstring describes; `trend="off"` and
    # the two one-sided arms are queued as their own cells so the filter and the
    # short side each have a measurement that does not include them.
    "ibs_reversion": [{"n": 200, "low": 0.2, "high": 0.8, "max_bars": 12}]
                     + [{"low": l} for l in (0.1, 0.15, 0.25, 0.3)]
                     + [{"high": h} for h in (0.7, 0.9)]
                     + [{"n": nn} for nn in (50, 100, 400)]
                     + [{"max_bars": m} for m in (6, 24, 48)]
                     + [{"trend": "off"}, {"arm": "long"}, {"arm": "short"}],
    "ha_trend": [{"n": v} for v in (1, 2, 3, 4, 5, 6, 8, 10, 13, 21)],
    "bb_walk": [{"n": n, "k": k, "confirm": c}
                for n in (10, 20, 40) for k in (1.5, 2.0, 2.5, 3.0)
                for c in (1, 2, 3, 5)],
    "sma_cross": [{"fast": f, "slow": s} for f in _FIB for s in _FIB if f < s],
    "ao_cross": [{"fast": f, "slow": s} for f in _FIB for s in _FIB if f < s],
    "rsi_reversion": [{"n": n, "low": lo, "high": hi}
                      for n in (7, 14, 21) for lo in (10, 20, 25, 30, 35)
                      for hi in (65, 70, 75, 80, 90) if lo + 20 <= hi],
    "psar": [],
    "vwap_reclaim": [{"dev": d, "max_bars": m}
                     for d in (0.5, 1.0, 1.5, 2.0, 2.5)
                     for m in (6, 12, 24, 48)],
    "range_fade": [{"n": n, "retest_bars": r, "confirm": c}
                   for n in (10, 20, 40, 80) for r in (1, 3, 6)
                   for c in (False, True)],
    "rsi_confirm": [{"high": h, "max_bars": m}
                    for h in (60, 65, 70, 75, 80) for m in (6, 12, 24, 48)],
    # Ratchet-only exit. The grid is deliberately small: the mechanism is one
    # idea (the trail is the whole exit), and the prototype already says it pays
    # only where a hold is measured in days, so four cells are enough to record
    # it on every frame instead of burning the queue on a dead axis.
    "trail_ride": [{"n": n, "trail_atr": t, "regime_len": r}
                   for n in (20, 55) for t in (2.0, 3.0, 4.0) for r in (0, 200)]
                  # The queued "trade only when volatility is expanding" lead, in
                  # its one measurable form: the channel break is taken only while
                  # relative ATR sits in the top slice of its own trailing window
                  # (`families.vol_rank`). Two cells, not a grid: the gate has one
                  # meaningful setting (how selective) and the prototype already
                  # showed the answer does not change between 0.75 and 0.85.
                  + [{"n": 20, "trail_atr": 4.0, "regime_len": 200,
                      "vol_gate": 0.85, "vol_look": 576},
                     {"n": 20, "trail_atr": 3.0, "regime_len": 200,
                      "vol_gate": 0.75, "vol_look": 576}],
    # Structure breaks. The swing width is how fussy a level has to be to count
    # (a 2-bar pivot is noise, an 8-bar pivot is a swing the desk watched); the
    # time stop is the only way out that is not a structural flip. Two of the
    # cells carry the video's own HH/HL filter so the queue measures whether the
    # trend state adds anything rather than assuming it.
    "swing_structure": [{"n": n, "max_bars": m}
                        for n in (2, 3, 5, 8) for m in (6, 12, 24, 48)]
                       + [{"n": 5, "max_bars": 24, "structure": True},
                          {"n": 8, "max_bars": 12, "structure": True}],
    # Confluence break (lead: jacobegolding, "Adaptive Market Structure Pro V3.8",
    # TradingView EPLJ6OlF, queued 2026-12-07). The grid is built around the ONE
    # claim the script makes - that a level a slower frame also stands at is worth
    # more than a level only the trading frame sees - so no cell bundles two
    # ideas:
    #   * `arm` is the witness itself. `solo` is the identical break with the
    #     witness deleted (the control), `confluence` is the lead, and `apart` is
    #     the mirror, so a positive reading cannot be credited to trading less
    #     often.
    #   * `htf_tf` is how much slower the witness's frame is: a daily swing beside
    #     a 4-hour level is the natural reading; a daily swing beside a 1-hour
    #     Level is the claim stretched, and `W` (a weekly swing) is the claim
    #     stretched the other way. Without this axis the witness would be measured
    #     at exactly one speed and a wrong choice would look like a dead idea.
    #   * `tol` is how close counts as "the same price" - the whole definition of
    #     confluence, and the one knob the script's own display thresholds.
    #   * `exit_n` and the stop are the exits, walked because the family's own
    #     exit is a later measurement and not part of this claim.
    # `max_bars=0` (no clock) is the stored rule and is not re-queued.
    "confluence_break": ([{"arm": a, "htf_tf": "D", "max_bars": 0}
                          for a in ("solo", "confluence", "apart")]
                         + [{"arm": "confluence", "htf_tf": tf, "max_bars": 0}
                            for tf in ("240", "W")]
                         + [{"arm": "confluence", "tol": t, "max_bars": 0}
                            for t in (0.25, 0.5, 1.0, 2.0, 4.0)]
                         + [{"arm": "confluence", "htf_pivot": hp_, "max_bars": 0}
                            for hp_ in (3, 8)]
                         + [{"arm": "confluence", "n": n_, "max_bars": 0}
                            for n_ in (3, 8)]
                         + [{"arm": a, "exit_n": 20, "max_bars": 0}
                            for a in ("solo", "confluence")]),
    # Price shelves that have repeatedly rejected price (Zeiierman's "Volume
    # Reclaim Nodes"). Three knobs and a small grid: how far back the shelf map
    # looks, how many rejections make a wall, and how long a break is given. The
    # target axis is included because the exit is the whole question on a frame
    # where the fee alone is 0.29R a trade.
    "vol_shelves": [{"look": lk, "min_touches": t, "max_bars": m, "target_atr": g}
                    for lk in (288, 576) for t in (4, 8, 12)
                    for m in (6, 12) for g in (0.0, 1.0)],
    # Compression break (own proposal). The `q=0` cells are the control arm: the
    # same breakout with the volatility gate switched off, so the grid measures
    # what the gate adds rather than only what the gated rule earns. Two gate
    # levels, not five: the question is "does a filter help at all", and a finer
    # sweep of a filter that the probe already suggests subtracts value would only
    # buy trials, not information.
    "vol_squeeze": [{"n": n, "q": q, "max_bars": m}
                    for n in (20, 55) for q in (0.0, 0.25, 0.5) for m in (12, 24)],
    # Squeeze box (lead: KingDonut, "SqueezeBox", TradingView EjCYxGPB). The grid
    # is built around the THREE things the script claims, one axis each, so no
    # cell bundles two of them:
    #   * `confirm` — `full` is the published rule; `close` deletes both
    #     confirmation halves (the control that says what the confirmation is
    #     worth), and `expand`/`momentum` keep one half each. Without the split a
    #     positive `full` cell could not be told apart from "the bands were
    #     expanding anyway".
    #   * `min_squeeze` — 2 is the script's own default, 1 is "any one narrowing
    #     candle", and 0 is the ungated control: the identical box break on a tape
    #     that was never required to contract, which is the only reading that can
    #     say whether the contraction carries anything.
    #   * `k` and the two band lengths — the widths the box is drawn at. `fast`/
    #     `slow` are the script's own 21/34; 13/21 is one classic Fibonacci pair
    #     back and exists so the box is not assumed to need the author's numbers.
    # `max_bars` adds the time stop and `box_life` limits how stale a box may be.
    "volume_flow": ([{"arm": a, "thresh": t, "max_bars": 0}
                     for a in ("flow", "price", "fade")
                     for t in (1.0, 1.5, 2.0, 2.5)]
                    # the smoothing the lead ships and one step either side, with the
                    # control arm beside each, so a spike in the smoothing cannot be
                    # read as the volume's contribution
                    + [{"arm": a, "thresh": 2.0, "max_bars": 0, "smooth": s}
                       for a in ("flow", "price") for s in (5, 9, 14, 21)]
                    # the median window and the spike cap: the two stages that make
                    # the reading "relative volume" at all
                    + [{"arm": "flow", "thresh": 2.0, "max_bars": 0, "look": lk}
                       for lk in (144, 240, 480, 960)]
                    + [{"arm": "flow", "thresh": 2.0, "max_bars": 0, "cap": cp}
                       for cp in (0.0, 2.0, 4.0, 8.0)]
                    # the time stop, against no time stop at all
                    + [{"arm": "flow", "thresh": 2.0, "max_bars": mb}
                       for mb in (12, 24, 48)]
                    # the shipped configuration, queued explicitly so the setting the
                    # record speaks about is never the one point missing from it
                    + [{"arm": "flow", "smooth": 9, "look": 480, "cap": 4.0,
                        "thresh": 2.0, "rms_win": 240, "max_bars": 0}]),
    "squeezebox": ([{"confirm": c, "min_squeeze": ms, "k": 2.0, "max_bars": mb}
                    for c in ("full", "close", "expand", "momentum")
                    for ms in (0, 1, 2) for mb in (0, 24)]
                   + [{"confirm": "full", "min_squeeze": 2, "k": kk, "max_bars": 0}
                      for kk in (1.0, 1.5, 2.5, 3.0)]
                   + [{"confirm": "full", "min_squeeze": 2, "k": 2.0, "max_bars": 0,
                       "fast": f_, "slow": s_}
                      for f_, s_ in ((13, 21), (21, 34), (21, 55))]
                   + [{"confirm": "full", "min_squeeze": 2, "k": 2.0, "max_bars": 0,
                       "box_life": bl} for bl in (24, 96, 240)]
                   + [{"confirm": "full", "min_squeeze": 2, "k": 2.0, "max_bars": 0,
                       "mom_smooth": sm} for sm in (0, 3, 6)]
                   # The shipped configuration, queued explicitly so the setting the
                   # report speaks about is never the one point missing from the
                   # record.
                   + [{"confirm": "full", "min_squeeze": 2, "k": 2.0, "max_bars": 0,
                       "fast": 21, "slow": 34, "mom_len": 3, "mom_smooth": 3,
                       "box_life": 96}]),
    # Cloud break (lead: the SAME repo's `trend4h/specs/zmid1d_cloud4h.json`, built
    # 2026-12-07). Two claims, and each is queued against its own control rather
    # than trusted: `arm` is the displacement itself — `cloud` reads the spans as
    # they were drawn 26 bars ago, `flat` reads the identical spans on the current
    # bar, so whatever the projection is worth is the difference between them; and
    # `gate` is the permission — `near` is the lead's "daily close within 1 sigma
    # of SMA(75)", `far` is its mirror, `off` is no permission at all. `sigma` and
    # the average's length are swept on the `near` arm only, because the mirror
    # exists to grade the claim and not to be tuned into agreement with it. The
    # cloud's four constants and the ratchet walk every value the repo did not
    # choose, so a spike on one of them is visible rather than assumed away.
    "cloud_break": ([{"arm": a, "gate": "off", "max_bars": 0}
                     for a in ("cloud", "flat")]
                    + [{"arm": "cloud", "gate": g, "max_bars": 0}
                       for g in ("near", "far")]
                    + [{"arm": "cloud", "gate": "near", "gate_sigma": s, "max_bars": 0}
                       for s in (0.5, 0.75, 1.0, 1.5, 2.0)]
                    + [{"arm": "cloud", "gate": "near", "gate_len": ln, "max_bars": 0}
                       for ln in (20, 50, 75, 100)]
                    # How much slower the permission's frame is, walked exactly as
                    # `regime_break` walks its own: the claim is about a DAILY read,
                    # and one step down is the measurement that says whether this is
                    # a regime filter or a smoothing.
                    + [{"arm": "cloud", "gate": "near", "gate_tf": gt, "max_bars": 0}
                       for gt in ("D", "W")]
                    + [{"arm": "cloud", "gate": "near", "conv": c, "max_bars": 0}
                       for c in (5, 9, 13)]
                    + [{"arm": "cloud", "gate": "near", "base": b_, "max_bars": 0}
                       for b_ in (20, 26, 34)]
                    + [{"arm": "cloud", "gate": "near", "span_b": sb, "max_bars": 0}
                       for sb in (26, 52, 78)]
                    + [{"arm": "cloud", "gate": "near", "shift": sh, "max_bars": 0}
                       for sh in (0, 13, 26, 52)]
                    + [{"arm": "cloud", "gate": "near", "trail_atr": tr, "max_bars": 0}
                       for tr in (3.0, 4.0, 5.0, 6.0, 8.0)]
                    # The passing cell, queued explicitly so the setting the report
                    # speaks about is never the one point missing from the record.
                    + [{"arm": "cloud", "gate": "near", "conv": 9, "base": 26,
                        "span_b": 52, "shift": 26, "gate_len": 75, "gate_sigma": 1.0,
                        "trail_atr": 5.0, "max_bars": 0}]),
    # Regime break (lead: byttrade/free-crypto-trading-bot, `trend4h/specs/`). The
    # family's whole claim is that the permission to take a channel break comes
    # from a SLOWER frame, so the grid must walk all three parts of that sentence:
    # which reading grants permission (`measure`), at what line (`thresh`), and on
    # how much slower a frame (`regime_tf`). `gate` is the control axis — `off` and
    # the mirror `trend` are queued beside every `calm` cell, because a filter that
    # only selects trades can always look good against the unfiltered rule and
    # cannot be credited without its opposite arm. The channel's own knobs
    # (`mult`, `atr_n`, `ema_n`) and the ratchet (`trail_atr`, the repo's only
    # exit) are swept too: measured by hand, the width and the trail are where the
    # money moves, so a stop-only probe would grade the wrong knobs.
    "regime_break": ([{"gate": g, "measure": "adx", "thresh": t, "regime_tf": "D",
                       "max_bars": 0}
                      for g in ("off", "calm", "trend")
                      for t in (15.0, 18.0, 20.0, 22.0, 25.0, 30.0)]
                     + [{"gate": "calm", "measure": "bbw", "thresh": t, "regime_tf": "D",
                         "max_bars": 0} for t in (0.10, 0.20, 0.30, 0.40)]
                     + [{"gate": "calm", "measure": "bbw", "thresh": 0.20,
                         "regime_tf": "D", "max_bars": 0}]
                     + [{"gate": "calm", "measure": "adx", "thresh": 20.0,
                         "regime_tf": rt, "max_bars": 0} for rt in ("D", "240")]
                     + [{"gate": "calm", "measure": "adx", "thresh": 20.0,
                         "regime_tf": "D", "trail_atr": tr, "max_bars": 0}
                        for tr in (2.0, 3.0, 4.0, 5.0, 6.0, 8.0)]
                     + [{"gate": "calm", "measure": "adx", "thresh": 20.0,
                         "regime_tf": "D", "mult": m_, "max_bars": 0}
                        for m_ in (1.5, 2.0, 2.5, 3.0)]
                     + [{"gate": "calm", "measure": "adx", "thresh": 20.0,
                         "regime_tf": "D", "atr_n": a_, "max_bars": 0}
                        for a_ in (10, 14, 20, 28)]
                     + [{"gate": "calm", "measure": "adx", "thresh": 20.0,
                         "regime_tf": "D", "ema_n": e_, "max_bars": 0}
                        for e_ in (10, 20, 34, 55)]
                     # The passing cell, queued explicitly so the setting the report
                     # speaks about is never the one point missing from the record.
                     + [{"gate": "calm", "measure": "adx", "thresh": 20.0,
                         "regime_tf": "D", "ema_n": 20, "atr_n": 20, "mult": 2.0,
                         "trail_atr": 5.0, "max_bars": 0}]),
    # Adaptive polynomial trend (lead: Julien_Exe's "Adaptive Polynomial Trend
    # Finder", TradingView K7vqwfrh). The lead is two claims in one script, and a
    # single cell would grade them as one:
    #   * `deg` — 2 is the curved read the script is about, 1 is the identical
    #     windows, the identical selection and a straight line. Without the 1 the
    #     bend could never be told apart from being a regression channel.
    #   * `pick` — True keeps the best-fitting window (the search), False holds
    #     the short window alone. Without the False the search has no baseline.
    #   * `arm` — `counter` is the mirror (fade the read), and `long`/`short` say
    #     whether the rule is one claim or two wearing one name.
    "poly_trend": ([{"arm": a, "deg": d, "pick": p, "max_bars": mb}
                    for a in ("both", "counter", "long", "short")
                    for d in (2, 1) for p in (True, False) for mb in (0, 24)]
                   # Window lengths: the shipped pair, one much shorter and one
                   # much longer, so the read is not assumed to need 20/80.
                   + [{"arm": "both", "deg": 2, "pick": True, "max_bars": 0,
                       "short": s_, "long": l_}
                      for s_, l_ in ((10, 40), (20, 80), (40, 160), (80, 240))]
                   # The lead's confidence floor, on the curved arm and its
                   # straight-line control at the same values, so the floor is
                   # measured as a filter rather than as a different rule.
                   + [{"arm": "both", "deg": d, "pick": True, "max_bars": 0,
                       "r2_min": q} for d in (2, 1) for q in (0.25, 0.5, 0.75)]
                   # The shipped configuration, queued explicitly so the setting
                   # the report speaks about is not the one point missing from the
                   # record.
                   + [{"arm": "both", "deg": 2, "pick": True, "short": 20,
                       "long": 80, "r2_min": 0.0, "max_bars": 0}]),
    # Relative-volume anomalies (lead: QuantNomad's "Relative Volume &
    # Anomalies"). The lead's whole content is a normalisation, so the grid
    # measures BOTH baselines and BOTH directions at the same multiplier, plus
    # `mult=0` as the ungated control. Without the `flat` cells the time-of-day
    # claim would be unfalsifiable; without the `fade` cells a positive reading
    # could not be attributed to the volume event rather than to the bar's own
    # direction. Multiplier 2 and 3 only: the question is whether the gate helps
    # at all, not where its optimum sits.
    "rel_volume": [{"mult": m, "arm": a, "norm": n, "max_bars": 12}
                   for m in (0.0, 2.0, 3.0)
                   for a in ("follow", "fade")
                   for n in ("tod", "flat")],
    # The 200-EMA corridor (lead: The Secret Mindset's 2-EMA scalping video,
    # wqfur7J3Pt8). Two axes, and each carries a claim rather than a guess:
    #   * `arm` — `escape` is the control (take the escape itself), `pullback` the
    #     lead (wait for the first return). Without the control the pullback's
    #     reading could be credited to the corridor when every channel rule here
    #     already earns something.
    #   * `touch` — 1 is the video's setup, 2 the return it calls a coin flip, so
    #     its own claim is measured on this tape instead of quoted.
    # `topq` and `flips` are the video's close-position and chop filters, each
    # measured at its own value beside 0 (off): a filter is only worth its cost if
    # the cell without it is on the record too.
    "ema_channel": ([{"arm": a, "touch": 1, "max_bars": 0}
                     for a in ("escape", "pullback")]
                    + [{"arm": "pullback", "touch": t, "max_bars": 0} for t in (2, 3)]
                    + [{"arm": a, "touch": 1, "topq": q, "max_bars": 0}
                       for a in ("escape", "pullback") for q in (0.5, 0.75)]
                    + [{"arm": a, "touch": 1, "flips": f, "max_bars": 0}
                       for a in ("escape", "pullback") for f in (2, 3)]
                    # The chop filter's own window. The video counts crossings over
                    # the last 20 bars; 10 and 40 say whether that lookback is a
                    # setting or an assumption.
                    + [{"arm": "pullback", "touch": 1, "flips": 2, "flip_look": fl,
                        "max_bars": 0} for fl in (10, 40)]
                    # The lever the video is emphatic about is the length, not the
                    # 200 it ships; one much shorter and one much longer say whether
                    # the corridor needs the author's number.
                    + [{"arm": a, "touch": 1, "length": ln, "max_bars": 0}
                       for a in ("escape", "pullback") for ln in (100, 300)]
                    # The shipped configuration, queued explicitly so the setting
                    # the report speaks about is never the one point missing.
                    + [{"arm": "pullback", "touch": 1, "length": 200, "topq": 0.0,
                        "flips": 0, "max_bars": 0}]),
    # The 20-bar breakout retest behind a Guppy ribbon (lead: blitz_algo's
    # "Tidemark | Guppy Ribbon Breakout Retest", sxiVz08F). Three axes, each a
    # claim rather than a guess:
    #   * `arm` — `break` takes the breakout itself (every channel rule this lab
    #     has), `retest` waits for the level to be tested. The difference IS the
    #     lead's one original idea, so both are queued.
    #   * `tide` — `on` is the lead, `off` deletes the ribbon and asks the same
    #     geometry bare. Without it a positive number could be the 20-bar breakout
    #     wearing a ribbon's name.
    #   * `swap_exit` — the lead's exit (close when the ribbon swaps), measured at
    #     1 beside the default level-failure exit at 0.
    # `look` and `wait` are the two constants the description names (20 bars, 15
    # bars), swept once each side so the author's numbers are measured rather than
    # assumed: 10/40 for the level, 8/30 for the patience.
    "ribbon_retest": ([{"arm": a, "tide": t, "exit_mode": "state", "max_bars": 0}
                       for a in ("break", "retest") for t in ("on", "off")]
                      + [{"arm": "retest", "tide": "on", "exit_mode": "level", "max_bars": 0}]
                      + [{"arm": a, "tide": "on", "look": lk, "exit_mode": "state",
                          "max_bars": 0}
                         for a in ("break", "retest") for lk in (10, 40)]
                      + [{"arm": "retest", "tide": "on", "wait": w, "exit_mode": "state",
                          "max_bars": 0} for w in (8, 30)]
                      # The shipped configuration, queued explicitly so the setting
                      # the report speaks about is never the one point missing.
                      + [{"arm": "retest", "tide": "on", "look": 20, "wait": 15,
                          "slope": 5, "exit_mode": "state", "max_bars": 0}]),
    # Liquidity sweep (lead: JPT's Volume Map + Liquidity Taken). Two questions,
    # two small axes. `pivot` sets how fussy a level has to be to count as one
    # where stops rest. `vol_mult` is the lead's actual claim: 0.0 is the gate
    # OFF and is the control arm the gate has to beat; 1.0 and 1.5 ask whether
    # "above average" or "clearly heavy" is the right reading. No finer sweep of
    # a filter the probe already shows subtracting value would only buy trials.
    "liquidity_sweep": [{"pivot": p, "vol_mult": g, "max_bars": m}
                        for p in (3, 5, 8) for g in (0.0, 1.0, 1.5)
                        for m in (6, 12)],
    # Step grid (lead: sanmaxdev/twingrid-binance). Two knobs, both real: how far
    # from the anchor the grid buys (`step_atr`), and what it takes off the table
    # (`target_atr`). `target_atr=0` is the control arm — the same entries exited
    # only on a return to the anchor — so the grid's fixed target is measured
    # rather than assumed. `anchor` is held at one value: it is the reference the
    # grid is built around, and sweeping it would ask a different question
    # (which lookback is the "mean") before the first one is answered.
    "grid_fade": [{"anchor": 240, "step_atr": s, "target_atr": t, "max_bars": 48}
                  for s in (1.0, 2.0, 3.0) for t in (0.0, 1.0, 2.0)],
    # Session map (lead: lucymatos' OHLC StatMap). The payoff is asymmetric by
    # construction (~3.5:1), so a profitable gross reading means nothing on its
    # own: `random` is the seeded null the open arm has to beat, `short` is the
    # mirror that shows whether the map carries any direction, and
    # `barrier="atr"` is the same shape with the statistics removed. Four cells
    # at one session length answer the claim; the fifth asks whether the daily
    # version is different from the 4-hour one before any finer sweep is bought.
    "session_map": [{"arm": "long", "barrier": "map", "epoch": 16},
                    {"arm": "short", "barrier": "map", "epoch": 16},
                    {"arm": "random", "barrier": "map", "epoch": 16},
                    {"arm": "long", "barrier": "atr", "epoch": 16},
                    {"arm": "long", "barrier": "map", "epoch": 96}],
    # Fibonacci retracement (lead: MAlphaCore "M-Alpha-Fibonacci Check"). The
    # queue walks the named ratios because *which* ratio is the entire claim, and
    # carries the seeded arbitrary-depth arm as its own cell: without that control
    # the family would only answer "does buying a pullback pay", which the
    # mean-reversion families here already answer. `swing` is held at 5 so the
    # first seven cells vary one thing at a time; the time stop is sampled at its
    # two ends rather than swept.
    "fib_retrace": ([{"swing": 5, "depth": d, "random_depth": False, "tol": 0.25,
                      "max_bars": 24}
                     for d in (38.2, 50.0, 61.8, 78.6)]
                    + [{"swing": 5, "depth": 61.8, "random_depth": True, "tol": 0.25,
                        "max_bars": 24}]
                    + [{"swing": 5, "depth": 61.8, "random_depth": False, "tol": 0.25,
                        "max_bars": m} for m in (12, 48)]),
    # Order block (lead: Kelly Carter, "Demand Supply & Order Block Pro"). The
    # queue's whole question is the retest: `retest=False` cells are the control
    # arm — the identical break, entered on its own close — so the difference is
    # attributable to waiting for the origin candle rather than to breaking
    # structure. Two pivots (how fussy a swing has to be) and two patience
    # settings, because the retest either happens quickly or the block is stale.
    #
    # `origin` carries the SECOND script's claim (Thomas-Sterling, "Order Block,
    # Demand & Supply Pro + BOS CHoCH", nIUVQWge, queued 2026-12-05): the block is
    # supposed to behave differently when it follows a break that continues the
    # trend (BOS) than when it follows one that reverses it (CHoCH). Three cells
    # at the shipped settings — `both` (the control, which reproduces every older
    # row exactly), `bos` and `choch` — so the split is measured on one tape and
    # the difference is attributable to it rather than to a different pivot or
    # retest window.
    "order_block": ([{"pivot": p, "block": 20, "retest": True, "retest_bars": r,
                      "max_bars": 24}
                     for p in (3, 5) for r in (3, 6, 12)]
                    + [{"pivot": p, "block": 20, "retest": False, "retest_bars": 6,
                        "max_bars": 24} for p in (3, 5)]
                    + [{"pivot": 5, "block": 20, "retest": True, "retest_bars": 6,
                        "max_bars": 24, "origin": o}
                       for o in ("both", "bos", "choch")]
                    # The higher-timeframe structure gate on the one arm that
                    # paid: the 4h continuation block was the only cell here with
                    # a positive net ($0.95 a trade) and it failed the bar on
                    # where the money sat, so the open question is whether a
                    # slower trend read rescues it on frames with enough trades.
                    # `off` is already covered above on every cell; the three
                    # filtered readings are queued at the passing `bos` setting,
                    # `counter` and `neutral` as the controls that say whether the
                    # filter does anything at all. The grid is per family and
                    # applies to every frame, so on 4h itself these cells are
                    # measured too and record `no trades`: a 4h bar has no slower
                    # 4h read of itself and the gate refuses to be built rather
                    # than silently passing the trade. That row is the honest
                    # record of it, not a wasted run.
                    + [{"pivot": 5, "block": 20, "retest": True, "retest_bars": 6,
                        "max_bars": 24, "origin": "bos", "gate": g,
                        "gate_tf": "240", "gate_pivot": 5}
                       for g in ("aligned", "counter", "neutral")]),
    # Change of character + wick sweep (lead: LuxAlgo, video aPsGPQfOclo). The
    # claim is three-part, so all four arms are queued: `break` is the bare swing
    # break, `choch` the trend flip alone, `sweep` the sweep-continuation alone,
    # and `both` the lead. The three control arms are the point — a `both` cell
    # that loses says nothing about *which* part of the lead is missing unless its
    # own halves were measured on the same tape. Two pivots, since `n` is how
    # fussy a level has to be before its sweep means anything.
    "choch_sweep": [{"n": p, "window": 12, "arm": a, "max_bars": m}
                    for p in (3, 5) for a in ("break", "choch", "sweep", "both")
                    for m in (6, 12)],
    # Guppy multiple moving average (lead: MarkitTick, TradingView xqoCO5vx). The
    # whole claim is that a *cluster* beats one line per horizon, so `pair` — the
    # same twelve averages read as one cross — is queued on every frame beside the
    # two cluster readings. Without it a positive cell could not be attributed to
    # the breadth the lead is about. Two time stops, because the state changes are
    # the exit that matters and `max_bars` is only the backstop.
    "gmma": [{"arm": a, "max_bars": m}
             for a in ("pair", "avg", "full") for m in (12, 24)],
    # The three arms are one experiment: `off` is the ungraded control every
    # graded arm must beat, and `top`/`bottom` are the two halves of the lead's
    # grade. Queued together so the tape is identical across them.
    "sweep_grade": [{"arm": a, "max_bars": m}
                    for a in ("off", "top", "bottom") for m in (12, 24)],
    # Drift trend (lead: RafaelZioni, "Quant Drift Kelly Options"). The filter's
    # own claim is that it weights new readings better than a plain average, so
    # the `mean` arm is queued at the same settings as its matching `kalman` arm
    # and is the only reason this family can answer anything. The lead author
    # says the read is "stronger over longer horizons", and the objective here is
    # the 15-minute scalp, so `horizon` is swept from the scalp end (2 bars = 30
    # minutes) to the longest cell that is still intraday (16 bars = 4 hours)
    # rather than swept wide: a setting that only works on a two-day hold is not
    # a scalp, and the stop grid would find that out before the horizon axis did.
    # Two conviction thresholds, because "how selective" is the knob that sets
    # the trade count and the fee bill together.
    "drift_trend": ([{"arm": a, "qr": q, "horizon": h, "thresh": t, "max_bars": 48}
                     for a in ("kalman", "mean")
                     for q in (0.05, 0.2) for h in (2, 8)
                     for t in (0.58, 0.65)]
                    + [{"arm": "kalman", "qr": 0.05, "horizon": 16, "thresh": 0.58,
                        "max_bars": 48}]),
    # SuperTrend (lead: GOLD_HUNTER_SIGNALS "SuperTrend Pro", TradingView
    # FY7bncWH). The whole claim is the one-sided ratchet on the ATR band, so the
    # `band` arm is queued beside every `supertrend` cell — the identical bands
    # with the ratchet removed. Two multipliers because how far the band sits
    # from price is the knob that sets both the trade count and how much of a run
    # the state survives, and `max_bars=0` stays in the grid so the published
    # rule (state-only exit) is measured rather than assumed to be a swing.
    # The measured band widths. The passing config of this rule — the one the
    # owner's report leads with — sits at mult 6 with a 5xATR catastrophe stop:
    # +$1.22 a trade net, 5 of 6 stretches positive. But the grid below used to
    # stop at mult 3, so `wf.axes_for` (which walks the queue's own values when a
    # family declares no hand-written grid) could not step the width axis at all:
    # the surface probe reported "mult 6.0 — not in the declared grid" and graded
    # the spike check on the arm, the time stop and the stop distance while the
    # knob the rule actually lives on was withheld. Measured 2026-12-04 by hand
    # on BTC 15m, enduring entry, 5xATR stop, $ per trade net:
    #   width 4 -> -$0.01      width 5 -> -$0.07
    #   width 6 -> +$1.09      width 7 -> +$0.15      width 8 -> -$0.15
    # so one step either side of 6 is already thinner and this rule is one band
    # width, not a region — a verdict the check could not reach until the grid
    # contained the value. The steps are 1-wide around 5-7 and the `band` control
    # now also runs at width 6, so the ratchet is compared at the rule's own
    # width instead of only at 2 and 3.
    #
    # The ATR length is the one knob every SuperTrend implementation carries and
    # this grid never walked it: the family's docstring has said since 2026-12-04
    # that "`mult`/`n` are queued as their own cells rather than trusted", `mult`
    # was, and `n` was pinned at 10 in all 258 stored rows. That is not a cosmetic
    # gap — `wf.axes_for` derives this family's walkable neighbourhood FROM this
    # list, so the probe's `n` axis held the single value 10 and the spike check
    # could not step the length at all while still calling itself a plateau test.
    # Measured by hand before queuing these cells (BTC, maker entry / taker exit,
    # 5xATR stop, dollars per trade net of fees, funding and spread, 15m over
    # 2,000 days): n=5 $0.03, n=7 $0.63, n=10 $1.39, n=14 $0.82, n=20 $1.17,
    # n=30 $0.35 — every length still pays and the wins-per-stretch count moves
    # 3, 4, 6, 3, 5, 4, so the length is a region and the passing setting is its
    # best point inside it.
    #
    # The leading cells are axis *seeds*, not research: `neighbours` steps a knob by
    # list index, so each derived axis only brackets its own value correctly if the
    # list ascends by first appearance. Every band width 2-8 has to be seen in order
    # and every ATR length 5-30 has to be seen in order, which the diagonal below
    # does in one pass. Each is an ordinary measurement and is recorded as such;
    # width 2 is the grid's worst setting, so it is expected to lose.
    # The passing cell (width 6, length 10) is queued explicitly underneath so it is
    # never the one point in the region that is missing from the record.
    "supertrend": ([{"arm": "supertrend", "mult": m, "n": n, "max_bars": 0}
                    for m, n in ((2.0, 5), (3.0, 7), (4.0, 10), (5.0, 14),
                                 (6.0, 20), (7.0, 30), (8.0, 10))]
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0}]
                   + [{"arm": a, "mult": m, "n": 10, "max_bars": mb}
                      for a in ("supertrend", "band") for m in (2.0, 3.0)
                      for mb in (0, 16)]
                   + [{"arm": "band", "mult": 6.0, "n": 10, "max_bars": 0}]
                   # The higher-timeframe structure gate, measured as its own
                   # cells. `gate=off` is already covered by every cell above, so
                   # only the three filtered readings are queued: `aligned` is the
                   # lead's own claim, `counter` and `neutral` are the controls
                   # that say whether the filter is doing anything at all.
                   + [{"arm": "supertrend", "mult": m, "n": 10, "max_bars": 0,
                       "gate": g, "gate_tf": "240", "gate_pivot": 5}
                      for m in (2.0, 3.0)
                      for g in ("aligned", "counter", "neutral")]
                   # The trend-strength gate (lead: huypq6/gtic-bot `adx_dmi.py`).
                   # `strength`/`strength_min`/`strength_hold` were live knobs on
                   # `fam_supertrend` with a written measurement in its docstring and
                   # NO cell in this grid, so `next_task` could never propose them:
                   # the family accepted a filter the loop had no way to run, which
                   # is the defect this block closes rather than a new idea. Both
                   # readings are queued at the rule's own passing width, because
                   # `strong` alone cannot tell a strength edge from the act of
                   # trading less — `weak` is the mirror that decides it. Two
                   # thresholds, since the lead's 25 is Wilder's textbook line and
                   # 30 is one step off it.
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "strength": s, "strength_min": t}
                      for s in ("strong", "weak") for t in (25, 30)]
                   # The close-location entry filter (lead: The Secret Mindset,
                   # video wqfur7J3Pt8, queued 2026-12-05): "if the breakout candle
                   # closes in the top quarter of its own range, buyers finished the
                   # candle in control". `strong` is the lead's reading and `weak` is
                   # its mirror at the same threshold -- without the mirror a reading
                   # could not be told apart from "entered on fewer bars" -- and `mid`
                   # is the band that trades a similar count to `strong` while
                   # claiming no direction. Two thresholds because 0.75 is the lead's
                   # own quarter and 0.60 is one step off it.
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "entry_loc": m, "loc_q": q}
                      for m in ("strong", "weak", "mid") for q in (0.75, 0.60)]
                   # The higher-frame EMA gate (lead:
                   # src_tradingview_khajanchi_smart_ema_trades, "Khajanchi Smart EMA
                   # Trades", TradingView 9A7gY5A1, queued 2026-12-05 from the script
                   # library). Its claim is the one higher-timeframe filter this
                   # family never carried: take the ribbon cross only while a slower
                   # chart's own average agrees, and it ships reading that on the
                   # 1-hour chart with a 21-bar average. The family already had the
                   # three-state *structure* gate, which is a different reading of the
                   # same tape (swing structure, not a trend average), so this is a
                   # new mechanism and not a renamed one. `with` is the lead's arm and
                   # `against` is its mirror — without the mirror a positive reading
                   # could not be told apart from "traded fewer bars", which is the
                   # trap every filter in this family has so far fallen into.
                   # Two slower frames, one per zone the rule is used on: a 1-hour
                   # read for the 15/30-minute cells (the lead's own choice of a
                   # frame four times slower) and a daily read for the 1-hour cell.
                   # `htf_ema_hold` is queued only at the daily reading, because the
                   # question "may a turning slower trend cut a position early" is a
                   # separate experiment from "may it refuse an entry" and the 1-hour
                   # cell is the only one whose dollars are large enough to see the
                   # second commission.
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "htf_ema": m, "htf_ema_tf": tf_, "htf_ema_len": ln}
                      for m in ("with", "against")
                      for tf_, ln in (("60", 21), ("D", 50))]
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "htf_ema": m, "htf_ema_tf": "D", "htf_ema_len": 50,
                       "htf_ema_hold": True}
                      for m in ("with", "against")]
                   # The trading-window filter (lead:
                   # src_tradingview_algopro_v1_strategy_proptraderz, "AlgoPro V1
                   # Strategy | PropTraderz", TradingView 0yGCusUU, queued
                   # 2026-12-06). Its confirmations are all mechanisms this family
                   # has already measured and none paid; what the script adds and
                   # nothing here has is a clock — trade only inside a window of the
                   # day the trader types, and optionally close anything open when
                   # the window ends. Two windows, because the lead's own example is
                   # the New York open and the honest second setting is the one a
                   # European desk would type; `session="out"` is the mirror on each
                   # (the identical rule opening only OUTSIDE the same window), which
                   # is what tells an hour-of-day edge from the act of trading less,
                   # and `session_flat` is the script's own close-at-window-end.
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "session": "in", "session_from": a, "session_to": b,
                       "session_flat": False}
                      for a, b in ((13.5, 16.0), (7.0, 10.0))]
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "session": "out", "session_from": a, "session_to": b,
                       "session_flat": False}
                      for a, b in ((13.5, 16.0), (7.0, 10.0))]
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "session": "in", "session_from": 13.5, "session_to": 16.0,
                       "session_flat": True}]
                   # The exit axis, which this family has never been asked about:
                   # every stored cell rides the band flip and nothing else. Lead
                   # (byttrade/free-crypto-trading-bot, `trend4h/specs/
                   # st4h_ema50_1d.json`): its supertrend spec ships a 5xATR
                   # ratchet AND a 10xATR profit target, so both are measured here
                   # as exits laid on the identical entries. Two cells per knob —
                   # the tight end and one the rule could plausibly live with — so
                   # the answer is a direction rather than a single point.
                   # `trail_atr=0` is every stored row and is not re-queued.
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "trail_atr": t} for t in (3.0, 5.0)]
                   # The adaptive band width (lead: Kelly_Carter12, "VZ SELF-AWARE
                   # TREND SYSTEM PRO MAX", TradingView BTUXf6xL, queued 2026-12-07
                   # from the script library). Its text says the adaptive mode
                   # "adjusts the ATR multiplier according to ADX conditions rather
                   # than relying on a completely fixed multiplier" — the one
                   # mechanism no band family here has. `tight` narrows the band on
                   # quiet tape and `wide` is its mirror, without which a positive
                   # reading could not be told apart from "a band of a different
                   # average width". Three gains so the answer is a region rather
                   # than a point: 0.10 and 0.15 are the measured best, 0.25 is one
                   # step past them. `adapt_line` is Wilder's own 25 and is not
                   # swept, because it is the definition of "trending", not a knob.
                   + [{"arm": "supertrend", "mult": 6.0, "n": 10, "max_bars": 0,
                       "adapt": a, "adapt_gain": g, "adapt_line": 25.0}
                      for a in ("tight", "wide") for g in (0.10, 0.15, 0.25)]),
    # Wyckoff distribution breakdown (lead: kingshukghosh71, TradingView
    # OTLOriik). The mechanism is a range (climax high + the reaction low under
    # it) and a failed upthrust above it before the breakdown counts, so `arm`
    # is queued both ways on every cell: `breakdown` is the same range and the
    # same breakdown close with the upthrust requirement deleted, and without it
    # a losing cell could not be attributed to the part the lead is about.
    # `look` asks how big a top has to be to be a climax; `range_life` asks how
    # long a range stays a level — both are the family's own definition of its
    # event, so both are varied rather than assumed. Two time-stop cells stand
    # in for the exit axis, since the structural exit is fixed by the rule.
    "wyckoff_break": ([{"arm": a, "look": lk, "ar_atr": 2.0, "max_bars": 12,
                        "range_life": 120}
                       for a in ("wyckoff", "breakdown") for lk in (30, 60)]
                      + [{"arm": "wyckoff", "look": 30, "ar_atr": 2.0, "max_bars": 24,
                          "range_life": 120},
                         {"arm": "wyckoff", "look": 30, "ar_atr": 2.0, "max_bars": 12,
                          "range_life": 240}]),
    # Hold-out regression channel (lead: itamardrori_, "Tested Regression Channel
    # [ITA]", TradingView PCaVNM6q). The lead's mechanism is a fit frozen on past
    # bars and projected through bars it never saw, so the grid must state both
    # the frozen band and its control. `slope=False` cells are that control on
    # every setting: the identical band held flat at the fit mean, so anything a
    # leaning line earns is attributable to the lean. `arm` is queued both ways on
    # the same band because "break the edge" and "fade the edge" are opposite
    # readings of one level and only the tape can say which is right. `test` is
    # held at 30 — the lead's own number, and the window the band is scored on —
    # while `max_bars` is swept because a frozen projection goes stale; the time
    # stop is the only answer to that in a position series. The two `r2` cells
    # carry the lead's published finding (cleaner fits held price worse) as a
    # measured comparison rather than a claim.
    "holdout_channel": ([{"fit": 100, "test": 30, "width": w, "slope": s, "arm": a,
                          "max_bars": m}
                         for w in (1.5, 2.0, 2.5) for s in (True, False)
                         for a in ("break", "fade") for m in (4, 12)]
                        + [{"fit": 100, "test": 30, "width": 2.0, "slope": True,
                            "arm": "break", "r2_min": lo, "r2_max": hi, "max_bars": 12}
                           for lo, hi in ((0.0, 0.3), (0.6, 1.0))]
                        + [{"fit": 50, "test": 30, "width": 2.0, "slope": True,
                            "arm": "break", "max_bars": 12},
                           {"fit": 200, "test": 30, "width": 2.0, "slope": True,
                            "arm": "break", "max_bars": 12}]),
    # VWAP range breakout + retest (lead: Zyroman's "VWAP Range Breakout" via
    # PineTrades, video 4k8u3Nldl24). Two questions the video never asks, each a
    # complete rule on the identical band: `arm` (wait for the pullback to the
    # broken edge, or take the break itself) and `gate` (does the lead's extra
    # anchored-VWAP condition add anything). `width` is swept because it is the
    # knob that decides how often a range can be cleared at all — the one number
    # that changes whether this is a scalp or a monthly trade — and `max_bars` is
    # the time stop. Everything else is held at the video's own setting.
    #
    # `gate` is queued on the retest arm only. It conditions the retest candle's
    # close, so on the break arm both settings are the same rule: measured
    # 2026-12-04, six break cells came back identical to the dollar with gate on
    # and off. Two trials that are one experiment inflate the search count every
    # winner is graded against, so the duplicate half is not queued.
    "vwap_range": ([{"arm": "retest", "gate": g, "width": w, "max_bars": m}
                    for g in (True, False) for w in (2.0, 4.0, 6.0) for m in (12, 48)]
                   + [{"arm": "break", "width": w, "max_bars": m}
                      for w in (2.0, 4.0, 6.0) for m in (12, 48)]
                   + [{"arm": "retest", "gate": True, "width": 4.0, "max_bars": 48,
                       "wait": w_}
                      for w_ in (3, 24)]
                   + [{"arm": "retest", "gate": True, "width": 4.0, "max_bars": 48,
                       "target_r": t} for t in (0.0, 3.0)]),
    # Fibonacci-pivot breakout gated by an EMA crossover (lead: jayneshkasliwal1,
    # "EMA Crossover + Fibonacci Pivot Breakout [Intraday]", TradingView bssdHj7j).
    # The lead's claim is about the PAIR, so all three arms are queued: `both` is
    # the rule as published, `pivot` deletes the EMA requirement (the level alone),
    # `ema` deletes the level (the crossover alone). Without the two halves a
    # reading could be credited to a filter that never did anything. `r1` is
    # swept because the pivot width is the one number that decides how often a day
    # can clear its range at all — the difference between a scalp and a monthly
    # trade — and the two values are the lead's own R1 (0.382) and R2 (0.618).
    # `max_bars=0` is the published day-trade exit; the non-zero cells add the
    # time stop the scalp objective imposes.
    "pivot_break": ([{"arm": a, "fast": f, "slow": 50, "r1": r1, "max_bars": mb}
                     for a in ("both", "pivot", "ema")
                     for f in (9, 21) for r1 in (0.382, 0.618) for mb in (0, 12)]),
    # SR breakout with a body-ratio anti-wick gate (lead: win1081402, "SR Breakout &
    # Imbalance Pro [W.AIgo]", TradingView HKV2Go6X). `body=0` is the control arm —
    # the identical levels and exits with the gate deleted — and it is the whole
    # test, so both values are always queued together. `arm="retest"` is the
    # pullback reading of the same flip. `atr_mult`/`vol_mult` are the script's own
    # other two gates, swept on a single cell each so the body gate is not credited
    # with what a volatility or a volume filter did. The time stop is a real axis
    # here: this rule's flip-level exit can hold for days, and the 12-bar cells are
    # what make it a weekly-cadence rule rather than a swing.
    "sr_break": ([{"arm": a, "body": b, "max_bars": mb}
                  for a in ("break", "retest") for b in (0.0, 0.42) for mb in (12, 48)]
                 + [{"arm": "break", "body": 0.42, "max_bars": 48, "atr_mult": 1.12},
                    {"arm": "break", "body": 0.42, "max_bars": 48, "vol_mult": 1.25},
                    {"arm": "break", "body": 0.66, "max_bars": 48},
                    {"arm": "break", "body": 0.42, "max_bars": 48, "pivot": 8}]),
    # Trend band + confirmed swing zone (lead: getphantomflow, "Clean Trend & Key
    # Areas [Lite]", TradingView yu2vNtdA). The band is `trend_band`, shared with
    # `supertrend`, so the only thing that varies is the entry: `arm="flip"` is
    # the control (the supertrend rule itself, reproduced bar for bar by a test)
    # and `arm="zone"` waits for price to come back to the last confirmed swing.
    # `mult` is swept around the band this lab's best rule already lives on
    # (2-4), because that is the knob that decides how often a trend exists at
    # all; `pivot` sets how fussy a swing has to be before its level counts, and
    # `tol` how near the level counts as a touch. `max_bars=0` is the lead's own
    # exit (the band flip); the non-zero cells add the time stop the owner's
    # cadence needs. The gate is not queued: it was measured on this exact band
    # on 2026-12-04 and it removed most of the trades and their consistency.
    # Confirmed swing zones entered only on a confirming candle (lead: ReubenMiles,
    # "Reversal Zone Intelligence", TradingView YBHL8iKQ). `arm` IS the lead, so
    # `zone` -- the confirming candle -- and `touch` -- the identical zones with the
    # candle test deleted -- are always queued together, and `anti` (entered only on
    # the candle the lead refuses) with them: without the pair a positive reading on
    # the lead's arm could not be told apart from "a bar arrived at a level". `pivot`
    # sets how fussy a swing is, `confirm` which pattern counts, and `max_bars` is not
    # optional here -- the lead defines no exit, and holding until the level fails
    # left a single 2021 long open for three years while every later fold came out
    # empty. Measured 2026-12-07: 72 cells, none profitable, and the candle test
    # moves nothing, so this queue exists to keep checking a claimed edge that has so
    # far measured at zero.
    "swing_zone": ([{"arm": a, "pivot": p, "confirm": c, "tol": 0.5, "max_bars": mb}
                    for a in ("zone", "touch", "anti")
                    for p in (5, 10, 20)
                    for c in ("both", "engulf", "wick")
                    for mb in (48,)]),
    "trend_zones": ([{"arm": "zone", "mult": m, "pivot": p, "tol": t, "max_bars": mb}
                     for m in (2.0, 2.5, 3.0, 3.5, 4.0)
                     for p in (5, 10) for t in (0.5, 1.0) for mb in (0, 48)]
                    + [{"arm": "flip", "mult": m, "max_bars": 0}
                       for m in (2.0, 2.5, 3.0, 3.5, 4.0)]),
    # Premium / discount dealing range (lead: VaultX_Trader, "PREMIUM & DISCOUNT
    # ZONES ULTIMATE", TradingView gYmRTLvu). `arm` IS the lead — `fade` is the
    # published reading (buy discount, sell premium, out at the middle) and
    # `trend` is the mirror on the identical ranges — so both are always queued
    # together, and likewise `src`: `swing` is the script's default range and
    # `look` its rolling alternative. Only the `fade` arm carries `exit_at`
    # because 50% is the lead's own target; the mirror arm has no claim about
    # the middle, so it is held to the time stop rather than given a made-up
    # level. `max_bars=0` cells are the unbounded hold so the time stop is a
    # measured axis too.
    "dealing_range": ([{"src": s, "arm": a, "max_bars": mb}
                       for s in ("swing", "look") for a in ("fade", "trend")
                       for mb in (0, 12, 24)]
                      + [{"src": "swing", "arm": "fade", "max_bars": 24, "lo": l_, "hi": h_}
                         for l_, h_ in ((20.0, 80.0), (25.0, 75.0), (40.0, 60.0))]
                      + [{"src": "swing", "arm": "fade", "max_bars": 24, "exit_at": e}
                         for e in (0.0, 100.0)]
                      + [{"src": "swing", "arm": "fade", "max_bars": 24, "swing": s_}
                         for s_ in (5, 20)]
                      + [{"src": "look", "arm": "fade", "max_bars": 24, "look": lk}
                         for lk in (40, 240)]),
    # The gap lead's two readings and its size gate, plus the two controls the
    # scripts never run: `arm="displacement"` takes the impulse instead of the
    # retrace, and `min_atr=0` deletes the size floor. Without those cells a
    # positive reading could be credited to the retrace or to the floor.
    "fvg": ([{"arm": a, "min_atr": m, "wait": 24, "max_bars": 48}
             for a in ("fill", "displacement") for m in (0.0, 0.5, 1.0)]
            + [{"arm": "fill", "min_atr": 0.5, "wait": w, "max_bars": 48}
               for w in (6, 12, 96)]
            + [{"arm": "fill", "min_atr": 0.5, "wait": 24, "max_bars": mb}
               for mb in (0, 12, 96)]
            # The 2026-12-07 lead's two own readings ("Fair Value Gap (FVG) -
            # Filtered & Clean", Aleksin_Aleksandar, kCslacLV), each measured
            # with ONE knob moved off the cells above:
            #   * `entry="mid"` is its 50% consequent-encroachment line instead of
            #     the far edge of the hole - a better fill and a wider stop;
            #   * `align="on"` is its EMA 20 / EMA 50 filter, at the author's pair
            #     and at a tighter one, so the filter is not graded only at the
            #     lengths the author happened to type.
            # `align="off"` is every cell above, so it is not repeated.
            + [{"arm": "fill", "min_atr": 0.5, "wait": 24, "max_bars": 48,
                "entry": "mid"}]
            + [{"arm": "fill", "min_atr": 0.5, "wait": 24, "max_bars": 48,
                "entry": e, "align": "on", "ema_n": f_, "slow_n": s_}
               for e in ("edge", "mid")
               for f_, s_ in ((20, 50), (9, 21))]),
    # The session-sweep lead (huypq6/gtic-bot ict_po3 v3 -> v4). The author's own
    # revision is the axis: `reject=True` is v4 (only fade a sweep that closed
    # back inside the range), `reject=False` is v3 (fade every poke, which he
    # found was fading a genuine breakout on 54% of days). The `break` cells are
    # the mirror he never runs — the same pokes taken WITH the break — so a
    # positive fade reading cannot be credited to the payoff shape, and the
    # `min_range_atr=0` cells delete the size floor so the gate is judged against
    # its own absence. Two flatten hours because the session end is the exit that
    # is not a barrier, and on a 24/7 perpetual it is the only thing standing in
    # for the close the script was written for.
    "session_sweep": ([{"arm": a, "reject": rj, "flatten_h": f_, "tp_r": tp,
                        "min_range_atr": mg}
                       for a, rj in (("fade", True), ("fade", False), ("break", True))
                       for f_ in (21, 24) for tp in (2.0, 0.0) for mg in (0.0, 1.0)]
                      + [{"arm": "fade", "reject": True, "flatten_h": 21, "tp_r": 4.0,
                          "min_range_atr": 0.0, "sl_buf_atr": 0.1},
                         {"arm": "fade", "reject": True, "flatten_h": 21, "tp_r": 2.0,
                          "min_range_atr": 0.0, "sl_buf_atr": 0.5}]),
    # CRT (LunqFX, 4KmeCfV4). Every cell is a complete rule because the model's
    # claim is three-part and each part needs its own control: the **mirror** arm
    # trades the pokes that closed OUTSIDE the range, which is the set the rule
    # throws away; `target="mid"` is the script's nearer settlement line; and
    # `outside=True` is its own "ignore outside candles" default, so the refusal
    # is measured rather than assumed to help.
    "crt": ([{"arm": a, "target": t, "outside": o, "window": w, "candles_tf": f_}
             for a in ("crt", "break") for t in ("far", "mid")
             for o in (True, False) for w in (1, 2)
             for f_ in ("D", "W")]
            + [{"arm": "crt", "target": "far", "outside": True, "window": 1,
                "candles_tf": "D", "max_bars": m} for m in (3, 6)]),
    # Harmonic Gartley (lead: WillyAlgoTrader, pEpn66Lv). No cell bundles two of
    # the lead's claims, so each can be charged separately:
    #   * `ratios` — `off` is the identical D retracement with the B/C windows
    #     deleted, the control that says whether the pattern's own ratios carry
    #     anything over "buy the last leg's depth".
    #   * `arm` — `zone` is the earliest actionable read, `confirm` is the lead's
    #     own reaction close; the difference is the price of waiting.
    #   * `family` — the three ratio sets the script publishes, because a Gartley
    #     and a Bat are different patterns and a single D line would conflate them.
    #   * `random_d` — a seeded arbitrary depth of the same leg, so 0.786 has to
    #     beat its own null line. `167` is the seed `fib_retrace`'s control uses.
    #   * `target` — the script's own ladder, measured because the exit is the
    #     whole question at 15 minutes.
    # `pivot` is the swing width the shape is drawn on, and it moves the number of
    # shapes more than anything else here (3 bars = 659 entries on 15m, 8 = 247).
    "harmonic": ([{"pivot": p, "family": f_, "arm": "zone", "ratios": "on"}
                  for p in (3, 5, 8) for f_ in ("gartley", "strict", "bat")]
                 + [{"pivot": 5, "family": "gartley", "arm": a, "ratios": "on"}
                    for a in ("zone", "confirm")]
                 + [{"pivot": 5, "family": "gartley", "arm": "zone", "ratios": r}
                    for r in ("on", "off")]
                 + [{"pivot": 5, "family": "gartley", "arm": "zone", "ratios": "on",
                     "random_d": 167}]
                 + [{"pivot": 5, "family": "gartley", "arm": "zone", "ratios": "on",
                     "target": t, "max_bars": 0} for t in ("near", "mid", "far")]
                 # The lead's own stop placement, and the control that hands the
                 # exit back to `run`. Queued because a stability probe that never
                 # stepped `stop_buf` would certify a rule whose risk it had not
                 # moved — the defect this lab has already paid for twice.
                 + [{"pivot": 5, "family": "gartley", "arm": "zone", "ratios": "on",
                     "stop_buf": b} for b in (0.0, 0.5)]
                 # The reaction window, which only the confirm arm reads.
                 + [{"pivot": 5, "family": "gartley", "arm": "confirm", "ratios": "on",
                     "wait": w} for w in (3, 8)]),
    # Pool sweep (lead: Viprasol, "Viprasol Liquidity & Zone Master", Vf8kwQz5,
    # queued 2026-12-08). The grid is built around the ONE claim the script adds —
    # that several swings at the same price make a level one swing does not — so
    # no cell bundles two ideas:
    #   * `arm` is the claim. `take` and `pool` are the two endings the script
    #     itself labels ("taken" and "swept"), and `single` is the identical rule
    #     with the merge deleted, which is the control the pooling has to beat.
    #   * `min_pool` is how many swings make a pool (2 is the script's own merge,
    #     3 asks for a level that was drawn three times).
    #   * `tol_atr` is what "equal" means — the script's 0.15, plus one step either
    #     side, because a pool count that only exists at one tolerance is a spike.
    #   * `pivot` and `max_bars` are the level width and the clock.
    # `levels=5` is the script's own memory and is not re-queued.
    "pool_sweep": ([{"arm": a, "min_pool": m, "tol_atr": 0.15, "max_bars": 12}
                    for a in ("pool", "take", "single") for m in (1, 2, 3)]
                   + [{"arm": "take", "min_pool": 2, "tol_atr": t, "max_bars": 12}
                      for t in (0.1, 0.3, 0.5)]
                   + [{"arm": "take", "min_pool": 2, "tol_atr": 0.15, "max_bars": mb,
                       "pivot": p_} for mb in (6, 24, 48) for p_ in (3, 8)]
                   # The script's own memory (how many levels each side it keeps),
                   # walked both ways: a rule that only pays when it remembers five
                   # levels is a rule with a hidden knob, not a pool.
                   + [{"arm": "take", "min_pool": 2, "tol_atr": 0.15, "max_bars": 12,
                       "levels": lv} for lv in (3, 8)]
                   # The cell the probe found: a wide tolerance and a slow clock.
                   # Queued explicitly so the setting the report speaks about is
                   # never the one point missing from its own grid.
                   + [{"arm": "take", "min_pool": 2, "tol_atr": 0.3, "max_bars": 48},
                      {"arm": "take", "min_pool": 2, "tol_atr": 0.3, "max_bars": 12}]),
    # Prior-day value nodes (lead: Niko-picasso369, "enigma unlocked price action",
    # DqhjMBk9, queued 2026-12-08). One claim, one axis per cell:
    #   * `arm` is the claim — the lead read three ways (value reclaim, boundary
    #     fade, break-follow).
    #   * `poc` is the volume weighting: `third` is the control the profile must
    #     beat, and it is measured at every arm so no arm is graded against a
    #     sharper level than its own control.
    #   * `bins` is the resolution of the profile; `max_bars` the clock.
    "prior_poc": ([{"arm": a, "poc": p_, "bins": 24, "max_bars": 12}
                   for a in ("bounce", "fade", "break")
                   for p_ in ("volume", "third")]
                  + [{"arm": "bounce", "poc": "volume", "bins": b, "max_bars": 12}
                     for b in (12, 36, 48)]
                  + [{"arm": "bounce", "poc": "volume", "bins": 24, "max_bars": mb}
                     for mb in (0, 2, 4, 6)]),
    # Previous day/week high-low record (lead: FibAlgo, FYIHt6Ta, queued
    # 2026-12-08). Cells are built so no one bundles two claims:
    #   * `period` is which line — yesterday's extreme or last week's. They are
    #     different objects (a 24-bar line and a 168-bar line) and the lead draws
    #     both, so neither may be inferred from the other.
    #   * `arm` is the script's own two labels, `sweep` (went beyond and closed
    #     back inside) and `break` (closed beyond). `break` is the mirror.
    #   * `align` is the control: `off` deletes the clock and trades the same
    #     triggers off a rolling `span`-bar extreme. It is measured at BOTH arms
    #     and BOTH periods, because a control is only a control where it is asked.
    #   * `max_bars` is the clock.
    "prior_extreme": ([{"period": p_, "arm": a, "align": al, "max_bars": 24}
     for p_ in ("D", "W") for a in ("sweep", "break")
     for al in ("on", "off")]
    + [{"period": "W", "arm": "break", "align": "on", "max_bars": mb}
       for mb in (0, 12, 48, 96)]
    + [{"period": "W", "arm": "sweep", "align": "on", "max_bars": mb}
       for mb in (0, 12, 48)]),
    # Displacement-validated order blocks (lead: Viprasol, bCWKppa2, queued
    # 2026-12-08). The one claim is that a zone only counts when the move that
    # left it was big:
    #   * `arm` is the claim — `zone` is the lead, `raw` the control that deletes
    #     the size floor, `anti` the mirror that trades the failure of the zone.
    #   * `disp_atr` is the ATR floor, walked from off to twice the script's own
    #     0.5; `body` is the strong-candle floor, walked from off to 0.7.
    #   * `fvg` is the script's optional fair-value-gap narrowing.
    #   * `max_bars` and `zone_age` are the two clocks.
    "displacement_zone": ([{"arm": a, "disp_atr": 0.5, "body": 0.5, "max_bars": 24}
         for a in ("zone", "raw", "anti")]
        + [{"arm": "zone", "disp_atr": d, "body": 0.5, "max_bars": 24}
           for d in (0.0, 0.25, 1.0)]
        + [{"arm": "zone", "disp_atr": 0.5, "body": b, "max_bars": 24}
           for b in (0.0, 0.3, 0.7)]
        + [{"arm": "zone", "disp_atr": 0.5, "body": 0.5, "fvg": f_}
           for f_ in (True,)]
        + [{"arm": "zone", "disp_atr": 0.5, "body": 0.5, "max_bars": 24,
            "look": w} for w in (5, 20)]
        + [{"arm": "zone", "disp_atr": 0.5, "body": 0.5, "max_bars": mb}
           for mb in (0, 48, 96)]
        + [{"arm": "zone", "disp_atr": 0.5, "body": 0.5, "max_bars": 24,
            "zone_age": za} for za in (60, 480)]),
    # The London opening range (lead: `london_breakout`, queued in-house
    # 2026-12-09). Two axes, each a claim:
    #   * `arm` — `break` is the published rule; `fade` is the mirror on the same
    #     range, without which a positive break reading could not be told apart
    #     from "the hour's edge gets poked and reverses".
    #   * `clock` — `on` is the fixed 07:00-08:00 window, `off` the identical rule
    #     on a rolling window of the same length. This is the control that decides
    #     whether the hour itself is what makes the level.
    # `flatten_h=0` holds the position past the US close instead of flattening at
    # 21:00 UTC — the rule's own exit against the harness one.
    "london_breakout": ([{"arm": a, "clock": "on", "flatten_h": 21}
                         for a in ("break", "fade")]
                        + [{"arm": "break", "clock": c, "flatten_h": 21}
                           for c in ("on", "off")]
                        + [{"arm": "break", "clock": "on", "flatten_h": 0}]),
    # The funding fade (lead: `funding_fade`, proposed in-house 2026-12-09). Three
    # arms and two threshold axes:
    #   * `arm` — `fade` is the claim, `crowd` its mirror, `carry` the no-threshold
    #     control that separates "extremes mean-revert" from "funding is usually
    #     positive and being short pays".
    #   * `z` — 2.0 is the lead's own tail; 1.5 and 2.5 bracket it so the reading
    #     is not a single cut-off.
    #   * `look` — 90 settlements is a month; 45 is a fortnight, so the
    #     standardisation's window is measured rather than assumed.
    "funding_fade": ([{"arm": a, "z": 2.0, "look": 90}
                      for a in ("fade", "crowd", "carry")]
                     + [{"arm": "fade", "z": z, "look": 90} for z in (1.5, 2.5)]
                     + [{"arm": "fade", "z": 2.0, "look": 45}]),
    # The trap-share claim (leads: Liquidity Trap Profiler [AxeAlgo] and Sweep Lab,
    # both queued by the 2026-12-09 sweep). The first entry is the setting the
    # leads describe; the rest are the controls and the neighbourhood:
    #   * `arm` — `fade` is the lead, `take` the mirror on the same heavy-volume
    #     pierce, so a positive fade cannot pass for "price moved".
    #   * `share_min` — 0.5 is the scripts' own trap threshold; 0.0 deletes the
    #     gate and leaves the plain sweep, 0.3 and 0.7 bracket it.
    #   * `max_bars` — 12 is the clock; 0 holds until the level fails, 48 is the
    #     slow read.
    "trap_share": ([{"arm": a, "share_min": 0.5, "max_bars": 12}
                    for a in ("fade", "take")]
                   + [{"arm": "fade", "share_min": s, "max_bars": 12}
                      for s in (0.0, 0.3, 0.7)]
                   + [{"arm": "fade", "share_min": 0.5, "max_bars": mb}
                      for mb in (0, 48)]),
    # The stacked-fan pullback (lead: geraked/tradingview `strategies/3MAF.pine`,
    # queued 2026-12-09 by the discovery sweep). The first row is the author's own
    # setting and the canonical cell; the rest measure the two claims the script
    # makes:
    #   * `arm` — `fractal` is the lead; `plain` deletes the fractal confirmation
    #     and keeps the identical fan and pullback window, so the trigger is
    #     charged for itself rather than credited to "three averages".
    #   * `frac` — 2 is the author's fractal width; 3 asks whether a slower
    #     confirmation is the part that matters.
    #   * the lengths — 10/30/60 is the same fan at a faster scale, which says
    #     whether a reading belongs to the mechanism or to the author's numbers.
    "three_ma_fractal": ([{"arm": "fractal", "frac": 2, "fast": 20, "mid": 50,
                           "slow": 100, "max_bars": 0}]
                         + [{"arm": "plain", "frac": 2, "max_bars": 0}]
                         + [{"arm": "fractal", "frac": 3, "max_bars": 0}]
                         + [{"arm": "fractal", "frac": 2, "fast": 10, "mid": 30,
                             "slow": 60, "max_bars": 0}]),
    # The ABC pullback (lead: geraked/tradingview `strategies/ABSAR.pine`, queued
    # 2026-12-09 by the discovery sweep). The first row is the author's own
    # setting and the canonical cell:
    #   * `arm` — `lead` is the pattern; `no_abc` deletes only the 38-62% retrace
    #     gate and keeps the identical cloud, bounce and SAR trigger, so the
    #     pattern is charged for itself instead of credited to "six averages".
    #   * the retrace band — 0.382-0.618 is the author's Fibonacci window (with
    #     the script's 5% error allowance); the two one-sided halves bracket it.
    #   * `prd` — 8 is the author's zigzag width; 5 and 12 ask whether the reading
    #     belongs to the mechanism or to the swing scale.
    "abc_psar": ([{"arm": "lead", "prd": 8, "fib_min": 0.382, "fib_max": 0.618}]
                 + [{"arm": "no_abc", "prd": 8}]
                 + [{"arm": "lead", "prd": 8, "fib_min": 0.5, "fib_max": 0.618}]
                 + [{"arm": "lead", "prd": 8, "fib_min": 0.236, "fib_max": 0.5}]
                 + [{"arm": "lead", "prd": p} for p in (5, 12)]),
    # The band reclaim (lead: geraked/tradingview `strategies/BBRSI.pine`, queued
    # 2026-12-09 by the discovery sweep). The first row is the author's own setting
    # and the canonical cell:
    #   * `arm` — `no_rsi` deletes the 3-period oscillator and keeps the band
    #     breach + reclaim, `rsi_only` deletes the band and keeps the oscillator
    #     recovery, so each half is charged for itself instead of the pair being
    #     credited to one of them.
    #   * `k` — 2.0 is the author's width; 2.5 asks whether the level has to be
    #     genuinely extreme.
    #   * `rsi_n` — 3 is the author's length (a fast exhaustion read); 14 is the
    #     lab's usual oscillator, so the reading can be attributed to the length.
    "bb_reclaim": ([{"arm": "lead", "n": 20, "k": 2.0, "rsi_n": 3, "low": 30,
                     "high": 70, "max_bars": 0}]
                   + [{"arm": "no_rsi", "n": 20, "k": 2.0, "max_bars": 0}]
                   + [{"arm": "rsi_only", "rsi_n": 3, "low": 30, "high": 70,
                       "max_bars": 0}]
                   + [{"arm": "lead", "n": 20, "k": 2.5, "rsi_n": 3,
                       "max_bars": 0}]
                   + [{"arm": "lead", "n": 20, "k": 2.0, "rsi_n": 14,
                       "max_bars": 0}]),
    # The cross-asset lead (lead: `eth_lead_btc`, proposed in-house 2026-12-10).
    # One code path, three arms, and the two knobs the claim turns on:
    #   * `arm` — `lead` is the claim (BTC trades ETH's channel break); `self` is
    #     the same impulse on BTC's own tape, i.e. the momentum rule this has to
    #     beat before "cross-asset" means anything; `lag` is the ETH signal one bar
    #     late, the falsification — a lead-lag edge is perishable, so a one-bar
    #     delay that keeps the money says the impulse was never a lead.
    #   * `max_bars` — 3 is the claim's own horizon. 1 and 6 bracket it; 0 is the
    #     different rule (hold the channel state, not the impulse) and is queued so
    #     the two can be told apart rather than conflated.
    #   * `look` — 20 is the declared channel; 10 and 40 move it.
    #   * `thresh` — 0.0 takes any close through the channel; 0.5 requires a
    #     half-ATR close beyond it, so a two-tick poke is not the trigger.
    "eth_lead": ([{"arm": a, "look": 20, "thresh": 0.0, "max_bars": 3}
                  for a in ("lead", "self", "lag")]
                 + [{"arm": "lead", "look": 20, "thresh": 0.0, "max_bars": mb}
                    for mb in (1, 6, 0)]
                 + [{"arm": "lead", "look": lk, "thresh": 0.0, "max_bars": 3}
                    for lk in (10, 40)]
                 + [{"arm": "lead", "look": 20, "thresh": 0.5, "max_bars": 3}]),
    # The cost gate (lead: `volatility_toll_gate`, queued 2026-12-10). The claim is
    # arithmetic rather than pattern: a rule only pays if the move it aims at is a
    # multiple of the round trip, so the entry is refused when it is not. `toll_bps`
    # stays fixed at the venue's 10-bps taker/taker round trip and only `k` moves —
    # need = k x toll / 10000, so varying toll would just rescale k and the surface
    # would look two-dimensional when it is one.
    #   * `k` — 3.0 is the lead's claim (aim at 3x the toll). 2.0 and 5.0 bracket it:
    #     if the edge lives only at one k, the gate is fitting the sample.
    #   * `arm` — `long`/`short` are deletion arms: a one-sided edge is a different
    #     rule from a symmetric one, and the frequent losing rules were mostly shorts.
    #   * `target_atr`/`trail_atr` — the exit is what makes one toll buy one move;
    #     5.0 stands a bigger target against 3.0, 2.0 asks whether the ratchet alone
    #     is doing the work.
    #   * `max_bars` — 0 is the claim (no time exit); 24 tests whether the hold is
    #     what pays or just the entry filter.
    "streak_fade": ([{"n": 4, "max_bars": 8, "arm": "fade"}]
                    + [{"n": v, "max_bars": 8, "arm": "fade"} for v in (2, 3, 5, 6)]
                    + [{"n": 4, "max_bars": m, "arm": "fade"} for m in (4, 12, 16)]
                    + [{"n": 4, "max_bars": 8, "arm": "follow"}]),
    # Two families added 2026-12-10 by the discovery sweep, each with the knob its
    # claim names plus the family's own control. `body_mass` walks `require` - max-of-N
    # versus an ATR floor - which separates "the biggest bar here" from "a big bar", and
    # `look`. `accel_bands` walks `factor`, where factor=0 IS the plain average high/low
    # channel with everything else identical, so the acceleration term is charged against
    # exactly its own removal.
    "body_mass": ([{"look": 26, "require": "max", "atr_mult": 1.0, "arm": "follow"}]
                  + [{"look": 26, "require": "atr", "atr_mult": v, "arm": "follow"}
                     for v in (0.5, 1.5)]
                  + [{"look": n, "require": "max", "atr_mult": 1.0, "arm": "follow"}
                     for n in (13, 52)]
                  + [{"look": 26, "require": "max", "atr_mult": 1.0, "arm": "fade"}]),
    "accel_bands": ([{"length": 20, "factor": 0.001, "scale": 4000.0, "arm": "both"}]
                    + [{"length": 20, "factor": v, "scale": 4000.0, "arm": "both"}
                       for v in (0.0, 0.002, 0.004)]
                    + [{"length": n, "factor": 0.001, "scale": 4000.0, "arm": "both"}
                       for n in (10, 40)]
                    + [{"length": 20, "factor": 0.001, "scale": 4000.0, "arm": a}
                       for a in ("long", "short")]),
    "toll_gate": ([{"k": 3.0, "target_atr": 3.0, "trail_atr": 2.5, "arm": "both", "max_bars": 0}]
                  + [{"k": k, "target_atr": 3.0, "trail_atr": 2.5, "arm": "both", "max_bars": 0}
                     for k in (2.0, 5.0)]
                  + [{"k": 3.0, "target_atr": 3.0, "trail_atr": 2.5, "arm": a, "max_bars": 0}
                     for a in ("long", "short")]
                  + [{"k": 3.0, "target_atr": t, "trail_atr": 2.5, "arm": "both", "max_bars": 0}
                     for t in (5.0,)]
                  + [{"k": 3.0, "target_atr": 3.0, "trail_atr": 2.0, "arm": "both", "max_bars": 0}]
                  + [{"k": 3.0, "target_atr": 3.0, "trail_atr": 2.5, "arm": "both", "max_bars": 24}]),
    # CP1's two-bar undercut-and-reclaim (leads queued 2026-12-09, implemented
    # 2026-12-10). One trigger, two directions, because the Pine script ships the
    # FADE and nothing here has measured whether the reclaim itself is the edge or
    # the reversal is. `reverse` is the direction switch: True fades the reclaim
    # (the script's own default), False takes it.
    #   * `max_bars` — 0 is the script's rule (stop or one-risk target); 6 and 24 add
    #     a time exit so "the target is too far" can be told apart from "the trigger
    #     is wrong".
    "undercut_reclaim": ([{"reverse": True, "max_bars": mb} for mb in (0, 6, 24)]
                         + [{"reverse": False, "max_bars": mb} for mb in (0, 6, 24)]),
    }
STOP_GRID = (2.0, 3.0, 4.0, 5.0)

# The cost side is a *search axis*, not a constant. For two years every row in this
# registry was measured taker-entry/taker-exit at 3xATR, so "costs eat the edge" was
# the only possible conclusion: mean cost was 0.39R per trade against a 0.06R edge,
# and the maker arm - which cuts the entry fee 60% - had never once been run. An arm
# the search cannot express is a conclusion the lab cannot honestly report.
FILL_GRID = (
    {"entry_fill": "taker", "exit_fill": "taker"},   # the old assumption
    {"entry_fill": "maker", "exit_fill": "taker"},   # passive entry, crossed exit
    {"entry_fill": "maker", "exit_fill": "maker"},   # passive both legs
)
COST_DEFAULT = FILL_GRID[0]

# Sizing and the exit rule are search axes for the same reason fills are: an arm
# the queue cannot express is a conclusion the lab cannot honestly report. The
# owner asked on 2026-12-05 to test 50% of equity per trade at 10x with a
# take-profit computed in strategy code, and until these rows existed the only
# thing that could ever be measured was 1%-risk sizing with no target — so the
# drawdown question they were asking about had no number attached to it.
#
# `margin_pct` 50 at `max_leverage` 10 is 5x the account on every trade against a
# median 0.3-0.6x for the risk-sized arm: not a variation on the same rule, a
# different bet. It is queued as its own axis at two targets so the target's
# contribution can be separated from the leverage's, which is the only way the
# answer to "does a smart take-profit make 10x safe" can be attributed.
# The owner's account (2026-12-08): "50% to 80% of equity and 5x to 10x leverage only,
# with profit reinvesting". These are the corners of that band and nothing outside it.
# `risk` sizing is kept as the first entry only so older rows stay reproducible; the
# canonical queue does not use it (see OWNER_SIZING below).
SIZE_GRID = [
    {"size_mode": "risk"},
    {"size_mode": "margin", "margin_pct": 50.0, "max_leverage": 10.0},
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0},
    {"size_mode": "margin", "margin_pct": 50.0, "max_leverage": 5.0},
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 5.0},
    # The take-profit arms stay: without them a cell measured only with no target cannot
    # separate the target's contribution from the leverage's, which is the whole reason
    # the sizing pass exists.
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0, "take_profit": 1.0},
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0, "take_profit": 2.0},
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0, "take_profit": 3.0},
]

# What every canonical measurement is now taken at. 80% of equity as margin at 10x is the
# top of the owner's band and the headline account; the queue also measures 50%@10x and
# 80%@5x once per cell so the band is bracketed rather than assumed.
OWNER_SIZING = {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0}
OWNER_SIZING_ARMS = [
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 10.0},
    {"size_mode": "margin", "margin_pct": 50.0, "max_leverage": 10.0},
    {"size_mode": "margin", "margin_pct": 80.0, "max_leverage": 5.0},
    {"size_mode": "margin", "margin_pct": 50.0, "max_leverage": 5.0},
]
# A stop must sit far enough from price that one round trip is a small fraction of
# risk. At 5m BTC, 2xATR makes the fee 0.34R of the risk it is betting.
WIDE_STOPS = (5.0, 8.0)


def paused() -> bool:
    return PAUSE.exists()


def pause(reason: str = "") -> None:
    PAUSE.write_text(json.dumps({"paused": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "reason": reason}), encoding="utf-8")


def resume() -> None:
    if PAUSE.exists():
        PAUSE.unlink()


def _tested(rows: list[dict]) -> set[tuple]:
    """(family, timeframe) pairs already measured, whatever the parameters."""
    # a "no trades" record still counts: retrying it would just repeat the result
    return {(r["family"], str(r["timeframe"])) for r in rows}


def resolved(family: str, params: dict | None) -> dict:
    """The params a run *will* be recorded with: family defaults merged with the grid.

    `families.run` merges defaults into whatever it is given, so a grid entry of
    {"low": 20, "high": 75} is recorded as {"n": 14, "low": 20, "high": 75}. Comparing
    the wedged partial dict against the resolved one never matched, and the same
    rsi_reversion 5m run was measured 1,463 times.
    """
    fn_entry = families.FAMILIES.get(family)
    defaults = fn_entry[1] if fn_entry else {}
    return {**defaults, **(params or {})}


def _cost_key(venue: dict | None) -> tuple:
    """The cost-side identity of a run: fills, stop, sizing and the exit rule.

    Without this a maker run and a taker run of the same rule are the same
    "experiment", so the queue would refuse to measure the second one.

    The sizing members are the same argument one level down. A run at 1% risk
    and a run at 50% margin are not two readings of one rule — they are different
    bets with different drawdowns — and a run with a script-computed take-profit
    exits on a different bar from one without, so its trades are not the same
    trades. Rows written before those axes existed carry no `size_mode` or
    `take_profit_atr`, and they fall back to the risk-sized, no-target reading
    that produced them, so every stored row keeps its identity.

    `max_leverage` joined them on 2026-12-09 to fix a livelock, not for symmetry.
    The canonical queue measures each cell at four arms of the owner's band —
    80%@10x, 50%@10x, 80%@5x, 50%@5x — and `_next_canonical` retires a cell only
    when the row's own leverage matches the arm. But this key omitted leverage,
    so `load()` collapsed the 10x and 5x rows of one cell into the single newest
    one: the queue proposed 10x, the 5x row survived, proposed 5x, the 10x row
    survived, and neither arm could ever be retired. Measured 2026-12-09 on
    sma_cross 15m: four rows in five minutes, all stamped `duplicate_of` each
    other, `next_task` still returning the same two cells. The four arms are
    separate bets and now have separate identities.
    """
    v = venue or {}
    sizing = v.get("size_mode") or "risk"
    return (v.get("entry_fill") or "taker", v.get("exit_fill") or "taker",
            v.get("maker_fill") or "touch", v.get("stop_fill") or "stop",
            sizing,
            float(v.get("margin_pct") or 0.0),
            # Leverage is part of the bet only when the sizing rule spends margin:
            # there `margin_pct x leverage` IS the notional. A risk-sized run sizes
            # from the stop distance and is the same bet at any cap the venue does
            # not bind, so it keeps the identity it has always had (many legacy
            # rows carry no cap stamp at all, and splitting those from their twins
            # would inflate the search every later candidate is deflated by).
            (float(v.get("max_leverage") or 0.0) if sizing == "margin" else 0.0),
            float(v.get("take_profit_atr") or 0.0))


def _tested_configs(rows: list[dict]) -> set[tuple]:
    return {(r["family"], str(r["timeframe"]),
             json.dumps(resolved(r["family"], r.get("params")), sort_keys=True),
             float(r.get("stop_atr") or 3.0), _cost_key(r.get("venue"))) for r in rows}


# The owner's rule, 2026-12-08: one fixed set of settings, measured once, per combination
# of rule and chart. When True the loop proposes only each family's own declared setting
# on each timeframe and never sweeps stops, fills, sizing or parameters.
#
# The sweeps are what made 60% of the registry settings of a handful of rules and 34%
# exact repeats, while sma_cross and bb_walk took 51% of all compute. Breadth - a new
# rule on a new chart - is where every bar-clearing result in this lab came from.
CANONICAL_ONLY = True


def _canonical_params(fam: str) -> dict:
    """The setting a family declares as its own: its own defaults.

    A family's declared setting is the one its docstring and signature are written
    around, and `families.run` merges exactly this table row into every run, so the
    defaults ARE what the rule does when nobody overrides it. Every family written
    for this queue repeats that setting as its first grid row, which is why reading
    the grid's first row looked right for them (corridor_rebound, trail_pilot,
    macd_divergence, london_breakout ...).

    It was wrong for the families that predate the queue, because their grids are
    combinatorial sweeps in ascending order: the first row is the SMALLEST knob
    values, not the rule. Measured 2026-12-09 against the live queue: `sma_cross`
    was being opened at fast 1 / slow 2 (a two-bar momentum flip) while the family's
    own defaults are 9/21, `supertrend` at mult 1.5 against a declared 3.0/10, and
    `rel_volume` at `mult 0.0` — the canonical cell deleted the volume filter the
    whole family is built on. 44 of 63 families were opened that way, and each task
    was stamped "the setting the rule is defined by" while doing it.
    """
    entry = families.FAMILIES.get(fam)
    return dict(entry[1]) if entry else {}


def _setting_text(params: dict) -> str:
    """The knob values a canonical task will actually run, for its own `why`.

    The sentence used to say only "the setting the rule is defined by". A reader
    could not see that `rel_volume` was being run with its filter off, because the
    numbers were never printed. They are printed now.
    """
    if not params:
        return ""
    return ", ".join("%s %s" % (k, v) for k, v in sorted(params.items()))


def _next_canonical(rows: list[dict]) -> dict | None:
    """One setting per (rule, chart), measured once.

    A cell counts as done when a row exists for that rule on that chart at the canonical
    setting AND the default stop. Rows taken at another stop or another setting are a
    different experiment and do not retire the cell, so a cell previously measured only
    at a neighbour's setting still gets its canonical reading.
    """
    # A cell counts as done only when it has been measured at the OWNER'S SIZING. A row
    # taken at 1% risk is a different experiment and does not retire the cell - otherwise
    # the 9,332 risk-sized rows already on file would mark every cell complete and the lab
    # would never measure a single one at 80% of equity, which is exactly the state this
    # change is repairing.
    def _size_key(row):
        v = row.get("venue") or {}
        mode = str(row.get("size_mode") or v.get("size_mode") or "risk")
        return (mode,
                round(float(row.get("margin_pct") or v.get("margin_pct") or 0.0), 4),
                round(float(v.get("max_leverage") or 0.0), 4))

    done = set()
    for r in rows:
        done.add((r.get("family"), str(r.get("timeframe")),
                  json.dumps(resolved(r.get("family"), r.get("params")), sort_keys=True),
                  float(r.get("stop_atr") or 3.0), _size_key(r)))

    for fam in families.FAMILIES:
        params = _canonical_params(fam)
        key_params = json.dumps(resolved(fam, params), sort_keys=True)
        for tf in research.TIMEFRAME_ORDER:
            for arm in OWNER_SIZING_ARMS:
                key = (fam, str(tf), key_params, 3.0,
                       ("margin", round(float(arm["margin_pct"]), 4),
                        round(float(arm["max_leverage"]), 4)))
                if key in done:
                    continue
                return {"kind": "canonical", "family": fam, "timeframe": str(tf),
                        "params": params, "stop_atr": 3.0, **arm,
                        "why": ("%s on %s at %s (the setting the family declares), "
                                "%.0f%% of equity, %gx"
                                % (fam, tf, _setting_text(params) or "its own defaults",
                                   arm["margin_pct"], arm["max_leverage"]))}
    return None


def next_task(rows: list[dict] | None = None) -> dict | None:
    """The next unmeasured unit of work. Under CANONICAL_ONLY that means: a rule on a
    chart it has never been measured on, at the family's own setting, once."""
    rows = rows if rows is not None else research.load()

    if CANONICAL_ONLY:
        return _next_canonical(rows)

    tested_pairs = _tested(rows)
    tested_cfg = _tested_configs(rows)
    # the stop grid must be compared as floats: a stored int 3 and a proposed 3.0 are
    # the same experiment, and treating them as different re-runs it

    # 1) a family that has never touched a timeframe
    for fam, tf in itertools.product(families.FAMILIES, research.TIMEFRAME_ORDER):
        if (fam, str(tf)) in tested_pairs:
            continue
        return {"kind": "pair", "family": fam, "timeframe": str(tf),
                "stop_atr": 3.0, "why": f"{fam} has never been measured on {tf}"}

    # 2) stop-distance neighbourhood around the current best
    best = research.leaderboard(rows)[0] if rows else None
    if best:
        for stop in STOP_GRID:
            cfg_key = (best["family"], str(best["timeframe"]),
                       json.dumps(resolved(best["family"], best.get("params")),
                                  sort_keys=True), float(stop),
                       _cost_key((best.get("venue") or {})))
            if cfg_key in tested_cfg:
                continue
            return {"kind": "stop", "family": best["family"], "timeframe": str(best["timeframe"]),
                    "params": best.get("params"), "stop_atr": stop,
                    "why": f"{best['family']} at {stop}xATR on {best['timeframe']}"}

    # 3) the cost side, for every rule that already has a parameter reading.
    #    A family measured only at taker/taker has never been asked whether it
    #    survives Pionex's maker fee, which is the single largest lever on a scalp.
    for fam, tf in itertools.product(families.FAMILIES, research.TIMEFRAME_ORDER):
        if (fam, str(tf)) not in tested_pairs:
            continue
        best_params = next((r.get("params") for r in reversed(rows)
                            if r["family"] == fam and str(r["timeframe"]) == str(tf)), None)
        for stop in WIDE_STOPS:
            for arm in FILL_GRID[1:]:
                cfg_key = (fam, str(tf),
                           json.dumps(resolved(fam, best_params), sort_keys=True),
                           float(stop), _cost_key(arm))
                if cfg_key in tested_cfg:
                    continue
                return {"kind": "cost", "family": fam, "timeframe": str(tf),
                        "params": best_params, "stop_atr": stop, **arm,
                        "why": "%s %sm at %dxATR, %s entry / %s exit"
                               % (fam, tf, stop, arm["entry_fill"], arm["exit_fill"])}

    # 3b) sizing and the exit rule, on the rule's own stored settings. A family
    #     measured only at 1% risk has never been asked the owner's actual
    #     question — 50% of the account at 10x, with a target computed in the
    #     strategy — and the answer cannot be inferred from the risk-sized rows
    #     because the notional differs five- to ten-fold. Ordered after the fill
    #     arms so the fee question is settled first, and before the parameter
    #     sweep so a levered reading of a working rule exists before more knobs
    #     are tried on it.
    for fam, tf in itertools.product(families.FAMILIES, research.TIMEFRAME_ORDER):
        if (fam, str(tf)) not in tested_pairs:
            continue
        best_params = next((r.get("params") for r in reversed(rows)
                            if r["family"] == fam and str(r["timeframe"]) == str(tf)), None)
        stop = 3.0
        for size in SIZE_GRID[1:]:
            cfg_key = (fam, str(tf),
                       json.dumps(resolved(fam, best_params), sort_keys=True),
                       float(stop), _cost_key(size))
            if cfg_key in tested_cfg:
                continue
            tp = size.get("take_profit")
            return {"kind": "sizing", "family": fam, "timeframe": str(tf),
                    "params": best_params, "stop_atr": stop, **size,
                    "why": ("%s %sm at %dxATR, %.0f%% of equity at %gx%s"
                            % (fam, tf, stop, float(size.get("margin_pct") or 0.0),
                               float(size.get("max_leverage") or 1.0),
                               ", %g-ATR take-profit" % tp if tp else ", no target"))}

    # 4) parameter neighbourhood of each family that has one
    for fam, grid in PARAM_GRID.items():
        for tf in research.TIMEFRAME_ORDER:
            for params in grid:
                cfg_key = (fam, str(tf), json.dumps(resolved(fam, params), sort_keys=True),
                           3.0, _cost_key(COST_DEFAULT))
                if cfg_key in tested_cfg:
                    continue
                return {"kind": "param", "family": fam, "timeframe": str(tf),
                        "params": params, "stop_atr": 3.0,
                        "why": f"{fam} {params} on {tf}"}

    return None            # nothing left to measure: ask for a new idea


def _live_avg_r() -> float:
    path = config.DATA / "live_config.json"
    if not path.exists():
        return 0.0
    return float(json.loads(path.read_text(encoding="utf-8"))["backtest"]["avg_r"])


def _ship(entry: dict) -> dict:
    from . import review
    cfg = review.build_family(entry["family"], str(entry["timeframe"]),
                              params=entry.get("params"), stop_atr=entry.get("stop_atr", 3.0))
    review.write(cfg)
    return cfg


def tick(autoship: bool | None = None) -> dict:
    """Run one experiment. Returns a report; prints nothing by itself."""
    if paused():
        return {"skipped": "paused"}

    rows = research.load()
    task = next_task(rows)
    if task is None:
        NEEDS_IDEA.write_text(json.dumps({
            "since": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tested": len(rows),
            "ideas": research.IDEAS,
            "next": "implement one of these in vision_lab/families.py, then the loop resumes",
        }, indent=1), encoding="utf-8")
        return {"needs_idea": True, "tested": len(rows), "ideas": [i["name"] for i in research.IDEAS]}

    if NEEDS_IDEA.exists():
        NEEDS_IDEA.unlink()

    entry = research.run_one(task["family"], task["timeframe"],
                             params=task.get("params"), stop_atr=task.get("stop_atr", 3.0),
                             entry_fill=task.get("entry_fill", "taker"),
                             exit_fill=task.get("exit_fill", "taker"),
                             maker_fill=task.get("maker_fill", "touch"),
                             stop_fill=task.get("stop_fill", "stop"),
                             # A sizing/target task carries these; every other kind
                             # leaves them absent, which is the risk-sized,
                             # no-target run every stored row already is.
                             size_mode=task.get("size_mode", "risk"),
                             margin_pct=task.get("margin_pct"),
                             max_leverage=task.get("max_leverage"),
                             take_profit=task.get("take_profit"))
    live = _live_avg_r()
    # Frequency is the point: a rule that earns over years but trades monthly is
    # not what this lab is for, so the scalp verdict gates candidacy.
    scalp_ok = bool(((entry.get("scalp") or {}).get("verdict") or {}).get("scalp"))
    candidate = (entry.get("trades", 0) >= 40
                 and entry.get("folds_positive") == entry.get("folds_total")
                 and entry.get("avg_r", 0) > live
                 and scalp_ok)

    allow_ship = AUTOSHIP.exists() if autoship is None else autoship
    shipped, gate = None, None
    if candidate and allow_ship:
        # Six good folds on BTC can still be one BTC-shaped fit. Only promote a
        # rule whose edge also shows up on independent symbols.
        try:
            # Graded on the arm it was MEASURED on, not the default one. The
            # candidate's own `venue` block says how its trades were paid for, and
            # a maker-entry rule graded at taker/taker is a different experiment:
            # measured 2026-12-03, 8 of the 18 live candidates sit on a maker arm
            # and bb_walk 1h at an 8xATR stop moves from UNPROVEN to
            # SELECTION-RISK once breadth is asked on the row's own arm. The gate
            # must describe the rule it is gating.
            cross = crossval.validate(task["family"], str(task["timeframe"]),
                                      entry.get("params"), task.get("stop_atr", 3.0),
                                      arm=entry.get("venue") or {})
            gate = crossval.summary(cross)
            if cross["label"] in ("HIGH", "MODERATE"):
                shipped = _ship(entry)
            else:
                shipped = {"held": f"cross-asset label {cross['label']}: {gate}"}
        except Exception as exc:                     # never let a ship failure kill the loop
            shipped = {"error": str(exc)}

    state = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ran": task,
             "result": {k: entry.get(k) for k in
                        ("trades", "win_rate", "avg_r", "profit_factor", "net_pct",
                         "max_dd_pct", "folds_positive", "folds_total", "worst_fold_r",
                         "verdict", "scalp")},
             "candidate": candidate, "scalp": scalp_ok,
             "shipped": bool(shipped and not shipped.get("error")
                                                     and not shipped.get("held")),
             "gate": gate, "held": (shipped or {}).get("held"),
             "tested": len(rows) + 1}
    config.write_json_atomic(STATE, state)
    return state


STARVED_MARKER = config.DATA / "loop_starved_announced.json"
STARVED_REANNOUNCE_HOURS = 24


def should_announce_starved(tested: int | None) -> bool:
    """True when the empty-queue notice is news: first time, count moved, or a day passed.

    The queue being dry does not change every two minutes. Announcing it on each fire
    turned one fact into a stream of identical messages, which is noise that trains the
    owner to ignore the channel.
    """
    prev = {}
    if STARVED_MARKER.exists():
        try:
            prev = json.loads(STARVED_MARKER.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            prev = {}
    from .monitor import _hours_since  # one implementation of "how long ago"

    moved = prev.get("tested") != tested
    stale = _hours_since(prev.get("at"), datetime.now(timezone.utc)) >= STARVED_REANNOUNCE_HOURS
    if not moved and not stale:
        return False
    config.write_json_atomic(STARVED_MARKER, {
        "tested": tested,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    return True


def report(state: dict) -> str:
    """Human line for a tick — empty unless something worth interrupting for."""
    from . import plain
    if state.get("skipped"):
        return ""
    if state.get("needs_idea"):
        ideas = state.get("ideas") or []
        if not ideas:
            # An empty list is a different answer from "here is the next idea", and the
            # old line rendered it as "... implement from: ." - a sentence that reads
            # like a missing value. Measured 2026-12-10, right after the last queued
            # family was measured: the queue was genuinely dry and every structural
            # idea on file had been built, so the honest next step is a sweep.
            return (f"I have now tried every combination I know how to build "
                    f"({state['tested']} tests, no repeats) and every idea on file has "
                    f"been built. The next step is a discovery sweep for a new mechanism.")
        names = ", ".join(ideas[:4]).replace("_", " ")
        return (f"I have now tried every combination I know how to build "
                f"({state['tested']} tests, no repeats). To go further I need a new "
                f"idea to implement from: {names}.")
    if not state.get("candidate"):
        return ""
    r = state["result"]
    ran = state["ran"]
    if state.get("held"):
        return ("A rule looked good on Bitcoin alone and was held back: %s on %s-minute "
                "bars, %d trades. It only works on Bitcoin, not on other coins, so I "
                "did not promote it." % (ran["family"].replace("_", " "),
                                          ran["timeframe"], r["trades"]))
    head = "I have a new live rule" if state.get("shipped") else "A new rule passed its test"
    m = ((r.get("scalp") or {}).get("metrics") or {})
    money_bit = (" After fees, %s." % plain.per_trade(m["net_per_trade_usd"])
                 if m.get("net_per_trade_usd") is not None else "")
    return ("%s: %s on %s-minute bars, %d trades, and it won money in %d of the %d "
            "stretches of history I split the years into.%s"
            % (head, ran["family"].replace("_", " "), ran["timeframe"], r["trades"],
               r["folds_positive"], r["folds_total"], money_bit))


def status() -> dict:
    rows = research.load()
    task = next_task(rows)
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    return {"paused": paused(), "tested": len(rows), "next": task,
            "last": state, "live_avg_r": _live_avg_r(),
            "autoship": AUTOSHIP.exists(), "needs_idea": NEEDS_IDEA.exists(),
            "backlog": research.backlog(),
            "plugin_backlog": research.backlog("plugin")}
