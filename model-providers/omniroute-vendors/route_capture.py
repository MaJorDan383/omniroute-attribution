"""OmniRoute route capture for the vendor profiles.

OmniRoute reports the route it actually took, but *how* depends on the wire:

* **Non-streamed** replies carry the attribution as response headers
  (``x-omniroute-model`` / ``x-omniroute-provider`` / ``x-omniroute-decision``).
* **Streamed** replies carry NO ``x-omniroute-*`` headers at all — only the SSE
  body's per-chunk ``model`` field names the upstream model (after a leading
  ``{"id": "chatcmpl-keepalive", "model": "keepalive"}`` chunk).

Hermes streams by default, so headers alone would mean no attribution on the
turns that matter. The OpenAI SDK's parsed objects drop both, so the capture has
to happen at the ``httpx`` layer — the same seam Hermes itself uses for LiteLLM
routes in ``agent/served_model.py``.

Two properties this module keeps, because Hermes breaks the naive version of
both:

1. **Cross-thread.** Streamed requests run on a request worker thread
   (``agent/chat_completion_helpers._StreamingCall.run``), while the caller that
   wants the answer stays on the turn thread; a ``threading.local`` silently
   loses the route. Instead the caller stamps every outgoing request with
   ``x-hermes-route-key`` and the hook keys the capture by that value, read back
   from ``response.request.headers`` — same request, any thread, and no race
   between concurrent sessions.
2. **Body-aware.** When the response is ``text/event-stream`` with no
   attribution headers, the hook wraps ``iter_bytes`` and sniffs the first real
   ``model`` out of the stream as it is consumed. The wrapper is a pass-through:
   bytes are yielded unchanged, in order, with normal back-pressure.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

# Bumped when the capture API changes: the attribution plugin re-executes a cached
# copy that predates it (a plugin reload would otherwise hand new code an old module).
# v3: remember_route marks fallback switches (model failed -> different model served).
# v4: stream sniff keeps watching after the first model so a mid-stream failover
#     (later chunks naming a different model) is captured as a fallback too.
# v5: routes also carry `requested` — the combo id the turn asked for, stamped by the
#     middleware next to the route key, so a route recorded in a session that was
#     switched TO the combo as a fallback destination stays self-describing.
# v6: a non-2xx response marks the turn failed (mark_route_failed) so the read API
#     returns no route instead of the previous turn's stale model; a success clears it.
MODULE_VERSION = 6

HEADER_MODEL = "x-omniroute-model"
HEADER_PROVIDER = "x-omniroute-provider"
HEADER_DECISION = "x-omniroute-decision"

# Opaque per-request marker the caller injects; the hook reads it back off the
# response's own request object. Never decoded — both sides build the same string.
KEY_HEADER = "x-hermes-route-key"
# The combo id the turn requested, stamped alongside KEY_HEADER and copied into the
# recorded route (`requested`). Lets a readout prove the route belongs to a combo
# turn even when the session's configured model is not a combo (fallback destination).
KEY_REQUESTED = "x-hermes-route-requested"

_HOOK_MARK = "_hermes_omniroute_route_hook"

# A streamed chunk can carry a placeholder model id; never treat it as a route.
_PLACEHOLDER_MODELS = frozenset({"", "keepalive", "auto"})

_MODEL_FIELD = re.compile(rb'"model"\s*:\s*"([^"]{1,200})"')

# Sniff window: keep a tail across chunk boundaries so a JSON string split between
# two reads still matches, instead of buffering the whole stream.
_SNIFF_TAIL = 2048
_SNIFF_MAX = 65536

# ── Route registry (process-wide, keyed by the request marker) ─────────────

_ROUTES: dict[str, dict] = {}
_ROUTES_LOCK = threading.Lock()
_ROUTES_MAX = 256


def encode_key(session_id: Any, turn_id: Any) -> str:
    """The marker for one turn: identical on the middleware and transform sides."""
    return f"{session_id or ''}|{turn_id or ''}"


def _evict_locked() -> None:
    if len(_ROUTES) >= _ROUTES_MAX:
        for stale in list(_ROUTES)[: _ROUTES_MAX // 4]:
            _ROUTES.pop(stale, None)


def clear_route(key: str) -> None:
    """Forget any route recorded for *key* (called before each request)."""
    if not key:
        return
    with _ROUTES_LOCK:
        _ROUTES.pop(key, None)


def remember_route(key: str, route: dict) -> None:
    """Record the route served for *key*.

    When the same turn already recorded a *different* real model (a retry after a
    failed attempt, or a mid-stream switch), the new route is marked as a fallback
    and keeps the previous model in ``fallback_from`` so the composer readout can
    show that a switch happened.

    A success clears any failure marker for the key (a retry that lands is a real
    route, not a failure).
    """
    if not key or not route:
        return
    with _ROUTES_LOCK:
        _evict_locked()
        prev_model = str((_ROUTES.get(key) or {}).get("model") or "").strip()
        new_model = str(route.get("model") or "").strip()
        enriched = dict(route)
        if (
            prev_model
            and new_model
            and prev_model.lower() not in _PLACEHOLDER_MODELS
            and new_model.lower() not in _PLACEHOLDER_MODELS
            and prev_model.lower() != new_model.lower()
        ):
            enriched["fallback"] = True
            enriched["fallback_from"] = prev_model
        enriched.pop("failed", None)  # a success supersedes a failure for this key
        _ROUTES[key] = enriched
        # Session-scoped latest route for the live composer chip. This map is never
        # consumed in-process, so the last decided upstream stays available until a
        # newer combo call overwrites it. pop+reinsert keeps dict order most-recent-first.
        sid = str(key or "").split("|", 1)[0]
        if sid:
            if len(_SESSION_LATEST) >= _SESSION_LATEST_MAX and sid not in _SESSION_LATEST:
                for stale in list(_SESSION_LATEST)[: _SESSION_LATEST_MAX // 4]:
                    _SESSION_LATEST.pop(stale, None)
            _SESSION_LATEST.pop(sid, None)
            _SESSION_LATEST[sid] = dict(enriched, turn=key, ts=time.time())


def mark_route_failed(key: str, status: int = 0) -> None:
    """Record that the turn's OmniRoute call failed, so the read API reports no route.

    Without this, a failed turn leaves the previous turn's route as the session's
    latest, and the composer would keep showing a model that this turn never used.
    The marker is replaced the moment any success lands for the same key (see
    remember_route), so a retry that succeeds still shows its real route.
    """
    if not key:
        return
    with _ROUTES_LOCK:
        _evict_locked()
        enriched = {
            "model": "",
            "provider": "",
            "decision": "",
            "source": "failed",
            "failed": True,
            "status": int(status or 0),
        }
        _ROUTES[key] = enriched
        sid = str(key or "").split("|", 1)[0]
        if sid:
            _SESSION_LATEST.pop(sid, None)
            _SESSION_LATEST[sid] = dict(enriched, turn=key, ts=time.time())


# Session -> most recent route dict (see remember_route). Kept separate from the
# per-turn map so the live readout persists across turns until overwritten.
_SESSION_LATEST: dict[str, dict] = {}
_SESSION_LATEST_MAX = 256


def latest_route(session_id: str | None = None) -> dict | None:
    """Most recently decided route for *session_id*, or the global latest when omitted.

    Read-only: entries stay until the session's next combo call overwrites them.
    Returns ``None`` when no combo route has been seen, or when the loaded capture
    module predates this store (the router then signals a gateway restart).
    """
    with _ROUTES_LOCK:
        if session_id:
            route = _SESSION_LATEST.get(str(session_id))
            return dict(route) if route else None
        if not _SESSION_LATEST:
            return None
        sid = next(reversed(_SESSION_LATEST))
        return dict(_SESSION_LATEST[sid])


def all_latest_routes() -> dict[str, dict]:
    """Snapshot of every session's latest route (diagnostics / id matching)."""
    with _ROUTES_LOCK:
        return {sid: dict(route) for sid, route in _SESSION_LATEST.items()}


# ── httpx hook ─────────────────────────────────────────────────────────────


def _request_key(response: Any) -> str:
    """The marker this response's request carried, or "" for a foreign request."""
    request = getattr(response, "request", None)
    headers = getattr(request, "headers", None)
    if headers is None:
        return ""
    try:
        return str(headers.get(KEY_HEADER) or "").strip()
    except Exception:
        return ""


def _request_requested(response: Any) -> str:
    """The combo id this response's request asked for, or "" when unstamped."""
    request = getattr(response, "request", None)
    headers = getattr(request, "headers", None)
    if headers is None:
        return ""
    try:
        return str(headers.get(KEY_REQUESTED) or "").strip()
    except Exception:
        return ""


def _route_from_headers(headers: Any) -> dict | None:
    model = str(headers.get(HEADER_MODEL) or "").strip()
    provider = str(headers.get(HEADER_PROVIDER) or "").strip()
    if not model:
        return None
    return {
        "model": model,
        "provider": provider,
        "decision": str(headers.get(HEADER_DECISION) or "").strip(),
        "source": "header",
    }


def _is_event_stream(response: Any) -> bool:
    headers = getattr(response, "headers", None)
    if headers is None:
        return False
    try:
        return "text/event-stream" in str(headers.get("content-type") or "").lower()
    except Exception:
        return False


def _sniff_stream(response: Any, key: str, requested: str = "") -> None:
    """Record the served model from the SSE body as it goes past.

    ``iter_text``/``iter_lines`` both delegate to ``iter_bytes``, so wrapping that
    one method covers every consumer (the OpenAI SDK reads ``iter_lines``).

    The sniff does not stop at the first model: a mid-stream failover re-emits a
    different ``model`` in later chunks, and each distinct real model is re-recorded
    (``remember_route`` marks the change as a fallback). Same-value repeats are
    deduped in ``state`` so a long stream only remembers once per distinct model.
    """
    original = getattr(response, "iter_bytes", None)
    if original is None or getattr(original, "_hermes_omni_sniff", False):
        return
    state = {"pending": b"", "last": ""}

    def sniffing_iter(*args: Any, **kwargs: Any):
        for chunk in original(*args, **kwargs):
            if chunk:
                state["pending"] = (state["pending"] + chunk)[-_SNIFF_MAX:]
                for match in _MODEL_FIELD.finditer(state["pending"]):
                    served = match.group(1).decode("utf-8", "replace").strip()
                    if served and served.lower() not in _PLACEHOLDER_MODELS:
                        if served.lower() != state["last"]:
                            state["last"] = served.lower()
                            remember_route(
                                key,
                                {
                                    "model": served,
                                    "provider": "",
                                    "decision": "",
                                    "source": "stream",
                                    "requested": requested,
                                },
                            )
                if len(state["pending"]) > _SNIFF_TAIL:
                    state["pending"] = state["pending"][-_SNIFF_TAIL:]
            yield chunk

    setattr(sniffing_iter, "_hermes_omni_sniff", True)
    try:
        response.iter_bytes = sniffing_iter
    except Exception:
        logger.debug("OmniRoute stream sniff install skipped", exc_info=True)


def _on_response(response: Any) -> None:
    """httpx response hook: record OmniRoute's route for the request that asked."""
    try:
        key = _request_key(response)
        if not key:
            return
        requested = _request_requested(response)
        status = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= status < 300:
            # The turn failed: mark it so the read API reports no route instead of
            # showing the previous turn's model. A later success for the same key
            # replaces this marker (remember_route clears the `failed` flag).
            mark_route_failed(key, status)
            return
        headers = getattr(response, "headers", None)
        if headers is None:
            return
        route = _route_from_headers(headers)
        if route is not None:
            route["requested"] = requested
            remember_route(key, route)
            return
        # No attribution headers: a streamed reply names the served model in-band.
        if _is_event_stream(response):
            _sniff_stream(response, key, requested)
    except Exception:
        logger.debug("OmniRoute route capture skipped", exc_info=True)


setattr(_on_response, _HOOK_MARK, True)


# ── Client construction ────────────────────────────────────────────────────


def _install_hook(client: Any) -> Any:
    """Append the capture hook to *client*'s response hooks (idempotent)."""
    hooks = getattr(client, "event_hooks", None)
    if not isinstance(hooks, dict):
        return client
    existing = tuple(hooks.get("response", ()) or ())
    if any(getattr(hook, _HOOK_MARK, False) for hook in existing):
        return client
    try:
        # httpx copies on assignment; rebuild the mapping instead of mutating the live list.
        client.event_hooks = {**hooks, "response": [*existing, _on_response]}
    except Exception:
        logger.debug("OmniRoute route hook install skipped", exc_info=True)
    return client


def _core_client(base_url: str, verify: Any) -> Any:
    """Hermes' own keepalive client for this endpoint (timeout/proxy/TLS policy included)."""
    try:
        from agent import process_bootstrap
        from agent.ssl_verify import resolve_httpx_verify

        resolved = resolve_httpx_verify(base_url=base_url) if verify is None else verify
        return process_bootstrap.build_keepalive_http_client(base_url, verify=resolved)
    except Exception:
        logger.debug("OmniRoute keepalive client unavailable; falling back", exc_info=True)
        return None


def build_http_client(base_url: str, *, verify: Any = None) -> Any:
    """An httpx client for OmniRoute carrying the route-capture hook.

    Built from Hermes' own keepalive client whenever it is importable, so this
    provider keeps core's SSE-safe read timeout, shared transport, proxy policy and
    resolved TLS verification instead of silently overriding them.
    """
    client = _core_client(base_url, verify)
    if client is not None:
        return _install_hook(client)

    import httpx

    return _install_hook(
        httpx.Client(
            timeout=httpx.Timeout(connect=15.0, read=None, write=15.0, pool=10.0),
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=100, keepalive_expiry=20.0),
            verify=True if verify is None else verify,
        )
    )


def _looks_like_omniroute(base_url: str) -> bool:
    url = str(base_url or "").lower()
    return "20128" in url or "omniroute" in url


def client_kwargs_extras(*, base_url: str = "", **_: Any) -> dict:
    """OpenAI-client kwargs carrying the capture hook. Empty for any other endpoint."""
    if not _looks_like_omniroute(base_url):
        return {}
    try:
        return {"http_client": build_http_client(str(base_url or ""))}
    except Exception:
        return {}
