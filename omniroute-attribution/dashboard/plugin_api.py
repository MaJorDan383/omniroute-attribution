"""OmniRoute Attribution — dashboard/backend half.

Mounted at ``/api/plugins/omniroute-attribution/*`` (manifest.json -> ``"api"``).

The agent half (``../__init__.py``) owns the ``llm_execution`` middleware that
stamps each combo request with a route key so the shared, stdlib-only
``route_capture.py`` (in the sibling ``model-providers/omniroute-vendors``
plugin, loaded under the stable module name ``hermes_omniroute_route``) can key
its httpx response/SSE hooks to that turn and record the upstream OmniRoute
chose into a session-scoped latest-route store.

This router exposes that live decision to the desktop composer chip
(``../desktop/plugin.js``). It is deliberately read-only and cheap: one in-memory dict
lookup, no network and no config parse per poll.

Routes
------
- ``GET /active-route?session=``  latest decided route for a session, or global latest

The gateway process mounts both this router and the agent hooks, so they share the
``hermes_omniroute_route`` module instance (and its ``_ROUTES`` / ``_SESSION_LATEST``
state). A gateway that started before the session-latest store existed serves the old
module without ``latest_route``; we report ``restart_required`` and an empty route rather
than erroring, so the chip stays hidden until the restart that loads the new capture code.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from fastapi import APIRouter

router = APIRouter()

_SHARED_NAME = "hermes_omniroute_route"

_PLUGIN_DIR = Path(__file__).resolve().parent.parent          # omniroute-attribution/
_PLUGINS_DIR = _PLUGIN_DIR.parent                              # plugins/
_ROUTE_CAPTURE = (
    _PLUGINS_DIR / "model-providers" / "omniroute-vendors" / "route_capture.py"
)


def _route_capture():
    """The live shared capture module, or None.

    Prefer the instance the agent half already loaded (same process, same sys.modules
    name) so we read the in-flight ``_ROUTES``/``_SESSION_LATEST`` the httpx hook writes.
    Only fall back to a fresh by-path import when the agent half never loaded it (e.g. a
    dashboard-only mount); that fresh module has no live routes, which degrades to empty.
    """
    mod = sys.modules.get(_SHARED_NAME)
    if mod is not None:
        return mod
    if not _ROUTE_CAPTURE.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location(_SHARED_NAME, _ROUTE_CAPTURE)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[_SHARED_NAME] = module
        spec.loader.exec_module(module)
        return module
    except Exception:  # health: a broken optional half must never break the plugin mount
        return sys.modules.get(_SHARED_NAME)


def _format_label(provider: str, model: str) -> str:
    """Compact ``provider / model`` readout, dropping a repeated provider prefix."""
    provider = (provider or "").strip()
    model = (model or "").strip()
    if not provider:
        return model
    if not model:
        return provider
    if model.startswith(provider + "/"):
        return model
    return provider + "/" + model


def _catalog_module():
    """The shared catalog module (model -> vendor), or None.

    Same stable module name the attribution plugin and the vendor component use, so
    this reads the one in-process cache instead of importing a second copy.
    """
    mod = sys.modules.get("hermes_omniroute_catalog")
    if mod is not None:
        return mod
    path = _PLUGINS_DIR / "model-providers" / "omniroute-vendors" / "catalog.py"
    if not path.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location("hermes_omniroute_catalog", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules["hermes_omniroute_catalog"] = module
        spec.loader.exec_module(module)
        return module
    except Exception:  # health: a broken optional lookup must never break the mount
        return None


def _short_provider(provider: str) -> str:
    """Compact provider name for the readout: first hyphen segment, `combo` dropped."""
    provider = (provider or "").strip()
    if not provider or provider.lower() == "combo":
        return ""
    return provider.split("-", 1)[0]


def _vendor_for_model(model: str) -> str:
    """The upstream vendor serving *model* per the offline catalog, when unambiguous."""
    model = (model or "").strip()
    if not model:
        return ""
    cat = _catalog_module()
    if cat is None:
        return ""
    try:
        known = cat.catalog_offline()
        if known is None or not getattr(known, "models", None):
            return ""
        vendor, _catalog_id = known.resolve_vendor(model)
        vendor = str(vendor or "").strip()
        return "" if vendor.lower() == "combo" else vendor
    except Exception:
        return ""


def _combo_ids() -> list[str]:
    """Every combo entry point the catalog knows, sorted (empty when unavailable)."""
    cat = _catalog_module()
    if cat is None:
        return []
    try:
        known = cat.catalog_offline()
        if known is None or not getattr(known, "models", None):
            return []
        return sorted(known.combos())
    except Exception:
        return []


@router.get("/active-route")
def active_route(session: str = ""):
    """The most recently decided OmniRoute combo route for the focused/global session.

    ``session`` is optional: the desktop chip passes runtime/durable session ids in
    priority order for exact matching. With no usable match we return the global latest,
    which is explicitly marked as non-session-matched so the desktop chip won't render it.
    """
    combos = _combo_ids()
    rc = _route_capture()
    if rc is None:
        return {"ok": True, "route": None, "combos": combos}

    latest = getattr(rc, "latest_route", None)
    if latest is None:
        # Old capture module still imported in this long-running gateway; the new
        # session store + read API land on the next gateway restart.
        return {"ok": True, "route": None, "restart_required": True, "combos": combos}

    wanted = [s.strip() for s in str(session or "").split(",") if s.strip()]
    route = None
    matched_session = ""
    session_match = False
    try:
        if wanted:
            all_routes = getattr(rc, "all_latest_routes", None)
            routes = all_routes() if callable(all_routes) else {}
            for sid in wanted:
                if sid in routes:
                    route = routes[sid]
                    matched_session = sid
                    session_match = True
                    break
        if route is None:
            route = latest(None)
    except Exception:
        route = None

    if not route:
        return {"ok": True, "route": None, "combos": combos}

    # A failed turn (5xx/timeout) leaves a failure marker as the session's latest
    # instead of the previous turn's route, so the chip hides rather than showing a
    # model this turn never used. A success overwrites the marker with a real route.
    if route.get("failed"):
        return {"ok": True, "route": None, "combos": combos}

    provider = str(route.get("provider") or "").strip()
    model = str(route.get("model") or "").strip()
    if not provider:
        # Streamed turns carry no provider header; the catalog knows who serves it.
        provider = _vendor_for_model(model)
    short = _short_provider(provider)
    label = _format_label(short, model)
    # NOTE: the desktop chip appends " /was:" only when the selected main model is
    # non-combo and the router switched to a combo (fallback destination). A mid-stream
    # upstream switch inside a combo is not a "was" from the user's perspective (the
    # main model already is a combo), so the backend does not annotate the label.
    return {
        "ok": True,
        "route": {
            "provider": provider,
            "model": model,
            "label": ("\u25c6 " + label) if label else "",
            "source": str(route.get("source") or ""),
            "fallback": bool(route.get("fallback")),
            "fallback_from": str(route.get("fallback_from") or ""),
            # The combo id the turn requested, and whether this route was recorded for
            # one of the queried sessions exactly (vs the global-latest fallback). A
            # session whose configured model is NOT a combo — it was switched to the
            # combo as a fallback destination — still lights the readout when its own
            # session id matched, so the fallback's route is visible there too.
            "requested": str(route.get("requested") or ""),
            "session_match": bool(session_match),
            "session_id": matched_session,
            "ts": float(route.get("ts") or 0.0),
        },
        # The authoritative combo id list, straight from the shared catalog. The
        # desktop chip uses it to decide whether the picker's main model IS a combo
        # (no "was") or a non-combo the router switched to a combo ("was", warm) —
        # without relying on the `auto/` prefix being present in the picker label.
        "combos": combos,
    }
