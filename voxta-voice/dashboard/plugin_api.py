"""Voxta Voice — dashboard backend for the status-bar chip.

Mounted by Hermes at ``/api/plugins/voxta-voice/*`` (manifest.json → ``"api"``).

Routes
------
- ``GET  /status``   → engine residency facts for the chip: TTS/STT state,
                        lease counts, idle windows, whether unload is permitted
- ``POST /settings`` → optional idle-unload timers (seconds) and the
                        "keep STT resident" switch; persisted to the plugin's
                        settings subtree so the agent half picks them up

The chip is read-only about *policy* it cannot honestly satisfy: Voxta owns the
models, so ``can_unload`` is reported as-is instead of being implied. See the
plugin README for why an app-scoped API key cannot unload modules.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter()

_PLUGIN_ID = "voxta-voice"
_STATE_FILE = "_engine_state.json"
# A live agent republishes every ~20 s (see the plugin's heartbeat), so anything
# older than this means the writer is gone and the file is a fossil.
_STATE_MAX_AGE_SECONDS = 90.0


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def _state_path() -> Path:
    path = _hermes_home() / "cache" / _PLUGIN_ID
    path.mkdir(parents=True, exist_ok=True)
    return path / _STATE_FILE


def _read_state() -> Dict[str, Any]:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _pid_alive(pid: Any) -> bool:
    """True when *pid* is a running process.

    On Windows ``os.kill(pid, 0)`` is not a probe — it calls TerminateProcess —
    so liveness comes from OpenProcess/GetExitCodeProcess instead.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _staleness(state: Dict[str, Any]) -> str:
    """Why *state* cannot be trusted, or "" when it is current."""
    if not state:
        return "plugin state not published yet"
    try:
        age = time.time() - float(state.get("updated_at") or 0)
    except (TypeError, ValueError):
        return "plugin state has no timestamp"
    if age > _STATE_MAX_AGE_SECONDS:
        return f"agent half went quiet {age / 60:.1f} min ago"
    if "agent_pid" in state and not _pid_alive(state["agent_pid"]):
        return "agent process is no longer running"
    return ""


@router.get("/status")
def status() -> Dict[str, Any]:
    """Engine residency for the chip. Never raises: an unreachable or dead agent
    half reports ``ok: false`` rather than the stale numbers its last write left
    behind, which the chip would otherwise render as a live "TTS loading…"."""
    state = _read_state()
    why = _staleness(state)
    if why:
        return {"ok": False, "reason": why}
    return {"ok": True, **state}


@router.post("/settings")
def settings(payload: Dict[str, Any]) -> Any:
    """Persist the optional idle-unload timers into this plugin's settings."""
    from hermes_cli.plugins import save_plugin_setting

    allowed = {
        "tts_unload_after_seconds": float,
        "stt_unload_after_seconds": float,
        "stt_always_loaded": bool,
    }
    written = {}
    for key, caster in allowed.items():
        if key not in payload:
            continue
        try:
            value = payload[key]
            if caster is float:
                value = max(0.0, float(value))
            elif caster is bool:
                value = value if isinstance(value, bool) else str(value).lower() in {"1", "true", "yes", "on"}
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": f"{key} is not valid"}, status_code=400)
        save_plugin_setting(_PLUGIN_ID, (key,), value)
        written[key] = value
    return {"ok": True, "written": written}
