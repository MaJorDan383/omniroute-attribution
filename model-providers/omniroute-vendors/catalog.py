"""Shared OmniRoute catalog access for the omniroute plugin components.

One `/v1/models` read feeds both components:

* ``omniroute-vendors`` (kind: model-provider) — one picker row per upstream
  vendor OmniRoute routes to, instead of a single 2,000-model ``om`` row.
* ``omniroute-attribution`` (general plugin) — the model -> vendor lookup used to
  label the footer appended to combo replies.

This file is loaded by explicit path from both components (see ``load()``), so it
never depends on either component's import machinery.

Nothing here raises into Hermes: a dead OmniRoute falls back to the on-disk
snapshot, then to an empty catalog, so provider discovery and reply delivery
never break because the router is down.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Bumped when this module's public surface changes: a copy cached in sys.modules by an
# earlier plugin load is re-executed rather than handed to newer caller code.
MODULE_VERSION = 1

# ── Configuration ──────────────────────────────────────────────────────────

DEFAULT_BASE_URL = "http://localhost:20128/v1"
BASE_URL_ENV_VARS = ("OMNIROUTE_BASE_URL", "HERMES_CUSTOM_OM_BASE_URL")
API_KEY_ENV_VARS = ("HERMES_CUSTOM_OM_API_KEY", "OMNIROUTE_API_KEY", "OM_API_KEY")

# One live read is ~1 MB but cheap; re-read after this long so a vendor enabled in
# OmniRoute appears without restarting Hermes.
CATALOG_TTL_SECONDS = 300.0
HTTP_TIMEOUT_SECONDS = 6.0

# OmniRoute tags every router/combo model with this `owned_by`. Combos are not an
# upstream vendor: they get their own picker row, and a reply that used one is
# exactly the reply that gets an attribution footer.
COMBO_OWNED_BY = "combo"

# Streamed chunks can carry a placeholder model id; never treat it as a real route.
PLACEHOLDER_MODEL_IDS = frozenset({"keepalive"})

# Vendor keys OmniRoute abbreviates, or that read badly title-cased.
VENDOR_DISPLAY_NAMES: dict[str, str] = {
    "cl": "Cline",
    "cline": "Cline",
    "cmd": "CommandCode",
    "command-code": "CommandCode",
    "kc": "Kilo Code",
    "kilocode": "Kilo Code",
    "gc": "Grok CLI",
    "grok-cli": "Grok CLI",
    "cx": "Codex",
    "codex": "Codex",
    "kr": "Kiro",
    "kiro": "Kiro",
    "gh": "GitHub",
    "github": "GitHub",
    "bzl": "BazaarLink",
    "bazaarlink": "BazaarLink",
    "cf": "Cloudflare AI",
    "cloudflare-ai": "Cloudflare AI",
    "cfp": "Cloudflare Playground",
    "cloudflare-playground": "Cloudflare Playground",
    "nous": "Nous Research",
    "nous-research": "Nous Research",
    "orcarouter": "OrcaRouter",
    "xkiro": "xKiro",
    "ds-web": "DeepSeek Web",
    "deepseek-web": "DeepSeek Web",
    "aihubmix": "AIHubMix",
    "AIHubMix": "AIHubMix",
    "agnes": "Agnes",
    "antigravity": "Antigravity",
    "gemini": "Google Gemini",
    "groq": "Groq",
    "mistral": "Mistral",
    "morph": "Morph",
    "nvidia": "NVIDIA NIM",
    "openrouter": "OpenRouter",
    "routeway": "Routeway",
    "combo": "OmniRoute Combos",
}


# ── Catalog model ──────────────────────────────────────────────────────────


# OmniRoute lists the same upstream model twice for most vendored providers: once
# under a short alias prefix (`cl/…`, `kc/…`, `nous/…`) and once under the full
# vendor key (`cline/…`, `kilocode/…`, `nous-research/…`). Both ids route to the
# same upstream, so every vendor row showed each model twice. `_vendor_listing`
# collapses each twin group to one id, preferring the full vendor key.
_NO_THINK_WRAPPER = "no-think/"


def _split_listing_id(model_id: str) -> tuple[str, str, str | None]:
    """`(wrapper, prefix, tail)` for an id: `no-think/gc/x` -> (`no-think/`, `gc`, `x`).

    `tail` is None for ids with no prefix at all (a bare combo like `Hand Picked`),
    which are never alias twins and are kept untouched.
    """
    wrapper = ""
    rest = model_id
    if rest.startswith(_NO_THINK_WRAPPER):
        wrapper = _NO_THINK_WRAPPER
        rest = rest[len(wrapper):]
    prefix, sep, tail = rest.partition("/")
    if not sep:
        return (wrapper, rest, None)
    return (wrapper, prefix, tail)


def _vendor_listing(ids: list[str], vendor: str) -> list[str]:
    """Alias/full-key twins collapsed to one id each, keeping catalog order.

    The survivor of a twin group is the id whose prefix IS the vendor key
    (`cline/anthropic/x` beats `cl/anthropic/x`); otherwise the longest prefix wins.
    Ids with no twin are returned unchanged and in their original position.
    """
    vendor_key = vendor.strip().lower()
    keep: dict[tuple[str, str], int] = {}
    ranks: dict[int, tuple[int, int]] = {}

    for index, model_id in enumerate(ids):
        wrapper, prefix, tail = _split_listing_id(model_id)
        if tail is None:
            keep[("", model_id)] = index
            continue
        key = (wrapper, tail)
        rank = (1 if prefix.lower() == vendor_key else 0, len(prefix))
        previous = keep.get(key)
        if previous is None:
            keep[key] = index
            ranks[index] = rank
        elif rank > ranks.get(previous, (0, 0)):
            ranks.pop(previous, None)
            keep[key] = index
            ranks[index] = rank

    survivors = set(keep.values())
    return [model_id for index, model_id in enumerate(ids) if index in survivors]


@dataclass(frozen=True)
class OmniModel:
    """One routable model on the OmniRoute catalog."""

    id: str
    vendor: str
    context_length: int | None = None
    supports_vision: bool = False
    supports_tools: bool = False
    supports_reasoning: bool = False
    output_modalities: tuple[str, ...] = ("text",)

    @property
    def listing_prefix(self) -> str:
        """The id's leading segment, excluding the `no-think/` wrapper (`cl` in `no-think/cl/x`)."""
        return _split_listing_id(self.id)[1]

    @property
    def listing_tail(self) -> str:
        """The id minus its prefix (`anthropic/claude-opus-5` in `cline/anthropic/claude-opus-5`)."""
        tail = _split_listing_id(self.id)[2]
        return self.id if tail is None else tail

    @property
    def is_combo(self) -> bool:
        return self.vendor == COMBO_OWNED_BY

    @property
    def is_chat(self) -> bool:
        """True when this model produces text — i.e. belongs in a chat model picker.

        OmniRoute's catalog also advertises image, video and speech models
        (`output_modalities: ['image']`, `['video']`, or TTS/STT endpoints). Hermes
        routes chat completions, so listing them promises a call the router rejects
        with 400.
        """
        return not self.output_modalities or "text" in self.output_modalities


@dataclass
class OmniCatalog:
    """A snapshot of OmniRoute's `/v1/models`."""

    models: dict[str, OmniModel] = field(default_factory=dict)
    fetched_at: float = 0.0
    source: str = "empty"  # "live" | "cached" | "disk" | "empty"
    _listing: dict[str, list[str]] | None = field(default=None, repr=False, compare=False)

    def vendors(self) -> dict[str, list[str]]:
        """Vendor -> its chat model ids in catalog order, combos included as `combo`.

        Alias/full-key twins (`cl/x` and `cline/x`) are collapsed so no vendor row
        lists the same upstream model twice.
        """
        if self._listing is not None:
            return {vendor: list(ids) for vendor, ids in self._listing.items()}

        grouped: dict[str, list[str]] = {}
        for model in self.models.values():
            if not model.is_chat:
                continue
            grouped.setdefault(model.vendor, []).append(model.id)

        self._listing = {
            vendor: _vendor_listing(ids, vendor) for vendor, ids in grouped.items()
        }
        return {vendor: list(ids) for vendor, ids in self._listing.items()}

    def vendor_models(self, vendor: str) -> list[str]:
        """One vendor's listing (deduped, chat-only) — the model picker's view of it."""
        return list(self.vendors().get(vendor) or [])

    def combos(self) -> set[str]:
        return {m.id for m in self.models.values() if m.is_combo}

    def vendor_of(self, model_id: str) -> str | None:
        """The upstream vendor serving `model_id`, or None when the id is unknown."""
        model = self.models.get(str(model_id or "").strip())
        return model.vendor if model else None

    def resolve_vendor(self, served_model: str) -> tuple[str | None, str]:
        """`(vendor, catalog_id)` for a model id as a provider reports it.

        A router's response carries the id its *upstream* used, which is often not
        the catalog id: OpenRouter reports `baidu/ernie-5.5:free` for the catalog's
        `openrouter/baidu/ernie-5.5:free`. Match exactly first, then by the longest
        catalog id that ends with the served id — the vendor prefix is what differs.
        """
        served = str(served_model or "").strip()
        if not served:
            return (None, "")

        model = self.models.get(served)
        if model is not None:
            return (model.vendor, model.id)

        # Suffix match: `openrouter/baidu/x:free` ends with `baidu/x:free`.
        best: tuple[str, str] | None = None
        needle = "/" + served
        for catalog_id, candidate in self.models.items():
            if catalog_id.endswith(needle) and (best is None or len(catalog_id) < len(best[1])):
                best = (candidate.vendor, catalog_id)
        if best is not None:
            return best

        return (None, served)

    def is_combo(self, model_id: str) -> bool:
        return self.vendor_of(model_id) == COMBO_OWNED_BY


# ── Endpoint + credential resolution ───────────────────────────────────────


def base_url() -> str:
    """OmniRoute's OpenAI-compatible base URL (env override, else localhost)."""
    for name in BASE_URL_ENV_VARS:
        value = str(os.environ.get(name, "") or "").strip()
        if value:
            return value.rstrip("/")
    return DEFAULT_BASE_URL


def api_key() -> str:
    """OmniRoute's bearer token, or '' (a localhost router often needs none)."""
    for name in API_KEY_ENV_VARS:
        value = str(os.environ.get(name, "") or "").strip()
        if value:
            return value
    return ""


# ── Fetching ───────────────────────────────────────────────────────────────


def _snapshot_path() -> Path:
    """On-disk snapshot so a restarted Hermes can map ids to vendors offline."""
    try:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    except Exception:
        home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
    return home / "cache" / "omniroute" / "catalog.json"


def _parse_models(payload: Any) -> dict[str, OmniModel]:
    """A `/v1/models` body (or our own snapshot) -> id-keyed catalog."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {}

    models: dict[str, OmniModel] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("id") or "").strip()
        if not model_id or model_id in PLACEHOLDER_MODEL_IDS:
            continue
        vendor = str(row.get("owned_by") or "").strip()
        if not vendor:
            # No owning vendor: use the id's namespace so the model stays reachable
            # under some row and the footer can still name something truthful.
            vendor = model_id.split("/", 1)[0]
        caps = row.get("capabilities")
        caps = caps if isinstance(caps, dict) else {}
        modalities = row.get("input_modalities")
        modalities = modalities if isinstance(modalities, list) else []
        outputs = row.get("output_modalities")
        outputs = tuple(str(o) for o in outputs) if isinstance(outputs, list) and outputs else ()
        context_length = row.get("context_length")
        models[model_id] = OmniModel(
            id=model_id,
            vendor=vendor,
            context_length=context_length if isinstance(context_length, int) and context_length > 0 else None,
            supports_vision=bool(caps.get("vision")) or ("image" in modalities),
            supports_tools=bool(caps.get("tool_calling")),
            supports_reasoning=bool(caps.get("reasoning")),
            output_modalities=outputs,
        )
    return models


def _fetch_live() -> dict[str, OmniModel]:
    """One `/v1/models` read. Raises on network/HTTP failure (callers swallow)."""
    request = urllib.request.Request(base_url() + "/models", method="GET")
    request.add_header("Accept", "application/json")
    key = api_key()
    if key:
        request.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        body = response.read()
    return _parse_models(json.loads(body.decode("utf-8")))


def _read_snapshot() -> dict[str, OmniModel]:
    try:
        return _parse_models(json.loads(_snapshot_path().read_text(encoding="utf-8")))
    except Exception:
        return {}


def _write_snapshot(models: dict[str, OmniModel]) -> None:
    """Persist a live read. Best-effort: a read-only home must not break a turn."""
    path = _snapshot_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {
                "id": m.id,
                "owned_by": m.vendor,
                "context_length": m.context_length,
                "input_modalities": ["text"] + (["image"] if m.supports_vision else []),
                # Persisted, NOT dropped: `is_chat` filters the snapshot path with this
                # field, so omitting it made every offline read advertise image/video
                # models (flux.1-*, agnes-image-*) as chat-completion rows.
                "output_modalities": list(m.output_modalities),
                "capabilities": {
                    "tool_calling": m.supports_tools,
                    "reasoning": m.supports_reasoning,
                    "vision": m.supports_vision,
                },
            }
            for m in models.values()
        ]
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"data": rows}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


_CACHE: OmniCatalog | None = None


def catalog_cached() -> "OmniCatalog | None":
    """The in-process catalog without ever touching the network.

    Hot-path callers (per-request middleware) must not perform I/O, so they read
    this and fall back to a heuristic rather than fetching.
    """
    return _CACHE


def catalog_offline() -> OmniCatalog:
    """The last on-disk snapshot, with NO network access.

    Provider discovery imports this plugin during startup, so the vendor list must
    come from disk: a blocking `/models` read here costs every launch its HTTP
    round-trip, and a router that is down at logon adds the full `HTTP_TIMEOUT_SECONDS`
    to gateway start (measured: 3.2s before the row list even exists).

    Seeds `_CACHE` (only when empty) with `fetched_at=0.0` so nothing else has to
    re-read the file, and so the two callers that matter keep working:

    * `catalog_cached()` — the attribution plugin's network-free combo check — now
      has a populated map at import instead of falling back to id shape, which would
      silently miss combos that are not named `auto/*` (e.g. `Hand Picked`).
    * `catalog()` — `fetched_at=0.0` is always older than `CATALOG_TTL_SECONDS`, so a
      snapshot NEVER satisfies a later live fetch. It also becomes the "keep serving
      the last good catalog" fallback when that fetch fails, which is exactly right.
    """
    global _CACHE
    if _CACHE is not None and _CACHE.models:
        return _CACHE
    models = _read_snapshot()
    snapshot = OmniCatalog(models=models, fetched_at=0.0, source="disk" if models else "empty")
    if models:
        _CACHE = snapshot
    return snapshot


def catalog(*, force_refresh: bool = False) -> OmniCatalog:
    """The current catalog: live when fresh/reachable, else the last good snapshot.

    Cached in-process for `CATALOG_TTL_SECONDS` so provider discovery, the picker
    and every footer lookup share a single network read.
    """
    global _CACHE
    now = time.time()

    if not force_refresh and _CACHE is not None and (now - _CACHE.fetched_at) < CATALOG_TTL_SECONDS:
        return _CACHE

    try:
        models = _fetch_live()
        if models:
            _write_snapshot(models)
            _CACHE = OmniCatalog(models=models, fetched_at=now, source="live")
            return _CACHE
    except Exception:
        pass

    # A failed refresh keeps serving the last good catalog instead of dropping
    # every vendor row mid-session.
    if _CACHE is not None and _CACHE.models:
        _CACHE = OmniCatalog(models=_CACHE.models, fetched_at=now, source="cached")
        return _CACHE

    models = _read_snapshot()
    _CACHE = OmniCatalog(models=models, fetched_at=now, source="disk" if models else "empty")
    return _CACHE


def warm() -> None:
    """Populate the in-process catalog once (import time / first picker open)."""
    try:
        catalog()
    except Exception:
        pass


def vendor_label(vendor: str) -> str:
    """Human label for an OmniRoute vendor key (`cl` -> Cline, `nvidia` -> NVIDIA NIM)."""
    return VENDOR_DISPLAY_NAMES.get(vendor, vendor.replace("-", " ").replace("_", " ").title())


def load() -> "Any":
    """Import this module once per process under a stable name, from either component."""
    name = "hermes_omniroute_catalog"
    module = sys.modules.get(name)
    if module is not None:
        return module
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve())
    if spec is None or spec.loader is None:
        raise ImportError("omniroute catalog is not importable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
