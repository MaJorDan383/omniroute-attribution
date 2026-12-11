"""Quantpedia: the closest thing to a register of published, cost-adjusted strategies.

Why this source. As of 2026-12-05 there is no public league table of verified profitable
BTC strategies - anyone with a working one has no reason to publish it, and published
claims are usually gross of costs or in-sample. Quantpedia catalogues academic and
practitioner strategies WITH the fields needed to judge them honestly:

    paperSharpeRatio, paperPerformance, paperVolatility, paperDrawdownMax,
    paperCalmarRatio, paperBacktestDuration, transactionCosts, confidence,
    robustnessChecks

`transactionCosts` is the field that matters most: a strategy whose paper performance
EXCLUDES costs has not been shown to survive trading. This module refuses to rank those
high, and reports how many it discarded rather than quietly including them.

The site is a Next.js app; the records arrive in a streamed script payload, not an API.
They are extracted from that payload and cached, so a failed fetch falls back to the last
good copy instead of returning nothing.

What this module does NOT do: it does not claim these strategies work on BTC. It produces
candidate HYPOTHESES, ranked by evidence quality, for the harness to measure on this
venue. A Sharpe 1.2 on US equities is a lead, not a result.
"""
from __future__ import annotations

import json
import re
import urllib.request
from datetime import datetime, timezone

from . import config

CACHE = config.DATA / "quantpedia.json"
SOURCE = "https://quantpedia.com/strategies/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131 Safari/537.36")
_RECORD = re.compile(r'\{"symbol":"#\d+".*?\}')

# Screening thresholds, stated once so a report can quote them.
MIN_SHARPE = 0.8
MIN_YEARS = 10
ACCEPTABLE_COSTS = ("Included",)   # "Mentioned" is not enough; it means "not done"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fetch(timeout: int = 45) -> dict:
    """Pull the catalogue, or return the cache with a note on why it is stale."""
    try:
        req = urllib.request.Request(SOURCE, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as fh:
            html = fh.read().decode("utf-8", "replace")
    except Exception as exc:
        cached = load()
        return {"ok": False, "why": "fetch failed: %s" % str(exc)[:160],
                "records": cached.get("records", []), "stale": True,
                "fetched": cached.get("fetched")}
    unescaped = html.encode().decode("unicode_escape", errors="ignore")
    rows, seen = [], set()
    for m in _RECORD.finditer(unescaped):
        try:
            rec = json.loads(m.group(0))
        except json.JSONDecodeError:
            continue
        if rec.get("symbol") in seen:
            continue
        seen.add(rec.get("symbol"))
        rows.append(rec)
    if not rows:
        cached = load()
        return {"ok": False, "why": "the page served no strategy records", 
                "records": cached.get("records", []), "stale": True,
                "fetched": cached.get("fetched")}
    payload = {"ok": True, "fetched": _now(), "records": rows,
               "count": len(rows), "stale": False}
    config.write_json_atomic(CACHE, payload)
    return payload


def load() -> dict:
    if CACHE.exists():
        try:
            return json.loads(CACHE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"records": [], "fetched": None}


def screen(records: list[dict], min_sharpe: float = MIN_SHARPE,
           min_years: float = MIN_YEARS,
           costs: tuple = ACCEPTABLE_COSTS) -> dict:
    """Split the catalogue into what survives honest screening and what does not.

    The discards are reported by reason, because "5 of 82 passed" means nothing without
    knowing that 17 excluded costs and 26 never reported them.
    """
    kept, dropped = [], {"no_sharpe": 0, "sharpe_too_low": 0, "costs_excluded": 0,
                         "too_short": 0}
    for r in records:
        sharpe = r.get("paperSharpeRatio")
        if not sharpe:
            dropped["no_sharpe"] += 1
            continue
        if sharpe < min_sharpe:
            dropped["sharpe_too_low"] += 1
            continue
        if (r.get("transactionCosts") or "") not in costs:
            dropped["costs_excluded"] += 1
            continue
        if (r.get("paperBacktestDuration") or 0) < min_years:
            dropped["too_short"] += 1
            continue
        kept.append(r)
    kept.sort(key=lambda r: -(r.get("paperSharpeRatio") or 0))
    return {"kept": kept, "dropped": dropped,
            "screened": len(records), "passed": len(kept),
            "bar": {"min_sharpe": min_sharpe, "min_years": min_years,
                    "costs": list(costs)}}


# Which published families plausibly transfer to a crypto perpetual, and how. This is the
# bridge between "a strategy that works on US equities" and "a rule this harness can
# measure". An empty mapping means: read it, but do not pretend to test it.
TRANSFER = {
    "trend": ("momentum", "simplest and most likely to transfer: a time-series momentum "
                           "filter is expressible as a channel or ATR-band family"),
    "momentum": ("momentum", "cross-sectional momentum needs many instruments; as a "
                              "time-series rule it can be tested on BTC alone"),
    "reversal": ("mean reversion", "short-term reversal transfers as an RSI or z-score "
                                   "fade, which the harness already measures"),
    "pairs": ("relative value", "needs a second leg; testable on BTC/ETH spread if the "
                                "harness gains a pair family"),
    "volatility": ("volatility", "vol-of-vol and dispersion need options; the harness "
                                 "cannot price them, so this is context only"),
    "carry": ("carry", "funding-rate carry is directly measurable here: it is the perp's "
                       "own funding series"),
    "seasonal": ("calendar", "day-of-week and month effects are cheap to measure and "
                             "usually absent net of costs"),
}


def classify(record: dict) -> tuple[str, str]:
    """Best-guess family and transfer note from the record's own keywords."""
    words = " ".join(record.get("keywords") or []).lower()
    name = (record.get("name") or "").lower()
    for key, (family, note) in TRANSFER.items():
        if key in words or key in name:
            return family, note
    return "unclassified", "no known transfer path; read the paper before testing"


def candidates(min_sharpe: float = MIN_SHARPE, min_years: float = MIN_YEARS,
               limit: int = 12) -> dict:
    """Screened strategies as testable leads, with their transfer path stated."""
    data = load()
    records = data.get("records") or []
    if not records:
        data = fetch()
        records = data.get("records") or []
    screened = screen(records, min_sharpe=min_sharpe, min_years=min_years)
    out = []
    for r in screened["kept"][:limit]:
        family, note = classify(r)
        out.append({"name": r.get("name"), "slug": r.get("urlSlug"),
                    "url": "https://quantpedia.com/strategies/%s" % r.get("urlSlug"),
                    "sharpe": r.get("paperSharpeRatio"),
                    "per_year_pct": r.get("paperPerformance"),
                    "volatility_pct": r.get("paperVolatility"),
                    "max_dd_pct": r.get("paperDrawdownMax"),
                    "years": r.get("paperBacktestDuration"),
                    "costs": r.get("transactionCosts"),
                    "confidence": r.get("confidence"),
                    "complexity": r.get("complexity"),
                    "crypto_family": family, "transfer": note})
    return {"candidates": out, "screened": screened, "fetched": data.get("fetched")}


def status() -> dict:
    data = load()
    return {"cached": bool(data.get("records")), "fetched": data.get("fetched"),
            "records": len(data.get("records") or []),
            "thresholds": {"min_sharpe": MIN_SHARPE, "min_years": MIN_YEARS,
                           "costs": list(ACCEPTABLE_COSTS)}}
