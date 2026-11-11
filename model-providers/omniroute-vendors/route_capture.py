"""OmniRoute response-header capture for the vendor profiles.

OmniRoute answers every request with the route it actually took:

    x-omniroute-model:    openrouter/free
    x-omniroute-provider: openrouter

The OpenAI SDK's parsed response drops HTTP headers, so Hermes never sees them —
and the body's ``model`` field is the *upstream provider's own* id
(``baidu/ernie-5.5-flash-preview:free``), which is not a catalog id and cannot be
mapped back to a vendor reliably: measured over 8 live combo calls, 0 served ids
existed in OmniRoute's catalog, and 149 catalog suffixes map to more than one
vendor. The header is the only trustworthy source.

So this module installs an ``httpx`` response hook — the same seam Hermes itself
uses for LiteLLM routes in ``agent/served_model.py`` — on the client built for
OmniRoute. The hook records the route on a thread-local; the caller reads it
immediately after the request returns, so concurrent sessions cannot
cross-contaminate.
"""

from __future__ import annotations

import threading
from typing import Any

HEADER_MODEL = "x-omniroute-model"
HEADER_PROVIDER = "x-omniroute-provider"
HEADER_DECISION = "x-omniroute-decision"

_HOOK_MARK = "_hermes_omniroute_route_hook"

_LOCAL = threading.local()

# ── Turn-scoped footer memo (process-wide) ─────────────────────────────────
#
# Lives here, not in a plugin module, because this module is loaded under a stable
# sys.modules name and therefore survives a plugin reload with ONE instance: a
# reloaded plugin module would otherwise store into a fresh dict while a previously
# registered callback read the old one, silently dropping footers.
_MEMO: dict = {}
_MEMO_LOCK = threading.Lock()
_MEMO_MAX = 256


def remember_turn(key: tuple, footer: str) -> None:
    """Record the footer owed to one turn (bounded, FIFO eviction)."""
    if not key or not footer:
        return
    with _MEMO_LOCK:
        if len(_MEMO) >= _MEMO_MAX:
            for stale in list(_MEMO)[: _MEMO_MAX // 4]:
                _MEMO.pop(stale, None)
        _MEMO[key] = footer


def claim_turn(key: tuple) -> str | None:
    """Take (and remove) the footer owed to one turn."""
    with _MEMO_LOCK:
        return _MEMO.pop(key, None)


def peek_turn(key: tuple) -> str | None:
    with _MEMO_LOCK:
        return _MEMO.get(key)


def last_route() -> dict | None:
    """The route captured for the most recent successful request on this thread."""
    return getattr(_LOCAL, "route", None)


def clear_route() -> None:
    """Forget this thread's last route (called before each request)."""
    _LOCAL.route = None


def _looks_like_omniroute(base_url: str) -> bool:
    url = str(base_url or "").lower()
    return "20128" in url or "omniroute" in url


def _on_response(response: Any) -> None:
    """httpx response hook: record OmniRoute's route headers on this thread."""
    try:
        headers = getattr(response, "headers", None)
        if headers is None:
            return
        model = headers.get(HEADER_MODEL) or ""
        provider = headers.get(HEADER_PROVIDER) or ""
        if not model and not provider:
            return
        if not (200 <= int(getattr(response, "status_code", 0) or 0) < 300):
            return
        _LOCAL.route = {
            "model": str(model).strip(),
            "provider": str(provider).strip(),
            "decision": str(headers.get(HEADER_DECISION) or "").strip(),
        }
    except Exception:
        pass


setattr(_on_response, _HOOK_MARK, True)


def build_http_client(base_url: str, *, verify: Any = True) -> Any:
    """An httpx client matching Hermes' streaming needs, plus the route hook.

    ``read=None`` mirrors ``agent.process_bootstrap.build_keepalive_http_client``:
    an SSE stream can stay quiet far longer than any fixed read timeout, so a
    finite read timeout would abort long combo turns.
    """
    import httpx

    return httpx.Client(
        timeout=httpx.Timeout(connect=15.0, read=None, write=15.0, pool=10.0),
        limits=httpx.Limits(max_keepalive_connections=20, max_connections=100, keepalive_expiry=20.0),
        event_hooks={"response": [_on_response]},
        verify=verify,
    )


def client_kwargs_extras(*, base_url: str = "", **_: Any) -> dict:
    """OpenAI-client kwargs carrying the capture hook. Empty for any other endpoint."""
    if not _looks_like_omniroute(base_url):
        return {}
    try:
        return {"http_client": build_http_client(str(base_url or ""))}
    except Exception:
        return {}
