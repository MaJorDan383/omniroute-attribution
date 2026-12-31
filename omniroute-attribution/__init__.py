"""Show, live in the composer, the upstream OmniRoute routed a combo to.

OmniRoute's `auto/*` (and `Hand Picked`) combos pick an upstream model per request,
so a reply to `auto/best-coding` may actually be served by `nvidia`. The request
never names that model and Hermes reports the model it asked for, so which model
really answered is invisible — unless the router says so.

The router says so differently per wire:

* **Non-streamed**: `x-omniroute-model` / `x-omniroute-provider` response headers.
* **Streamed**: no `x-omniroute-*` headers at all; only the SSE body's per-chunk
  `model` field names the served model.

Hermes streams by default and issues streamed requests on a worker thread, so the
capture is keyed by a per-request marker instead of a thread-local, and it reads
the served model out of the stream body when the headers are absent. See
`route_capture.py` in `model-providers/omniroute-vendors/`.

`llm_execution` middleware stamps the outgoing request with `x-hermes-route-key`
and clears the turn's stale route. The capture records the decided upstream into a
session-scoped latest-route store, and the desktop half (dashboard/plugin_api.py
+ desktop/plugin.js) polls it to show a small readout before the composer's main
model picker — only in sessions whose main model is an OmniRoute combo.

No end-of-turn footer is appended anymore; the composer readout replaces it.
Only combo-routed turns are annotated; a pinned model already names itself.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

# ── Shared modules ─────────────────────────────────────────────────────────
#
# The catalog (model -> vendor) and the route capture (httpx hook) live in the
# `omniroute-vendors` model-provider component, which cannot be imported as a
# package from here. Both are loaded by absolute path under stable names so the two
# components share one instance (and therefore one catalog cache) per process.

_VENDORS_DIR = Path(__file__).resolve().parent.parent / "model-providers" / "omniroute-vendors"

# The shared modules keep state across a plugin reload, so a cached copy can predate
# this plugin's code. These are the versions this file was written against.
_CATALOG_VERSION = 1
_CAPTURE_VERSION = 7


def _shared(name: str, filename: str, min_version: int):
    module = sys.modules.get(name)
    if module is not None and int(getattr(module, "MODULE_VERSION", 0) or 0) >= min_version:
        return module
    path = _VENDORS_DIR / filename
    if not path.exists():
        return None
    try:
        if module is not None:
            # Stale copy from before a reload: re-execute into the SAME module object
            # so every holder of the reference sees the current code.
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                return None
            spec.loader.exec_module(module)
            return module
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        logger.debug("shared OmniRoute module %s unavailable", name, exc_info=True)
        if name not in sys.modules or sys.modules.get(name) is module:
            sys.modules.pop(name, None)
        return None


def _catalog_module():
    return _shared("hermes_omniroute_catalog", "catalog.py", _CATALOG_VERSION)


def _capture_module():
    return _shared("hermes_omniroute_route", "route_capture.py", _CAPTURE_VERSION)


def _catalog():
    """The catalog without touching the network (disk snapshot at worst)."""
    module = _catalog_module()
    if module is None:
        return None
    try:
        known = module.catalog_cached()
        if known is not None and known.models:
            return known
        # First use in a process that did not load the vendor component: the on-disk
        # snapshot is enough to recognise combos like `Hand Picked` and to name a
        # vendor for a served model. One small file read, never HTTP.
        known = module.catalog_offline()
        return known if known is not None and known.models else None
    except Exception:
        return None


# ── Turn identity ──────────────────────────────────────────────────────────


def _turn_key(kwargs) -> str:
    """The marker for this turn, or "" when it has no identity.

    Built only from the turn id and session id: the httpx hook reads the marker
    back off ``response.request.headers`` on whatever thread the request runs on,
    so both sides must build the identical string.
    """
    capture = _capture_module()
    turn = str(kwargs.get("turn_id") or "").strip()
    if not turn:
        return ""
    session = str(kwargs.get("session_id") or "").strip()
    return capture.encode_key(session, turn) if capture is not None else f"{session}|{turn}"


# ── Route interpretation ───────────────────────────────────────────────────


def _is_omniroute_turn(kwargs) -> bool:
    """True when this API call goes to an OmniRoute endpoint."""
    from urllib.parse import urlparse

    base_url = str(kwargs.get("base_url") or "").strip()
    if base_url:
        parsed = None
        try:
            parsed = urlparse(base_url)
            host = (parsed.hostname or "").lower()
        except Exception:
            host = ""
        if parsed is not None:
            try:
                if (parsed.port == 20128) and host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
                    return True
            except ValueError:
                pass
        if "omniroute" in host:
            return True

    provider = str(kwargs.get("provider") or "").strip().lower()
    return provider == "om" or provider.startswith("om-")


def _is_combo_model(model_id: str) -> bool:
    """True when `model_id` is one of OmniRoute's router/combo entry points.

    Combos are the only models whose resolved upstream differs from the requested
    id, so they are the only ones needing attribution. Asked of the shared catalog
    (`owned_by == "combo"`), which covers `Hand Picked` as well as `auto/*`; an
    unknown `auto/*` id counts as a combo.
    """
    model_id = str(model_id or "").strip()
    if not model_id:
        return False
    known = _catalog()
    if known is not None and model_id in known.models:
        return known.is_combo(model_id)
    return model_id.split("/", 1)[0] == "auto"





# ── Plugin registration ────────────────────────────────────────────────────


def on_llm_execution(**kwargs):
    """Wrap the provider call so the route OmniRoute chose can be read for this turn."""
    request = kwargs.get("request")
    next_call = kwargs.get("next_call")
    if next_call is None:
        return None
    if request is None:
        request = {}
    if not isinstance(request, dict):
        return next_call(request)

    if not _is_omniroute_turn(kwargs):
        return next_call(request)

    requested = str(request.get("model") or kwargs.get("model") or "").strip()
    # Only combo requests get attributed: a pinned model IS the model.
    if not _is_combo_model(requested):
        return next_call(request)

    capture = _capture_module()
    key = _turn_key(kwargs)
    if capture is None or not key:
        return next_call(request)

    # Stamp the request so the httpx hook can key its capture to this turn from
    # whatever thread the request ends up running on, and drop any route an earlier
    # call in this turn left behind. The requested combo id rides along so a route
    # recorded in a session switched TO the combo (fallback destination) stays
    # self-describing on the read API.
    try:
        capture.clear_route(key)
        headers = dict(request.get("extra_headers") or {})
        headers[capture.KEY_HEADER] = key
        if requested:
            headers[capture.KEY_REQUESTED] = requested
        request = {**request, "extra_headers": headers}
    except Exception:
        logger.debug("OmniRoute route marker skipped", exc_info=True)

    return next_call(request)





# ── Mobile-app reply suffix ─────────────────────────────────────────────────
#
# The Hermes mobile app cannot render the composer readout, so on a turn the app
# submitted the same live-route text is appended to the reply itself. The text is
# IDENTICAL to the composer's (same route record, same "non-combo main switched to
# a combo is a /was:" rule); on every other surface the reply is untouched.

def _turn_client_is_mobile(ctx) -> bool:
    """True when the running turn was submitted by the Hermes mobile app."""
    accessor = getattr(ctx, "turn_client", None)
    if not callable(accessor):
        return False
    try:
        client = accessor()
    except Exception:
        return False
    if not isinstance(client, dict):
        return False
    kind = str(client.get("kind") or "").strip().lower()
    name = str(client.get("name") or "").strip().lower()
    if kind == "mobile":
        return True
    return name in ("hermes-mobile-ios", "hermes-mobile-android")


def _suffix_label(route: dict, current_model: str = "") -> str:
    """The composer-identical text for a recorded route, or "" when none displays.

    Mirrors desktop/plugin.js: ``provider/model`` (◆-free, plain), plus `` /was:``
    ONLY when the picker's main model is not a combo at all (the router switched a
    non-combo session to a combo). Every switch UNDER a combo — mid-stream failover,
    per-request rerouting — is normal combo behavior and stays plain: membership
    decides, never timing.
    """
    model = str(route.get("model") or "").strip()
    provider = str(route.get("provider") or "").strip()
    if not model:
        return ""
    if provider and provider.lower() != "combo" and not model.startswith(provider + "/"):
        label = provider.split("-", 1)[0] + "/" + model
    else:
        label = model
    requested = str(route.get("requested") or "").strip()
    current = current_model
    if not requested or not current:
        return label
    # The picker id may carry a provider prefix (`om-combos/auto/coding`); match
    # tails so the same prefix-tolerant rule as the chip applies.
    tail2 = lambda s: "/".join(str(s or "").split("/")[-2:])
    if requested == current or tail2(requested) == tail2(current) or current.endswith("/" + requested):
        return label  # the main model IS the combo that produced the route
    # A combo main (possibly under a provider prefix, `om-combos/auto/coding`): an
    # upstream switch inside any combo is not a "was". `Hand Picked` is a combo by
    # definition, matching the desktop chip.
    stripped = "/".join(current.split("/")[-2:])
    if _is_combo_model(stripped) or _is_combo_model(current) or current.lower() == "hand picked":
        return label
    return label + " /was:"  # non-combo main the router switched to a combo


def on_transform_llm_output(**kwargs):
    """Append the live-route text to replies the mobile app is waiting on."""
    ctx = _ctx
    if ctx is None or not _turn_client_is_mobile(ctx):
        return None
    text = str(kwargs.get("response_text") or "")
    if not text:
        return None
    capture = _capture_module()
    if capture is None:
        return None
    key = capture.encode_key(kwargs.get("session_id"), kwargs.get("turn_id"))
    route = capture.route_for_key(key)
    if not route or route.get("failed"):
        return None
    suffix = _suffix_label(route, str(kwargs.get("model") or ""))
    if not suffix:
        return None
    return text + "\n\n" + suffix


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_middleware("llm_execution", on_llm_execution)
    if hasattr(ctx, "register_hook"):
        ctx.register_hook("transform_llm_output", on_transform_llm_output)
