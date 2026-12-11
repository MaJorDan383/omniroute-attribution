"""btc-research-lab — self-improving BTC perpetual strategy lab.

The tool module is `lab_tools.py`, deliberately NOT `tools.py`: a module named
`tools` on sys.path shadows the Hermes `tools` package and breaks the plugin on
import (found by tests_regress).

Registers seven tools and one skill. The heavy lifting lives in the vendored
``vision_lab`` package next to this file, so the plugin is self-contained: no
imports from the original research repo, and the optional external engines
(PineForge, the TradingView scraper, the Pine compiler bridge) are resolved by
env var with sane defaults.
"""
from __future__ import annotations

from pathlib import Path

from . import lab_tools as tools

TOOLSET = tools.TOOLSET
SKILL = "btc-research-lab"
SKILL_DESCRIPTION = "Run and improve the BTC strategy lab: loop, brief, ship, watch."
EMOJI = "📈"


def _daily_refit(run) -> str:
    """Idle task: re-measure and re-ship whatever rule is live.

    Idle tasks run in the gateway process when the agent has been quiet, so this
    replaces the weekly cron job. Everything it touches is the same code the CLI
    uses, and a failure is returned as a summary instead of raised.
    """
    import json
    try:
        from vision_lab import config, review
        live_path = config.DATA / "live_config.json"
        if not live_path.exists():
            return "no live rule"
        live = json.loads(live_path.read_text(encoding="utf-8"))
        fam = live.get("family")
        if not fam:
            return "live rule is not a family rule; nothing to re-fit"
        cfg = review.build_family(fam, str(live.get("interval") or "120"),
                                  params=live.get("params"),
                                  stop_atr=float(live.get("stop_atr") or 3.0))
        review.write(cfg)
        bt = cfg.get("backtest") or {}
        return "re-fit %s %sm: %s/%s folds, avg %.3fR" % (
            fam, live.get("interval"), bt.get("folds_positive"), bt.get("folds_total"),
            bt.get("avg_r") or 0.0)
    except Exception as exc:                     # never raise out of an idle task
        return "re-fit failed: %s" % exc


def register(ctx) -> None:
    for name, schema in tools.SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset=TOOLSET, schema=schema,
            handler=lambda args, _h=tools.HANDLERS[name], session_id="", **_: _h(args or {}),
            emoji=EMOJI,
        )
    # Stamp the surface this process just registered. Hermes loads a plugin's Python
    # tools once and only refreshes them in a new session, so a long-running gateway
    # keeps serving the module it imported at startup; the 2-minute tick, a fresh
    # interpreter, compares what the file says now against this stamp and reports the
    # gap instead of letting a fixed tool be called in its broken form for hours.
    try:
        from vision_lab import areas
        areas.record_surface()
    except Exception:                            # never break plugin load over a stat
        pass
    ctx.register_idle_task("daily-refit", _daily_refit, interval_hours=24,
                           min_idle_hours=0.5, first_run="defer")
    skill_path = Path(__file__).resolve().parent / "skills" / SKILL / "SKILL.md"
    if skill_path.exists():
        ctx.register_skill(name=SKILL, path=skill_path, description=SKILL_DESCRIPTION)


__all__ = ["register"]
