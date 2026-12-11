"""BTC Lab — dashboard/desktop backend for the status-bar chip.

Mounted at ``/api/plugins/btc-research-lab/*`` (manifest.json -> "api").

Everything here reads the same files the agent half writes, and every mutation
goes through the same code the CLI uses, so the chip can never put the system in
a state the loop does not understand:

- ``GET  /status``   loop state, live rule, settings, next work unit
- ``POST /settings`` risk %, autoship, watcher, tick units, alert delivery
- ``POST /loop``     pause | resume | tick (one nudge, no schedule change)
- ``GET  /models``   models this machine can run the research on
- ``POST /model``    pin the research agent to a model, or follow the main one
- ``GET  /card``     the live HTML card
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision_lab import (areas, config, doctrine, failover, loop, research,  # noqa: E402
                        settings, showcase, sources, watch, worklog)

router = APIRouter()
PLUGIN_ID = "btc-research-lab"
AGENT_JOB_NAME = "BTC lab agent"
HERMES = "hermes"


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def _json(payload: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status)


# ------------------------------------------------------------------ hermes io
def _run(args: list[str], timeout: float = 60.0) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([HERMES, *args], capture_output=True, text=True, timeout=timeout)
    except Exception as exc:                              # CLI missing / hung
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def _jobs() -> list[dict]:
    """The cron store, read directly: `hermes cron list` does not print the model."""
    path = _hermes_home() / "cron" / "jobs.json"
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("jobs", [])
    except (json.JSONDecodeError, OSError):
        return []


def _agent_job() -> dict | None:
    """Find the research job by NAME — ids change when a job is recreated."""
    jobs = _jobs()
    for job in jobs:
        if (job.get("name") or "").strip().lower() == AGENT_JOB_NAME.lower():
            return job
    for job in jobs:
        name = (job.get("name") or "").lower()
        if "btc" in name and ("agent" in name or "research" in name):
            return job
    return None


def _agent_job_id() -> str | None:
    job = _agent_job()
    return job.get("id") if job else None


def _agent_model() -> dict:
    job = _agent_job()
    if not job:
        return {"job": None, "model": settings.get().get("research_model", ""),
                "provider": "", "pinned": False}
    model = job.get("model") or ""
    return {"job": job.get("id"), "model": model or "main",
            "provider": job.get("provider") or "", "pinned": bool(model)}


def _candidate_models() -> list[dict]:
    """Every model this machine can drive the research with.

    Local providers are read through the same parse the failover uses, so their
    `base_url` is known and the unsloth-lifecycle catalogue can drop ids that
    cannot answer a completion (embeddings, STT, TTS live in the same inventory).
    """
    cfg = _hermes_home() / "config.yaml"
    if not cfg.exists():
        return []
    text = cfg.read_text(encoding="utf-8", errors="replace")
    catalogue = failover._catalogue()
    runtime = failover.unsloth_runtime()
    resident = str(runtime.get("model") or "")

    models: list[dict] = []
    for provider, spec in failover._providers(text).items():
        base = spec.get("base_url") or ""
        local = any(h in base for h in ("127.0.0.1", "localhost", "0.0.0.0"))
        catalogue_ids = list(spec.get("models") or [])
        ids = list(catalogue_ids)
        # THE CATALOGUE IS THE EVIDENCE, NOT THE SELECTED MODEL.
        #
        # `providers.unsloth.models` is mirrored from Studio's live `/v1/models` by the
        # unsloth-lifecycle plugin, and that plugin deliberately REMOVES ids the server
        # no longer serves: "A declared id the server no longer lists is a model whose GGUF
        # is gone, and leaving it makes the picker offer an id that 404s."
        #
        # This function then appended `spec["model"]` — the provider's SELECTED model —
        # unconditionally, which put the deleted model straight back into the chip.
        # Measured 2026-12-09: the catalogue held 2 ids while the chip offered 3, because
        # `AtomicChat/Inkling-2-Mini-Uncensored-GGUF` had been unloaded and dropped from the
        # catalogue but was still `model:`. The chip therefore advertised a model that
        # could not answer, and did not track the unsloth plugin's findings at all.
        #
        # When a discovered catalogue exists, it is authoritative: the selected model is
        # shown only if it is in it. With no catalogue (`models:` absent, i.e. a
        # hand-curated list or a provider that never synced) the selected model is added as
        # before, because there is nothing to check it against.
        selected = str(spec.get("model") or "")
        if selected and (not catalogue_ids or selected in catalogue_ids):
            ids.append(selected)
        ids = list(dict.fromkeys(ids))          # the active model is often also listed
        if local and catalogue is not None and ids:
            kept = []
            for model_id in ids:
                try:
                    if catalogue.is_chat_model(model_id=model_id):
                        kept.append(model_id)
                except Exception:
                    kept.append(model_id)
            ids = kept
        for model_id in ids:
            models.append({"provider": provider, "model": model_id, "base_url": base,
                           "local": local,
                           "resident": bool(resident) and model_id in resident})

    # the active default, so the menu can mark it
    m = re.search(r"^model:\s*\n(?:  .*\n)*?  default:\s*(\S+)", text, re.M)
    default = m.group(1) if m else ""
    for entry in models:
        entry["default"] = entry["model"] == default
    models.sort(key=lambda row: (not row["default"], not row["resident"]))
    return models[:40]


def _live_scalp(live: dict) -> dict:
    """The live rule's scalp verdict, flattened for the chip.

    Deliberately failure-tolerant: a measurement that cannot run must degrade the
    chip to `known: false` rather than break the whole `/status` response, since the
    settings menu and the loop controls share this endpoint.
    """
    try:
        from vision_lab import card as card_mod
        block = card_mod.live_scalp(live)
    except Exception as exc:
        return {"known": False, "error": str(exc)[:120]}
    if not block.get("ok"):
        return {"known": False, "error": str(block.get("error") or "not measured")[:120]}
    m, v = block.get("metrics") or {}, block.get("verdict") or {}
    return {"known": True, "is_scalp": bool(v.get("scalp")),
            "reasons": v.get("reasons") or [],
            "trades_per_day": m.get("trades_per_day"),
            "median_hold_minutes": m.get("median_hold_minutes"),
            "cost_ratio": m.get("cost_ratio"),
            "net_per_trade_usd": m.get("net_per_trade_usd"),
            "as_of_bar": block.get("as_of_bar")}


# --------------------------------------------------------------------- routes
@router.get("/status")
def status() -> JSONResponse:
    try:
        cfg = settings.get()
        st = loop.status()
        live = {}
        path = config.DATA / "live_config.json"
        if path.exists():
            live = json.loads(path.read_text(encoding="utf-8"))
        wstatus = {}
        wpath = config.DATA / "watch_status.json"
        if wpath.exists():
            wstatus = json.loads(wpath.read_text(encoding="utf-8"))
        return _json({
            "ok": True,
            "paused": st["paused"],
            "tested": st["tested"],
            "next": st.get("next"),
            "needs_idea": st.get("needs_idea"),
            "backlog": len(st.get("backlog") or []),
            "plugin_backlog": len(st.get("plugin_backlog") or []),
            "live": {
                "rule": live.get("rule_text") or live.get("family"),
                "interval": live.get("interval"),
                "stop_atr": live.get("stop_atr"),
                "avg_r": (live.get("backtest") or {}).get("avg_r"),
                "folds": "%s/%s" % ((live.get("backtest") or {}).get("folds_positive"),
                                    (live.get("backtest") or {}).get("folds_total")),
                "confidence": (live.get("confidence") or {}).get("label"),
                # The chip shows whether the live rule is even a scalp. Measured
                # from the rule's own trade list (memoised on rule + last bar), so
                # a swing rule can no longer read as "205% and 6/6 periods" while
                # failing every frequency and hold limit the lab is graded on.
                "scalp": _live_scalp(live),
            },
            "position": wstatus.get("position"),
            "last_bar": wstatus.get("last_bar"),
            "last_close": wstatus.get("last_close"),
            # how late the watcher saw the bar it is quoting: the signal is only
            # as live as this number, so the chip shows it next to the position
            "alert_lag_min": wstatus.get("alert_lag_min"),
            "max_lag_min": wstatus.get("max_lag_min"),
            "stale": wstatus.get("stale"),
            "settings": cfg,
            "agent": _agent_model(),
            "running": next((r for r in worklog.executions(3) if r["status"] == "running"), None),
            "recent_runs": worklog.executions(3),
            "areas": areas.summary(),
            "next_area": areas.next_area(),
            "failover": failover.state(),
            # Distinct tests, not registry rows: a repeated configuration is excluded
            # at load time, so this is the number a person can trust.
            "passed_scalp": _passed_scalp(),
            "sources": sources.status(),
            "doctrine": {"principles": len(doctrine.all_principles()),
                         "amendments": len(doctrine.amendments())},
        })
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


def _passed_scalp() -> int:
    """How many measured rules clear every scalp test."""
    try:
        n = 0
        for row in research.load():
            if ((row.get("scalp") or {}).get("verdict") or {}).get("scalp"):
                n += 1
        return n
    except Exception:
        return 0


@router.post("/discover")
def discover(body: dict) -> JSONResponse:
    """Sweep GitHub / TradingView / papers / subtitles for new strategies now."""
    try:
        out = sources.digest(max_new=int((body or {}).get("max_new") or 4), hours=0)
        msg = "%d new idea(s) queued" % len(out.get("queued") or [])
        if out.get("throttled"):
            msg = "already swept recently (%s)" % out["throttled"]
        for name, why in (out.get("unavailable") or {}).items():
            msg += " · %s unavailable: %s" % (name, why)
        return _json({"ok": True, "messages": [msg], "result": out})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.post("/report")
def report(body: dict) -> JSONResponse:
    """Build the research report and return the page to open."""
    try:
        rows = research.load()
        html = showcase.board(rows, sources.status())
        path = config.RUNS / "board.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8")
        best = showcase.closest(rows)
        if best["entry"] is not None:
            (config.RUNS / "best.html").write_text(showcase.render(best["entry"]),
                                                   encoding="utf-8")
        return _json({"ok": True, "path": str(path),
                      "messages": ["report written to %s" % path.name],
                      "closest": (best["entry"] or {}).get("family"),
                      "closest_trades": best["trades"],
                      "closest_is_thin": best["thin"]})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.get("/board")
def board() -> JSONResponse:
    try:
        return _json({"ok": True, "html": showcase.board(research.load(), sources.status())})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.post("/settings")
def set_settings(body: dict) -> JSONResponse:
    try:
        return _json({"ok": True, "settings": settings.update(body or {})})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.post("/loop")
def control_loop(body: dict) -> JSONResponse:
    action = (body or {}).get("action", "status")
    try:
        if action == "pause":
            loop.pause(body.get("reason") or "paused from the chip")
        elif action == "resume":
            loop.resume()
        elif action == "tick":
            units = int(body.get("units") or settings.get().get("tick_units", 4))
            lines = []
            for _ in range(max(1, min(units, 10))):
                state = loop.tick(autoship=settings.get().get("autoship", True))
                line = loop.report(state)
                if line:
                    lines.append(line)
                if state.get("candidate") or state.get("needs_idea") or state.get("skipped"):
                    break
            return _json({"ok": True, "action": "tick", "messages": lines,
                          "status": loop.status()})
        return _json({"ok": True, "action": action, "status": loop.status()})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.get("/models")
def models() -> JSONResponse:
    try:
        return _json({"ok": True, "models": _candidate_models(), "agent": _agent_model()})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.post("/model")
def set_model(body: dict) -> JSONResponse:
    body = body or {}
    model = (body.get("model") or "").strip()
    provider = (body.get("provider") or "").strip()
    job = _agent_job_id()
    try:
        if not job:
            settings.update({"research_model": model})
            return _json({"ok": False, "error": f"no cron job named {AGENT_JOB_NAME!r}"}, 404)
        args = ["cron", "edit", job]
        args += ["--unpin"] if not model else ["--model", model, "--pin"]
        if model and provider:
            args += ["--provider", provider]
        proc = _run(args, timeout=90)
        ok = proc.returncode == 0
        if ok:
            settings.update({"research_model": model})
        return _json({"ok": ok, "agent": _agent_model(),
                      "message": (proc.stdout or proc.stderr or "").strip()[-300:]})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.post("/wake")
def wake_now(body: dict) -> JSONResponse:
    """Ask the cron monitor for an agent run on its next tick."""
    try:
        from vision_lab import monitor
        nonce = monitor.request_wake((body or {}).get("reason") or "chip")
        return _json({"ok": True, "nonce": nonce,
                      "note": "the next cron tick will wake the agent"})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.post("/review")
def review_now(body: dict) -> JSONResponse:
    """Re-measure and re-ship whichever rule is live (the weekly job, on demand)."""
    try:
        from vision_lab import review
        live_path = config.DATA / "live_config.json"
        live = json.loads(live_path.read_text(encoding="utf-8")) if live_path.exists() else {}
        fam = live.get("family")
        if not fam:
            return _json({"ok": False, "error": "no family rule is live"}, 400)
        cfg = review.build_family(fam, str(live.get("interval") or "120"),
                                  params=live.get("params"),
                                  stop_atr=float(live.get("stop_atr") or 3.0))
        review.write(cfg)
        bt = cfg.get("backtest") or {}
        return _json({"ok": True, "rule": cfg.get("rule_text"),
                      "folds": "%s/%s" % (bt.get("folds_positive"), bt.get("folds_total")),
                      "avg_r": bt.get("avg_r"), "confidence": cfg.get("confidence")})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)


@router.get("/card")
def card() -> JSONResponse:
    try:
        from vision_lab import card as card_mod
        path = card_mod.write()
        return _json({"ok": True, "path": str(path), "html": path.read_text(encoding="utf-8")})
    except Exception as exc:
        return _json({"ok": False, "error": str(exc)}, 500)
