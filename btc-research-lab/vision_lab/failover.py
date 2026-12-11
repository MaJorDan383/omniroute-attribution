"""Model failover: when the cloud model stops being payable, use a local one.

The plugin cannot change the main Hermes model — but it owns its cron jobs, and a
cron job can be pinned to a provider and model (`hermes cron edit --model …
--provider … --pin`). So the failover is narrow and honest:

1. read the job's own execution ledger (`cron/executions.db`);
2. if its newest failure is a credit/billing refusal, pin the job to a local model
   from the Hermes config (a provider whose `base_url` is loopback);
3. say so once, in the tick's output;
4. after `PROBE_HOURS`, unpin for one run — if the cloud still refuses, the next
   evaluation pins local again, so a topped-up account recovers by itself.

Nothing here spends tokens: it reads sqlite and writes job metadata.
"""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from datetime import datetime, timezone

from . import config

HERMES_HOME = config.LAB.parent.parent
JOBS = HERMES_HOME / "cron" / "jobs.json"
EXECUTIONS = HERMES_HOME / "cron" / "executions.db"
STATE = config.DATA / "failover.json"
AGENT_JOB = "BTC lab agent"

PROBE_HOURS = 6.0          # how long a local pin is trusted before probing the cloud
FAILURE_WINDOW_H = 3.0     # only a recent refusal counts, so an old error cannot switch
LOG_WINDOW_H = 3.0         # the gateway's own refusal must be at least this fresh
LOG_TAIL_BYTES = 400_000   # per file; the tick runs every 2 min, so read the tail only

# Phrases a provider uses when the account, not the request, is the problem.
FUNDS = ("insufficient", "insufficient_quota", "quota", "credit", "credits",
         "payment required", "402", "billing", "out of funds", "balance is too low",
         "exceeded your current quota", "no balance", "top up", "top-up")
RATE = ("rate limit", "429", "too many requests")
AUTH = ("401", "403", "invalid api key", "unauthorized", "authentication")


def classify(text: str) -> str | None:
    """Which failure is this? None when it is not a known provider refusal."""
    low = (text or "").lower()
    if not low:
        return None
    # a 429 is a throttle, not a bill; check it before the money words
    if any(p in low for p in RATE):
        return "rate_limit"
    if any(p in low for p in FUNDS):
        return "insufficient_funds"
    if any(p in low for p in AUTH):
        return "auth"
    return None


# ----------------------------------------------------------------- providers
def _providers(text: str) -> dict[str, dict]:
    """The `providers:` block, parsed without PyYAML (the engine venv lacks it)."""
    out: dict[str, dict] = {}
    inside = False
    current = None
    for line in text.splitlines():
        if re.match(r"^providers:\s*$", line):
            inside = True
            continue
        if inside and line and not line.startswith(" "):
            break
        if not inside:
            continue
        head = re.match(r"^  ([A-Za-z0-9_.-]+):\s*$", line)
        if head:
            current = head.group(1)
            out[current] = {"base_url": "", "models": [], "model": ""}
            continue
        if current is None:
            continue
        base = re.match(r"^    base_url:\s*(\S+)", line)
        if base:
            out[current]["base_url"] = base.group(1)
            continue
        single = re.match(r"^    model:\s*(\S+)\s*$", line)
        if single:
            out[current]["model"] = single.group(1).strip()
            continue
        if re.match(r"^    models:\s*$", line):
            continue
        item = re.match(r"^      (\S.*?):\s*\{?\}?\s*$", line)
        if item:
            out[current]["models"].append(item.group(1).strip())
    return out


UNSLOTH_PLUGIN = config.LAB.parent / "unsloth-lifecycle"


def _catalogue():
    """The unsloth-lifecycle plugin's own catalogue filter, imported by path.

    Its ``chat_models`` knows which catalogued ids actually answer chat (Studio
    lists embedding, TTS and STT models under the same inventory), so the failover
    can never pin the research job to a model that cannot serve a completion.
    """
    path = UNSLOTH_PLUGIN / "unsloth_catalog.py"
    if not path.exists():
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("unsloth_catalog", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


def unsloth_runtime() -> dict:
    """What Studio currently has loaded, from the plugin's own runtime file."""
    path = UNSLOTH_PLUGIN / "_runtime.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def local_models(config_path=None) -> list[dict]:
    """Local chat models, best first: the resident one, then the catalogue order."""
    path = config_path or (HERMES_HOME / "config.yaml")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    catalogue = _catalogue()
    runtime = unsloth_runtime()
    resident = str(runtime.get("model") or "")

    rows = []
    for provider, spec in _providers(text).items():
        base = spec.get("base_url") or ""
        if not any(host in base for host in ("127.0.0.1", "localhost", "0.0.0.0")):
            continue
        # THE CATALOGUE IS THE EVIDENCE, NOT THE SELECTED MODEL. `models:` is mirrored from
        # Studio's live /v1/models by the unsloth-lifecycle plugin, which removes ids the
        # server no longer serves. Appending `model:` unconditionally put a DELETED model
        # back into the list - and this is the failover path, so the consequence was not a
        # cosmetic menu entry but a pinned model that cannot answer a completion.
        # Measured 2026-12-09: catalogue 2 ids, this list 3, the extra being an unloaded
        # `AtomicChat/Inkling-2-Mini-Uncensored-GGUF`.
        catalogue_ids = list(spec.get("models") or [])
        selected = str(spec.get("model") or "")
        ids = list(catalogue_ids)
        if selected and (not catalogue_ids or selected in catalogue_ids):
            ids.append(selected)
        ids = list(dict.fromkeys(ids))
        if catalogue is not None and ids:
            try:
                ids = list(catalogue.chat_models(ids))
            except Exception:
                pass
        for model in ids:
            rows.append({"provider": provider, "model": model, "base_url": base,
                         "resident": bool(resident) and model in resident,
                         "server_up": bool(runtime.get("server_up"))})
    rows.sort(key=lambda r: (not r["resident"],))
    return rows


# ------------------------------------------------------------------ job state
def agent_job() -> dict | None:
    if not JOBS.exists():
        return None
    try:
        jobs = json.loads(JOBS.read_text(encoding="utf-8")).get("jobs", [])
    except (json.JSONDecodeError, OSError):
        return None
    for job in jobs:
        if (job.get("name") or "").strip().lower() == AGENT_JOB.lower():
            return job
    return None


def recent_runs(job_id: str, limit: int = 4) -> list[dict]:
    if not EXECUTIONS.exists():
        return []
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % EXECUTIONS.as_posix(), uri=True)
        try:
            cur = conn.execute(
                "select status, claimed_at, finished_at, substr(coalesce(error,''),1,400) "
                "from executions where job_id=? order by rowid desc limit ?", (job_id, limit))
            return [{"status": s, "claimed": c, "finished": f, "error": e}
                    for s, c, f, e in cur.fetchall()]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def _run(args: list[str]) -> dict:
    try:
        proc = subprocess.run(["hermes", "cron", "edit", *args], capture_output=True,
                              text=True, timeout=60)
        return {"ok": proc.returncode == 0, "out": (proc.stdout or "").strip()[-300:],
                "err": (proc.stderr or "").strip()[-300:]}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "err": str(exc)}


def pin_local(job_id: str, model: str, provider: str) -> dict:
    return _run([job_id, "--model", model, "--provider", provider, "--pin"])


def unpin(job_id: str) -> dict:
    return _run([job_id, "--unpin"])


# ---------------------------------------------------------------------- state
def state() -> dict:
    if not STATE.exists():
        return {}
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save(patch: dict) -> dict:
    current = state()
    current.update(patch)
    STATE.write_text(json.dumps(current, indent=1), encoding="utf-8")
    return current


def _hours_since(ts: str | None, now: datetime) -> float:
    if not ts:
        return 1e9
    try:
        then = datetime.fromisoformat(ts)
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return max(0.0, (now - then).total_seconds() / 3600.0)
    except ValueError:
        return 1e9


# ------------------------------------------------- gateway-level refusals
# The ledger only sees a run that *died*. When the primary provider refuses for
# funds and the fallback chain answers, the row lands `completed` and the
# refusal is invisible here — the account is dry, but the job looks healthy
# until the fallbacks run out too. The gateway log carries the raw refusal with
# its provider and timestamp, so the same signal is readable without waiting for
# a failed fire (`failover_fidelity`).
LOG_LINE_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})")
LOG_PROVIDER = re.compile(r"\bprovider=([A-Za-z0-9_.\-]+)")
LOG_MODEL = re.compile(r"\bmodel=([A-Za-z0-9_./\-]+)")
LOG_API_FAILED = "api call failed"


def _log_candidates() -> list:
    """agent.log plus one rotation, skipping files that do not exist yet."""
    logs = HERMES_HOME / "logs"
    out = []
    for name in ("agent.log", "agent.log.1"):
        path = logs / name
        try:
            if path.exists() and path.stat().st_size:
                out.append(path)
        except OSError:
            continue
    return out


def _tail_lines(path, limit: int = LOG_TAIL_BYTES) -> list[str]:
    """The last `limit` bytes of a log, decoded and cut down to whole lines."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > limit:
                fh.seek(size - limit)
                fh.readline()          # drop the partial first line
            data = fh.read()
    except OSError:
        return []
    return data.decode("utf-8", "replace").splitlines()


def _line_ts(line: str) -> datetime | None:
    hit = LOG_LINE_TS.match(line)
    if not hit:
        return None
    try:
        naive = datetime.strptime(hit.group(1), "%Y-%m-%d %H:%M:%S,%f")
    except ValueError:
        return None
    return naive.astimezone(timezone.utc)      # log stamps are host-local


def tracked_providers(config_path=None) -> set:
    """The providers the research job actually leans on: main model + fallbacks.

    A funds refusal on any of them puts the next fire at risk, whether or not the
    fallback chain papered over this one. Providers outside the set (a chat
    session on some unrelated endpoint) are ignored, so one stray 402 elsewhere
    cannot pin the lab to a local model.
    """
    path = config_path or (HERMES_HOME / "config.yaml")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()

    def block_after(name: str) -> str:
        hit = re.search(r"^%s:\s*$" % name, text, re.M)
        if not hit:
            return ""
        rest = text[hit.end():]
        end = re.search(r"^\S", rest, re.M)
        return rest[:end.start()] if end else rest

    names = set()
    main = re.search(r"^\s+provider:\s*(\S+)", block_after("model"), re.M)
    if main:
        names.add(main.group(1).strip().strip("'\""))
    for hit in re.finditer(r"^\s*-?\s*provider:\s*(\S+)", block_after("fallback_providers"), re.M):
        names.add(hit.group(1).strip().strip("'\""))
    return {n for n in names if n}


def provider_refusal(now: datetime | None = None, window_h: float = LOG_WINDOW_H,
                     providers: set | None = None, files: list | None = None) -> dict | None:
    """The newest account-level refusal the gateway logged inside the window.

    Only `API call failed` lines count — those are model calls, and `classify`
    decides whether the reason is the account rather than the request. Files are
    scanned newest-last-line-first and the newest match across files wins.
    """
    now = now or datetime.now(timezone.utc)
    names = {p.lower() for p in (providers if providers is not None
                                else tracked_providers())}
    newest = None
    for path in (files if files is not None else _log_candidates()):
        for line in reversed(_tail_lines(path)):
            if LOG_API_FAILED not in line.lower():
                continue
            when = _line_ts(line)
            if when is None or _hours_since(when.isoformat(), now) > window_h:
                continue
            hit = LOG_PROVIDER.search(line)
            provider = (hit.group(1) if hit else "").lower()
            # An unparseable provider line is not evidence about our job.
            if not provider or (names and provider not in names):
                continue
            kind = classify(line)
            if not kind:
                continue
            model = LOG_MODEL.search(line)
            cand = {"provider": provider, "model": model.group(1) if model else "",
                    "kind": kind, "at": when.isoformat(timespec="seconds"),
                    "line": line.strip()[-240:]}
            if newest is None or _hours_since(cand["at"], now) < _hours_since(newest["at"], now):
                newest = cand
            break                       # the newest match in a file is enough
    return newest


def evaluate(now: datetime | None = None, enabled: bool = True) -> dict:
    """Decide whether to pin local, keep local, or probe the cloud again."""
    if not enabled:
        return {"action": "none", "reason": "failover disabled"}
    now = now or datetime.now(timezone.utc)
    job = agent_job()
    if not job:
        return {"action": "none", "reason": "no agent job"}

    job_id = job.get("id") or ""
    if not job_id:
        return {"action": "none", "reason": "agent job has no id"}
    pinned = bool(job.get("model"))
    st = state()
    runs = recent_runs(job_id, 4)

    if pinned:
        hours = _hours_since(st.get("switched_at"), now)
        if hours >= PROBE_HOURS and not st.get("probe_pending"):
            result = unpin(job_id)
            _save({"probe_at": now.isoformat(timespec="seconds"), "probe_pending": True,
                   "probe_ok": result.get("ok")})
            return {"action": "probe-cloud", "ok": result.get("ok"),
                    "model": job.get("model"), "hours_local": round(hours, 1)}
        return {"action": "keep-local", "model": job.get("model"),
                "provider": job.get("provider"), "hours_local": round(hours, 1)}

    # Two independent sources, because they fail differently: the ledger only
    # notices a fire that *died*, and the gateway log notices the account going
    # dry while the fallback chain is still answering (a completed row). Whichever
    # is newer wins; the log is consulted second only on a tie.
    failure = next((r for r in runs if r["status"] == "failed" and r.get("finished")), None)
    ledger = None
    if failure and _hours_since(failure.get("finished"), now) <= FAILURE_WINDOW_H:
        kind = classify(failure.get("error") or "")
        if kind:
            ledger = {"kind": kind, "source": "ledger",
                      "reason": (failure.get("error") or "")[:200],
                      "at": failure.get("finished"), "provider": "", "model": ""}
    logged = provider_refusal(now=now)
    if logged and (ledger is None
                   or _hours_since(logged["at"], now) < _hours_since(ledger["at"], now)):
        refusal = dict(logged, source="gateway-log", reason=logged["line"][:200])
    else:
        refusal = ledger

    if refusal is None:
        _save({"probe_pending": False})
        return {"action": "none", "reason": "cloud healthy"}

    if refusal["kind"] == "insufficient_funds":
        candidates = local_models()
        if not candidates:
            return {"action": "none", "reason": "cloud refused for funds and no local "
                                              "model is configured",
                    "source": refusal["source"]}
        pick = candidates[0]
        result = pin_local(job_id, pick["model"], pick["provider"])
        _save({"switched_at": now.isoformat(timespec="seconds"),
               "model": pick["model"], "provider": pick["provider"],
               "source": refusal["source"],
               "refused_provider": refusal.get("provider") or "",
               "reason": refusal["reason"],
               "probe_pending": False, "pin_ok": result.get("ok")})
        return {"action": "switched", "ok": result.get("ok"), **pick,
                "source": refusal["source"], "at": refusal.get("at"),
                "reason": refusal["reason"][:160]}

    return {"action": "none", "source": refusal["source"],
            "reason": f"last refusal was {refusal['kind']}, not billing"}
