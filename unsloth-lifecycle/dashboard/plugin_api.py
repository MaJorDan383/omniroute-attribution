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
_UNLOAD_TIMEOUT = 90.0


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


def _desktop_app_pid() -> int:
    """PID of ``unsloth-studio.exe``, or 0. While it runs, it owns the backend."""
    if os.name != "nt":
        return 0
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq unsloth-studio.exe", "/NH", "/FO", "CSV"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        ).stdout
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower().startswith("unsloth-studio") and parts[1].isdigit():
                return int(parts[1])
    except Exception:  # health: allow BLE001
        pass
    return 0


def _loaded_models(root: str, key: str) -> list[str]:
    data = _json(f"{root}/api/inference/status", key)
    if not isinstance(data, dict):
        return []
    out: list[str] = []
    active = str(data.get("active_model") or "").strip()
    if active:
        out.append(active)
    for mid in data.get("loaded") or []:
        if isinstance(mid, str) and mid.strip() and mid not in out:
            out.append(mid)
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
        "checked_at": time.time(),
    }


@router.post("/unload")
def unload() -> Any:
    settings = _settings()
    root = _api_root(str(settings["base_url"]))
    key = _api_key(str(settings["key_env"]))

    app_pid = _desktop_app_pid()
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


@router.post("/settings")
def settings_write(payload: dict) -> Any:
    """Persist ``unload_on_switch`` through the canonical plugin-settings writer."""
    if "unload_on_switch" not in payload:
        return JSONResponse(status_code=400, content={"ok": False, "error": "nothing to set"})
    value = _as_bool(payload["unload_on_switch"], True)
    try:
        from hermes_cli.plugins_state import save_plugin_setting

        save_plugin_setting(_PLUGIN_ID, ("unload_on_switch",), value)
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except Exception as exc:  # health: allow BLE001
        return JSONResponse(status_code=500, content={"ok": False, "error": type(exc).__name__})
    return {"ok": True, "unload_on_switch": value}
