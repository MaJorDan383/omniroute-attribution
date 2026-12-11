"""Go out and find candidate strategies, instead of waiting to be told one.

The lab's first purpose is to discover rules, and until now its only sources were a
hand-written list of eight functions, three YouTube channels, and what an agent felt
like inventing. This module is the missing organ: it walks the real sources, stores
what it finds, and records every candidate with a reason.

Sources that work from this machine (verified 2026-12-02):

* **GitHub repo search** — unauthenticated, 10 req/min. Code search needs a token
  (401), so this reads the *default branch's* file listing and pulls files that look
  like strategies. Registered key ``HERMES_GITHUB_TOKEN`` lifts the limit when set.
* **TradingView public scripts** — reachable through the local tradingview-bridge
  (``indicator_search``) *when the desktop app is open*; the bridge needs CDP, so a
  closed app must not be reported as "no results".
* **YouTube subtitles** — already implemented in ``youtube.py``; a statement in a
  video is a lead, and this module turns its sentences into candidates like any other.
* **arXiv** — 403 from the default agent without the polite delay header; retried with
  a longer timeout and a descriptive UA, and reported as unavailable rather than empty
  when it refuses. Papers rarely ship code, so this is the lowest-yield source.

Nothing here measures anything. Every candidate lands in ``research_backlog.json``
tagged with its origin, and only a run can promote it (doctrine
``leads-are-not-evidence``).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

from . import config, pine_ingest, research, youtube

STATE = config.DATA / "source_state.json"
LOG = config.DATA / "source_finds.jsonl"
# ONE SWEEP AT A TIME. `digest()` reads source_state.json at the start and writes it
# at the end, so two concurrent callers (the 2-minute tick and a gateway session, or
# the agent's own btc_discover) each write their older copy back: repos already read
# are re-read, `pine_seen` and `github_repos` regress, and a found file reaches the
# backlog twice. The claim below is taken between the throttle check and the walk and
# released in a finally, so the second caller answers "busy" instead of duplicating
# the first. The statement of the hazard was in this module for a day with nothing
# enforcing it; on 2026-12-08 the duplicate showed up in data/source_finds.jsonl.
# The claim lives beside the state it protects, so a caller that points `STATE` at a
# scratch directory (every sweep test does) isolates the claim with it instead of
# taking a lock in the live data directory.
CLAIM_NAME = "sweep_claim.json"
# Optional explicit override; None means "beside STATE" (see `claim_path`).
CLAIM = None
# How long a claim may stand before another sweep treats it as an orphan. A real
# sweep is a handful of HTTP calls and finishes in seconds; the ceiling only has to
# be longer than the slowest honest sweep, because a dead process cannot release
# its own claim. Liveness is deliberately NOT probed: this runs under the cron
# interpreter, which has no psutil, and `os.kill(pid, 0)` on Windows does not test
# for existence - it calls TerminateProcess and would kill the process holding the
# claim. Age is the only portable test, and 15 minutes of a wedged claim costs the
# tick eight skipped attempts on a sweep that runs every six hours.
SWEEP_CLAIM_MAX_SECONDS = 900
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

# What is worth looking for. A generic "trading strategy" query returns noise;
# these follow the venue and the objective: perpetual futures, intraday, BTC.
GITHUB_QUERIES = (
    "binance futures strategy backtest python",
    "btc perpetual scalping strategy",
    "crypto trading bot backtest fees funding",
    "pinescript strategy backtest",
    "tradingview pine strategy collection",
    # TOPIC SEARCHES. GitHub's phrase search matches name/description/readme, so a
    # collection called `tradingview_pinescript` with no description is invisible to every
    # phrase above - measured 2026-12-09: all five returned 20 repos each and never once
    # surfaced aceri/tradingview_pinescript, while `topic:tradingview-pine-scripts` put it
    # at rank 8. Topics are the handle authors actually maintain, and they are what makes
    # a repo findable regardless of what its files are called.
    "topic:pinescript-strategies",
    "topic:pinescript-indicators",
    "topic:tradingview-pine-scripts",
    "topic:trading-strategy",
)
# Which filenames look like a rule. The hints are applied to a *path normalised
# into words*: camelCase is split first (``TWAPStrategy`` -> ``TWAP_Strategy``) and
# then every token must stand alone. An unanchored search treated "rsi" inside
# "versions" and "ema" inside "schema" as a strategy lead, so two of the four
# queued families leads on 2026-12-02 were a database migration and an engine unit
# test — each one cost a families slot and a triage read (discovery area).
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
STRATEGY_HINTS = re.compile(
    r"\b(strateg(?:y|ies)|signal\w*|entr(?:y|ies)|backtest\w*|scalp\w*|breakout\w*|"
    r"mean.?revers\w*|momentum|ema|rsi|vwap|"
    # Indicator families the lab already builds rules from. A Pine INDICATOR file is a
    # lead, not plumbing: `ao_cross`, `bb_walk`, `rsi_reversion`, `supertrend` and
    # `gmma` are all rules derived from indicators. Without these names a collection of
    # indicator scripts - like aceri/tradingview_pinescript, whose files are called
    # `AO.txt`, `CCI coded OBV.txt`, `Fast AO.txt` - matched nothing and was skipped
    # even after `.txt` was admitted.
    r"ao|cci|obv|macd|adx|atr|stoch\w*|bollinger|rsi|williams|roc|"
    r"moving.?average|oscillator|indicator|channel|bands?|supertrend|gmma|"
    r"ichimoku|donchian|keltner|parabolic|sar|fib\w*|pivot\w*|"
    r"revers\w*|trend|swing|divergen\w*|volume|volatility|squeeze)\b",
    re.IGNORECASE)
# Filenames that carry a rule are worth trying first: a repo with 60 matching paths
# is mostly plumbing, and taking them in tree order picked the plumbing.
STRATEGY_PREFER = re.compile(
    r"\b(strateg(?:y|ies)|scalp\w*|breakout\w*|signal\w*)\b", re.IGNORECASE)
# Path segments that are infrastructure, never a trading rule: migrations, test
# harnesses, release scripts. Matched on whole segments, so a strategy that happens
# to live in a folder called "strategies" is untouched.
DENY_SEGMENTS = frozenset({
    "tests", "test", "testing", "alembic", "migrations", "migration", "benchmarks",
    "scripts", "docs", "documentation", "node_modules", ".github", "fixtures",
    "vendor", "build", "dist", "__pycache__",
    # Test corpora and tutorials ship valid-looking rule files on purpose: a
    # conformance corpus holds `breakout.pine` and `strategy_template.pine` that
    # compile cleanly and are still fixtures, and a tutorial holds one copy of the
    # rule it teaches. Four such files were queued as families work on 2026-12-10.
    "conformance", "corpus", "testdata", "tutorial", "tutorials",
    # App screens. `TradeJS/.../components/Strategies/RuntimeStrategyCard.presenter.ts`
    # was queued as families work on 2026-12-10 and read 14 kB of Angular presenter
    # before anyone noticed: the folder name `components` was not refused, and its
    # content passed the rule check because a presenter that formats PnL names prices
    # and trades. A screen is never a rule, so the folder and the filename both say no.
    "components", "views", "screens", "presenters",
})
DENY_STEMS = frozenset({"__init__", "conftest", "setup", "conf", "config", "main",
                        "utils", "helpers", "types", "models", "schema", "schemas",
                        # UI artefacts, refused by name for the same reason. A
                        # presenter/component/view formats numbers, it does not decide
                        # a position, and the content check cannot always tell — see the
                        # `RuntimeStrategyCard.presenter.ts` note above.
                        "presenter", "component", "view", "screen"})
# Web and app plumbing. Four of the four GitHub leads queued on 2026-12-06 were one
# of these: a FastAPI router ("perplab/api/routers/strategies.py"), a 402-character
# TypeScript server action, a backtest engine and a research helper. Every one passed
# the filename rule on the word "strategy"/"backtest" in its path and cost a families
# slot, so the web-shaped folders are refused by name rather than by guesswork.
DENY_WEB_SEGMENTS = frozenset({"api", "apis", "routers", "router", "routes",
                               "endpoints", "controllers", "actions", "hooks",
                               "middleware", "frontend", "ui", "pages"})
# A file whose name is made only of these words is an engine or a report, not a rule.
# `backtest_strategy.py` keeps its place because "strategy" is not in this set.
PLUMB_STEM_WORDS = frozenset({"backtest", "backtests", "backtesting", "backtester",
                              "engine", "sim", "simulation", "simulator", "runner",
                              "replay", "report", "reporting", "dashboard"})
# Code files a repository tree may offer. `.txt` is here because old Pine collections
# predate the `.pine` extension and ship their scripts as plain text - aceri/
# tradingview_pinescript holds 74 of them and none ends in `.pine`, so the whole repository
# was invisible to the sweep. `.txt` is admitted conditionally: `looks_like_pine()` must
# find a real Pine construct before the file is kept (see `raw_file` callers).
CODE_EXT = (".pine", ".py", ".js", ".ts", ".txt")

# The extensions that need their content checked before being trusted. Everything else in
# CODE_EXT is code by definition; `.txt` is not.
SNIFF_EXT = (".txt",)


def looks_like_pine(text: str) -> bool:
    """True when the text contains an actual Pine DECLARATION, not prose about trading.

    Anchored on the declaration shape on purpose. A bare search for "strategy(" matches a
    README that explains one - "The strategy( is explained below" passed the first version
    of this check - and the lab has already paid for that class of mistake: an unanchored
    filename match queued a database migration and an engine unit test as rule families on
    2026-12-02.

    A Pine declaration is `strategy(`, `study(` or `indicator(` at the start of a line
    followed by a quoted title or a named argument. A `//@version` header is also accepted
    on its own, because it can only appear at the top of a Pine script.
    """
    if not text:
        return False
    head = text[:4000]
    # The version header must OPEN a line, which is the only place Pine accepts it. A
    # sentence that merely mentions `//@version` is prose, and the first version of this
    # check accepted it.
    if re.search(r"^[ \t]*//@version\s*=", head, re.MULTILINE):
        return True
    return bool(re.search(
        r"^[ \t]*(?:strategy|study|indicator)\s*\(\s*(?:[\"']|[A-Za-z_]\w*\s*=)",
        head, re.MULTILINE))
# How deep into a saved search to look. GitHub answers the same query in the same
# star order every time, so a shallow read is not a smaller sample - it is a
# permanently fixed one: repositories behind the first five could never be reached.
SEARCH_DEPTH = 20
# Tree listings are the metered call (60/hour unauthenticated). 12 leaves room for
# the five search calls plus the rest of a session's work.
MAX_TREES = 12


def _as_words(path: str) -> str:
    """A path with camelCase and snake_case split into separate words.

    Underscores are turned into spaces, not kept. `\\b` treats `_` as a word
    character, so a hint anchored with `\\b` could never fire at a `_` seam: the
    camelCase note above was true of the split and false of the match, and
    `pine/DonchianBreakout.pine` - a breakout rule, one of the lab's own family
    names - was invisible to the pick rule that exists to find exactly that.
    """
    s = (path or "").replace("\\", "/")
    return _CAMEL.sub("_", s).replace("_", " ")


def looks_like_strategy(path: str) -> bool:
    """True when a repository path could hold a trading rule, not build machinery."""
    words = _as_words(path)
    parts = [p.lower().strip() for p in words.split("/") if p.strip()]
    if not parts:
        return False
    # Whole-segment matches, plus their word-split tokens so a folder named
    # `my_tests/` is read as `tests` rather than as an unknown name.
    for p in parts[:-1]:
        if p in DENY_SEGMENTS or any(t in DENY_SEGMENTS for t in p.split()):
            return False
    # Web-shaped folders hold endpoints and screens, never a rule.
    for p in parts[:-1]:
        if p in DENY_WEB_SEGMENTS or any(t in DENY_WEB_SEGMENTS for t in p.split()):
            return False
    # The stem is split on EVERY non-alphanumeric character, not just spaces. A
    # dotted stem (`RuntimeStrategyCard.presenter.ts`) kept `presenter` glued to
    # `Card` as one token, so the deny list could not see it and an Angular
    # presenter was queued as families work on 2026-12-10 — the same file the
    # content check then passed, because a presenter that formats PnL reads prices
    # and trades all day.
    stem_words = [w for w in re.split(r"[^A-Za-z0-9]+", parts[-1].rsplit(".", 1)[0]) if w]
    if not stem_words:
        return False
    if any(w in DENY_STEMS for w in stem_words):
        return False
    if stem_words[0] == "test" or stem_words[-1] == "test" or "conftest" in stem_words:
        return False
    # "backtest_engine.py" is the simulator; "backtest_strategy.py" is the rule that
    # runs in it. Only a name built entirely from plumbing words is refused.
    if all(w in PLUMB_STEM_WORDS for w in stem_words):
        return False
    return bool(STRATEGY_HINTS.search(words))


# The shapes that are never a rule, whatever the file is called. Read from the CONTENT
# because the path cannot tell a rule from the harness that tests it: the sweep queued a
# TypeScript conformance test, a LuxAlgo `any.ts` helper and a StrategySnapshotCard UI
# component as families work before this existed (2026-12-10), each one passing a path
# rule that only saw the word "strategy".
ARTIFACT_PATTERNS = (
    (r"\b(?:pytest|unittest|jest|mocha|chai|vitest)\b|\bdef test_[A-Za-z_]\w*"
     r"|\bdescribe\s*\(|\bexpect\s*\(|\bit\s*\(\s*['\"]", "a test harness"),
    (r"\bop\.create_table\b|\bColumn\s*\(|\bdeclarative_base\b|\bsqlalchemy\b"
     r"|\balembic\b|\b@(?:Entity|Table|Column)\b|\bmongoose\.model\b|\bprisma\.",
     "a database model"),
    (r"@Component\b|\bngOnInit\b|\bselector\s*:\s*['\"]|\buseState\b"
     r"|\bReact\.\w|\bexport default function (?:Page|Layout)\b"
     # The Angular presenter that reached the families queue on 2026-12-10 had no
     # @Component decorator — it was a plain class that formatted a strategy card —
     # so the class name is the only UI fact in the text.
     r"|\bclass\s+\w*Presenter\b", "a UI component"),
)
# A rule makes decisions on market data; a helper library does neither. Both lists are
# read as whole words on a camelCase/snake_case split, so `entryPrice` counts as
# `entry` and `following` never counts as `low`.
DECISION_WORDS = frozenset({
    "entry", "entries", "exit", "exits", "signal", "signals", "position", "positions",
    "order", "orders", "buy", "buys", "sell", "sells", "long", "short", "stop", "stops",
    "target", "targets", "fill", "fills", "trade", "trades"})
MARKET_WORDS = frozenset({
    "price", "prices", "close", "closes", "high", "highs", "low", "lows", "open",
    "opens", "ohlc", "candle", "candles", "bar", "bars", "volume", "atr", "kline",
    "klines", "returns"})


def rule_code_verdict(text: str, path: str) -> tuple[bool, str]:
    """(keep, why) for a non-Pine source file: does its CONTENT read like a rule?

    The path rule above is a cheap first cut, not a verdict: the GitHub sweep queues a
    file the moment its PATH looks like a strategy, so on 2026-12-10 it queued
    `TradeJS/apps/app/src/app/components/Strategies/StrategySnapshotCard.presenter.ts`
    (an Angular presenter), `LuxAlgo/PineTS/src/namespaces/strategy/methods/any.ts` (a
    one-line TypeScript helper) and `be-thomas/OpenPineScript/conformance/.../breakout.pine`
    (a test fixture). Each cost the families area a slot and a triage read.

    The verdict is deliberately a DENY on positive evidence of an artefact (a test
    framework, a schema, a UI component, a file of type declarations) plus a loose
    REQUIRE of trading vocabulary, rather than a strict shape match. A false refusal
    costs one file this sweep - the repo's listing is cached and its other files stay
    reachable - while a false acceptance costs a triage read of a file that could never
    have been a rule.
    """
    if not text or not text.strip():
        return False, "empty file"
    for pattern, why in ARTIFACT_PATTERNS:
        if re.search(pattern, text):
            return False, why
    # A file of type declarations carries no decision logic, however many trading nouns
    # its types name.
    decls = len(re.findall(r"^\s*(?:export\s+)?(?:interface|type)\s+[A-Za-z_]\w*\s*(?:=|\{)",
                           text, re.MULTILINE))
    code = len(re.findall(r"\b(?:def|function|fn)\s+[A-Za-z_]|\bclass\s+[A-Za-z_]|=>", text))
    if decls >= 3 and decls > code:
        return False, "type declarations without logic"
    words = set(re.findall(r"[a-z_]+", _as_words(text.lower())))
    if sum(1 for w in words if w in DECISION_WORDS) < 2:
        return False, "no trading-decision code"
    if not any(w in words for w in MARKET_WORDS):
        return False, "never reads a price"
    return True, ""


def _filter_fingerprint() -> str:
    """Identity of the pick rule, so a repo read under an older one is re-opened.

    Without this, the filter can only ever get *worse*: every repo it touched is
    marked read, so a fix to the filter never sees the repos it was wrong about.

    Every table `looks_like_strategy` consults has to be in this blob, and two were
    not: `DENY_WEB_SEGMENTS` and `PLUMB_STEM_WORDS` were added to the rule — the
    tightening that refuses `api/routers/strategies.py` and `backtest.py` — without
    moving the stamp, so the repos that tightening was written for stayed cached as
    read and were never re-listed. A fingerprint covering three of the five inputs is
    not a weaker guard; it is an absent one for exactly the change that mattered.
    """
    import hashlib
    blob = "|".join((STRATEGY_HINTS.pattern, STRATEGY_PREFER.pattern,
                     ", ".join(sorted(DENY_SEGMENTS)), ", ".join(sorted(DENY_STEMS)),
                     ", ".join(sorted(DENY_WEB_SEGMENTS)),
                     ", ".join(sorted(PLUMB_STEM_WORDS)),
                     ", ".join(sorted(CODE_EXT)),
                     # The CONTENT rule decides what a repo offers just as much as the
                     # path tables do; a fingerprint that omitted it would leave every
                     # repo read under the old rule cached as finished.
                     ", ".join(p for p, _ in ARTIFACT_PATTERNS),
                     ", ".join(sorted(DECISION_WORDS)), ", ".join(sorted(MARKET_WORDS))))
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


PAPER_TERMS = ("trading strategy", "intraday momentum", "order flow", "mean reversion")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"github_repos": [], "pine_seen": [], "youtube_seen": [], "papers_seen": [],
            "runs": {}, "unavailable": {}}


def _save(st: dict) -> None:
    config.write_json_atomic(STATE, st)


# ------------------------------------------------------------- sweep claim
def claim_path():
    """Where the claim file lives: beside the state it protects, resolved per call.

    Late-bound rather than computed at import for the same reason every other path in
    this package is: tests point `sources.STATE` at a scratch directory, and a claim
    frozen at import would be taken in the live data directory on every test run. An
    explicit `sources.CLAIM` (a Path) still wins, for a caller that wants to place it.
    """
    if CLAIM is not None:
        return CLAIM
    return STATE.parent / CLAIM_NAME


def _claim_age(path) -> float | None:
    """Seconds since the claim file was written, or None when it is unreadable."""
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def take_claim() -> dict:
    """Claim the right to sweep. Returns ``{"ok": True, "token": ...}`` or a refusal.

    Three outcomes, and the reason they are distinguished matters:

    * ``ok`` - no live claim; this sweep owns the walk.
    * ``busy`` - another process holds a claim younger than
      ``SWEEP_CLAIM_MAX_SECONDS``; the caller must not walk. Reporting this as
      "nothing found" would be the lie the old code told while it re-read files.
    * ``stale``-cleared - the previous claim is older than the ceiling, so its
      process died without releasing it. It is replaced, and the reason is kept so a
      later reader can see the sweep was abandoned rather than wonder.

    The claim is written with ``O_CREAT|O_EXCL``: the file's existence IS the lock, so
    two processes racing here cannot both succeed - one creates, the other's create
    fails and it re-reads to learn whether the winner is live. Atomic state writes
    prune nothing, so an abandoned claim does not leak a temp file either.
    """
    token = "%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])
    payload = json.dumps({"pid": os.getpid(), "token": token, "at": _now()}).encode()
    path = claim_path()
    for attempt in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            age = _claim_age(path)
            if age is not None and age < SWEEP_CLAIM_MAX_SECONDS:
                held = {}
                try:
                    held = json.loads(path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    pass
                return {"ok": False, "why": "busy", "pid": held.get("pid"),
                        "held_for": int(age),
                        "message": "another sweep is running (pid %s, %ds in)"
                                   % (held.get("pid"), int(age))}
            # An orphaned claim: the holder is gone (or wedged past the ceiling) and
            # cannot release it. Replace it on the second pass; if the unlink races
            # with a third process doing the same, the retry loop settles it.
            try:
                path.unlink()
            except OSError:
                pass
            continue
        except OSError as exc:
            return {"ok": False, "why": "unwritable",
                    "message": "the sweep claim could not be created: %s" % exc}
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        return {"ok": True, "token": token}
    return {"ok": False, "why": "busy",
            "message": "another sweep is running and the claim could not be replaced"}


def release_claim(token: str | None) -> None:
    """Drop the claim, but only if it is still ours.

    A claim replaced by a later sweep must not be deleted by the sweep it replaced:
    the token check makes release a no-op in that case, so a slow first sweep cannot
    delete the live process's claim on its way out.
    """
    if not token:
        return
    path = claim_path()
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return
    if (held or {}).get("token") != token:
        return
    try:
        path.unlink()
    except OSError:
        pass


def claim_state() -> dict:
    """What the claim file says right now, for status and for the tool's refusal text."""
    path = claim_path()
    if not path.exists():
        return {"held": False}
    age = _claim_age(path)
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        held = {}
    return {"held": bool(age is not None and age < SWEEP_CLAIM_MAX_SECONDS),
            "pid": (held or {}).get("pid"), "since": (held or {}).get("at"),
            "age_s": None if age is None else int(age)}


def _fetch(url: str, timeout: int = 30, accept: str = "application/json") -> bytes | None:
    headers = {"User-Agent": UA, "Accept": accept}
    token = os.environ.get("HERMES_GITHUB_TOKEN") or ""
    if token and "api.github.com" in url:
        headers["Authorization"] = "Bearer " + token
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as fh:
            return fh.read()
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError):
        return None
    except ValueError:
        # An unescaped space or control character in a repo path raises here, before
        # any network call. It is one unreadable file, not a dead source: returning
        # None lets the sweep skip it and keep walking (2026-12-06: one path with a
        # space, "strategies/MTF BB.pine", aborted the entire GitHub sweep).
        return None


def _log(entry: dict) -> None:
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


# ------------------------------------------------------------------ github
def github_repos(query: str, limit: int = 5) -> list[dict]:
    """Repos matching a query, most-starred first."""
    url = ("https://api.github.com/search/repositories?"
           + urllib.parse.urlencode({"q": query, "sort": "stars", "order": "desc",
                                     "per_page": max(1, min(limit, 20))}))
    raw = _fetch(url)
    if not raw:
        return []
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return []
    out = []
    for item in data.get("items") or []:
        out.append({"full_name": item.get("full_name"),
                    "stars": item.get("stargazers_count") or 0,
                    "branch": item.get("default_branch") or "main",
                    "description": (item.get("description") or "")[:200],
                    "url": item.get("html_url")})
    return out


def repo_tree(full_name: str, branch: str) -> list[str] | None:
    """Paths in a repo — ``None`` when the listing could not be read at all.

    ``[]`` used to mean both "this repo holds no rule file" and "GitHub refused
    this listing" (a 403 on the hourly budget, a 500, a network timeout). The
    cached listing treats ``[]`` as a finished repo, so one refused call retired
    that repository permanently: it is never listed again, and nothing anywhere
    records that it was never actually read. Two entries sit in today's state in
    exactly that shape (`ZorClawAI/ZorClawAI-Trading-Bot`, `streetyoga/atapi`),
    and there is no way to tell a repo with no strategy files from one the API
    refused. "Not read" and "nothing there" are different answers, and the sweep
    may only cache the second.
    """
    url = "https://api.github.com/repos/%s/git/trees/%s?recursive=1" % (full_name, branch)
    raw = _fetch(url)
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or "tree" not in data:
        # A refusal body (`{"message": "API rate limit exceeded..."}`) parses as
        # JSON and would otherwise read as an empty repo.
        return None
    return [n.get("path") for n in (data.get("tree") or [])
            if n.get("type") == "blob" and n.get("path", "").endswith(CODE_EXT)]


def raw_file(full_name: str, branch: str, path: str, limit: int = 400_000) -> str:
    # Repo tree paths arrive verbatim from GitHub and may contain spaces ("MTF BB.pine").
    # Percent-encode each segment so the request is legal and the file is actually read;
    # an unescaped space used to abort the whole sweep with an InvalidURL.
    quoted = urllib.parse.quote(path, safe="/")
    url = "https://raw.githubusercontent.com/%s/%s/%s" % (full_name, branch, quoted)
    raw = _fetch(url, accept="text/plain")
    if not raw:
        return ""
    return raw[:limit].decode("utf-8", "replace")


def github_candidates(per_repo: int = 2, max_repos: int = 4,
                      trees_left: int | None = None) -> list[dict]:
    """Strategy-looking files from the best repos for each query.

    Two defects decided what this could ever see, both measured on 2026-12-06:

    * A saved search answers in a fixed star order and only its first five repos were
      looked at, so the sixth was unreachable for ever - `repos_seen` froze at 16 while
      45 unread repos sat in the same result pages.
    * A repo was marked read the moment it offered its FIRST file. A collection of
      2,011 Pine scripts (theonetrade/pynecore-strategies) was therefore exhausted by
      its second file, and every later sweep skipped the largest pile of real Pine on
      GitHub.

    Files are now tracked individually. A repo is finished only when nothing eligible
    in it is unread, and the eligible file list is cached, so a repo with more to give
    is revisited for the price of a search it was already in.

    `trees_left` caps NEW repo listings per sweep: that call is metered at 60/hour
    unauthenticated, and a sweep that spent the hour's budget hunting leads would
    starve the rest of the session.
    """
    st = _state()
    # A repo read under an older pick rule has not really been read: the filter was
    # the thing that decided what it offered. When the rule changes, forget which
    # files were visited so the fixed rule actually sees them (2026-12-02).
    stamp = _filter_fingerprint()
    if st.get("filter") != stamp:
        st["github_files"] = []
        st["github_paths"] = {}
        st["filter"] = stamp
        _save(st)
    read_files = set(st.get("github_files") or [])
    trees = dict(st.get("github_paths") or {})     # repo -> eligible paths, cached
    budget = MAX_TREES if trees_left is None else int(trees_left)
    found, looked = [], []
    unreadable: list[str] = []   # repos whose listing GitHub refused this sweep
    refused: list[str] = []      # files its PATH offered but its CONTENT ruled out
    unseen_seen = 0          # repos we had not opened before
    # WHICH QUERIES GET A TURN. The loop below stops once it has `per_repo * max_repos`
    # candidates, and the real tick asks for only two (per_repo=1, max_repos=2). The phrase
    # queries come first and always satisfy that, so the topic queries were never reached -
    # measured 2026-12-09: three topic queries find aceri/tradingview_pinescript, and a live
    # sweep still returned six candidates from the older queries and none from aceri.
    # Rotating the order per sweep means every query eventually leads, at no extra cost.
    order = list(GITHUB_QUERIES)
    if order:
        turn = int(st.get("query_turn") or 0) % len(order)
        order = order[turn:] + order[:turn]
    for query in order:
        if len(found) >= per_repo * max_repos:
            break
        for repo in github_repos(query, limit=SEARCH_DEPTH):
            if len(found) >= per_repo * max_repos:
                break
            full = repo["full_name"]
            if full not in trees:
                if budget <= 0:
                    continue         # no listing left this sweep; try the next query
                budget -= 1
                listed = repo_tree(full, repo["branch"])
                if listed is None:
                    # GitHub refused the listing (rate limit, 5xx, timeout). Caching
                    # `[]` here would retire a repository nobody has read, which is
                    # how two repos in today's state became permanently empty. Left
                    # uncached, so the next sweep asks again.
                    unreadable.append(full)
                    continue
                trees[full] = [p for p in listed if looks_like_strategy(p)]
            # The listing outlives the rule that built it. `_filter_fingerprint`
            # forgets which FILES were read when the pick rule changes, but the
            # cached paths themselves were never re-filtered, so a path the current
            # rule refuses is still served from cache: today's 07:04 sweep queued
            # `trend4h/backtest.py`, a backtest engine, from a listing that had it
            # cached, and `looks_like_strategy` says False for that exact path.
            # Re-applying the rule costs one regex per cached path and makes the
            # state self-healing, so a filter fix reaches repos already recorded.
            eligible = [p for p in trees[full] if looks_like_strategy(p)]
            trees[full] = eligible       # written back by this function's own save
            unread = [p for p in eligible if "%s::%s" % (full, p) not in read_files]
            if not unread:
                continue             # this repo has nothing left to offer
            if full not in looked:
                unseen_seen += 1
                looked.append(full)
            # A named strategy beats an indicator beats plumbing: with 60 eligible
            # files the first two in tree order were release scripts.
            unread.sort(key=lambda p: (not STRATEGY_PREFER.search(_as_words(p)), p))
            picks = unread[:per_repo]
            for path in picks:
                read_files.add("%s::%s" % (full, path))   # read or not, never retried
                source = raw_file(full, repo["branch"], path)
                if not source:
                    continue
                # A .txt has to prove it is Pine before it is worth a read attempt or a
                # queue slot. A .pine is Pine by definition and is not re-read to prove it.
                if path.lower().endswith(SNIFF_EXT) and not looks_like_pine(source):
                    continue
                # Anything that is not Pine is judged on its CONTENT as well as its path.
                # The queue used to take the path's word for it, which is how a TypeScript
                # conformance test and a UI presenter became families work orders; the
                # refusal is logged with its reason so a wrong filter stays visible.
                if not path.lower().endswith(".pine"):
                    keep, why = rule_code_verdict(source, path)
                    if not keep:
                        refused.append("%s/%s - %s" % (full, path, why))
                        _log({"at": _now(), "what": "%s/%s" % (full, path),
                              "accepted": False, "why": "not a rule: " + why})
                        continue
                found.append({"repo": full, "stars": repo["stars"],
                              "path": path, "source": source,
                              "url": "%s/blob/%s/%s" % (repo["url"], repo["branch"], path),
                              # a Pine .txt is Pine: it goes down the same
                              # compile-before-queue path as a .pine file
                              "kind": ("pine" if path.endswith(".pine")
                                       or (path.lower().endswith(SNIFF_EXT)
                                           and looks_like_pine(source))
                                       else "code")})
            if picks:
                # Continue to the next repo rather than leaving the query. `break` here
                # made `max_repos` meaningless: each query contributed exactly one repo,
                # so a collection ranked 8th in its search was never the FIRST repo of any
                # query and could not be reached at all - measured 2026-12-09, aceri/
                # tradingview_pinescript at rank 8 and 13 of two topic queries, never read.
                # The candidate cap at the top of the loops still bounds the work.
                continue
        time.sleep(1.0)          # unauthenticated search: stay under 10/min
    # Repos with nothing left unread are finished; the rest stay reachable through the
    # cached listing. `repos_read` counts repositories opened for the first time - the
    # status line that once read 0 after eleven repos (the old count subtracted the set
    # it had just added each entry to).
    done = [r for r, ps in trees.items()
            if ps and all("%s::%s" % (r, p) in read_files for p in ps)]
    st["github_repos"] = sorted(done)[-400:]
    st["github_files"] = sorted(read_files)[-4000:]
    st["github_paths"] = {r: ps for r, ps in sorted(trees.items())[-120:]}
    # Repos GitHub would not list this sweep. Recorded rather than swallowed: they
    # are the one thing a "sweep found nothing" answer can be confusing, and without
    # this the state cannot say whether a repository is empty or was never reached.
    st["github_unreadable"] = sorted(set(unreadable))[:40]
    # Files that looked like a rule by their path and were refused by their content. Kept
    # beside the unreadable list so a filter that is too strict is visible from status()
    # instead of looking like a repository with nothing in it.
    st["github_refused"] = refused[-40:]
    st["repos_read"] = int(st.get("repos_read") or 0) + len(looked)
    # Advance the query rotation, so the next sweep leads with the next query and every
    # query eventually gets a turn ahead of the budget cutoff.
    st["query_turn"] = int(st.get("query_turn") or 0) + 1
    # "no new repos" and "searched and found nothing" are different answers, and the
    # old sweep printed the second for the first. Record which one happened so the
    # digest can say the searches are exhausted instead of implying the world is.
    if unseen_seen == 0:
        st["github_exhausted"] = _now()
    else:
        st.pop("github_exhausted", None)
    _save(st)
    return found


# ------------------------------------------------- tradingview public library
TV_INDEX = "https://www.tradingview.com/scripts/"
TV_CATEGORIES = ("trendanalysis", "oscillators", "momentum", "volatility",
                 "movingaverages", "statistics", "cycles")
_SCRIPT_LINK = re.compile(r'href="(https://www\.tradingview\.com/script/[^"#?]+)"')
_H1 = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
_TAG = re.compile(r"<[^>]+>")


def tradingview_library(pages: int = 2, categories: int = 2) -> list[dict]:
    """Published strategies/indicators listed on tradingview.com/scripts/.

    Anonymous and unauthenticated (verified: HTTP 200). The listing gives titles and
    links; the *source code* is not served without the desktop app's session, so what
    is captured here is a named, ranked candidate that `pine_ingest` can accept the
    moment its source is available (a pasted script, the app's editor, a repo copy).
    Recording the title is still worth it: it tells the lab what the community is
    actually trading, which is a lead the doctrine explicitly wants.
    """
    found: list[dict] = []
    urls = [TV_INDEX] + ["%s%s/" % (TV_INDEX, c) for c in TV_CATEGORIES[:categories]]
    for url in urls[:max(1, pages)]:
        html = _fetch(url, timeout=35, accept="text/html") or b""
        if not html:
            continue
        text = html.decode("utf-8", "replace")
        seen_here = set()
        for link in _SCRIPT_LINK.findall(text):
            if link in seen_here:
                continue
            seen_here.add(link)
            slug = link.rstrip("/").rsplit("/", 1)[-1]
            title = _TAG.sub("", slug.split("-", 1)[-1]).replace("-", " ").strip()
            found.append({"title": title[:90], "url": link, "kind": "tradingview-script"})
        time.sleep(1.0)
    return found


# ---------------------------------------------------------- tradingview pine
def tradingview_candidates(query: str = "strategy") -> dict:
    """Published Pine from the TradingView library, via the local bridge.

    Returns ``{"ok": bool, "items": [...], "why": str}``: a closed desktop app is
    reported as unavailable, never as "nothing found", because the two mean opposite
    things to whoever reads the digest.
    """
    try:
        from . import validate as validate_mod
        bridge = validate_mod.Bridge()
    except Exception as exc:
        return {"ok": False, "items": [], "why": "bridge import failed: %s" % exc}
    try:
        bridge.initialize()
        res = bridge.call("indicator_search", {"query": query})
    except Exception as exc:
        return {"ok": False, "items": [],
                "why": "TradingView is not answering (open the desktop app): %s" % str(exc)[:120]}
    finally:
        try:
            bridge.close()
        except Exception:
            pass
    text = str(res)
    if "CDP connection failed" in text:
        return {"ok": False, "items": [],
                "why": "TradingView desktop is closed, so the script library is unreachable"}
    items = []
    for m in re.finditer(r'"(\w[\w\s\.\-]{3,40})"', text):
        name = m.group(1).strip()
        if name and len(name) < 41 and name.lower() not in ("success", "result", "content"):
            items.append(name)
    return {"ok": True, "items": list(dict.fromkeys(items))[:20],
            "why": "" if items else "the library answered but listed nothing"}


# ------------------------------------------------------------------ arxiv
def papers(query: str = "trading strategy", limit: int = 3) -> dict:
    """arXiv abstracts. Offered as context, never as a rule with a code path."""
    url = ("http://export.arxiv.org/api/query?"
           + urllib.parse.urlencode({"search_query": "all:%s" % query, "max_results": limit}))
    raw = _fetch(url, timeout=45, accept="application/atom+xml")
    if not raw:
        return {"ok": False, "items": [], "why": "arxiv refused the request (403/network)"}
    text = raw.decode("utf-8", "replace")
    titles = re.findall(r"<title>(.*?)</title>", text, re.S)[1:]
    return {"ok": True, "items": [t.strip()[:160] for t in titles][:limit], "why": ""}


# ------------------------------------------------------------------ digest
def digest(max_new: int = 6, hours: float | None = None) -> dict:
    """One pass over every source; queue what is new. Cheap enough for the tick.

    A candidate becomes a backlog row (never a measurement). Pine sources are pushed
    through ``pine_ingest`` first, so only scripts that actually compile are queued —
    an uncompilable script is a search result, not a strategy.
    """
    out = {"queued": [], "skipped": [], "unavailable": {}}
    st = _state()
    # GitHub's unauthenticated search allows 10 requests/minute and the tick fires
    # every 2 minutes; without this the sweep would starve itself on HTTP 403.
    interval = 6.0 if hours is None else hours
    last = st.get("last_digest")
    if interval and last:
        try:
            age = (datetime.now(timezone.utc)
                   - datetime.fromisoformat(last)).total_seconds() / 3600.0
        except ValueError:
            age = interval + 1
        if age < interval:
            return {"queued": [], "skipped": [], "unavailable": {},
                    "throttled": "%.1fh since the last sweep" % age}
    # ONE SWEEP AT A TIME. Taken after the throttle (a caller that is not due must not
    # hold the lock either) and released in the finally that wraps the whole walk, so
    # a source that raises still frees it. `busy` is a result, not a failure: the caller
    # is told which process is sweeping and how long it has held the claim, so it can
    # report "someone else is sweeping" instead of "nothing was found".
    claim = take_claim()
    if not claim.get("ok"):
        if claim.get("why") == "busy":
            # Phrased so the "could not read <source>: <why>" line every caller already
            # prints says something true. It is not "nothing found" - the sources were
            # not read at all, on purpose, because another process was reading them.
            why = ("another sweep was already walking them (pid %s, %ds in) - this "
                   "pass stood down rather than read every file twice"
                   % (claim.get("pid"), claim.get("held_for") or 0))
            return {"queued": [], "skipped": [], "unavailable": {"sources": why},
                    "busy": why, "claim": claim_state()}
        # An unwritable claim path is not a reason to stop finding strategies: the
        # lock protects against duplicates, and losing that protection is better than
        # losing the sweep. Say so, and walk anyway.
        out["unavailable"]["claim"] = claim.get("message") or "the sweep claim failed"
    token = claim.get("token")
    try:
        return _digest_walk(out, max_new, st)
    finally:
        release_claim(token)


def _digest_walk(out: dict, max_new: int, st: dict) -> dict:
    """The walk itself, run under the claim. Split out so the claim is always freed."""
    new_pine: list[str] = []
    # How many candidates this pass looked at, whatever the outcome. Written to state so a
    # sweep that ran and queued nothing can say so instead of printing nothing.
    out["considered"] = 0
    # One dead source must not cost the whole sweep. github_candidates used to be called
    # eagerly inside this loop's tuple, so one unreadable file killed the TradingView and
    # arXiv branches as well (2026-12-06: "MTF BB.pine" aborted the whole run).
    try:
        gh_cands = github_candidates(per_repo=1, max_repos=6, trees_left=8)
    except Exception as exc:
        gh_cands = []
        out["unavailable"]["github"] = "the GitHub sweep raised: %s" % str(exc)[:120]
    if _state().get("github_exhausted"):
        # Not the same as "the world has no strategies": these five searches have now
        # been read to their last page. Saying so is what tells the next reader to add
        # a query instead of concluding discovery is finished.
        out["unavailable"]["github"] = ("every repository the saved searches return "
                                        "has now been read")
    for name, entry in (("github", gh_cands),
                        ("tradingview", None), ("arxiv", None)):
        if name == "github":
            for cand in entry or []:
                if len(out["queued"]) >= max_new:
                    break
                out["considered"] += 1
                _queue(out, cand)
        elif name == "tradingview":
            # Public listing first: it needs no app, no token and no login.
            listing = tradingview_library(pages=1, categories=1)
            fresh = [x for x in listing if x["url"] not in set(st.get("pine_seen") or [])]
            out["considered"] += len(fresh)
            for item in fresh[:2]:
                if len(out["queued"]) >= max_new:
                    break
                _queue(out, {"repo": "tradingview", "path": item["title"],
                             "source": "", "url": item["url"], "kind": "script-name",
                             "description": "listed on tradingview.com/scripts"})
            if fresh:
                new_pine = [x["url"] for x in fresh]
                # Deliberately NOT saved here. This branch used to call `_save(st)`,
                # and `st` is the copy read at sweep start — before github_candidates()
                # recorded the repos it opened. Writing it back erased that record, so
                # every sweep re-read the same two files (identical entries in
                # source_finds.jsonl at 01:31, 07:08, 13:11, 19:12, 01:13, 07:16) and
                # `status()` reported 0 repos after sweeps that read three. The single
                # save at the end of digest() folds this in from a fresh read.
            if not listing:
                res = tradingview_candidates("strategy")
                if not res["ok"]:
                    out["unavailable"]["tradingview"] = res["why"]
        else:
            res = papers()
            if not res["ok"]:
                out["unavailable"]["arxiv"] = res["why"]
            else:
                # Dedupe and cap, the same treatment `pine_seen` already got. Without
                # it every sweep appended the same fetch result again: the live state held
                # the same three paper titles about twenty-seven times each.
                st["papers_seen"] = list(dict.fromkeys(
                    (st.get("papers_seen") or []) + list(res["items"])))[-400:]
    leads = youtube.digest(per_channel=1)
    out["queued"].extend({"name": l["name"], "source": l["source"]} for l in leads)
    # github_candidates() saved its own progress while we held an older copy of the
    # file. Re-read before writing, or the repo list it just recorded is clobbered
    # back to empty - which is exactly how status reported 0 repos after a sweep
    # that had read three.
    fresh = _state()
    fresh["last_digest"] = _now()
    fresh["runs"] = {**(fresh.get("runs") or {}),
                     "digests": int((fresh.get("runs") or {}).get("digests", 0)) + 1}
    fresh["unavailable"] = out["unavailable"]
    # What the pass actually looked at, so the tick can say "ran, nothing new" rather than
    # printing nothing. `_digest_walk` fills `considered`; it is absent on the early
    # returns, which is why this is a get().
    fresh["last_counts"] = {"considered": int(out.get("considered") or 0),
                            "queued": len(out.get("queued") or []),
                            "skipped": len(out.get("skipped") or []),
                            "when": _now()}
    # The caller needs what was examined to say "ran, nothing new" - storing it only in
    # state made the tick read an empty dict and report 0 candidates either way.
    out["counts"] = {"considered": int(out.get("considered") or 0),
                     "skipped": len(out.get("skipped") or [])}
    fresh["papers_seen"] = list(dict.fromkeys(
        st.get("papers_seen") or fresh.get("papers_seen") or []))[-400:]
    if new_pine:
        fresh["pine_seen"] = list(dict.fromkeys((fresh.get("pine_seen") or []) + new_pine))[-400:]
    _save(fresh)
    return out


def _name_for(label: str) -> str:
    """The backlog key for a found file: short enough to read, unique enough to keep.

    The name must identify the FILE, not the first 48 characters of its path. Three
    rules from one repo (grid.py, indicators.py, liquidation.py) all truncated to the
    same key, and add_idea replaces by name - so each new lead silently deleted the
    one before it and a sweep that queued three reported queued one (2026-12-06).
    A label longer than the cap keeps its first 40 characters and takes a hash of the
    whole label, so two files that agree for 40 characters stay two rows.
    """
    base = "src_%s" % re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    if len(base) <= 48:
        return base[:48]
    return "%s_%s" % (base[:40], hashlib.sha1(label.encode("utf-8")).hexdigest()[:8])


def _queue(out: dict, cand: dict) -> None:
    """Turn one found file into a backlog row, or say why it was skipped."""
    label = "%s/%s" % (cand.get("repo"), cand.get("path"))
    src = cand.get("source") or ""
    if cand.get("kind") == "pine" and src:
        ing = pine_ingest.ingest(src, label=label, url=cand.get("url") or "")
        if not ing.get("accepted"):
            out["skipped"].append({"what": label, "why": ing.get("reason", "refused")})
            _log({"at": _now(), "what": label, "accepted": False, "why": ing.get("reason")})
            return
    # ONE SCRIPT IS ONE WORK ORDER. The name above is minted from a label, so the
    # same script reached the queue twice on 2026-12-08 under two names: a host
    # running the pre-06fa0e3 naming rule wrote
    # `src_tradingview_nambou_fibonacci_odds_does_price_res` at 13:05:38 while the
    # tick, on the current rule, wrote `..._do_2897c4eb` three seconds later. Both
    # were 'queued', so the families area was billed twice for one script and the
    # monitor reported ideas=4 where three scripts had been found. Keying the lead on
    # the script it points at, rather than on the name the sweep happened to mint,
    # makes the second sighting a sighting under whatever the naming rule is that day.
    url = (cand.get("url") or "").strip()
    if url:
        prior = next((r for r in research.backlog()
                      if (r.get("source") or "").strip() == url), None)
        if prior is not None:
            # add_idea is the one place that knows how to record a sighting: it keeps
            # a finished row's status (keep-the-failures) and counts the extra sighting.
            entry = research.add_idea(name=prior["name"], why=prior.get("why") or label,
                                      source=url, kind="plugin", area="families")
            out.setdefault("seen_again", []).append({"name": entry["name"],
                                                     "status": entry.get("status")})
            _log({"at": _now(), "what": label, "accepted": True, "idea": entry["name"],
                  "status": entry.get("status") or "queued",
                  "why": "this script is already a work order"})
            return
    name = _name_for(label)
    entry = research.add_idea(
        name=name,
        why="found in %s%s" % (label, (" — " + cand["description"]) if cand.get("description") else ""),
        source=cand.get("url") or label, kind="plugin", area="families")
    # A file seen again is not a new work order. `add_idea` now returns the existing
    # row for a lead that has already been finished, and counting it as queued made a
    # sweep with nothing to do report "found N new idea(s)" every time it re-read the
    # same repo - the same defect one level up from the backlog write.
    if (entry.get("status") or "queued") == "queued":
        out["queued"].append({"name": entry["name"], "source": entry["source"]})
    else:
        out.setdefault("seen_again", []).append({"name": entry["name"],
                                                 "status": entry.get("status")})
    _log({"at": _now(), "what": label, "accepted": True, "idea": entry["name"],
          "status": entry.get("status") or "queued"})


def due(interval_h: float = 2.0) -> bool:
    """Will a sweep actually run if the tick gives it the budget?

    The tick needs to know this BEFORE it decides how much to keep back. Without it the
    reserve was held on every fire while the sweep ran on one in thirty - measured
    2026-12-09: 124s of a 210s tick left unused.

    An unreadable or missing timestamp counts as due: refusing to spend on discovery because
    the state file is corrupt is a worse failure than a wasted reserve.
    """
    try:
        st = _state()
        last = st.get("last_digest")
        if not last:
            return True
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(last)).total_seconds() / 3600.0
        return age >= float(interval_h)
    except Exception:
        return True


def status() -> dict:
    st = _state()
    queued = [r for r in research.backlog()
              if r.get("status") == "queued" and r.get("name", "").startswith("src_")]
    return {"repos_seen": max(len(st.get("github_repos") or []), int(st.get("repos_read") or 0)),
            "pine_seen": len(st.get("pine_seen") or []),
            "papers_seen": len(st.get("papers_seen") or []),
            "queued_from_sources": len(queued),
            # Whether a sweep is running right now. Without this, "nothing found" and
            # "someone else is sweeping" look identical from outside.
            "sweep": claim_state(),
            "github_exhausted": st.get("github_exhausted") or "",
            "github_unreadable": st.get("github_unreadable") or [],
            "github_refused": st.get("github_refused") or [],
            "last_digest": st.get("last_digest") or "never",
            "unavailable": st.get("unavailable") or {}}
