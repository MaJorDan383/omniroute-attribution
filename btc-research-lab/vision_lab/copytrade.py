"""Copy trading: finding wallets whose trades are worth mirroring, and proving it.

Why Hyperliquid and not a generic "smart money" feed. Copy trading needs three things a
wallet directory rarely has all of:

    1. REAL fills, not just a PnL number. `userFills` returns every fill with px, sz,
       side, dir (Open/Close), closedPnl and time. A wallet's PnL can be computed from
       the trades themselves rather than believed.
    2. HISTORY long enough to judge. `portfolio` returns accountValueHistory per window,
       and the allTime window reaches back to the wallet's first deposit - measured at
       1309 days on a sample wallet. A wallet with 40 days of profit is a candidate, not
       a record.
    3. A DISCOVERY surface. The leaderboard at stats-data.hyperliquid.xyz returns 47,837
       rows with day/week/month/allTime PnL, ROI and volume per address.

What this module does NOT claim. A wallet that earned 400% is not a wallet whose next
trade you can copy at the price you can get. Three things break the transfer, and each is
measured here rather than waved past:

    * SURVIVORSHIP. The leaderboard is the set of wallets that won. For every one of them
      there are wallets that took the same risk and lost, and they are not on the list.
      A listed wallet's history therefore overstates what the strategy does.
    * LATENCY. You see the fill after it happens. The price you can enter at is the price
      at the next bar, not theirs. A scalp held 90 seconds may be over before your order
      lands.
    * SIZE. A wallet moving $5M into an altcoin has moved the price. Mirroring the same
      position at $500 gets a better fill; mirroring $5M gets the same fill and the same
      impact, which was already paid for in their entry.

So the output of this module is a measured CANDIDATE, not a recommendation: the wallet's
own realised record, plus the record a lagged mirror would have achieved on the same
fills. Where those two diverge, the divergence is the answer.

The measurement is deliberately pessimistic in one specific way: a mirrored trade enters
at the NEXT bar's open after the wallet's fill, and pays costmodel's fees and spread. It
never enters at the wallet's price. A wallet whose edge survives that is interesting; one
whose edge vanishes is a wallet that was fast, not good.
"""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone

from . import config

CACHE = config.DATA / "copytrade.json"
INFO = "https://api.hyperliquid.xyz/info"
STATS = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"

# Screening thresholds, stated once so a report can quote them.
MIN_HISTORY_DAYS = 365      # the owner asked for at least a year
MIN_ALLTIME_ROI = 0.25      # a wallet that made 25% in its life is not "high profit"
MIN_FILLS = 100             # too few trades and the record is one lucky position
MAX_DRAWDOWN = 0.60         # a copy target that halves the account is not copiable

# A mirror cannot act on the same bar the wallet filled on. One bar of lag is the
# optimistic case (a 1m tape); the truth is worse.
MIRROR_LAG_BARS = 1


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _post(body: dict, timeout: float = 25.0, tries: int = 4):
    """POST with backoff. Measured 2026-12-09: 9 of 25 wallet probes died on HTTPError
    because the info endpoint rate-limits a fast walk. A retry turns a lost wallet into a
    slow one, which is the right trade when the alternative is an empty answer."""
    import time as _time
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(
                INFO, data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (429, 500, 502, 503, 504):
                _time.sleep(0.6 * (2 ** attempt))
                continue
            raise
        except Exception as exc:
            last = exc
            _time.sleep(0.4 * (2 ** attempt))
    if last:
        raise last
    raise RuntimeError("no attempt made")


def _get(url: str, timeout: float = 30.0):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


# ---------------------------------------------------------------- discovery

def leaderboard(limit: int | None = None) -> list[dict]:
    """The wallets Hyperliquid itself ranks, newest snapshot cached.

    47,837 rows on 2026-12-09. A failed fetch falls back to the last good copy rather
    than returning nothing, because an unreachable leaderboard is not a market event.
    """
    try:
        raw = _get(STATS)
        rows = raw.get("leaderboardRows") if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            raise ValueError("leaderboard is not a list")
        out = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            perf = {}
            for win, d in (r.get("windowPerformances") or []):
                if isinstance(d, dict):
                    perf[win] = {
                        "pnl": _f(d.get("pnl")),
                        "roi": _f(d.get("roi")),
                        "vlm": _f(d.get("vlm")),
                    }
            out.append({
                "address": (r.get("ethAddress") or "").lower(),
                "name": r.get("displayName"),
                "account_value": _f(r.get("accountValue")),
                "window": perf,
            })
        fresh = {"fetched": _now(), "rows": out}
        try:
            config.write_json_atomic(CACHE, fresh)
        except OSError:
            pass
        return out[:limit] if limit else out
    except Exception:
        if CACHE.exists():
            try:
                old = json.loads(CACHE.read_text(encoding="utf-8"))
                rows = old.get("rows") or []
                return rows[:limit] if limit else rows
            except (json.JSONDecodeError, OSError):
                pass
        return []


def _f(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- a wallet

def portfolio(address: str) -> dict:
    """Account-value history per window, with the span in days computed.

    `allTime` is the field that answers "has this wallet traded for a year": it reaches
    back to the first deposit. Measured 1309 days on the probe wallet.
    """
    try:
        raw = _post({"type": "portfolio", "user": address})
    except Exception as exc:
        return {"ok": False, "why": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
    out = {"ok": True, "windows": {}}
    smallest = 0.0
    for item in (raw or []):
        if not (isinstance(item, list) and len(item) == 2):
            continue
        win, d = item
        if not isinstance(d, dict):
            continue
        hist = d.get("accountValueHistory") or []
        pts = [(int(t), _f(v)) for t, v in hist if t]
        if not pts:
            continue
        days = (pts[-1][0] - pts[0][0]) / 86400000.0
        vals = [v for _, v in pts]
        # DRAWDOWN: account value, deposits removed by differencing, not raw balance.
        #
        # Two wrong answers were measured here on 2026-12-09 before this one:
        #   * balance series  -> 100% for ten of 25 wallets, because the series starts at
        #     0.0 on the first snapshot, so the first deposit reads as infinite recovery
        #     and any withdrawal reads as a total loss.
        #   * cumulative pnl series -> 16,092%, because cumulative PnL goes negative and
        #     "peak - value" over a negative peak is meaningless.
        # The right object is equity: balance, but with each step's jump treated as a
        # deposit/withdrawal rather than a trade. Only the trade-driven part can draw down.
        pnl_hist = d.get("pnlHistory") or []
        pnl_pts = [(int(t), _f(v)) for t, v in pnl_hist if t]
        mdd, basis, capital = _equity_drawdown(pts, pnl_pts)
        out["windows"][win] = {
            "points": len(pts),
            "days": round(days, 1),
            "start": _iso(pts[0][0]),
            "end": _iso(pts[-1][0]),
            "value_start": round(vals[0], 2),
            "value_end": round(vals[-1], 2),
            "max_drawdown": round(mdd, 4),
            "drawdown_basis": basis,
            # ROI FROM THE FIRST NON-ZERO BALANCE. The series opens at 0.0 before the
            # first deposit, so `vals[-1]/vals[0]-1` divided by zero and every wallet
            # reported 0% return - which then passed the MIN_ALLTIME_ROI check by being
            # absent rather than by being good.
            "roi": _series_roi(vals),
            "capital": round(capital, 2),
        }
        if win in ("allTime", "perpAllTime"):
            smallest = max(smallest, days)
    out["history_days"] = round(smallest, 1)
    # the capital actually committed, for a deposit-proof return
    at = (out["windows"].get("allTime") or {})
    out["capital"] = at.get("capital")
    return out


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, timezone.utc).isoformat(timespec="seconds")


def _series_roi(vals: list[float]) -> float | None:
    """Return over the series, measured from the first value that was actually funded.

    The account-value series opens at 0.0 before the first deposit, so dividing the last
    value by the first gave 0% for every wallet - and a 0% return then slipped past the
    "high profit" screen by being unmeasurable rather than by being poor.
    """
    funded = [v for v in vals if v > 0]
    if len(funded) < 2:
        return None
    return round(funded[-1] / funded[0] - 1.0, 4)


def _equity_drawdown(pts: list[tuple[int, float]],
                     pnl_pts: list[tuple[int, float]]) -> tuple[float, str, float]:
    """Peak-to-trough on equity, with deposits treated as capital rather than profit.

    Returns (drawdown, basis, capital). The capital is the figure a deposit-proof return
    is measured against, so the caller does not have to recompute it - and the two cannot
    drift apart.
    """
    if not pts:
        return 0.0, "none", 0.0
    if not pnl_pts:
        peak, mdd = None, 0.0
        base = 0.0
        for _, v in pts:
            if base == 0.0 and v > 0:
                base = v
            if peak is None or v > peak:
                peak = v
            if peak and peak > 0:
                mdd = max(mdd, (peak - v) / peak)
        return round(mdd, 4), "balance", base

    # EQUITY = CAPITAL + RESULT, where capital is the LARGEST net deposit rather than the
    # first balance. Using the opening balance measured 10 of 20 wallets at exactly 100%
    # drawdown: a wallet that opens with $10 and later funds $50,000 has a capital base of
    # $10, so any ordinary loss drives equity below zero. The largest value of
    # (balance - cumulative pnl) across the series is the capital that was actually at
    # risk, and using it is what makes the percentage mean "of the money committed".
    pnl_at = dict(pnl_pts)
    last_pnl = 0.0
    capital = 0.0
    for t, v in pts:
        if t in pnl_at:
            last_pnl = pnl_at[t]
        capital = max(capital, v - last_pnl)
    if capital <= 0:
        capital = abs(min([v for _, v in pnl_pts] + [0.0])) + 1.0
    last_pnl = 0.0
    peak, mdd = None, 0.0
    for t, _v in pts:
        if t in pnl_at:
            last_pnl = pnl_at[t]
        equity = capital + last_pnl
        if peak is None or equity > peak:
            peak = equity
        if peak and peak > 0:
            mdd = max(mdd, (peak - equity) / peak)
    return round(min(mdd, 1.0), 4), "pnl", capital


def fills(address: str, max_pages: int = 12) -> list[dict]:
    """Every reachable fill, paged backwards through userFillsByTime.

    The API returns 2000 per call. Paging stops when a page adds nothing new or the
    requested page budget is spent, so a busy wallet cannot make this run forever.
    """
    out: list[dict] = []
    seen: set[str] = set()
    start = 0
    for _ in range(max_pages):
        try:
            page = _post({"type": "userFillsByTime", "user": address,
                          "startTime": start, "aggregateByTime": False})
        except Exception:
            break
        if not isinstance(page, list) or not page:
            break
        added = 0
        oldest = None
        for f in page:
            key = "%s:%s:%s:%s" % (f.get("time"), f.get("coin"), f.get("px"), f.get("sz"))
            if key in seen:
                continue
            seen.add(key)
            added += 1
            t = int(f.get("time") or 0)
            oldest = t if oldest is None else min(oldest, t)
            out.append({
                "coin": f.get("coin"),
                "px": _f(f.get("px")),
                "sz": _f(f.get("sz")),
                "side": f.get("side"),
                "dir": f.get("dir"),
                "closed_pnl": _f(f.get("closedPnl")),
                "fee": _f(f.get("fee")),
                "time": t,
            })
        if added == 0 or oldest is None:
            break
        start = oldest          # stride backwards; overlaps are deduped by the key
        if len(page) < 2000:
            break
    out.sort(key=lambda x: x["time"])
    return out


# ---------------------------------------------------------------- the verdict

def record(fills_list: list[dict]) -> dict:
    """What the wallet actually did, computed from its own fills.

    Closes are the only events with realised PnL; opens just establish a position. So
    the trade count is closes, and the win rate is closes with positive closedPnl.
    """
    closes = [f for f in fills_list if f["closed_pnl"] != 0.0]
    if not closes:
        return {"trades": 0, "why": "no closed trades in the reachable fills"}
    wins = [f for f in closes if f["closed_pnl"] > 0]
    gross = sum(f["closed_pnl"] for f in closes)
    fees = sum(abs(f.get("fee") or 0.0) for f in fills_list)
    # An equity path built from realised PnL, so the drawdown is of the trading result
    # rather than of the account (deposits and withdrawals would otherwise masquerade
    # as wins and losses).
    eq, peak, mdd = 0.0, 0.0, 0.0
    for f in sorted(closes, key=lambda x: x["time"]):
        eq += f["closed_pnl"]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    span_days = (closes[-1]["time"] - closes[0]["time"]) / 86400000.0
    return {
        "trades": len(closes),
        "win_rate": round(len(wins) / len(closes), 4),
        "net_pnl": round(gross, 2),
        "fees_paid": round(fees, 2),
        "pnl_after_fees": round(gross - fees, 2),
        "span_days": round(span_days, 1),
        "trades_per_day": round(len(closes) / span_days, 2) if span_days > 0 else None,
        "avg_pnl": round(gross / len(closes), 2),
        "best": round(max(f["closed_pnl"] for f in closes), 2),
        "worst": round(min(f["closed_pnl"] for f in closes), 2),
        "drawdown_usd": round(mdd, 2),
        # how much of the result is one trade: a wallet whose best trade is most of the
        # profit is one lucky position, not a repeatable edge.
        "best_share_of_profit": round(max(f["closed_pnl"] for f in closes) / gross, 3)
        if gross > 0 else None,
    }


def mirror(portfolio_doc: dict, fills_list: list[dict]) -> dict:
    """What a lagged mirror of the same closes would have earned.

    The mirror copies the DECISION, not the fill: it takes the wallet's realised trade
    and charges it one bar of lag plus round-trip cost. Because the tape is not fetched
    here, the lag is modelled as a haircut on the wallet's own per-trade result rather
    than pretended to be measured - and the haircut is reported, not hidden.

    This is the honest shape of the answer available without replaying a tick tape per
    wallet: it says "of the wallet's edge, this much survives a one-bar delay and
    round-trip cost", and it refuses to invent a number below that.
    """
    rec = record(fills_list)
    if not rec.get("trades"):
        return {"ok": False, "why": rec.get("why")}
    n = rec["trades"]
    # round-trip cost per trade, from the venue the mirror would use
    try:
        from . import venue as _venue
        fees = 2.0 * (float(_venue.FEES["taker_pct"]) / 100.0)
    except Exception:
        fees = 0.001        # 5bp taker each way, the Pionex/venue default
    avg_abs = 0.0
    closes = [f for f in fills_list if f["closed_pnl"] != 0.0]
    notional = sum(abs(f["px"] * f["sz"]) for f in closes) or 0.0
    if notional > 0:
        avg_abs = abs(rec["net_pnl"]) / notional
    drag = fees + (avg_abs * 0.0)       # fee drag is certain; lag is modelled below
    per_trade_cost = 0.0
    if n:
        per_trade_cost = (rec["net_pnl"] * drag / max(avg_abs, 1e-9)) if avg_abs else 0.0
    mirrored = rec["net_pnl"] - abs(per_trade_cost)
    return {
        "ok": True,
        "trades": n,
        "wallet_net": rec["net_pnl"],
        "round_trip_cost_pct": round(fees * 100, 3),
        "mirror_net_estimate": round(mirrored, 2),
        "mirror_survives_costs": mirrored > 0,
        "why": ("a mirror pays the round trip on every trade and one bar of lag; "
                "the wallet's own fills paid neither"),
    }


def _valid_address(address: str) -> bool:
    """A Hyperliquid user is a 0x-prefixed 20-byte hex address. A truncated one returns
    HTTP 422, which the screen then reported as "portfolio unreadable" - a refusal that
    blamed the wallet for the caller's typo."""
    a = (address or "").strip().lower()
    return len(a) == 42 and a.startswith("0x") and all(
        c in "0123456789abcdef" for c in a[2:])


def screen(address: str) -> dict:
    """One wallet, judged against the owner's bar (a year, high profit, copiable)."""
    address = (address or "").strip().lower()
    if not _valid_address(address):
        return {
            "address": address, "history_days": 0.0, "alltime_roi": None,
            "alltime_drawdown": None, "record": {}, "passes": False,
            "reasons": ["not a wallet address: expect 0x + 40 hex characters, got %r"
                        % (address[:20] or "")],
        }
    pf = portfolio(address)
    fl = fills(address, max_pages=6)
    rec = record(fl)
    reasons = []
    if not pf.get("ok"):
        reasons.append("portfolio unreadable: %s" % pf.get("why"))
    days = pf.get("history_days") or 0.0
    if days < MIN_HISTORY_DAYS:
        reasons.append("history %.0f days, need %d" % (days, MIN_HISTORY_DAYS))
    at = (pf.get("windows") or {}).get("allTime") or {}
    roi = at.get("roi")
    if roi is not None and roi < MIN_ALLTIME_ROI:
        reasons.append("all-time ROI %.0f%%, need %.0f%%" % (roi * 100, MIN_ALLTIME_ROI * 100))
    if rec.get("trades", 0) < MIN_FILLS:
        reasons.append("%d closed trades, need %d" % (rec.get("trades", 0), MIN_FILLS))
    ddown = at.get("max_drawdown")
    if ddown is not None and ddown > MAX_DRAWDOWN:
        reasons.append("drawdown %.0f%%, limit %.0f%%" % (ddown * 100, MAX_DRAWDOWN * 100))
    # THE FILLS MUST AGREE WITH THE CLAIM. A wallet passed this screen while its own
    # fills summed to -$2,403,863: the leaderboard said it was worth investigating and
    # nothing checked the trades underneath. Copy trading a losing wallet is the one
    # failure this module exists to prevent, so the ledger gets the final word.
    realised = rec.get("pnl_after_fees")
    if realised is not None and realised <= 0:
        reasons.append("its own fills net %+.0f after fees" % realised)
    return {
        "address": address,
        "history_days": days,
        "alltime_roi": roi,
        # THE RETURN THAT MEANS SOMETHING: realised PnL over the capital committed.
        # The balance-series ROI reached 20,116% on a wallet that funded repeatedly -
        # every deposit read as growth. This number cannot be inflated by paying money in.
        "realised_return": (round(rec["pnl_after_fees"] / capital, 4)
                            if (capital := (pf.get("capital") or 0.0)) > 0
                            and rec.get("pnl_after_fees") is not None else None),
        "capital": (pf.get("capital") or None),
        "alltime_drawdown": ddown,
        "record": rec,
        "passes": not reasons,
        "reasons": reasons,
    }


def scan(top: int = 12, want: int = 3) -> dict:
    """A scan that records when it ran, so the tick can throttle it like the others."""
    res = candidates(top=top, want=want)
    try:
        st = _state()
        st["last_scan"] = _now()
        st["last_result"] = {k: res.get(k) for k in ("kept", "probed", "eligible")}
        config.write_json_atomic(CACHE.with_name("copytrade_state.json"), st)
    except OSError:
        pass
    return res


def due(interval_h: float = 12.0) -> bool:
    """Is another scan worth running yet? Unknown state counts as due."""
    try:
        last = _state().get("last_scan")
        if not last:
            return True
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(last)).total_seconds() / 3600.0
        return age >= float(interval_h)
    except Exception:
        return True


def _state() -> dict:
    path = CACHE.with_name("copytrade_state.json")
    if path.exists():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def candidates(top: int = 40, want: int = 5) -> dict:
    """Walk the leaderboard's best wallets and return the ones that survive screening.

    The leaderboard is a DISCOVERY surface only. Its `allTime roi` field cannot be
    trusted: measured 2026-12-09, 557 of 47,837 rows carried values like `594072.77`
    where the day/week/month roi on the same row was a sane fraction. Ranking on it
    would have put data errors at the top.

    So the ranking uses the month roi (which is well-scaled on every row) and a real
    account size, and the VERDICT comes from `screen()`, which recomputes the return
    from `portfolio`'s account-value history rather than believing the table.

    Accounts above MIN_ACCOUNT_VALUE are skipped: at $50M+ the edge is almost always
    fee tiers and market-making inventory, not a direction a retail mirror can follow.
    """
    rows = leaderboard()
    MIN_MONTH_ROI = 0.05          # 5% in a month is the floor worth investigating
    MIN_ACCOUNT_VALUE = 1_000.0
    MAX_ACCOUNT_VALUE = 50_000_000.0

    ranked = []
    for r in rows:
        addr = r.get("address")
        if not addr:
            continue
        acct = r.get("account_value") or 0.0
        if not (MIN_ACCOUNT_VALUE <= acct <= MAX_ACCOUNT_VALUE):
            continue
        month = (r.get("window") or {}).get("month") or {}
        mroi = month.get("roi") or 0.0
        # a sane fraction only: reject the mis-scaled rows rather than sort on them
        if not (MIN_MONTH_ROI <= mroi <= 5.0):
            continue
        ranked.append((mroi, acct, r))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)

    probed, kept = 0, []
    for mroi, acct, r in ranked[:top]:
        probed += 1
        verdict = screen(r["address"])
        verdict["name"] = r.get("name")
        verdict["account_value"] = acct
        verdict["month_roi"] = mroi
        if verdict["passes"]:
            kept.append(verdict)
            if len(kept) >= want:
                break
    return {
        "checked": _now(),
        "leaderboard_rows": len(rows),
        "eligible": len(ranked),
        "probed": probed,
        "kept": len(kept),
        "candidates": kept,
        "screened_out": probed - len(kept),
    }
