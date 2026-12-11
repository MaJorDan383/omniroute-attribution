"""Trading-channel subtitles as *leads*, never as evidence.

The Hermes ``youtube-content`` skill ships the transcript fetcher, so this module
points at that script instead of re-implementing YouTube parsing. A transcript is
cheap (no model tokens) and occasionally names a setup the lab has not tried; it is
never a measurement. Every claim it produces lands in the backlog as a registry row
carrying the video URL, and only a run can promote it.

Channels are addressed by **channel id**, not handle: a rename on YouTube cannot
silently change who is being read.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from glob import glob
from pathlib import Path

from . import config, research, settings as _settings

HERMES_HOME = config.LAB.parent.parent
HELPER = HERMES_HOME / "skills" / "media" / "youtube-content" / "scripts" / "fetch_transcript.py"
STATE = config.DATA / "youtube_state.json"
RUNTIME = config.DATA / "youtube_runtime.json"

CHANNELS = [
    {"name": "luxalgo", "label": "LuxAlgo", "channel": "UC-luaBAGSqZ---25Wifnnhg"},
    {"name": "secret_mindset", "label": "The Secret Mindset", "channel": "UC9yk_6ks1g1ipJJsxtLKLcA"},
    {"name": "pinetrades", "label": "PineTrades", "channel": "UCpwDBjHySPPXMoI86xFrHFg"},
]

# terms that make a sentence worth a look for an intraday venue; kept deliberately
# narrow — a broad vocabulary turns every video into ten useless rows
SETUP_TERMS = (
    "vwap", "liquidity", "order block", "fair value gap", "fvg", "imbalance",
    "session", "killzone", "london", "new york", "asian", "sweep", "stop hunt",
    "support", "resistance", "breakout", "retest", "ema", "rsi", "atr",
    "volume profile", "divergence", "range", "mean reversion", "scalp",
    "macd", "bollinger", "ichimoku", "pivot", "momentum", "trendline", "gap",
    "stochastic", "supertrend", "keltner", "donchian", "channel", "heikin",
    "candle", "wick", "order flow", "open interest", "liquidation", "delta",
    "limit order", "maker", "spread", "slippage", "trailing", "risk reward",
)
MIN_TRANSCRIPT_CHARS = 1500
FRAGMENT_STARTS = ("and ", "so ", "but ", "or ", "because ", "that ", "which ", "then ",
                   "okay", "right", "yeah", "now ")
ACTION_TERMS = ("enter", "entry", "buy", "sell", "short", "long", "exit", "stop",
                "target", "take profit", "when", "only if", "wait for", "confirm")


def _state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"seen": [], "rotation": 0, "last_run": ""}


def _save(data: dict) -> None:
    config.write_json_atomic(STATE, data)


def _python() -> str | None:
    """An interpreter that can import youtube_transcript_api, cached.

    The cron tick runs on the pineforge venv, which does not carry the extra; Hermes'
    own install venvs do. Probing once and remembering the winner keeps the digest
    cheap instead of importing its way through four interpreters every tick.
    """
    if RUNTIME.exists():
        try:
            cached = json.loads(RUNTIME.read_text(encoding="utf-8")).get("python")
        except json.JSONDecodeError:
            cached = None
        if cached and Path(cached).exists():
            return cached
    candidates = [sys.executable]
    candidates += sorted(glob(str(HERMES_HOME / "installs" / "*" / "environments" / "*" /
                                "venv" / "Scripts" / "python.exe")), reverse=True)
    candidates.append(str(HERMES_HOME / "hermes-agent" / ".venv" / "Scripts" / "python.exe"))
    for cand in candidates:
        if not cand or not Path(cand).exists():
            continue
        try:
            got = subprocess.run([cand, "-c", "import youtube_transcript_api"],
                                 capture_output=True, timeout=60)
        except Exception:
            continue
        if got.returncode == 0:
            config.write_json_atomic(RUNTIME, {"python": cand})
            return cand
    return None


def latest(channel: str, limit: int = 5) -> list[dict]:
    """Newest uploads from the public RSS feed (no API key, no quota)."""
    url = "https://www.youtube.com/feeds/videos.xml?channel_id=" + channel
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "replace")
    # stdlib ElementTree expands entities and fetches external ones by default. This
    # feed is a fixed YouTube endpoint that never emits a DTD, so anything carrying
    # one is either a MITM or a poisoned cache: refuse it rather than parse it.
    if "<!DOCTYPE" in raw or "<!ENTITY" in raw:
        raise ValueError("youtube feed carried a DTD; refusing to parse")
    ns = {"a": "http://www.w3.org/2005/Atom",
          "yt": "http://www.youtube.com/xml/schemas/2015"}
    rows = []
    for entry in ET.fromstring(raw).findall("a:entry", ns)[:limit]:
        vid = entry.find("yt:videoId", ns)
        title = entry.find("a:title", ns)
        published = entry.find("a:published", ns)
        if vid is None:
            continue
        rows.append({"video": vid.text, "title": (title.text if title is not None else ""),
                     "published": (published.text if published is not None else "")})
    return rows


def transcript(video: str, py: str, timeout: int = 240) -> str:
    got = subprocess.run([py, str(HELPER), video, "--text-only"],
                         capture_output=True, text=True, timeout=timeout)
    text = (got.stdout or "").strip()
    if got.returncode != 0 or text.startswith("{"):
        return ""
    return text


def claims(text: str, limit: int = 2) -> list[str]:
    """Sentences that name both a setup and a decision. Cheap, no model call."""
    flat = " ".join(text.split())
    sentences = re.split(r"(?<=[.!?])\s+", flat)
    scored = []
    for sent in sentences:
        sent = sent.lstrip("> ").strip()
        low = sent.lower()
        # transcripts have no speaker turns, so a sentence opening on a conjunction
        # is a fragment of the previous one and carries no complete condition
        if low.startswith(FRAGMENT_STARTS):
            continue
        setups = sum(1 for t in SETUP_TERMS if t in low)
        if setups < 2 or not any(a in low for a in ACTION_TERMS):
            continue
        if not 70 <= len(sent) <= 260:
            continue
        scored.append((setups, sent))
    scored.sort(key=lambda r: -r[0])
    out, seen = [], set()
    for _, sent in scored:
        key = sent.lower()[:70]
        if key in seen:
            continue
        seen.add(key)
        out.append(sent)
        if len(out) >= limit:
            break
    return out


def _slug(text: str, width: int = 5) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())[:width]
    return "_".join(words) or "clip"


def digest(per_channel: int = 1, hours: float | None = None) -> list[dict]:
    """Read one new clip per channel and queue its testable sentences.

    Called from the 2-minute tick, so it self-throttles: ``youtube_interval_h``
    (default 6 h) between digests, one clip per channel, and a clip is never read
    twice. No key, no model.
    """
    try:
        cfg = _settings.get()
    except Exception:
        cfg = {}
    interval = hours if hours is not None else float(cfg.get("youtube_interval_h") or 0)
    state = _state()
    last = state.get("last_run") or ""
    if interval and last:
        try:
            age = (datetime.now(timezone.utc) -
                   datetime.fromisoformat(last)).total_seconds() / 3600.0
        except ValueError:
            age = interval + 1
        if age < interval:
            return []
    cap = int(cfg.get("youtube_max_queued") or 8)
    queued = len([r for r in research.backlog()
                  if r.get("name", "").startswith("yt_") and r.get("status") == "queued"])
    if cap and queued >= cap:
        return []  # the lead queue is full; measure some before reading more
    py = _python()
    if not py:
        return []

    added = []
    seen = set(state.get("seen") or [])  # json gives a list back, we keep it a set
    for ch in CHANNELS:
        try:
            rows = latest(ch["channel"], limit=5)
        except Exception:
            continue
        fresh = [r for r in rows if r["video"] not in seen][:per_channel]
        for row in fresh:
            try:
                text = transcript(row["video"], py)
            except Exception:
                text = ""
            seen.add(row["video"])
            if len(text) < MIN_TRANSCRIPT_CHARS:
                continue  # a short or a promo, not a rule with a condition in it
            url = "https://www.youtube.com/watch?v=" + row["video"]
            for i, sent in enumerate(claims(text, limit=2), 1):
                entry = research.add_idea(
                    name="yt_%s_%s_%d" % (ch["name"], _slug(row["title"]), i),
                    why="[%s] %s" % (ch["label"], sent),
                    source=url, kind="plugin", area="families")
                added.append(entry)
    state.update({"seen": list(seen)[-400:], "last_run": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "rotation": (int(state.get("rotation") or 0) + 1)})
    _save(state)
    return added


def due(interval_h: float = 6.0) -> bool:
    """Will the subtitle pass actually run if the tick keeps budget for it?

    Same reason as sources.due(): the tick was reserving for a pass that runs once every
    six hours, on fires two minutes apart. Unknown state counts as due.
    """
    try:
        last = _state().get("last_run")
        if not last:
            return True
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(last)).total_seconds() / 3600.0
        return age >= float(interval_h)
    except Exception:
        return True


def status() -> dict:
    state = _state()
    return {"channels": [c["label"] for c in CHANNELS], "read": len(state.get("seen") or []),
            "last_run": state.get("last_run") or "never",
            "helper": HELPER.exists(), "interval_h": 6}
