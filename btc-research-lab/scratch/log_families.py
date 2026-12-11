import sys, json
sys.path.insert(0, '.')
from vision_lab import selfdev, areas

note = (
    "families: tested the queued liquidity-sweep lead (Jos-ProTrader, Volume Map + Liquidity "
    "Taken) by turning it into a real rule, liquidity_sweep, with the lead's own volume filter "
    "measured as a separate control arm rather than assumed to help. The plain sweep fade is "
    "gross-positive and net-negative on every fast frame: on BTC at Pionex costs 5m is 2,852 "
    "trades, about 10 a day holding 20 minutes, making +0.010 USD before costs and losing 0.350 "
    "after; 15m is 4,759 trades, 2.4 a day holding an hour, +0.006 before and -0.210 after. The "
    "volume filter IS the lead's argument and it subtracts: on 15m the filtered arm loses 0.241 a "
    "trade against 0.210 for the identical unfiltered sweep, and its gross goes negative "
    "(+0.006 -> -0.039), so the heavy-volume sweeps are the worse half of the population. An "
    "independent probe of 23,458 raw sweeps over 300 days agrees: the bounce is +0.005 pct when "
    "volume is high and +0.017 pct when it is not, against a 0.10 pct round trip. The mechanism is "
    "real but a tenth of the toll. All eight frames refused; best was 2-hour at -0.050 a trade. "
    "1062 checks, was 1047."
)
detail = {
    "area": "families",
    "checks": "1062 (was 1047)",
    "measured": {
        "5m_plain": {"trades": 2852, "trades_per_day": 10.29, "median_hold_min": 20,
                     "gross_usd": 0.010, "net_usd": -0.350},
        "15m_plain": {"trades": 4759, "trades_per_day": 2.41, "median_hold_min": 60,
                      "gross_usd": 0.006, "net_usd": -0.210},
        "15m_volume_gated": {"trades": 4145, "gross_usd": -0.039, "net_usd": -0.241},
        "5m_volume_gated": {"net_usd": -0.436},
        "raw_probe": {"sweeps": 23458, "bounce_high_vol_pct": 0.005,
                      "bounce_low_vol_pct": 0.017, "round_trip_pct": 0.100},
        "best_frame": "120m at -0.050 USD/trade, still negative",
    },
    "verdict": "rejected on every frame; the volume filter the lead argues for makes it worse",
    "also": {
        "abandoned_non_strategies": 2,
        "filed": "discovery: strategy_hint_matches_substrings",
        "queued": "validation: surface_axes_liquidity_sweep",
    },
    "tests_added": [
        "liquidity_sweep:fires", "liquidity_sweep:time-bounded",
        "liquidity_sweep:uses-confirmed-swings", "liquidity_sweep:gate-removes-entries",
        "liquidity_sweep:gate-can-refuse-everything", "liquidity_sweep:causal-under-truncation",
        "liquidity_sweep:registered", "liquidity_sweep:queued",
        "liquidity_sweep:grid-knobs-are-real", "liquidity_sweep:control-arm-queued",
        "liquidity_sweep:exemption-names-the-owed-axes",
    ],
}
entry = selfdev.log(note, detail)
areas.touch("families", note[:80])
print(json.dumps({"head": entry.get("head"), "ts": entry.get("ts")}, indent=1))
