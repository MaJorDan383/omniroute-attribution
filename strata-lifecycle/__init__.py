"""Keep Strata usable from Hermes when nothing is serving.

Strata's engine is owned by its runtime (the desktop app's Start button, or
``strata runtime start``). When that instance is not up, Hermes' ``strata`` provider row
is a dead endpoint: every turn fails with a transport error and falls back to another
provider, which is silent and expensive. Two independent problems, two fixes:

1. **The catalog goes stale in the picker.** A ``providers.<slug>`` row only live-probes
   ``/v1/models`` when it is the current provider (or the caller asked for a refresh),
   and a stopped Strata answers nothing at all. Fix: mirror the served catalog into
   ``providers.strata.models`` whenever the server answers, so the picker is right
   whether Strata is up, down or between models.

2. **Nothing is listening.** ``pre_api_request`` fires before every real call; when the
   request targets Strata and the port is dead, start the saved profile with Strata's own
   documented ``strata runtime start`` (the same ``strata_control.runtime.start`` the
   desktop app's Start button runs), then wait for ``/health`` before letting the call go.

Design constraints carried over from the Unsloth lifecycle plugin, for the same reasons:

* ``pre_api_request`` is **abandoned** at ``plugins.hook_callback_timeout`` (30 s default),
  so the start path only spawns and polls a bounded window; the CLI child keeps working
  after the hook is abandoned.
* The spawn must never show a console window (see ``strata_launch.hidden_popen_kwargs``).
* Writes go through ``save_config`` and only when something changed, so a turn cannot
  churn ``config.yaml``.
* Everything is best-effort: a plugin that breaks a turn to tidy a picker is worse than a
  stale picker. Every entry point swallows its own exceptions.

Strata specifics this half encodes:

* ``/health`` is unauthenticated and 2 ms, and its ``service`` field is ``"strata"`` --
  that is how a port is identified as Strata rather than something else.
* ``/v1/unload`` frees VRAM but needs a JSON content type (Strata refuses a plain form
  POST so a random web page cannot unload the model); no ``Origin`` header means "not a
  browser", which is what we are.
* The served model id changes with whatever the app loaded last, and Hermes always asks
  for the configured default. So the sync also repoints ``providers.strata.model`` at the
  single served id when the configured one is gone -- otherwise every turn 404s.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)

MODULE_VERSION = 1

# ── defaults (all overridable through plugins.entries.strata-lifecycle.settings) ──
DEFAULT_PROVIDER = "strata"
DEFAULT_BASE_URL = "http://127.0.0.1:18500"
#: Strata's app default engine port (host/server/native-control.mjs, "18500+ range").
DEFAULT_PORT = 18500
DEFAULT_KEY_ENV = "STRATA_API_KEY"
#: Profile this plugin saves for an installed model when nothing startable exists. Named,
#: so it is obvious in `strata profile list` which profile the plugin created.
DEFAULT_PROVISION_PROFILE = "hermes"

# The hook is abandoned at the 30 s callback timeout; leave room for the call itself.
# Measured on this host: profile discovery 1.4 s + a spawn that returns instantly, so the
# wait dominates. A cold engine that needs longer keeps starting behind us (the CLI is its
# own process).
HEALTH_DEADLINE_S = 14.0
# Off the turn path, a CLI child plus a catalog read can be slow, but nothing like
# Unsloth's 43 s cold catalog: Strata answers /v1/models in ~2 ms once bound.
SYNC_TIMEOUT_S = 30.0
PROBE_TIMEOUT_S = 2.5
HEALTH_TIMEOUT_S = 0.6
# Unloading a 24-40 GB expert pack is a real teardown, not an HTTP formality.
UNLOAD_TIMEOUT_S = 200.0
# A broken profile must not spawn a child on every single turn.
START_BACKOFF_S = 120.0
# "Bound but not healthy yet" is remembered, so a foreign process squatting the port does
# not cost HEALTH_DEADLINE_S on every turn.
BOUND_UNHEALTHY_BACKOFF_S = 60.0
# A CLI call is ~0.4 s; discovery is cached so it never runs per turn.
PROFILE_TTL_S = 60.0

_STATE_LOCK = threading.Lock()
_LAST_FAILED_START = 0.0
_START_IN_FLIGHT = False
_SYNC_IN_FLIGHT = False
_UNLOAD_IN_FLIGHT = False
_LOAD_SYNC_DONE = threading.Event()
_LAST_START_ERROR = ""
_LAST_START_AT = 0.0
_BOUND_UNHEALTHY_UNTIL = 0.0
# turn_id -> True once a Strata request was seen for that turn (a fallback chain issues
# several pre_api_request calls per turn with different providers).
_TURN_SAW_STRATA: dict[str, bool] = {}
# dict, not set: trimming must evict OLDEST first.
_UNLOADED_TURNS: dict[str, bool] = {}
# session_id -> True while that session has Strata in use. The automatic unload fires only
# when THIS session then sends a turn on another provider; another chat/session switching
# its provider must not evict the model the Strata session is still using.
_SESSIONS_USING_STRATA: dict[str, bool] = {}
_MAX_TURN_TRACK = 128

_SETTINGS_CACHE: tuple[object, dict] | None = None
_API_KEY_CACHE: dict[str, tuple[object, str]] = {}
_HOME_CACHE: tuple[float, Path | None] | None = None
_PROFILE_CACHE: tuple[float, str] | None = None
_LAUNCHER = None
_CATALOG = None

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
_DESKTOP_APP_EXE = "strata-desktop.exe"
_TH32CS_SNAPPROCESS = 0x00000002
if os.name == "nt":  # pragma: no cover - platform specific
    import ctypes as _ct
    from ctypes import wintypes as _wt

    class _PROCESSENTRY32W(_ct.Structure):
        _fields_ = [
            ("dwSize", _wt.DWORD),
            ("cntUsage", _wt.DWORD),
            ("th32ProcessID", _wt.DWORD),
            ("th32DefaultHeapID", _ct.POINTER(_ct.c_ulong)),
            ("th32ModuleID", _wt.DWORD),
            ("cntThreads", _wt.DWORD),
            ("th32ParentProcessID", _wt.DWORD),
            ("pcPriClassBase", _ct.c_long),
            ("dwFlags", _wt.DWORD),
            ("szExeFile", _wt.WCHAR * 260),
        ]
else:
    _PROCESSENTRY32W = None  # type: ignore[assignment]

_PLUGIN_DIR = Path(__file__).resolve().parent
_RUNTIME_NAME = "_runtime.json"
_OVERRIDE_NAME = "_settings_override.json"
# The runtime-start child's own output. Strata's reason for refusing a start appears here
# and nowhere else, so a failed autostart can explain itself instead of reporting a timeout.
_START_LOG_NAME = "_strata_start.log"


# ─────────────────────────── shared modules, by path ───────────────────────────


def _by_path(filename: str):
    """Import a sibling module by file path.

    ``__init__`` is loaded under more than one name (``hermes_plugins.strata_lifecycle``
    in the gateway, by file path in the test harness), so a relative import is not
    dependable. Both modules are stdlib-only by design, which is what lets the dashboard
    half import the same code from a different process.
    """
    global _LAUNCHER
    if filename == "strata_launch.py" and _LAUNCHER is not None:
        return _LAUNCHER
    path = _PLUGIN_DIR / filename
    spec = importlib.util.spec_from_file_location("strata_lifecycle_" + filename[:-3], path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    if filename == "strata_launch.py":
        _LAUNCHER = mod
    return mod


def _launcher():
    return _by_path("strata_launch.py")


def _catalog_mod():
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = _by_path("strata_catalog.py")
    return _CATALOG


# ─────────────────────────── handoff files ───────────────────────────
# Hermes' config lock is a process-local RLock, so the agent and the dashboard writing
# config.yaml concurrently could each lose the other's change. The halves own ONE file
# each: _runtime.json (agent -> dashboard) and _settings_override.json (dashboard -> agent).


def _atomic_write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)
    except Exception:  # health: allow BLE001
        logger.debug("strata-lifecycle: could not write %s", path.name, exc_info=True)


def _file_sig(path: Path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _read_override() -> dict:
    try:
        raw = (_PLUGIN_DIR / _OVERRIDE_NAME).read_text(encoding="utf-8", errors="replace")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:  # health: allow BLE001
        return {}


def _publish_runtime(**fields) -> None:
    """Merge diagnostics into ``_runtime.json`` for the chip. Never raises."""
    try:
        path = _PLUGIN_DIR / _RUNTIME_NAME
        current: dict = {}
        try:
            existing = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(existing, dict):
                current = existing
        except Exception:  # health: allow BLE001
            current = {}
        current.update(fields)
        current["updated_at"] = time.time()
        _atomic_write_json(path, current)
    except Exception:  # health: allow BLE001
        logger.debug("strata-lifecycle: runtime publish failed", exc_info=True)


# ─────────────────────────── settings ───────────────────────────


def _config_sig():
    try:
        from hermes_cli.config import get_config_path

        st = Path(get_config_path()).stat()
        return (st.st_mtime_ns, st.st_size)
    except Exception:  # health: allow BLE001
        return None


def _settings() -> dict:
    """Plugin settings via the canonical read, with safe defaults.

    ``plugins.entries.<id>.settings`` is the documented home for plugin tunables, so no
    new config key is invented here. Memoized on ``config.yaml`` and the override file,
    because this runs before every API request.
    """
    global _SETTINGS_CACHE
    sig = (_config_sig(), _file_sig(_PLUGIN_DIR / _OVERRIDE_NAME))
    if _SETTINGS_CACHE is not None and _SETTINGS_CACHE[0] == sig:
        return dict(_SETTINGS_CACHE[1])
    out = _read_settings()
    override = _read_override()
    for key in ("unload_on_switch", "autostart"):
        if key in override:
            out[key] = _as_bool(override[key], default=out[key])
    _SETTINGS_CACHE = (sig, out)
    return dict(out)


def _read_settings() -> dict:
    out = {
        "provider": DEFAULT_PROVIDER,
        "base_url": DEFAULT_BASE_URL,
        "key_env": DEFAULT_KEY_ENV,
        "autostart": True,
        "sync_models": True,
        "unload_on_switch": True,
        "profile": "",
        "provision_profile": DEFAULT_PROVISION_PROFILE,
        "strata_home": "",
        "model": "",
    }
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
        entry = ((cfg.get("plugins") or {}).get("entries") or {}).get("strata-lifecycle") or {}
        user = entry.get("settings") if isinstance(entry, dict) else None
        if isinstance(user, dict):
            for key in out:
                if key in user and user[key] is not None:
                    out[key] = user[key]
        for flag in ("autostart", "sync_models", "unload_on_switch"):
            out[flag] = _as_bool(out[flag], default=True)
        # The provider block is the source of truth for the endpoint, so a user who
        # repointed providers.strata does not have to repoint the plugin too.
        prov = (cfg.get("providers") or {}).get(out["provider"]) or {}
        if isinstance(prov, dict):
            out["base_url"] = str(prov.get("base_url") or out["base_url"])
            out["key_env"] = str(prov.get("key_env") or out["key_env"])
            out["model"] = str(prov.get("model") or "")
    except Exception:  # health: allow BLE001 -- settings must never break a hook
        logger.debug("strata-lifecycle: settings read failed; using defaults", exc_info=True)
    return out


def _as_bool(value: object, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"false", "no", "0", "off", "disabled"}:
            return False
        if text in {"true", "yes", "1", "on", "enabled"}:
            return True
    return default


def _api_key(key_env: str) -> str:
    """The bearer token Strata expects (env first, then ``.env``), memoized on the file.

    A keyless Strata is legitimate (``--no-api-key``), so an empty result is a supported
    state, not an error: requests then go out without an Authorization header.
    """
    val = (os.environ.get(key_env) or "").strip()
    if val:
        return val
    try:
        from hermes_constants import get_hermes_home

        env_path = Path(get_hermes_home()) / ".env"
        try:
            st = env_path.stat()
            sig: object = (st.st_mtime_ns, st.st_size)
        except OSError:
            return ""
        cached = _API_KEY_CACHE.get(key_env)
        if cached is not None and cached[0] == sig:
            return cached[1]
        found = ""
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line.startswith(f"{key_env}="):
                    found = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
        _API_KEY_CACHE[key_env] = (sig, found)
        return found
    except Exception:  # health: allow BLE001
        logger.debug("strata-lifecycle: .env key read failed", exc_info=True)
    return ""


# ─────────────────────────── URL + HTTP helpers ───────────────────────────


def _host_port(base_url: str, *, want_root: bool = False):
    """``(host, port)`` for a base URL -- plus the root URL when *want_root*.

    One parser for every caller, so the port probed for openness and the root used for
    ``/health`` can never disagree. The root keeps any path prefix and the scheme's
    default port rather than inventing one.
    """
    from urllib.parse import urlparse

    raw = (base_url or "").strip()
    if raw and "//" not in raw:
        raw = f"http://{raw}"
    url = raw.rstrip("/")
    for suffix in ("/v1/chat/completions", "/v1", "/api"):
        if url.lower().endswith(suffix):
            url = url[: -len(suffix)]
            break
    try:
        parsed = urlparse(url)
        scheme = (parsed.scheme or "http").lower()
        host = parsed.hostname or "127.0.0.1"
        explicit = parsed.port
        path = (parsed.path or "").rstrip("/")
    except Exception:  # health: allow BLE001
        return ("127.0.0.1", DEFAULT_PORT, "http://127.0.0.1:%d" % DEFAULT_PORT) \
            if want_root else ("127.0.0.1", DEFAULT_PORT)

    if not want_root:
        return host, explicit or DEFAULT_PORT
    default_port = {"http": 80, "https": 443}.get(scheme, DEFAULT_PORT)
    port = explicit or default_port
    host_for_url = f"[{host}]" if ":" in host else host
    netloc = f"{host_for_url}:{explicit}" if explicit else host_for_url
    return host, port, f"{scheme}://{netloc}{path}"


def _api_root(base_url: str) -> str:
    """``base_url`` minus its OpenAI path suffix: the root the control routes live under.

    A provider row's ``base_url`` is the *inference* endpoint (``http://host:18500/v1``),
    but ``/health`` hangs off the root. Naive concatenation yields ``/v1/health``, which
    404s and reads as "server down" forever.
    """
    return _host_port(base_url, want_root=True)[2]


def _get(url: str, key: str, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        # HTTPError holds a socket; closing it explicitly avoids a descriptor leak on a
        # helper this hot.
        try:
            exc.close()
        except Exception:  # health: allow BLE001
            pass
        return exc.code, b""
    except Exception:  # health: allow BLE001 -- refused/timeout are both "not up"
        return 0, b""


def _json_get(url: str, key: str, timeout: float) -> object | None:
    status, body = _get(url, key, timeout)
    if status != 200 or not body:
        return None
    try:
        return json.loads(body.decode("utf-8", errors="replace"))
    except Exception:  # health: allow BLE001
        logger.debug("strata-lifecycle: JSON parse failed for %s", url, exc_info=True)
        return None


def _post_json(url: str, key: str, payload: dict | None, timeout: float) -> tuple[int, object]:
    """POST JSON. Strata's control routes require ``application/json`` from non-browsers."""
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"})
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:  # health: allow BLE001
                return resp.status, None
    except urllib.error.HTTPError as exc:
        body = None
        try:
            raw = exc.read()
            try:
                body = json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:  # health: allow BLE001
                body = None
        except Exception:  # health: allow BLE001
            body = None
        code = exc.code
        try:
            exc.close()
        except Exception:  # health: allow BLE001
            pass
        return code, body
    except Exception:  # health: allow BLE001
        return 0, None


def _health(base_url: str, key: str, timeout: float = HEALTH_TIMEOUT_S) -> dict | None:
    """Strata's own liveness route: ``{status: ok, service: strata, model, loaded, ...}``.

    ``service`` is the proof that this port is Strata and not some other OpenAI-shaped
    server, so a stale ``base_url`` is detected instead of silently trusted.
    """
    data = _json_get(f"{_api_root(base_url)}/health", key, timeout)
    if isinstance(data, dict) and data.get("service") == "strata":
        return data
    return None


def _health_ok(base_url: str, key: str, timeout: float = HEALTH_TIMEOUT_S) -> bool:
    return _health(base_url, key, timeout) is not None


def _v1_status(base_url: str, key: str, timeout: float = PROBE_TIMEOUT_S) -> dict | None:
    """``GET /v1/status``: loaded state, context, concurrency, activity (one call)."""
    data = _json_get(f"{_api_root(base_url)}/v1/status", key, timeout)
    return data if isinstance(data, dict) else None


def _live_catalog(base_url: str, key: str, timeout: float = SYNC_TIMEOUT_S) -> list | None:
    """The served catalog, or ``None`` when the server did not answer.

    ``None`` and ``[]`` mean different things: an empty list is a server that is up and
    reports no model (fully unloaded), which must NOT prune the declared picker list --
    a model id that is temporarily unloadable is still the right thing to ask for.
    """
    data = _json_get(f"{_api_root(base_url)}/v1/models", key, timeout)
    if not isinstance(data, dict):
        return None
    items = data.get("data")
    if not isinstance(items, list):
        return None
    return items


def _endpoint_candidates(base_url: str) -> list[str]:
    """Ports worth probing when the configured endpoint does not answer.

    Strata's app takes ``18500`` or the next free port in that range, while a headless
    ``strata runtime start`` serves whatever port the run config names (measured: 8080),
    so a stale ``base_url`` is a real failure mode -- the row keeps pointing at a port
    nothing serves while the model answers on another.
    """
    host, _port, root = _host_port(base_url, want_root=True)
    out = [root]
    for port in _launcher().PORT_CANDIDATES:
        cand = f"http://{host}:{port}"
        if cand not in out:
            out.append(cand)
    return out


def _first_healthy(base_url: str, key: str, timeout: float = HEALTH_TIMEOUT_S) -> str | None:
    """The answering root among the candidates, as a ``.../v1`` base URL, or ``None``.

    Socket first so a closed port costs microseconds; only an open port pays the HTTP probe.
    """
    launcher = _launcher()
    for root in _endpoint_candidates(base_url):
        host, port = _host_port(root)
        if not launcher.port_open(host, port, 0.12):
            continue
        if _health_ok(root, key, timeout):
            return root.rstrip("/") + "/v1"
    return None


def _adopt_endpoint(found: str, provider: str) -> str:
    """Point ``providers.<slug>.base_url`` at where Strata actually answers.

    Only for the same (loopback) host: repointing a remote URL on a port sweep would be a
    guess, not a fix. Returns the base URL to use for this turn either way.
    """
    settings = _settings()
    configured = str(settings.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
    if found.rstrip("/") == configured:
        return configured
    try:
        c_host, _c_port, _ = _host_port(configured, want_root=True)
        f_host, _f_port, _ = _host_port(found, want_root=True)
        if c_host.lower() not in _LOOPBACK_HOSTS or f_host.lower() != c_host.lower():
            return configured
        try:
            from hermes_cli.config import load_config, save_config
        except Exception:  # health: allow BLE001 -- no config writer in this process
            return found

        cfg = load_config()
        prov = (cfg.get("providers") or {}).get(provider)
        if not isinstance(prov, dict):
            return configured
        if str(prov.get("base_url") or "").rstrip("/") == found.rstrip("/"):
            return found
        prov["base_url"] = found
        cfg.setdefault("providers", {})[provider] = prov
        save_config(cfg)
        logger.info("strata-lifecycle: Strata answers on %s, not %s; providers.%s.base_url "
                    "repointed", found, configured, provider)
        _publish_runtime(detected_base_url=found, base_url=found)
        return found
    except Exception:  # health: allow BLE001 -- a config write failure must not break the turn
        logger.warning("strata-lifecycle: could not adopt %s", found, exc_info=True)
        return found


def _discover_endpoint(base_url: str, key: str) -> tuple[str, dict] | None:
    """Find the Strata server on a nearby port. Returns ``(root, health)`` or ``None``.

    Off the turn path only: each candidate is a socket probe plus a 0.6 s health call.
    """
    found = _first_healthy(base_url, key)
    if found:
        health = _health(found, key)
        if health is not None:
            return _api_root(found), health
    return None


# ─────────────────────────── install, profile, start ───────────────────────────


def _strata_home() -> Path | None:
    """Strata's install root, cached: a moved install is rare, a per-turn ``stat`` is not."""
    global _HOME_CACHE
    now = time.monotonic()
    if _HOME_CACHE is not None and (now - _HOME_CACHE[0]) < PROFILE_TTL_S:
        return _HOME_CACHE[1]
    explicit = ""
    try:
        explicit = str(_settings().get("strata_home") or "").strip()
    except Exception:  # health: allow BLE001
        explicit = ""
    home = _launcher().find_home(explicit)
    _HOME_CACHE = (now, home)
    return home


def _profile_entries(home: Path | None) -> list[dict]:
    """Saved profiles as ``strata profile list --output json`` reports them."""
    ok, payload = _launcher().run_cli_json(home, ["profile", "list", "--output", "json"],
                                           timeout=20.0)
    if not ok or not isinstance(payload, dict):
        return []
    return [p for p in (payload.get("profiles") or []) if isinstance(p, dict) and p.get("id")]


def _source_exists(entry: dict) -> bool:
    """Whether a profile's run config is actually on disk.

    A profile can outlive the run config it names (the Strata app's own ``app-1`` did,
    after its model was removed). Starting it fails with ``cannot read run config``, so it
    must not win selection over one that can start.
    """
    source = str(entry.get("source_config") or "").strip()
    if not source:
        return False
    try:
        return Path(source).is_file()
    except OSError:
        return False


def _pick_profile(entries: list[dict], configured: str = "") -> str:
    """Choose a profile to start: configured, the app's own, ours, or the only startable one."""
    if configured:
        return configured
    ids = [str(p.get("id")) for p in entries]
    startable = [str(p.get("id")) for p in entries if _source_exists(p)]
    app = [i for i in startable if i.lower().startswith("app")]
    if app:
        return app[0]
    if DEFAULT_PROVISION_PROFILE in startable:
        return DEFAULT_PROVISION_PROFILE
    if len(startable) == 1:
        return startable[0]
    if len(ids) == 1:
        return ids[0]          # even broken: its own error is the most truthful one
    return ""


def _installed_models(home: Path | None) -> list[dict]:
    """Installed run configs as ``strata models list --output json`` reports them."""
    ok, payload = _launcher().run_cli_json(home, ["models", "list", "--output", "json"],
                                           timeout=40.0)
    if not ok or not isinstance(payload, dict):
        return []
    out: list[dict] = []
    for entry in payload.get("models") or []:
        if not isinstance(entry, dict):
            continue
        source = str(entry.get("source_config") or "").strip()
        if source and Path(source).is_file():
            out.append(entry)
    return out


def _last_loaded_model() -> str:
    """What the Strata app loaded last, read from its own state (tie-break hint only).

    ``<profile>/.strata/data/native-host.json`` -> ``lastLoaded.model``. Read-only, and
    only consulted when several installed models exist: it mirrors what Strata's own UI
    had selected.
    """
    try:
        path = _launcher().real_profile() / ".strata" / "data" / "native-host.json"
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        loaded = data.get("lastLoaded") if isinstance(data, dict) else None
        return str((loaded or {}).get("model") or "") if isinstance(loaded, dict) else ""
    except Exception:  # health: allow BLE001
        return ""


def _selected_model(home: Path | None = None) -> dict | None:
    """The model to serve: Strata's current selection, not a saved profile.

    Order: the id ``providers.strata.model`` names (what Hermes last served), then the
    model the Strata app loaded last, then the first installed model whose components are
    present, then the first installed model.
    """
    models = _installed_models(home)
    if not models:
        return None
    try:
        want = str(_settings().get("model") or "").strip()
    except Exception:  # health: allow BLE001
        want = ""
    if want:
        for entry in models:
            if str(entry.get("id") or entry.get("name") or "") == want:
                return entry
    last = _last_loaded_model()
    if last:
        for entry in models:
            if str(entry.get("id") or entry.get("name") or "") == last:
                return entry
    present = [m for m in models if str(m.get("component_status") or "") == "present"]
    return (present or models)[0]


def _pin_own_profile(home: Path | None, name: str, source: str) -> str:
    """Point profile *name* at run config *source*, creating it when it does not exist.

    ``strata profile use-config NAME --from-config`` is Strata's documented way to move a
    saved profile onto another run config: when its selection changes (…-balanced ->
    …-compact) this plugin's profile follows it instead of the plugin refusing until a
    profile is made by hand.
    """
    entries = _profile_entries(home)
    existing = next((p for p in entries if str(p.get("id")) == name), None)
    if existing is not None and _source_exists(existing) \
            and str(existing.get("source_config") or "") == source:
        return name
    argv = (["profile", "use-config", name, "--from-config", source, "--output", "json"]
            if existing is not None else
            ["profile", "create", name, "--from-config", source, "--output", "json"])
    ok, _res = _launcher().run_cli_json(home, argv, timeout=40.0)
    if ok:
        logger.info("strata-lifecycle: profile %r -> %s (%s)", name, source, argv[1])
        return name
    for entry in _profile_entries(home):      # "create" refuses a name that already exists
        if str(entry.get("id")) == name and _source_exists(entry):
            return name
    return ""


def _provision_profile(home: Path | None, name: str) -> str:
    """Serve Strata's currently selected model without needing a saved profile.

    Finds the installed run config Strata would start (``strata models list``) and pins the
    plugin's own profile at it (``profile create``, or ``profile use-config`` when it
    already exists). So a machine that never opened the GUI -- or one whose app profile
    lost its run config -- can still start, and switching models in Strata is picked up.
    Returns the profile name, or ``""`` when no installed model exists.
    """
    model = _selected_model(home)
    if not model:
        return ""
    return _pin_own_profile(home, name, str(model.get("source_config") or ""))


def _discover_profile(home: Path | None = None) -> str:
    """Which saved profile to start.

    The plugin setting wins. Otherwise: the desktop app's own profile (``app-*``) when its
    run config is readable, then a profile this plugin provisioned, then the only startable
    profile. With nothing startable -- or when our own profile points at a model Strata no
    longer selects -- it binds the plugin profile to Strata's current selection. All through
    the documented ``strata profile``/``strata models`` CLI; never by parsing Strata's files.
    """
    global _PROFILE_CACHE
    try:
        configured = str(_settings().get("profile") or "").strip()
    except Exception:  # health: allow BLE001
        configured = ""
    if configured:
        return configured

    now = time.monotonic()
    if _PROFILE_CACHE is not None and (now - _PROFILE_CACHE[0]) < PROFILE_TTL_S:
        return _PROFILE_CACHE[1]

    home = home or _strata_home()
    entries = _profile_entries(home)
    profile = _pick_profile(entries)
    startable = {str(p.get("id")): str(p.get("source_config") or "")
                 for p in entries if _source_exists(p)}
    name = DEFAULT_PROVISION_PROFILE
    try:
        name = str(_settings().get("provision_profile") or name).strip() or name
    except Exception:  # health: allow BLE001
        pass

    if profile in startable:
        if profile == name:
            # Our own profile follows Strata's current selection.
            selected = _selected_model(home)
            source = str((selected or {}).get("source_config") or "")
            if source and source != startable[profile]:
                profile = _pin_own_profile(home, name, source) or profile
    else:
        provisioned = _provision_profile(home, name)
        if provisioned:
            profile = provisioned
            _publish_runtime(provisioned_profile=provisioned)
    _PROFILE_CACHE = (now, profile)
    return profile


def _wait_health(base_url: str, key: str, deadline_s: float) -> str | None:
    """Poll the candidates until one answers ``/health`` or the window closes."""
    deadline = time.monotonic() + deadline_s
    while True:
        found = _first_healthy(base_url, key)
        if found:
            return found
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.5)


def _start_server(home: Path | None, profile: str) -> bool:
    """Start the saved profile through Strata's own runtime. Returns False on spawn failure."""
    global _LAST_START_ERROR, _LAST_START_AT
    if not profile:
        _LAST_START_ERROR = ("no Strata model to start: no installed model found — install or "
                             "prepare one in Strata, or set "
                             "plugins.entries.strata-lifecycle.settings.profile")
        _LAST_START_AT = time.monotonic()
        _publish_runtime(server_up=False, last_start_error=_LAST_START_ERROR,
                         last_start_at=time.time())
        logger.warning("strata-lifecycle: %s", _LAST_START_ERROR)
        return False
    ok, error = _launcher().spawn_runtime_start(home, profile,
                                                log_path=_PLUGIN_DIR / _START_LOG_NAME)
    if not ok:
        _LAST_START_ERROR = error
        _LAST_START_AT = time.monotonic()
        _publish_runtime(server_up=False, last_start_error=error, last_start_at=time.time())
        logger.warning("strata-lifecycle: could not start profile %s: %s", profile, error)
        return False
    logger.info("strata-lifecycle: asked Strata to start profile %s", profile)
    _publish_runtime(last_spawn_at=time.time(), profile=profile, server_up=True,
                     last_start_error="")
    return True


def _ensure_running(base_url: str, key: str) -> str | None:
    """Make sure Strata answers; start the saved profile once if nothing is listening.

    Returns the base URL that actually answers (``None`` on failure). The answer can be on
    another port than the configured one: the app serves 18500+, a headless
    ``runtime start`` serves whatever port the run config names (8080 for a CLI-installed
    model). In that case the provider row is repointed so the next turn goes straight there.
    """
    global _LAST_FAILED_START, _START_IN_FLIGHT, _LAST_START_ERROR, _LAST_START_AT
    global _BOUND_UNHEALTHY_UNTIL
    provider = str(_settings().get("provider") or DEFAULT_PROVIDER)

    found = _first_healthy(base_url, key)
    if found:
        _BOUND_UNHEALTHY_UNTIL = 0.0
        return _adopt_endpoint(found, provider)

    host, port = _host_port(base_url)
    launcher = _launcher()

    if launcher.port_open(host, port):
        now = time.monotonic()
        if now < _BOUND_UNHEALTHY_UNTIL:
            logger.debug("strata-lifecycle: %s:%s was recently unhealthy; not waiting again",
                         host, port)
            return None
        found = _wait_health(base_url, key, HEALTH_DEADLINE_S)
        if found:
            _BOUND_UNHEALTHY_UNTIL = 0.0
            logger.info("strata-lifecycle: Strata finished starting on %s", found)
            return _adopt_endpoint(found, provider)
        _BOUND_UNHEALTHY_UNTIL = time.monotonic() + BOUND_UNHEALTHY_BACKOFF_S
        logger.warning("strata-lifecycle: %s:%s is bound but never became healthy; not "
                       "starting a duplicate", host, port)
        return None

    home = _strata_home()
    profile = _discover_profile(home)

    with _STATE_LOCK:
        if _START_IN_FLIGHT:
            starting = False
        # Backoff gates FAILED starts only: a server that came up and was stopped
        # afterwards (the desktop app's Stop, `runtime stop`) must start again at once.
        elif _LAST_FAILED_START and (time.monotonic() - _LAST_FAILED_START) < START_BACKOFF_S:
            logger.debug("strata-lifecycle: previous start failed recently; not retrying yet")
            return None
        else:
            _START_IN_FLIGHT = True
            starting = True

    if starting:
        try:
            if not _start_server(home, profile):
                with _STATE_LOCK:
                    _LAST_FAILED_START = time.monotonic()
                return None
        finally:
            with _STATE_LOCK:
                _START_IN_FLIGHT = False

    found = _wait_health(base_url, key, HEALTH_DEADLINE_S)
    if found:
        with _STATE_LOCK:
            _LAST_FAILED_START = 0.0
        _LAST_START_ERROR = ""
        _publish_runtime(server_up=True, last_start_error="")
        logger.info("strata-lifecycle: Strata is up on %s", found)
        return _adopt_endpoint(found, provider)

    with _STATE_LOCK:
        _LAST_FAILED_START = time.monotonic()
    # Strata's own reason, when the child already printed one ("cannot read run config",
    # "the port is held"). Without it the chip can only say "did not answer", which is
    # true and useless.
    tail = _launcher().read_tail(_PLUGIN_DIR / _START_LOG_NAME)
    _LAST_START_ERROR = ("started profile %s, but /health did not answer within %.0fs"
                         % (profile or "?", HEALTH_DEADLINE_S))
    if tail:
        _LAST_START_ERROR += f" ({tail})"
    _LAST_START_AT = time.monotonic()
    _publish_runtime(server_up=False, last_start_error=_LAST_START_ERROR,
                     last_start_at=time.time())
    logger.warning("strata-lifecycle: Strata did not answer on %s within %ss",
                   base_url, HEALTH_DEADLINE_S)
    return None


# ─────────────────────────── catalog sync ───────────────────────────


def _declared_ids(cfg: dict, provider: str) -> list[str]:
    """Every model id the provider block declares, in any of the three supported shapes.

    Blank and non-string ids are dropped: a ``models:`` list of dicts can carry an entry
    without a usable ``id``, and writing ``""`` back would invent a model.
    """
    prov = (cfg.get("providers") or {}).get(provider)
    models = (prov or {}).get("models") if isinstance(prov, dict) else None
    ids: list[str] = []
    if isinstance(models, dict):
        ids = [k for k in models if isinstance(k, str)]
    elif isinstance(models, list):
        for entry in models:
            if isinstance(entry, str):
                ids.append(entry)
            elif isinstance(entry, dict):
                mid = entry.get("id")
                if isinstance(mid, str):
                    ids.append(mid)
    elif isinstance(models, str) and models.strip():
        ids = models.split(",")
    return [mid.strip() for mid in ids if mid and mid.strip()]


def _sync_models(base_url: str, key: str, provider: str,
                 timeout: float = SYNC_TIMEOUT_S) -> int:
    """Mirror the served catalog into ``providers.<slug>``. Returns the count written.

    Why the declaration and not discovery: a ``providers:`` row live-probes only when it
    is current (or on an explicit refresh), so a stopped Strata leaves the picker showing
    a stale subset. Keeping ``models:`` in sync makes the picker right in every state,
    and Hermes still prefers a live read whenever it can get one.

    Strata serves ONE model at a time, so the default follows the server: when the
    configured ``model`` is not in the live catalog, it is repointed at the single served
    id. Leaving it stale means every turn sends an id the server answers 404 for --
    ``model_not_found`` -- and Hermes falls back to another provider without saying so.
    """
    live = _live_catalog(base_url, key, timeout)
    if not live:
        logger.debug("strata-lifecycle: no catalog to sync (server down, or nothing loaded)")
        return 0

    catalog = _catalog_mod()
    chat = catalog.chat_ids(live)
    if not chat:
        logger.debug("strata-lifecycle: catalog has no chat model; leaving the picker alone")
        return 0
    hidden = [i.get("id") for i in live if isinstance(i, dict) and i.get("id") not in chat]
    if hidden:
        logger.info("strata-lifecycle: hiding %d non-chat model(s): %s",
                    len(hidden), ", ".join(str(x) for x in hidden[:4]))
    served_ctx = catalog.context_of(live, chat[0])

    try:
        from hermes_cli.config import load_config, save_config

        cfg = load_config()
        prov = (cfg.get("providers") or {}).get(provider)
        if not isinstance(prov, dict):
            logger.debug("strata-lifecycle: providers.%s missing; nothing to sync", provider)
            return 0

        declared = _declared_ids(cfg, provider)
        existing = prov.get("models")
        metadata = existing if isinstance(existing, dict) else {}

        # Keep the existing order for survivors, append arrivals.
        ordered = [mid for mid in declared if mid in set(chat)]
        ordered += [mid for mid in chat if mid not in set(ordered)]

        configured = str(prov.get("model") or "").strip()
        new_default = ""
        if configured not in ordered:
            new_default = ordered[0]
            logger.warning("strata-lifecycle: providers.%s.model %r is not served; "
                           "repointing it at %r", provider, configured, new_default)

        ctx_changed = False
        if served_ctx >= 8000 and prov.get("context_length") != served_ctx:
            ctx_changed = True

        same = (set(declared) == set(ordered) and prov.get("models_discovered") is True
                and not new_default and not ctx_changed)
        if same:
            _publish_runtime(catalog_count=len(ordered), last_sync_at=time.time(),
                             served_context=served_ctx)
            return 0

        # Strata serves one model at a time and its id changes with the build (…-balanced ->
        # …-compact). The route's per-model metadata (reasoning_efforts above all) belongs to
        # the engine family, not the id, so it follows the repointed default instead of being
        # dropped -- dropping it brings back the 400 "Unexpected reasoning effort".
        carried: dict = {}
        for mid in declared:
            entry_meta = metadata.get(mid)
            if isinstance(entry_meta, dict) and entry_meta:
                carried = entry_meta
                break
        prov["models"] = {
            mid: (dict(metadata[mid]) if isinstance(metadata.get(mid), dict) and metadata.get(mid)
                  else ({} if mid == configured else dict(carried)))
            for mid in ordered
        }
        prov["models_discovered"] = True
        # The declared map is curated (chat-only), so runtime enumeration must not put the
        # hidden ids straight back into the picker.
        if prov.get("discover_models") is not False:
            prov["discover_models"] = False
        if new_default:
            prov["model"] = new_default
        if ctx_changed:
            prov["context_length"] = served_ctx
        cfg.setdefault("providers", {})[provider] = prov
        save_config(cfg)
        logger.info("strata-lifecycle: synced %d model(s) into providers.%s (context %s)",
                    len(ordered), provider, served_ctx or "unstated")
        _publish_runtime(catalog_count=len(ordered), last_sync_at=time.time(),
                         served_context=served_ctx, default_model=ordered[0])
        return len(ordered)
    except Exception:  # health: allow BLE001 -- a sync failure must never break a turn
        logger.warning("strata-lifecycle: model sync failed", exc_info=True)
        return 0


def _schedule_background_sync(base_url: str, key: str, provider: str) -> None:
    """One catalog sync on a daemon thread, coalescing repeats."""
    global _SYNC_IN_FLIGHT
    with _STATE_LOCK:
        if _SYNC_IN_FLIGHT:
            return
        _SYNC_IN_FLIGHT = True

    def _run() -> None:
        global _SYNC_IN_FLIGHT
        try:
            _sync_models(base_url, key, provider, timeout=SYNC_TIMEOUT_S)
        finally:
            with _STATE_LOCK:
                _SYNC_IN_FLIGHT = False

    try:
        threading.Thread(target=_run, name="strata-lifecycle-sync", daemon=True).start()
    except Exception:  # health: allow BLE001
        with _STATE_LOCK:
            _SYNC_IN_FLIGHT = False
        logger.debug("strata-lifecycle: could not schedule sync", exc_info=True)


# ─────────────────────────── ownership + unload ───────────────────────────


def _desktop_app_pid() -> int:
    """PID of ``strata-desktop.exe``, or 0 when the app is not running.

    A direct Toolhelp snapshot rather than a ``tasklist`` subprocess: shelling out costs
    ~480 ms on this host, far too much for something consulted around a turn. The walk is
    a few milliseconds and spawns nothing.

    While the app runs it owns the runtime and its model, which is the signal that stops
    an *automatic* unload from interrupting normal Strata use.
    """
    if os.name != "nt":
        try:
            out = subprocess.run(["ps", "-A", "-o", "pid=,comm="],
                                 capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                parts = line.split(None, 1)
                if len(parts) != 2 or not parts[0].isdigit():
                    continue
                name = parts[1].strip().rsplit("/", 1)[-1].lower()
                if name in (_DESKTOP_APP_EXE, "strata-desktop"):
                    return int(parts[0])
        except Exception:  # health: allow BLE001
            logger.debug("strata-lifecycle: POSIX app probe failed", exc_info=True)
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snap == wintypes.HANDLE(-1).value or not snap:
            return 0
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            found = 0
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() == _DESKTOP_APP_EXE:
                    found = int(entry.th32ProcessID)
                    break
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
            return found
        finally:
            k32.CloseHandle(snap)
    except Exception:  # health: allow BLE001
        logger.debug("strata-lifecycle: desktop app probe failed", exc_info=True)
    return 0


def _unload_resident(base_url: str, key: str) -> bool:
    """Free the served model's VRAM with ``POST /v1/unload``. Returns True when freed.

    Strata answers 409 (``ModelBusy``) while a request is running or queued: that is a
    refusal, not a failure, and the caller must not treat it as one.
    """
    status, body = _post_json(f"{_api_root(base_url)}/v1/unload", key, {}, UNLOAD_TIMEOUT_S)
    if status == 200:
        state = body.get("status") if isinstance(body, dict) else ""
        logger.info("strata-lifecycle: unloaded the Strata model (status=%s)", state or "?")
        _publish_runtime(last_unload_at=time.time(), model="")
        return True
    if status == 409:
        logger.info("strata-lifecycle: unload refused -- a request is running")
    else:
        logger.debug("strata-lifecycle: unload answered %s", status)
    return False


def _schedule_unload(base_url: str, key: str) -> None:
    """Coalesced background unload, off the turn path."""
    global _UNLOAD_IN_FLIGHT
    with _STATE_LOCK:
        if _UNLOAD_IN_FLIGHT:
            return
        _UNLOAD_IN_FLIGHT = True

    def _run() -> None:
        global _UNLOAD_IN_FLIGHT
        try:
            # The desktop-app guard lives here, off the turn path: while the app owns the
            # runtime its model is the app's to manage, and an unprompted eviction would
            # interrupt a conversation in the app.
            if _desktop_app_pid():
                logger.debug("strata-lifecycle: desktop app is running; not unloading")
            else:
                live = _first_healthy(base_url, key) or base_url
                _unload_resident(live, key)
        finally:
            with _STATE_LOCK:
                _UNLOAD_IN_FLIGHT = False

    try:
        threading.Thread(target=_run, name="strata-lifecycle-unload", daemon=True).start()
    except Exception:  # health: allow BLE001
        with _STATE_LOCK:
            _UNLOAD_IN_FLIGHT = False
        logger.debug("strata-lifecycle: could not schedule unload", exc_info=True)


def _trim_turn_track_locked() -> None:
    """Bound the turn trackers. Caller holds ``_STATE_LOCK``.

    Both are keyed by turn id and would otherwise grow for the life of the process.
    Insertion order is iteration order, so dropping the first key drops the oldest.
    """
    while len(_TURN_SAW_STRATA) > _MAX_TURN_TRACK:
        _TURN_SAW_STRATA.pop(next(iter(_TURN_SAW_STRATA)), None)
    while len(_UNLOADED_TURNS) > _MAX_TURN_TRACK:
        _UNLOADED_TURNS.pop(next(iter(_UNLOADED_TURNS)), None)
    while len(_SESSIONS_USING_STRATA) > _MAX_TURN_TRACK:
        _SESSIONS_USING_STRATA.pop(next(iter(_SESSIONS_USING_STRATA)), None)


# ─────────────────────────── hooks ───────────────────────────


def _provider_matches(provider: str | None, base_url: str | None, target: str,
                      target_url: str) -> bool:
    """Does this request belong to the Strata provider?

    Match the slug, and also the endpoint: a ``model.provider: custom`` launch pointed at
    Strata should still get the server started.
    """
    if (provider or "").strip().lower() == target.lower():
        return True
    try:
        from urllib.parse import urlparse

        a = urlparse((base_url or "").strip())
        b = urlparse(target_url.strip())
        if not (a.hostname and b.hostname):
            return False
        host_a, host_b = a.hostname.lower(), b.hostname.lower()
        same_host = (host_a == host_b
                     or (host_a in _LOOPBACK_HOSTS and host_b in _LOOPBACK_HOSTS))
        return same_host and a.port == b.port
    except Exception:  # health: allow BLE001
        return False


def _mentions_endpoint(text: str, root: str) -> bool:
    """Does a transport error message name this endpoint?

    Real clients spell it ``host='127.0.0.1', port=18500`` (httpx) or as a bare URL, so
    testing only for the contiguous ``host:port`` misses the common case and the hook
    would silently never fire.
    """
    if not text or not root:
        return False
    if root in text:
        return True
    try:
        from urllib.parse import urlparse

        parsed = urlparse(root)
        host = (parsed.hostname or "").lower()
        port = str(parsed.port or "")
    except Exception:  # health: allow BLE001
        return False
    low = text.lower()
    return bool(host) and bool(port) and host in low and port in low


_TRANSPORT_MARKERS = ("ConnectionError", "ConnectionRefused", "ConnectError",
                      "APIConnectionError", "Timeout", "URLError", "OSError",
                      "NewConnectionError", "RemoteDisconnected", "ConnectTimeout")


def _declared_model_ids(provider: str) -> list[str]:
    """The ids ``providers.<slug>`` declares, for identifying a failure by its model."""
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
    except Exception:  # health: allow BLE001
        return []
    return _declared_ids(cfg, provider)


def _is_our_failure(provider: str, model: str, message: str, root: str,
                    slug: str) -> bool:
    """Does this failed call belong to the Strata provider?

    Three independent signals, because each one alone misses the common case:

    1. the provider slug is ours;
    2. the model id is one ``providers.strata`` declares -- required in practice, because a
       named custom provider row is handed to the transport as ``provider="custom"``;
    3. the message names our endpoint -- the only signal left for a
       ``model.provider: custom`` launch with a model id we have never seen.

    A connection *timeout* strings out of httpx as ``timed out``, naming nothing, which is
    why (2) has to exist: without it every real timeout was declined and the user got the
    bare transport verdict this hook is supposed to explain.
    """
    if (provider or "").strip().lower() == slug.lower():
        return True
    wanted = (model or "").strip()
    if wanted and wanted in _declared_model_ids(slug):
        return True
    return _mentions_endpoint(message, root)


def on_transform_api_error_classification(**kwargs):
    """Explain a failed local Strata call instead of a bare connection error.

    Core maps transport failures to ``timeout`` (``_V_TIMEOUT``, no hint overrides), so
    returning that same reason cannot change recovery behaviour -- this only adds an
    actionable message. Declines unless the failure is transport-level AND belongs to this
    provider: this hook REPLACES the built-in verdict, so a wrong guess for someone else's
    provider would silently change their retry behaviour.
    """
    try:
        if kwargs.get("status_code"):
            return None                      # never override an HTTP-level verdict

        error = kwargs.get("error")
        error_type = str(kwargs.get("error_type") or "")
        message = str(kwargs.get("error_message") or "")
        transport = isinstance(error, (ConnectionError, TimeoutError, OSError)) or any(
            marker in error_type for marker in _TRANSPORT_MARKERS)
        if not transport:
            return None

        settings = _settings()
        provider = str(settings.get("provider") or DEFAULT_PROVIDER)
        root = _api_root(str(settings.get("base_url") or DEFAULT_BASE_URL))
        if not _is_our_failure(str(kwargs.get("provider") or ""), str(kwargs.get("model") or ""),
                               message, root, provider):
            return None                      # not our endpoint: stay out of the way
        host_port = root.split("://", 1)[-1]

        if settings.get("autostart") is False:
            why = "autostart is disabled (plugins.entries.strata-lifecycle.settings.autostart)"
        elif _LAST_START_ERROR and (time.monotonic() - _LAST_START_AT) < 600:
            why = f"the last start attempt failed: {_LAST_START_ERROR}"
        else:
            why = "it is not running and did not start"

        return {
            "reason": "timeout",             # mirrors the built-in transport verdict
            "retryable": True,
            "message": (f"Strata backend at {host_port} is unreachable — {why}. "
                        f"Start Strata (or a model in the Strata app), or use the Strata "
                        f"statusbar chip to check it."),
        }
    except Exception:  # health: allow BLE001 -- classification hooks must never raise
        logger.debug("strata-lifecycle: error classification declined", exc_info=True)
        return None


def on_pre_api_request(**kwargs) -> None:
    """Start Strata (if needed) before the call; unload it once the user moves away."""
    try:
        settings = _settings()
        provider = str(settings.get("provider") or DEFAULT_PROVIDER)
        base_url = str(settings.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        turn_id = str(kwargs.get("turn_id") or "")
        session_id = str(kwargs.get("session_id") or "")
        key = _api_key(str(settings.get("key_env") or DEFAULT_KEY_ENV))

        if not _provider_matches(kwargs.get("provider"), kwargs.get("base_url"), provider,
                                 base_url):
            # A turn on another provider. Unload only when THIS turn never used Strata (so
            # a mid-turn fallback cannot yank the model the same turn is about to retry on)
            # AND this session is the one that had Strata in use. Changing the provider in
            # another session or chat must not evict the model that session still uses.
            if settings.get("unload_on_switch") is not False and turn_id and session_id:
                fire = False
                with _STATE_LOCK:
                    if (not _TURN_SAW_STRATA.get(turn_id, False)
                            and session_id in _SESSIONS_USING_STRATA
                            and turn_id not in _UNLOADED_TURNS):
                        _SESSIONS_USING_STRATA.pop(session_id, None)
                        _UNLOADED_TURNS[turn_id] = True
                        fire = True
                    _trim_turn_track_locked()
                if fire:
                    _schedule_unload(base_url, key)
            return

        with _STATE_LOCK:
            if turn_id:
                _TURN_SAW_STRATA[turn_id] = True
                _UNLOADED_TURNS.pop(turn_id, None)
            if session_id:
                _SESSIONS_USING_STRATA[session_id] = True
            _trim_turn_track_locked()
        if kwargs.get("retry_count") not in (0, None):
            # A retry already has a warm (or known-dead) server; skip the probe.
            return

        effective = base_url
        if settings.get("autostart") is not False:
            found = _ensure_running(base_url, key)
            if not found:
                return  # the turn will fail; the classification hook explains it
            effective = found

        if settings.get("sync_models") is not False:
            # OFF the turn path: pre_api_request is abandoned at the hook timeout, and the
            # picker reads config on its own schedule, so the catalog can land a moment
            # later without delaying the user's call.
            _schedule_background_sync(effective, key, provider)
    except Exception:  # health: allow BLE001 -- hooks must fail open
        logger.warning("strata-lifecycle: pre_api_request failed", exc_info=True)


def _background_initial_sync() -> None:
    """One-shot probe + sync at plugin load, off the load path.

    Deliberately does NOT start the server: a plain Hermes boot must not grab VRAM for a
    provider the user may never select. It does look one port over, because Strata's app
    picks ``18500+`` and a stale ``base_url`` is worth reporting before the first turn.
    """
    if _LOAD_SYNC_DONE.is_set():
        return
    _LOAD_SYNC_DONE.set()
    try:
        settings = _settings()
        if settings.get("sync_models") is False:
            return
        base_url = str(settings.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        key = _api_key(str(settings.get("key_env") or DEFAULT_KEY_ENV))
        found = _discover_endpoint(base_url, key)
        if found is None:
            return
        root, health = found
        if root != _api_root(base_url):
            logger.info("strata-lifecycle: Strata answers on %s, not the configured %s",
                        root, base_url)
            _publish_runtime(detected_base_url=root, server_up=True,
                             model=str(health.get("model") or ""))
        _schedule_background_sync(root + "/v1", key,
                                 str(settings.get("provider") or DEFAULT_PROVIDER))
    except Exception:  # health: allow BLE001
        logger.debug("strata-lifecycle: initial sync failed", exc_info=True)


def register(ctx) -> None:
    """Register the hooks and kick the one-shot catalog probe."""
    ctx.register_hook("pre_api_request", on_pre_api_request)
    ctx.register_hook("transform_api_error_classification",
                      on_transform_api_error_classification)
    try:
        threading.Thread(target=_background_initial_sync, name="strata-lifecycle-sync",
                         daemon=True).start()
    except Exception:  # health: allow BLE001
        logger.debug("strata-lifecycle: could not start initial sync thread", exc_info=True)
    logger.info("strata-lifecycle registered (v%s, py%s)", MODULE_VERSION,
                sys.version.split()[0])
