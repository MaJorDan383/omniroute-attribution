"""Append the resolved model + provider to replies OmniRoute routed via a combo.

OmniRoute's `auto/*` (and `Hand Picked`) combos pick an upstream model per request,
so a reply to `auto/best-coding` may actually be served by `openrouter/free`. The
request never names that model and Hermes reports the model it asked for, so which
model really answered is invisible — unless the router says so.

OmniRoute does: `x-omniroute-model` and `x-omniroute-provider` on every response.
Those headers are read by the vendor profiles' httpx response hook (see
`route_capture.py` in `model-providers/omniroute-vendors/`) and left on a
thread-local, because the SDK's parsed response object drops them.

This plugin turns that into a footer on the final reply:

    ◆ openrouter / free

* `llm_execution` middleware runs around the provider call, i.e. on the same thread
  that made the request, so it can read the captured route immediately and store it
  under the turn.
* `transform_llm_output` appends the footer once at the end of the turn, when the
  final text exists.

Only combo-routed turns are annotated; a pinned model already names itself.
The rewrite is append-only so streamed deltas stay a valid prefix of the final text
(no `hold_stream`, which would disable streaming for the whole profile).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

# ── Shared modules ─────────────────────────────────────────────────────────
#
# The catalog (model -> vendor) and the route capture (httpx hook) live in the
# `omniroute-vendors` model-provider component, which cannot be imported as a
# package from here. Both are loaded by absolute path under stable names so the two
# components share one instance (and therefore one catalog cache) per process.

_VENDORS_DIR = Path(__file__).resolve().parent.parent / "model-providers" / "omniroute-vendors"


def _shared(name: str, filename: str):
    module = sys.modules.get(name)
    if module is not None:
        return module
    path = _VENDORS_DIR / filename
    if not path.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        sys.modules.pop(name, None)
        return None


def _catalog_module():
    return _shared("hermes_omniroute_catalog", "catalog.py")


def _capture_module():
    return _shared("hermes_omniroute_route", "route_capture.py")


# ── Turn-scoped route memo ─────────────────────────────────────────────────
#
# The memo itself lives in the shared `route_capture` module (loaded under a stable
# sys.modules name), so it survives a plugin reload with a single instance. These
# helpers are the typed accessors this plugin uses.


def _memo_key(kwargs) -> tuple[str, str]:
    """Key the memo by session + turn.

    Used identically by the middleware and the output transform so a footer can only
    be claimed by the turn that earned it. When a caller sends no turn id, the api
    request id stands in (never an empty key, which would let any turn claim it).
    """
    session = str(kwargs.get("session_id") or "")
    turn = str(kwargs.get("turn_id") or "")
    request_id = str(kwargs.get("api_request_id") or "")
    return (session, turn or request_id)


def _remember(key: tuple[str, str], footer: str) -> None:
    """Store this turn's footer in the shared (reload-stable) memo."""
    capture = _capture_module()
    if capture is None:
        return
    capture.remember_turn(key, footer)


def _claim(key: tuple[str, str]) -> str | None:
    """Take this turn's footer out of the shared memo."""
    capture = _capture_module()
    if capture is None:
        return None
    return capture.claim_turn(key)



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
    id, so they are the only ones needing a footer. Asked of the shared catalog
    (`owned_by == "combo"`); an unknown `auto/*` id counts as a combo.
    """
    model_id = str(model_id or "").strip()
    if not model_id:
        return False
    try:
        module = _catalog_module()
        if module is not None:
            # Hot path: never fetch. Use the in-process catalog if discovery already
            # loaded it, else fall back to the id's shape.
            known = module.catalog_cached()
            if known is not None and model_id in known.models:
                return known.is_combo(model_id)
    except Exception:
        pass
    return model_id.split("/", 1)[0] == "auto"


def _footer_for(route: dict) -> str:
    """`◆ openrouter / free` from a captured route."""
    provider = str(route.get("provider") or "").strip()
    model = str(route.get("model") or "").strip()
    if not model:
        return ""
    # OmniRoute names the served model with the upstream's own namespace
    # (`openrouter/free`, `baidu/ernie:free`). When it matches the provider, drop the
    # repeated prefix; otherwise the model is the whole answer.
    if provider and model.startswith(provider + "/"):
        model = model[len(provider) + 1:]
    if provider and model:
        return f"◆ {provider} / {model}"
    return f"◆ {model}"


# ── Plugin registration ────────────────────────────────────────────────────


def on_llm_execution(**kwargs):
    """Wrap the provider call so the route OmniRoute chose can be read for this turn."""
    request = kwargs.get("request") or {}
    next_call = kwargs.get("next_call")
    if next_call is None:
        return None

    if not _is_omniroute_turn(kwargs):
        return next_call(request)

    capture = _capture_module()
    if capture is not None:
        # Drop any route left by an earlier request on this worker thread, so a
        # response that carries no headers cannot inherit a stale identity.
        try:
            capture.clear_route()
        except Exception:
            pass

    response = next_call(request)

    try:
        requested = str(request.get("model") or kwargs.get("model") or "").strip()
        # Only combo requests get attributed: a pinned model IS the model.
        if not _is_combo_model(requested):
            return response

        route = capture.last_route() if capture is not None else None
        if not route:
            return response
        served = str(route.get("model") or "").strip()
        if not served or served.lower() == "keepalive":
            return response
        footer = _footer_for(route)
        if footer:
            _remember(_memo_key(kwargs), footer)
    except Exception:
        pass

    return response


def on_transform_output(**kwargs):
    """Append this turn's attribution footer to the final text."""
    response_text = kwargs.get("response_text")
    if not isinstance(response_text, str) or not response_text.strip():
        return None

    key = _memo_key(kwargs)
    footer = _claim(key)
    if not footer:
        return None

    if footer in response_text:
        return None

    separator = "" if response_text.endswith("\n") else "\n\n"
    return f"{response_text}{separator}{footer}"


def register(ctx):
    ctx.register_middleware("llm_execution", on_llm_execution)
    ctx.register_hook("transform_llm_output", on_transform_output)
