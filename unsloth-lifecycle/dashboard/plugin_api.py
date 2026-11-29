"""Unsloth lifecycle — dashboard backend for the residency chip.

Mounted at ``/api/plugins/unsloth-lifecycle/*`` (manifest.json -> ``"api"``).

This half only drives the *local* Unsloth Studio API. The agent half
(``../../__init__.py``) owns autostart, catalog sync and the automatic
unload-on-provider-switch; the chip is the manual override so a provider switch
takes effect immediately instead of waiting for the first turn on the new
provider.

Routes
------
- ``GET  /status``   backend liveness, resident model(s), app ownership, settings
- ``POST /unload``   free VRAM now (refused while the desktop app owns the backend)
- ``POST /settings`` toggle ``unload_on_switch``

Deliberately no /load here: loading a model is Studio's business and the agent
half already does it on demand.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter()

_PLUGIN_ID = "unsloth-lifecycle"
_DEFAULT_BASE_URL = "http://127.0.0.1:8888"
_DEFAULT_KEY_ENV = "HERMES_CUSTOM_UNSLOTH_API_KEY"
_PROBE_TIMEOUT = 2.5
# Studio documents a 160s teardown for a 600 GB GGUF; a shorter cap would report a
# failure while the unload was still progressing.
_UNLOAD_TIMEOUT = 200.0
# Loading is slow by nature (weights to VRAM); the client budget matches.
_LOAD_TIMEOUT = 600.0

# Handoff files, one writer each. Hermes' config lock is a process-local RLock, so this
# half writing config.yaml while the agent might also write it could lose either change.
# The dashboard therefore owns the override file and only READS the agent's runtime file.
_PLUGIN_DIR = Path(__file__).resolve().parent.parent
_OVERRIDE_NAME = "_settings_override.json"
_RUNTIME_NAME = "_runtime.json"


def _read_json_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:  # health: allow BLE001
        return {}


def _write_json_atomic(path: Path, data: dict) -> None:
    """Temp + os.replace, so the agent never reads a half-written file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


# ── config / endpoint resolution ────────────────────────────────────────────


def _settings() -> dict:
    """Effective plugin settings; falls back to safe defaults on any read failure."""
    out = {"provider": "unsloth", "base_url": _DEFAULT_BASE_URL,
           "key_env": _DEFAULT_KEY_ENV, "unload_on_switch": True}
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
        entry = ((cfg.get("plugins") or {}).get("entries") or {}).get(_PLUGIN_ID) or {}
        user = entry.get("settings") if isinstance(entry, dict) else None
        if isinstance(user, dict):
            for key in ("provider", "base_url", "key_env"):
                if user.get(key):
                    out[key] = str(user[key])
            if "unload_on_switch" in user:
                out["unload_on_switch"] = _as_bool(user["unload_on_switch"], True)
        override = _read_json_file(_PLUGIN_DIR / _OVERRIDE_NAME)
        if "unload_on_switch" in override:
            out["unload_on_switch"] = _as_bool(override["unload_on_switch"], out["unload_on_switch"])
        # The provider block wins for the endpoint, matching the agent half.
        prov = (cfg.get("providers") or {}).get(out["provider"]) or {}
        if isinstance(prov, dict):
            out["base_url"] = str(prov.get("base_url") or out["base_url"])
            out["key_env"] = str(prov.get("key_env") or out["key_env"])
    except Exception:  # health: allow BLE001
        pass
    return out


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


def _api_root(base_url: str) -> str:
    """Provider ``base_url`` minus its OpenAI suffix (``/v1``): control routes live on the root."""
    url = (base_url or "").strip().rstrip("/")
    for suffix in ("/v1/chat/completions", "/v1", "/api"):
        if url.lower().endswith(suffix):
            return url[: -len(suffix)]
    return url


def _api_key(key_env: str) -> str:
    val = (os.environ.get(key_env) or "").strip()
    if val:
        return val
    try:
        home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
        env_path = home / ".env"
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line.startswith(f"{key_env}="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:  # health: allow BLE001
        pass
    return ""


# ── studio probing ──────────────────────────────────────────────────────────


def _get(url: str, key: str, timeout: float = _PROBE_TIMEOUT) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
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


_TH32CS_SNAPPROCESS = 0x00000002
_DESKTOP_APP_EXE = "unsloth-studio.exe"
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

# The chip polls every 5s; a subprocess probe here measured 481 ms per call, so the
# answer is memoized briefly. Only the read-only display path uses the memo — the
# destructive /unload route always re-checks live.
_APP_PID_CACHE: tuple[float, int] | None = None
_APP_PID_TTL_S = 10.0


def _probe_app_pid() -> int:
    """One live process-table read for ``unsloth-studio``. 0 when it is not running.

    Windows uses a Toolhelp snapshot; a ``tasklist`` subprocess measured 481 ms here,
    which is far too much for something polled every few seconds. Other platforms get a
    single ``ps`` pass so the ownership guard does not silently vanish where the plugin
    also claims support.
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
                if name in (_DESKTOP_APP_EXE, "unsloth-studio"):
                    return int(parts[0])
        except Exception:  # health: allow BLE001
            return 0
        return 0
    try:
        k32 = _ct.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = _wt.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [_wt.DWORD, _wt.DWORD]
        k32.Process32FirstW.argtypes = [_wt.HANDLE, _ct.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [_wt.HANDLE, _ct.POINTER(_PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [_wt.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _wt.HANDLE(-1).value:
            return 0
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = _ct.sizeof(_PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, _ct.byref(entry))
            while ok:
                if entry.szExeFile.lower() == _DESKTOP_APP_EXE:
                    return int(entry.th32ProcessID)
                ok = k32.Process32NextW(snap, _ct.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except Exception:  # health: allow BLE001
        return 0
    return 0


def _desktop_app_pid(fresh: bool = False) -> int:
    """PID of the Unsloth desktop app, or 0. While it runs, it owns the backend.

    Memoized for ``_APP_PID_TTL_S`` unless *fresh* — the chip polls every few seconds.
    """
    global _APP_PID_CACHE
    now = time.monotonic()
    if not fresh and _APP_PID_CACHE is not None and (now - _APP_PID_CACHE[0]) < _APP_PID_TTL_S:
        return _APP_PID_CACHE[1]
    found = _probe_app_pid()
    _APP_PID_CACHE = (now, found)
    return found


def _loaded_models(root: str, key: str) -> list[str]:
    data = _json(f"{root}/api/inference/status", key)
    if not isinstance(data, dict):
        return []
    out = [m for m in (data.get("loaded") or []) if isinstance(m, str) and m.strip()]
    if not out:
        # ``loaded`` is authoritative; ``active_model`` is only a fallback for a build
        # that reports it alone (see the agent half).
        active = str(data.get("active_model") or "").strip()
        if active:
            out = [active]
    return out


# ── routes ──────────────────────────────────────────────────────────────────


@router.get("/status")
def status() -> dict:
    settings = _settings()
    base_url = str(settings["base_url"]).rstrip("/")
    root = _api_root(base_url)
    key = _api_key(str(settings["key_env"]))

    health = _json(f"{root}/api/health", key)
    up = isinstance(health, dict) and health.get("status") == "healthy"
    loaded = _loaded_models(root, key) if up else []
    app_pid = _desktop_app_pid()

    configured_model, default_model, default_stale = _resolve_target(root, key)
    runtime = _read_json_file(_PLUGIN_DIR / _RUNTIME_NAME)
    diagnostics = {
        "last_start_error": str(runtime.get("last_start_error") or ""),
        "last_start_at": runtime.get("last_start_at") or 0,
        "last_spawn_at": runtime.get("last_spawn_at") or 0,
        "last_unload_at": runtime.get("last_unload_at") or 0,
        "last_sync_at": runtime.get("last_sync_at") or 0,
        "catalog_count": runtime.get("catalog_count"),
        "agent_updated_at": runtime.get("updated_at") or 0,
    }

    return {
        "ok": True,
        "plugin": _PLUGIN_ID,
        "server_up": up,
        "base_url": base_url,
        "loaded": loaded,
        "model": loaded[0] if loaded else "",
        # While the app owns the backend the chip must not offer a destructive unload:
        # the model there is the app's, not Hermes's.
        "app_pid": app_pid,
        "app_owned": bool(app_pid),
        "can_unload": bool(up and loaded and not app_pid),
        "unload_on_switch": bool(settings["unload_on_switch"]),
        # What Hermes will actually request. The chip uses this to enable "Load" when the
        # resident model is a DIFFERENT one, which is the common case (Studio keeps whatever
        # was last picked) and used to leave the button permanently dead.
        "default_model": default_model,
        # Non-empty configured id that the server cannot serve: it was deleted, and
        # Hermes will keep requesting it until the default is repointed.
        "configured_model": configured_model,
        "default_stale": default_stale,
        "diagnostics": diagnostics,
        "checked_at": time.time(),
    }


@router.post("/unload")
def unload() -> Any:
    settings = _settings()
    root = _api_root(str(settings["base_url"]))
    key = _api_key(str(settings["key_env"]))

    # Fresh, never the display cache: this route destroys state, so the ownership
    # check must reflect the world right now.
    app_pid = _desktop_app_pid(fresh=True)
    if app_pid:
        return JSONResponse(
            status_code=409,
            content={"ok": False, "app_owned": True,
                     "error": "The Unsloth desktop app owns this backend — unload from Studio "
                              "itself so you do not interrupt what it is doing."})

    health = _json(f"{root}/api/health", key)
    if not (isinstance(health, dict) and health.get("status") == "healthy"):
        return {"ok": True, "unloaded": [], "note": "backend is not running"}

    models = _loaded_models(root, key)
    if not models:
        return {"ok": True, "unloaded": [], "note": "nothing is loaded"}

    unloaded: list[str] = []
    failed: list[dict] = []
    for mid in models:
        payload = json.dumps({"model_path": mid}).encode("utf-8")
        req = urllib.request.Request(
            f"{root}/api/inference/unload", data=payload, method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"})
        if key:
            req.add_header("Authorization", f"Bearer {key}")
        try:
            with urllib.request.urlopen(req, timeout=_UNLOAD_TIMEOUT) as resp:
                if resp.status == 200:
                    unloaded.append(mid)
                else:
                    failed.append({"model": mid, "status": resp.status})
        except urllib.error.HTTPError as exc:
            failed.append({"model": mid, "status": exc.code})
        except Exception as exc:  # health: allow BLE001
            failed.append({"model": mid, "error": type(exc).__name__})

    # A model listed in ``active_model`` but already gone fails to unload; that must not
    # mark the whole action failed when the resident one did free. Report honestly:
    # success if anything unloaded or nothing needed to.
    return {"ok": bool(unloaded) or not failed, "unloaded": unloaded, "failed": failed}


_TOGGLE_KEYS = ("unload_on_switch", "autostart")


def _unsloth_provider() -> dict:
    try:
        from hermes_cli.config import load_config_readonly

        prov = ((load_config_readonly() or {}).get("providers") or {}).get("unsloth")
        return prov if isinstance(prov, dict) else {}
    except Exception:  # health: allow BLE001
        return {}


def _live_catalog(root: str, key: str) -> list:
    """Model ids the server actually serves right now (empty when it is down)."""
    data = _json(f"{root}/v1/models", key)
    out = []
    for entry in (data or {}).get("data") or []:
        if isinstance(entry, dict):
            mid = entry.get("id")
            if isinstance(mid, str) and mid.strip():
                out.append(mid)
    return out


def _resolve_target(root: str, key: str) -> tuple:
    """Resolve ``(configured, chosen, stale)`` -- what to load, and whether config is lying.

    Hermes always requests ``providers.unsloth.model``, but that pin can outlive the model:
    delete the GGUF and the config still names it, so the picker and this chip keep
    advertising something unloadable. The live catalog is the only proof of what can be
    served, so a configured id that is not in it is reported as stale and replaced by a
    model that does exist.
    """
    prov = _unsloth_provider()
    configured = str(prov.get("model") or "").strip()
    live = _live_catalog(root, key)
    if not live:
        # Server down: nothing to verify against, so honour config as-is.
        declared = _declared_model_ids(prov)
        return configured, (configured or (declared[0] if declared else "")), False
    if configured and configured in live:
        return configured, configured, False
    declared = [m for m in _declared_model_ids(prov) if m in live]
    chosen = declared[0] if declared else live[0]
    return configured, chosen, bool(configured)


def _default_model(root: str, key: str) -> str:
    """The model a load would actually target (never an id the server cannot serve)."""
    return _resolve_target(root, key)[1]


def _declared_model_ids(prov: dict) -> list:
    models = prov.get("models") if isinstance(prov, dict) else None
    if isinstance(models, dict):
        return [k for k in models if isinstance(k, str) and k.strip()]
    if isinstance(models, list):
        out = []
        for entry in models:
            if isinstance(entry, str) and entry.strip():
                out.append(entry)
            elif isinstance(entry, dict) and isinstance(entry.get("id"), str):
                out.append(entry["id"])
        return out
    if isinstance(models, str) and models.strip():
        return [p.strip() for p in models.split(",") if p.strip()]
    return []


@router.post("/load")
def load_model_route(payload: dict) -> Any:
    """Load a model into Studio.

    Starting the backend is not the same as serving: Studio answers ``/v1/chat/completions``
    with 404 while nothing is resident, so a backend this plugin started will 404 every turn
    until a model is loaded. This is deliberately a manual action -- grabbing VRAM on a guess
    is the user's call, not the plugin's.
    """
    settings = _settings()
    root = _api_root(str(settings["base_url"]))
    key = _api_key(str(settings["key_env"]))

    health = _json(f"{root}/api/health", key)
    if not (isinstance(health, dict) and health.get("status") == "healthy"):
        return {"ok": False, "error": "backend is not running; the next turn will start it"}

    # Loading is ADDITIVE and safe even when the desktop app owns the backend: it cannot
    # interrupt anything the app is doing, and the app's UI shows the model it now serves.
    # (Unload stays guarded -- that one is destructive.) The only real refusal is "there is
    # already something resident", which is a no-op rather than an error.
    model = str(payload.get("model") or "").strip() or _default_model(root, key)
    if not model:
        return JSONResponse(status_code=400,
                            content={"ok": False, "error": "no model to load (none configured)"})

    resident = _loaded_models(root, key)
    if resident and resident[0] == model:
        return {"ok": True, "loaded": model, "note": "already loaded"}

    app_owned = bool(_desktop_app_pid(fresh=True))

    body = json.dumps({"model_path": model}).encode("utf-8")
    req = urllib.request.Request(
        f"{root}/api/inference/load", data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"})
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=_LOAD_TIMEOUT) as resp:
            if resp.status != 200:
                return {"ok": False, "error": f"load returned {resp.status}"}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"load refused ({exc.code})"}
    except Exception as exc:  # health: allow BLE001
        return {"ok": False, "error": type(exc).__name__}

    return {"ok": True, "loaded": model, "app_owned": app_owned}


@router.post("/settings")
def settings_write(payload: dict) -> Any:
    """Persist the chip's toggles to the override file the agent reads.

    Deliberately NOT written to config.yaml. ``save_plugin_setting`` would be the canonical
    writer, but Hermes' config lock is a process-local RLock, and the agent half also
    writes config.yaml (the catalog sync) from a different process — two read-modify-write
    cycles that could each drop the other's change. One writer per file removes the race
    entirely, and the agent merges this file over the config defaults.
    """
    keys = [k for k in _TOGGLE_KEYS if k in payload]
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
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except Exception as exc:  # health: allow BLE001
        return JSONResponse(status_code=500, content={"ok": False, "error": type(exc).__name__})
    return {"ok": True, **written}
