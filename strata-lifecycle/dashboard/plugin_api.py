"""Strata lifecycle — dashboard backend for the residency chip.

Mounted at ``/api/plugins/strata-lifecycle/*`` (manifest.json -> ``"api"``).

The agent half (``../../__init__.py``) owns autostart, catalog sync and the automatic
unload-on-provider-switch. This half serves the chip and performs the two destructive or
long-running actions a user asks for by hand:

Routes
------
- ``GET  /status``    backend liveness, served model, ownership, catalog, diagnostics
- ``POST /load``      load the model now (starts the saved profile first if nothing serves)
- ``POST /unload``    free VRAM now (Strata answers 409 while a request is running)
- ``POST /settings``  toggle ``unload_on_switch`` / ``autostart``

Design notes that matter:

* ``/status`` probes ``/health`` then ``/v1/status`` -- two local calls (~2 ms each). It
  deliberately does NOT read ``/v1/models`` on every poll: the model list comes from
  ``providers.strata.models`` (which the agent half keeps in sync), so the menu works with
  Strata closed *and* cannot disagree with what Hermes will request.
* Loading a real expert pack takes minutes, so ``/load`` accepts the work, returns, and
  reports progress through ``/status`` (``busy.phase``: starting -> waiting -> loading ->
  done). ``done`` means ``/v1/status`` reports the model loaded, not that a 200 came back.
* Hermes' config lock is a process-local RLock, so this process never writes config.yaml.
  The chip's toggles go to ``_settings_override.json``, which the agent half merges over
  its config defaults; diagnostics come the other way through ``_runtime.json``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

router = APIRouter()

_PLUGIN_ID = "strata-lifecycle"
_DEFAULT_BASE_URL = "http://127.0.0.1:18500"
_DEFAULT_KEY_ENV = "STRATA_API_KEY"
_PROBE_TIMEOUT = 2.5
# A backend that is binding (or loading weights) accepts the socket but does not answer,
# so an HTTP probe costs the whole timeout on every poll. Probe the socket first and keep
# the health call short: the chip polls at 1 s while something is starting.
_HEALTH_TIMEOUT = 0.6
_STATE_TIMEOUT = 1.5
# Strata's unload drains a request queue before it frees VRAM.
_UNLOAD_TIMEOUT = 200.0
# A cold model load is minutes; the route accepts and returns, the worker gets the budget.
_LOAD_TIMEOUT = 900.0

_PLUGIN_DIR = Path(__file__).resolve().parent.parent
_OVERRIDE_NAME = "_settings_override.json"
_RUNTIME_NAME = "_runtime.json"

_BUSY_LOCK = threading.Lock()
_BUSY: dict[str, Any] = {"loading": False, "phase": "", "target": "", "error": "",
                         "since": 0.0, "warning": ""}
_WORKER_IN_FLIGHT = False

_SETTINGS_CACHE: dict | None = None
_SETTINGS_AT = 0.0
_SETTINGS_TTL = 2.0
_APP_PID_CACHE: tuple[float, int] = (0.0, 0)
_APP_PID_TTL = 10.0
_LAUNCHER = None
_CATALOG = None


# ── shared modules, by path (the dashboard may not import the plugin package) ──


def _module(filename: str):
    path = _PLUGIN_DIR / filename
    name = "strata_lifecycle_dash_" + filename[:-3]
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _launcher():
    global _LAUNCHER
    if _LAUNCHER is None:
        _LAUNCHER = _module("strata_launch.py")
    return _LAUNCHER


def _catalog_mod():
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = _module("strata_catalog.py")
    return _CATALOG


# ── small helpers ────────────────────────────────────────────────────────────


def _hermes_home() -> Path:
    """This profile's Hermes home, resolved without trusting inherited env first."""
    env = (os.environ.get("HERMES_HOME") or "").strip()
    if env and Path(env).is_dir():
        return Path(env)
    local = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local and (Path(local) / "hermes").is_dir():
        return Path(local) / "hermes"
    return Path.home() / ".hermes"


def _read_json_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:  # health: allow BLE001
        return {}


def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _as_bool(value: Any, default: bool) -> bool:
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


def _load_config() -> dict:
    """Hermes config, through the canonical reader when this process can import it."""
    try:
        from hermes_cli.config import load_config_readonly

        return load_config_readonly() or {}
    except Exception:  # health: allow BLE001
        pass
    try:
        import yaml

        path = _hermes_home() / "config.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:  # health: allow BLE001
        return {}


def _settings() -> dict:
    global _SETTINGS_CACHE, _SETTINGS_AT
    now = time.monotonic()
    if _SETTINGS_CACHE is not None and (now - _SETTINGS_AT) < _SETTINGS_TTL:
        return dict(_SETTINGS_CACHE)
    out = {"provider": "strata", "base_url": _DEFAULT_BASE_URL, "key_env": _DEFAULT_KEY_ENV,
           "autostart": True, "sync_models": True, "unload_on_switch": True,
           "profile": "", "strata_home": ""}
    cfg = _load_config()
    entry = ((cfg.get("plugins") or {}).get("entries") or {}).get(_PLUGIN_ID) or {}
    user = entry.get("settings") if isinstance(entry, dict) else None
    if isinstance(user, dict):
        for key in out:
            if key in user and user[key] is not None:
                out[key] = user[key]
    for flag in ("autostart", "sync_models", "unload_on_switch"):
        out[flag] = _as_bool(out[flag], True)
    prov = (cfg.get("providers") or {}).get(out["provider"]) or {}
    if isinstance(prov, dict):
        out["base_url"] = str(prov.get("base_url") or out["base_url"])
        out["key_env"] = str(prov.get("key_env") or out["key_env"])
    override = _read_json_file(_PLUGIN_DIR / _OVERRIDE_NAME)
    for flag in ("unload_on_switch", "autostart"):
        if flag in override:
            out[flag] = _as_bool(override[flag], out[flag])
    _SETTINGS_CACHE, _SETTINGS_AT = out, now
    return dict(out)


def _api_key(key_env: str) -> str:
    val = (os.environ.get(key_env) or "").strip()
    if val:
        return val
    try:
        path = _hermes_home() / ".env"
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith(f"{key_env}="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:  # health: allow BLE001
        pass
    return ""


def _api_root(base_url: str) -> str:
    raw = (base_url or "").strip()
    if raw and "//" not in raw:
        raw = "http://" + raw
    url = raw.rstrip("/")
    for suffix in ("/v1/chat/completions", "/v1", "/api"):
        if url.lower().endswith(suffix):
            url = url[: -len(suffix)]
            break
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = parsed.hostname or "127.0.0.1"
    path = (parsed.path or "").rstrip("/")
    host_for_url = f"[{host}]" if ":" in host else host
    netloc = f"{host_for_url}:{parsed.port}" if parsed.port else host_for_url
    return f"{scheme}://{netloc}{path}"


def _get(url: str, key: str, timeout: float = _PROBE_TIMEOUT) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:  # health: allow BLE001
            pass
        return exc.code, b""
    except Exception:  # health: allow BLE001
        return 0, b""


def _json(url: str, key: str, timeout: float = _PROBE_TIMEOUT) -> Any:
    status, body = _get(url, key, timeout)
    if status != 200 or not body:
        return None
    try:
        return json.loads(body.decode("utf-8", errors="replace"))
    except Exception:  # health: allow BLE001
        return None


def _post_json(url: str, key: str, payload: dict | None, timeout: float) -> tuple[int, Any]:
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
        body: Any = None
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


def _candidate_roots(configured_root: str) -> list[str]:
    """Roots to try: the configured one, then Strata's usual ports on the same host.

    The app serves 18500+; a headless ``strata runtime start`` serves whatever port the run
    config names (measured: 8080). One list for every route, so the chip cannot report "up"
    on a port the Load button then fails to reach.
    """
    parsed = urllib.parse.urlparse(configured_root)
    host = parsed.hostname or "127.0.0.1"
    scheme = parsed.scheme or "http"
    out = [configured_root.rstrip("/")]
    for port in _launcher().PORT_CANDIDATES:
        cand = f"{scheme}://{host}:{port}"
        if cand not in out:
            out.append(cand)
    return out


def _live_root(configured_root: str, key: str) -> str | None:
    """The answering root among the candidates, or None. Socket first, then /health."""
    launcher = _launcher()
    for cand in _candidate_roots(configured_root):
        parsed = urllib.parse.urlparse(cand)
        if not launcher.port_open(parsed.hostname or "127.0.0.1", parsed.port or 18500, 0.12):
            continue
        if _health_ok(cand, key, _HEALTH_TIMEOUT):
            return cand.rstrip("/")
    return None


def _wait_live_root(configured_root: str, key: str, deadline_s: float) -> str | None:
    deadline = time.time() + deadline_s
    while True:
        found = _live_root(configured_root, key)
        if found:
            return found
        if time.time() >= deadline:
            return None
        time.sleep(1.0)


def _health(root: str, key: str, timeout: float = _HEALTH_TIMEOUT) -> dict | None:
    data = _json(f"{root}/health", key, timeout)
    if isinstance(data, dict) and data.get("service") == "strata":
        return data
    return None


def _health_ok(root: str, key: str, timeout: float = _HEALTH_TIMEOUT) -> bool:
    return _health(root, key, timeout) is not None


def _probe_app_pid() -> int:
    """``strata-desktop.exe`` PID, or 0. Same Toolhelp walk as the agent half."""
    if os.name != "nt":
        try:
            import subprocess

            out = subprocess.run(["ps", "-A", "-o", "pid=,comm="], capture_output=True,
                                 text=True, timeout=10).stdout
            for line in out.splitlines():
                parts = line.split(None, 1)
                if len(parts) == 2 and parts[0].isdigit() and \
                        parts[1].strip().rsplit("/", 1)[-1].lower() in (
                            "strata-desktop.exe", "strata-desktop"):
                    return int(parts[0])
        except Exception:  # health: allow BLE001
            pass
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
        if snap == wintypes.HANDLE(-1).value or not snap:
            return 0
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() == "strata-desktop.exe":
                    return int(entry.th32ProcessID)
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except Exception:  # health: allow BLE001
        pass
    return 0


def _desktop_app_pid(fresh: bool = False) -> int:
    global _APP_PID_CACHE
    now = time.monotonic()
    if not fresh and _APP_PID_CACHE[0] and (now - _APP_PID_CACHE[0]) < _APP_PID_TTL:
        return _APP_PID_CACHE[1]
    pid = _probe_app_pid()
    _APP_PID_CACHE = (now, pid)
    return pid


def _served_state(root: str, key: str) -> tuple[bool, str, int, dict]:
    """``(loaded, model, context, status)`` from ``/v1/status``; empty on failure."""
    state = _json(f"{root}/v1/status", key, _STATE_TIMEOUT)
    if not isinstance(state, dict):
        return False, "", 0, {}
    model = str(state.get("model") or "")
    loaded = bool(state.get("loaded"))
    ctx = 0
    context = state.get("context")
    if isinstance(context, dict):
        for field in ("native", "max_positions"):
            val = context.get(field)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                ctx = val
                break
    cache = state.get("cache_max_tokens")
    if not ctx and isinstance(cache, int) and not isinstance(cache, bool):
        ctx = cache
    return loaded, model, ctx, state


def _provider_block() -> dict:
    cfg = _load_config()
    prov = (cfg.get("providers") or {}).get(_settings()["provider"])
    return prov if isinstance(prov, dict) else {}


def _declared_model_ids(prov: dict) -> list[str]:
    models = prov.get("models") if isinstance(prov, dict) else None
    out: list[str] = []
    if isinstance(models, dict):
        out = [k for k in models if isinstance(k, str)]
    elif isinstance(models, list):
        out = [m for m in models if isinstance(m, str)]
    elif isinstance(models, str) and models.strip():
        out = [m.strip() for m in models.split(",")]
    return [m.strip() for m in out if m and m.strip()]


_INSTALLED_TTL_S = 30.0
# Strata's installed run configs change only when a model is installed or removed, and
# `strata models list` costs a CLI start (~1.5 s): cache it, the chip polls every 3 s.
_INSTALLED_CACHE: list[str] = []
_INSTALLED_AT = 0.0


def _installed_ids(settings: dict) -> list[str]:
    """Every model Strata has installed (``strata models list``), cached for 30 s."""
    global _INSTALLED_CACHE, _INSTALLED_AT
    now = time.monotonic()
    if _INSTALLED_AT and (now - _INSTALLED_AT) < _INSTALLED_TTL_S:
        return _INSTALLED_CACHE
    launcher = _launcher()
    home = launcher.find_home(str(settings.get("strata_home") or ""))
    if home is None:
        return _INSTALLED_CACHE
    ok, payload = launcher.run_cli_json(home, ["models", "list", "--output", "json"], timeout=30.0)
    if ok and isinstance(payload, dict):
        ids: list[str] = []
        for entry in payload.get("models") or []:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip():
                ids.append(entry["id"].strip())
        _INSTALLED_CACHE = ids
        _INSTALLED_AT = now
    return _INSTALLED_CACHE


# Strata's tier run configs per model (``strata models update --help`` names Compact,
# Balanced and Ultra for Qwen4-35B-A3B).
_TIER_TAGS = ("compact", "balanced", "ultra")


def _model_family(mid: str) -> str:
    """The model id without its trailing Strata tier tag: 'qwen4-35b-a3b-compact' -> 'qwen4-35b-a3b'.

    Strata ships one model as per-tier run configs, so ``strata models list`` returns the
    same model once per tier. Only the declared id is what Hermes requests, so a tier
    sibling is not a separate model row -- listing both made the one model appear twice.
    """
    text = str(mid or "").strip().lower()
    head, sep, tail = text.rpartition("-")
    if sep and head and tail in _TIER_TAGS:
        return head
    return text


def _catalogue(loaded_model: str, default_model: str, installed=("",)) -> list[dict]:
    """Models the chip can load: what Hermes declares plus Strata's distinct installed models.

    Declared provider ids come first (they work with Strata closed); then every installed
    model (``strata models list``) that is not a tier sibling of a declared one, so the
    list covers models Strata can serve beyond the synced id without showing the same
    model twice (see ``_model_family``). A loaded model is always listed so its row can
    offer Unload. Non-chat entries are filtered out. ``resident`` marks the model currently
    loaded; the chip makes that row a status line and every other row a Load button.
    """
    prov = _provider_block()
    declared = _declared_model_ids(prov)
    if default_model and default_model not in declared:
        declared = [default_model] + declared
    families = {_model_family(mid) for mid in declared}
    ordered = list(declared)
    for mid in installed:
        if mid and mid not in ordered and _model_family(mid) not in families:
            ordered.append(mid)
    if loaded_model and loaded_model not in ordered:
        ordered.append(loaded_model)
    catalog = _catalog_mod()
    rows = []
    for mid in dict.fromkeys(ordered):
        if not catalog.is_chat_model(None, mid):
            continue
        rows.append({
            "id": mid,
            "resident": mid == loaded_model,
            "default": mid == default_model,
            "local": True,
        })
    return rows


def _set_busy(**fields) -> None:
    with _BUSY_LOCK:
        _BUSY.update(fields)
        if fields.get("loading") and not _BUSY.get("since"):
            _BUSY["since"] = time.time()


def _busy_snapshot() -> dict:
    with _BUSY_LOCK:
        snap = dict(_BUSY)
    if snap.get("loading") and snap.get("since"):
        snap["elapsed_s"] = round(time.time() - snap["since"], 1)
    else:
        snap["elapsed_s"] = 0.0
    return snap


# ── routes ───────────────────────────────────────────────────────────────────


@router.get("/status")
def status() -> dict:
    settings = _settings()
    base_url = str(settings["base_url"]).rstrip("/")
    root = _api_root(base_url)
    key = _api_key(str(settings["key_env"]))

    # Find the live server among the candidates: the app serves 18500+, a headless
    # `runtime start` serves the run config's port (measured 8080), and the provider row
    # may still name the other one.
    live_root = _live_root(root, key)
    up = bool(live_root)
    probe_root = live_root or root
    loaded, model, ctx, raw_state = _served_state(probe_root, key) if up else (False, "", 0, {})
    app_pid = _desktop_app_pid()

    prov = _provider_block()
    configured_model = str(prov.get("model") or "")
    declared = _declared_model_ids(prov)
    default_model = configured_model or (declared[0] if declared else "")
    default_stale = bool(up and default_model and model and default_model != model)
    models = _catalogue(model if loaded else "", default_model, _installed_ids(settings))
    runtime = _read_json_file(_PLUGIN_DIR / _RUNTIME_NAME)
    diagnostics = {
        "last_start_error": str(runtime.get("last_start_error") or ""),
        "last_start_at": runtime.get("last_start_at") or 0,
        "last_spawn_at": runtime.get("last_spawn_at") or 0,
        "last_unload_at": runtime.get("last_unload_at") or 0,
        "last_sync_at": runtime.get("last_sync_at") or 0,
        "catalog_count": runtime.get("catalog_count"),
        "served_context": runtime.get("served_context"),
        "profile": runtime.get("profile") or settings.get("profile") or "",
        "provisioned_profile": runtime.get("provisioned_profile") or "",
        "detected_base_url": (live_root + "/v1") if live_root and live_root != root else (
            runtime.get("detected_base_url") or ""),
        "agent_updated_at": runtime.get("updated_at") or 0,
    }

    return {
        "ok": True,
        "plugin": _PLUGIN_ID,
        "server_up": bool(up),
        "base_url": base_url,
        "effective_base_url": (live_root + "/v1") if live_root else base_url,
        "loaded": [model] if (loaded and model) else [],
        "model": model if loaded else "",
        "models": models,
        "busy": _busy_snapshot(),
        "can_start": bool(settings["autostart"]),
        # While the app owns the runtime its model is the app's to manage; that is
        # disclosed in the menu and blocks only the automatic unload.
        "app_pid": app_pid,
        "app_owned": bool(app_pid),
        "can_unload": bool(up and loaded),
        "unload_on_switch": bool(settings["unload_on_switch"]),
        "default_model": default_model,
        "configured_model": configured_model,
        "default_stale": default_stale,
        # Strata serves one window at a time; Hermes refuses anything under 64K unless the
        # provider is lmstudio with an explicit context_length (Strata documents that
        # workaround). Surface the number so the chip can say which case this is.
        "context": ctx,
        "context_below_floor": bool(ctx and ctx < 64000),
        "uptime_s": (raw_state.get("uptime_s") if isinstance(raw_state, dict) else None),
        "diagnostics": diagnostics,
        "checked_at": time.time(),
    }


class _UnloadBody(BaseModel):
    model: str = ""


@router.post("/unload")
def unload(body: _UnloadBody | None = None) -> Any:
    """Free VRAM now. ``{"model": id}`` targets the served model by name."""
    settings = _settings()
    root = _api_root(str(settings["base_url"]))
    key = _api_key(str(settings["key_env"]))
    # Fresh, never the display cache: this destroys state, so ownership is read now -- but
    # only to REPORT it. The user asked to free VRAM; refusing because the app happens to
    # be running would kill the chip's main action in the normal configuration.
    app_pid = _desktop_app_pid(fresh=True)

    if not _health_ok(root, key, _PROBE_TIMEOUT):
        found = _live_root(root, key)
        if not found:
            return {"ok": True, "unloaded": [], "note": "backend is not running"}
        root = found

    loaded, model, _ctx, _state = _served_state(root, key)
    wanted = str((body.model if body else "") or "").strip()
    if wanted and model and wanted != model:
        # Not a failure: the row's action is stateful and can race a poll, so a model that
        # is already gone is exactly the requested end state.
        return {"ok": True, "unloaded": [], "app_owned": bool(app_pid),
                "note": f"{wanted} is not resident"}
    if not loaded:
        return {"ok": True, "unloaded": [], "app_owned": bool(app_pid),
                "note": "nothing is loaded"}

    code, payload = _post_json(f"{root}/v1/unload", key, {}, _UNLOAD_TIMEOUT)
    if code == 200:
        return {"ok": True, "unloaded": [model or "model"], "app_owned": bool(app_pid),
                "status": (payload or {}).get("status") if isinstance(payload, dict) else None}
    if code == 409:
        return {"ok": False, "unloaded": [], "app_owned": bool(app_pid),
                "error": "a request is running or queued; Strata refused to unload"}
    if code == 0:
        return {"ok": False, "unloaded": [], "app_owned": bool(app_pid),
                "error": "Strata did not answer the unload"}
    return {"ok": False, "unloaded": [], "app_owned": bool(app_pid),
            "error": f"unload answered HTTP {code}"}


class _LoadBody(BaseModel):
    model: str = ""


def _source_exists(entry: dict) -> bool:
    """Whether a profile's run config is still on disk (it can outlive its model)."""
    source = str(entry.get("source_config") or "").strip()
    try:
        return bool(source) and Path(source).is_file()
    except OSError:
        return False


def _dashboard_profile(home, settings: dict) -> str:
    """Saved profile for the Load button: configured, the app's, ours, or one made now.

    Same order as the agent half, with one difference in what "made now" means: the
    plugin's own profile is bound to Strata's *current selection* -- the installed run
    config whose model is the one Hermes serves, else one whose components are present.
    ``strata profile create`` / ``strata profile use-config`` do the binding, so switching
    models in Strata is picked up without the user ever making a profile by hand.
    """
    configured = str(settings.get("profile") or "").strip()
    if configured:
        return configured
    launcher = _launcher()
    ok, payload = launcher.run_cli_json(home, ["profile", "list", "--output", "json"], timeout=20.0)
    entries = [p for p in (payload.get("profiles") or []) if isinstance(p, dict) and p.get("id")] \
        if ok and isinstance(payload, dict) else []
    ids = [str(p.get("id")) for p in entries]
    startable = {str(p.get("id")): str(p.get("source_config") or "")
                 for p in entries if _source_exists(p)}
    app = [i for i in startable if i.lower().startswith("app")]
    if app:
        return app[0]
    name = str(settings.get("provision_profile") or "hermes").strip() or "hermes"

    ok, payload = launcher.run_cli_json(home, ["models", "list", "--output", "json"], timeout=40.0)
    models = [m for m in ((payload.get("models") if ok and isinstance(payload, dict) else None)
                          or []) if isinstance(m, dict) and str(m.get("source_config") or "")
           and Path(str(m.get("source_config"))).is_file()]
    want = str(_provider_block().get("model") or "")
    source = ""
    for entry in models:
        if want and str(entry.get("id") or entry.get("name") or "") == want:
            source = str(entry.get("source_config"))
            break
    if not source and models:
        present = [m for m in models if str(m.get("component_status") or "") == "present"]
        source = str((present or models)[0].get("source_config"))

    if name in startable:
        if source and source != startable[name]:
            return _dash_pin(launcher, home, name, source, exists=True) or name
        return name
    if source:
        return _dash_pin(launcher, home, name, source, exists=name in ids)
    if len(startable) == 1:
        return next(iter(startable))
    if len(ids) == 1:
        return ids[0]                      # broken, but its error is the true one
    return ""


def _dash_pin(launcher, home, name: str, source: str, *, exists: bool) -> str:
    """``profile create`` or ``profile use-config`` so profile *name* names *source*."""
    verb = "use-config" if exists else "create"
    ok, _res = launcher.run_cli_json(
        home, ["profile", verb, name, "--from-config", source, "--output", "json"], timeout=40.0)
    return name if ok else ""


def _load_worker(root: str, key: str, model: str, allow_start: bool) -> None:
    """Start (if needed), load, then wait for residency. Reports phases via /status."""
    global _WORKER_IN_FLIGHT
    try:
        settings = _settings()
        live = _live_root(root, key)
        if not live:
            if not allow_start:
                _set_busy(loading=False, phase="error", error="backend is not running")
                return
            home = _launcher().find_home(str(settings.get("strata_home") or ""))
            profile = _dashboard_profile(home, settings)
            if not profile:
                _set_busy(loading=False, phase="error",
                          error="no saved Strata profile to start")
                return
            _set_busy(loading=True, phase="starting", target=model, error="", warning="")
            ok, error = _launcher().spawn_runtime_start(
                home, profile, log_path=_PLUGIN_DIR / "_strata_start.log")
            if not ok:
                _set_busy(loading=False, phase="error", error=error)
                return

        _set_busy(loading=True, phase="waiting", target=model, error="")
        live = _wait_live_root(root, key, 240.0)
        if not live:
            _set_busy(loading=False, phase="error",
                      error="Strata did not answer /health within 240s")
            return

        _set_busy(loading=True, phase="loading", target=model, error="")
        code, payload = _post_json(f"{live}/v1/load", key, {}, 60.0)
        if code not in (200, 202):
            detail = ""
            if isinstance(payload, dict):
                err = payload.get("error")
                detail = (err.get("message") if isinstance(err, dict) else str(err or "")) or ""
            _set_busy(loading=False, phase="error",
                      error=detail or f"/v1/load answered {code or 'nothing'}")
            return

        _set_busy(loading=True, phase="waiting-resident", target=model, error="")
        deadline = time.time() + _LOAD_TIMEOUT
        ctx = 0
        while time.time() < deadline:
            loaded, served, ctx, _state = _served_state(live, key)
            if loaded and (not model or not served or served == model):
                warning = ""
                if ctx and ctx < 64000:
                    warning = (f"Strata serves a {ctx:,}-token window, below Hermes' 64K "
                               f"floor — turns will be refused. Relaunch Strata with at "
                               f"least 64K context (--context 64k).")
                _set_busy(loading=False, phase="done", target=model or served, error="",
                          warning=warning)
                return
            time.sleep(2.0)
        _set_busy(loading=False, phase="error",
                  error="the model did not become resident within %ds" % int(_LOAD_TIMEOUT))
    except Exception as exc:  # health: allow BLE001
        _set_busy(loading=False, phase="error", error=f"{type(exc).__name__}: {exc}"[:300])
    finally:
        with _BUSY_LOCK:
            _WORKER_IN_FLIGHT = False


@router.post("/load")
def load_model_route(payload: _LoadBody | None = None) -> Any:
    """Accept a load and return; progress is reported through ``/status``."""
    global _WORKER_IN_FLIGHT
    settings = _settings()
    base_url = str(settings["base_url"]).rstrip("/")
    root = _api_root(base_url)
    key = _api_key(str(settings["key_env"]))
    model = str((payload.model if payload else "") or "").strip() or \
        str(_provider_block().get("model") or "")

    with _BUSY_LOCK:
        if _WORKER_IN_FLIGHT:
            return {"ok": True, "accepted": True, "target": model, "already": True}
        _WORKER_IN_FLIGHT = True
    _set_busy(loading=True, phase="starting", target=model, error="", warning="", since=time.time())

    try:
        threading.Thread(target=_load_worker, daemon=True,
                         args=(root, key, model, bool(settings["autostart"]))).start()
    except Exception as exc:  # health: allow BLE001
        with _BUSY_LOCK:
            _WORKER_IN_FLIGHT = False
        _set_busy(loading=False, phase="error", error=str(exc)[:200])
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)[:200]})

    return {"ok": True, "accepted": True, "target": model,
            "starting_backend": _live_root(root, key) is None}


_TOGGLE_KEYS = ("unload_on_switch", "autostart")


@router.post("/settings")
def settings_write(payload: dict) -> Any:
    """Persist the chip's toggles to the override file the agent reads.

    Deliberately NOT written to config.yaml: the agent half writes that file (catalog
    sync) from a different process, and Hermes' config lock is process-local. One writer
    per file removes the race; the agent merges this file over the config defaults.
    """
    keys = [k for k in _TOGGLE_KEYS if isinstance(payload, dict) and k in payload]
    if not keys:
        return JSONResponse(status_code=400, content={"ok": False, "error": "nothing to set"})

    path = _PLUGIN_DIR / _OVERRIDE_NAME
    try:
        current = _read_json_file(path)
        written = {}
        for key in keys:
            written[key] = _as_bool(payload[key], current.get(key, True))
            current[key] = written[key]
        _write_json_atomic(path, current)
        global _SETTINGS_CACHE, _SETTINGS_AT
        _SETTINGS_CACHE, _SETTINGS_AT = None, 0.0
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except Exception as exc:  # health: allow BLE001
        return JSONResponse(status_code=500, content={"ok": False, "error": type(exc).__name__})
    return {"ok": True, **written}
