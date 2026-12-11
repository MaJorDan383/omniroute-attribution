"""Record where a rule came from, at the moment the rule is created.

`sources_report.ORIGINS` was a hand-maintained dict with 25 entries while the plugin
defined 36 rules, so eleven - including the top earner, ema_channel at 37%/yr - reported
"untagged" and the sources report credited nobody for the best result. A human
remembering to edit a table cannot keep up with a loop that adds rules on its own.

The store is data/rule_origins.json. First write wins: a rule's origin does not change
because someone measured it again, and letting a later call overwrite would let an
importer erase the real lead. Unknown kinds are refused rather than stored, so a typo
cannot silently create a category nothing reports.

Nothing here guesses. A rule with no record still reports "untagged"; the fix is to make
recording normal, not to invent attributions.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import config

STORE = config.DATA / "rule_origins.json"

# The useful question is whether an outside lead paid, so the buckets are the kinds of
# lead plus "built here".
KINDS = ("github", "tradingview", "video", "paper", "quantpedia", "in-house")


def _load() -> dict:
    if STORE.exists():
        try:
            return json.loads(STORE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def record(rule: str, kind: str, lead: str = "", url: str = "") -> dict:
    """Record where a rule came from, once."""
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise ValueError("unknown origin kind %r; expected one of %s"
                         % (kind, ", ".join(KINDS)))
    state = _load()
    if rule in state:
        return state[rule]
    state[rule] = {"kind": kind, "lead": lead[:160], "url": url[:300],
                   "recorded": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    config.write_json_atomic(STORE, state)
    return state[rule]


def get(rule: str) -> dict | None:
    return _load().get(rule)


def kind_of(rule: str, fallback: str = "untagged") -> str:
    rec = get(rule)
    return (rec or {}).get("kind") or fallback


def all_origins() -> dict:
    return _load()


def missing(rules) -> list[str]:
    """Rules with no recorded origin - the honest gap, not a guess."""
    state = _load()
    return [r for r in rules if r not in state]


def infer_kind(url: str) -> str:
    """Map a lead's URL to an origin kind. Returns "" when it is not recognisable."""
    u = (url or "").lower()
    if "github.com" in u:
        return "github"
    if "tradingview.com" in u:
        return "tradingview"
    if "youtube.com" in u or "youtu.be" in u:
        return "video"
    if "arxiv.org" in u or "ssrn.com" in u or ".pdf" in u:
        return "paper"
    if "quantpedia.com" in u:
        return "quantpedia"
    return ""
