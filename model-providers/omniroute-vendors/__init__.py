"""OmniRoute upstream vendors as first-class Hermes model-provider rows.

OmniRoute serves ~2,150 models from ~26 upstream vendors behind one endpoint, but
Hermes renders that as a single ``om`` row: one flat list where a Cline model and
an NVIDIA model sit side by side with nothing saying which is which.

This plugin registers one ``ProviderProfile`` per vendor so the model list shows
``OmniRoute · Cline``, ``OmniRoute · OpenRouter``, … instead of one undifferentiated
row. Every profile shares OmniRoute's base URL and credential; what differs is
``fetch_models()``, which returns only that vendor's models.

The vendor set is read once per process at import from a local snapshot (see
``catalog.py``) — provider discovery runs early in startup, so a blocking network
call here would be paid by every Hermes launch. ``fetch_models()`` then re-reads
live (5-minute in-process cache) when the picker or setup flow asks for models.
A vendor added inside OmniRoute therefore appears after a Hermes restart.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from providers import register_provider
from providers.base import ProviderProfile

_SLUG_PREFIX = "om-"
_GROUP_ID = "omniroute"

# Cannot-read-snapshot fallback: vendors OmniRoute served when this list was last
# reconciled, so the rows still exist (with empty model lists) instead of vanishing
# entirely on a machine that has never completed a catalog read. Trimmed to vendors
# the router actually serves — `cloudflare-ai` and `duckduckgo-web` were dropped
# upstream and their rows lingered here forever.
_KNOWN_VENDORS: tuple[str, ...] = (
    "cline", "nous-research", "routeway", "command-code", "nvidia",
    "orcarouter", "openrouter", "kilocode", "codex", "grok-cli", "agnes", "AIHubMix",
    "groq", "gemini", "deepseek-web", "mistral", "morph", "kiro", "antigravity",
    "github", "cloudflare-playground", "xkiro", "combo",
)


def _load_catalog_module():
    """Import the shared catalog module once per process.

    Loaded by absolute path under a stable name so the attribution plugin and this
    one share a single in-process cache instead of fetching the catalog twice.
    """
    return _load_sibling("hermes_omniroute_catalog", "catalog.py")


def _capture_module():
    """Import the shared route-capture module once per process."""
    return _load_sibling("hermes_omniroute_route", "route_capture.py")


def _load_sibling(name: str, filename: str):
    """Load a sibling module by absolute path under a stable process-wide name."""
    module = sys.modules.get(name)
    if module is not None:
        return module
    path = Path(__file__).with_name(filename)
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


def _slug_for(vendor: str) -> str:
    """Stable provider slug for a vendor key (`nous-research` -> `om-nous-research`)."""
    clean = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in vendor.strip().lower())
    return _SLUG_PREFIX + (clean.strip("-") or "unknown")


def _safe(fn, fallback):
    try:
        return fn()
    except Exception:
        return fallback


def _build_profiles(cat):
    """One profile per vendor, for the vendor set in the offline snapshot.

    Reads `catalog_offline()` (disk only, no HTTP): this runs at import during provider
    discovery, so it must not block on the router. A live read happens in
    `fetch_models()` once a picker/setup flow asks for models, and a vendor added in
    OmniRoute appears after the next successful fetch refreshes the snapshot.
    """
    offline = _safe(lambda: cat.catalog_offline(), None)
    vendors = dict((offline.vendors() if offline is not None else {}) or {})
    # One snapshot object, read once: calling `cat.catalog()` inside the per-model loop
    # below re-entered the network fetch (measured 2.1s of a 3.2s boot with the router down).
    models_by_id = offline.models if offline is not None else {}
    # Seed the static vendor tuple ONLY on a cold install that has never read a catalog
    # (no on-disk snapshot and no models). Those bootstrap rows let `fetch_models()`
    # live-read the router on the first picker open. Once OmniRoute has served any catalog,
    # the live/snapshot vendor set is the sole authority: force-adding every known vendor
    # here kept rows alive for upstreams the router dropped (cline, github, kiro, mistral,
    # routeway, xkiro, cloudflare-playground, …), which render as empty
    # "paste HERMES_CUSTOM_OM_API_KEY" rows with no model to pick. Vendors OmniRoute adds
    # appear from the snapshot without being in the static tuple.
    if not vendors and not models_by_id:
        for vendor in _KNOWN_VENDORS:
            vendors.setdefault(vendor, [])

    profiles = []
    for vendor, model_ids in sorted(vendors.items()):
        # Combos are OmniRoute's own router, not an upstream provider — they get
        # their own row so the routing entry points stay grouped together.
        label = _safe(lambda: cat.vendor_label(vendor), None) or vendor
        is_combo = vendor == cat.COMBO_OWNED_BY
        slug = "om-combos" if is_combo else _slug_for(vendor)

        capabilities = {}
        for model_id in model_ids:
            model = models_by_id.get(model_id)
            if model is None:
                continue
            entry = {}
            if model.context_length:
                entry["context_window"] = model.context_length
            entry["supports_vision"] = model.supports_vision
            entry["supports_tools"] = model.supports_tools
            entry["supports_reasoning"] = model.supports_reasoning
            capabilities[model_id] = entry

        profile = _VendorProfile(
            name=slug,
            display_name=f"OmniRoute · {label}",
            description=f"OmniRoute ({label} via the OmniRoute router)",
            signup_url=_safe(lambda: cat.base_url().rsplit("/v1", 1)[0], None) or "",
            env_vars=tuple(cat.API_KEY_ENV_VARS) + tuple(cat.BASE_URL_ENV_VARS),
            base_url=_safe(lambda: cat.base_url(), None) or cat.DEFAULT_BASE_URL,
            auth_type="api_key",
            default_aux_model="",
            # Deliberately EMPTY. Core's `merge_profile_catalog` treats a plugin's
            # `fallback_models` as a CURATED allow-list and unions it into every live
            # catalog refresh (`static_catalog(...) or profile.fallback_models`), so
            # seeding it with the import-time snapshot pinned retired models forever:
            # each refresh re-added the old ids, rows grew monotonically, and a vendor
            # OmniRoute had dropped kept its row. The row still renders offline because
            # `fetch_models()` below falls back to the on-disk snapshot on its own.
            fallback_models=(),
            # Curated floor only. Core's `_build_curated_lists` (model_switch_providers.py:1343)
            # seeds the non-blocking GUI picker with `static_models or fallback_models` so a cold
            # disk-cache read never renders an empty vendor row (the fingerprint keys on
            # auth.json, which rewrites on every request, so the picker's disk cache goes cold
            # constantly). Unlike `fallback_models` it is not used by `merge_profile_catalog`
            # (which reads only live + `fallback_models`), so it cannot pin retired models:
            # rows show the last snapshot when the cache is cold and converge back to live on
            # the next refresh. It mirrors the same snapshot `fetch_models()` falls back to.
            static_models=tuple(model_ids),
            model_capabilities=capabilities,
            picker_group=(_GROUP_ID, "OmniRoute", "Every upstream provider OmniRoute routes to"),
        )
        # Not constructor args: ProviderProfile is a dataclass that rejects unknown
        # keywords, so the vendor binding is attached after construction.
        profile.cat = cat
        profile.vendor = vendor
        profiles.append(profile)
    return profiles


class _VendorProfile(ProviderProfile):
    """A single OmniRoute vendor's slice of the catalog."""

    # Set by _build_profiles; declared for clarity in the dataclass subclass.
    cat: object = None
    vendor: str = ""

    def fetch_models(self, *, api_key=None, base_url=None, timeout: float = 8.0):
        """Only this vendor's models.

        The default implementation returns every model the endpoint serves, which
        would put all ~2,400 OmniRoute models in each of the 24 vendor rows.
        """
        cat = self.cat
        if cat is None:
            return None
        # Live read (5-minute in-process cache); degrades to its own disk snapshot
        # when the router is unreachable. `fallback_models` is intentionally empty
        # (see the note in _build_profiles) so the snapshot is the sole offline source.
        catalog = _safe(lambda: cat.catalog(), None)
        if catalog is None or not catalog.models:
            catalog = _safe(lambda: cat.catalog_offline(), None)
        if catalog is None or not catalog.models:
            return None
        # `vendor_models` already filters to chat models AND collapses the alias
        # twins OmniRoute lists (`cl/x` + `cline/x`) so a model appears once.
        models = _safe(lambda: catalog.vendor_models(self.vendor), None) or []
        # Combos lead their row so the `auto/*` entry points are the first thing seen.
        if self.vendor == cat.COMBO_OWNED_BY:
            models.sort()
        return models or None

    def build_client_kwargs_extras(self, **context):
        """Attach the response hook that captures OmniRoute's chosen route.

        The route headers (`x-omniroute-model` / `x-omniroute-provider`) are the only
        reliable record of which upstream model a combo actually used; the SDK drops
        them, so they have to be read at the httpx layer.
        """
        capture = _capture_module()
        if capture is None:
            return {}
        return capture.client_kwargs_extras(base_url=str(context.get("base_url") or self.base_url or ""))


def register_vendors() -> list[str]:
    """Register every vendor profile; returns the slugs registered (for diagnostics)."""
    cat = _load_catalog_module()
    if cat is None:
        return []
    slugs = []
    for profile in _build_profiles(cat):
        register_provider(profile)
        slugs.append(profile.name)
    return slugs


_REGISTERED = register_vendors()
