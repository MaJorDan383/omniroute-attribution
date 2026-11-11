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
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter()

_PLUGIN_ID = "voxta-voice"
_STATE_FILE = "_engine_state.json"


def _hermes_home() -> Path:
    import os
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


@router.get("/status")
def status() -> Dict[str, Any]:
    """Engine residency for the chip. Never raises: an unreachable agent half
    reports ``unknown`` rather than a 500 the chip would render as a crash."""
    state = _read_state()
    if not state:
        return {"ok": False, "reason": "plugin state not published yet"}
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
