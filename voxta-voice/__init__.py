"""Voxta voice plugin — Hermes TTS/STT backed by a running Voxta server.

Voxta (https://voxta.ai) runs its voice stack as local modules and exposes it
over plain HTTP, so Hermes can use the same engines Voxta uses without any
SignalR or chat orchestration:

    POST /api/tts/speak        {culture, serviceId, parameters, text} -> audio/wav
    POST /api/transcription    multipart "audio" file                 -> {"text": ...}

Both are bearer-authenticated with a Voxta API key (Profile menu -> API keys).

Service ids are discovered from the server's default configuration:
    GET /api/configurations            -> default configuration id
    GET /api/configurations/{id}       -> services.TextToSpeech.defaultServiceId
                                          services.SpeechToText.defaultServiceId
so a normal install works with only a URL and a key.

Registered names: ``voxta`` for both ``tts.provider`` and ``stt.provider``.
"""

from __future__ import annotations

import io
import json
import logging
import os
import queue
import shutil
import struct
import threading
import time
import urllib.error
import urllib.parse
from http import client as http_client
from pathlib import Path
from typing import Any, Callable, Optional

from agent.transcription_provider import TranscriptionProvider
from agent.tts_provider import TTSProvider

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:5384"
DEFAULT_CULTURE = "en-US"
_DISCOVERY_TTL_SECONDS = 300.0
# Whether the plugin applies `speed` itself via ffmpeg atempo. Chatterbox/Turbo —
# the engine this plugin was built against — ignores `parameters.speed` entirely
# (measured: speed=3.0 and speed=1.0 give the same duration), so without this a
# speed request silently does nothing. Engines that DO honour the key natively
# (Azure, Windows Speech) would be sped up twice, hence a setting rather than a
# guess: Voxta's configuration exposes only an opaque service GUID, so the plugin
# has no way to tell which engine is behind it.
_DEFAULT_POSTPROCESS_SPEED = True

# --------------------------------------------------------------------------- HTTP


def _is_transient(reason: Any) -> bool:
    """True for connection-refused/reset and similar transport-level errors."""
    if isinstance(reason, (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError)):
        return True
    errno = getattr(reason, "errno", None)
    if errno in (10061, 10054, 10053, 111, 61):
        return True
    msg = str(reason).lower()
    return any(tok in msg for tok in (
        "connection refused", "connection reset", "timed out", "timeout",
        "temporarily unavailable"))


def _fix_wav_sizes(raw: bytes) -> bytes:
    """Rewrite Voxta's placeholder RIFF/data sizes to the real lengths.

    Voxta streams TTS with a placeholder header — ``RIFF`` size and the ``data``
    chunk size are both ``0xFFFFFFFF`` (a "length unknown yet" marker for a
    streamed body). The bytes that follow are complete, but a player that trusts
    the header computes a ~89,000 second duration, seeks past EOF and stops after
    the first moment of audio ("read aloud begins then stops").

    Only a plain PCM WAV whose sizes are the placeholder is touched; anything
    already correct, or not a RIFF/WAVE file, is returned unchanged.
    """
    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        return raw
    pos = 12
    while pos + 8 <= len(raw):
        chunk_id = raw[pos:pos + 4]
        chunk_size = struct.unpack("<I", raw[pos + 4:pos + 8])[0]
        if chunk_id == b"data":
            if chunk_size != 0xFFFFFFFF and chunk_size <= len(raw) - (pos + 8):
                return raw  # already honest
            body = len(raw) - (pos + 8)
            out = bytearray(raw)
            # RIFF size counts everything after this field.
            struct.pack_into("<I", out, 4, min(len(raw) - 8, 0xFFFFFFFF))
            struct.pack_into("<I", out, pos + 4, min(body, 0xFFFFFFFF))
            # Drop a trailing odd-length pad byte if the producer added one.
            if body & 1 and len(out) > pos + 8 + body:
                del out[pos + 8 + body:]
            return bytes(out)
        pos += 8 + chunk_size + (chunk_size & 1)
    return raw


class VoxtaClient:
    """Minimal stdlib HTTP client for the two Voxta audio endpoints."""

    def __init__(self, base_url: str, api_key: str, timeout: float = 120.0,
                     connect_retry_seconds: float = 30.0,
                     start_command: str = ""):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.connect_retry_seconds = max(0.0, connect_retry_seconds)
        self.start_command = start_command
        self._start_attempt_at = 0.0
        self._lock = threading.Lock()
        self._cache: dict[str, Any] = {}
        self._cache_at = 0.0
        self._last_error: str = ""
        # A small pool, not one connection. Measured: reusing a connection is
        # 2.1ms vs 14.9ms to open a fresh one, so pooling matters — but a single
        # shared connection serialized callers, and a cold engine load (69-146s)
        # then blocked the status-chip poll and any STT call behind it. Each
        # request takes a connection from the pool and returns it when done, so
        # concurrent TTS/STT/poll traffic no longer queues behind one another.
        self._idle: queue.LifoQueue = queue.LifoQueue(maxsize=8)

    # -- connection pool ---------------------------------------------------
    @property
    def _host_port(self) -> tuple[str, int]:
        parsed = urllib.parse.urlsplit(self.base_url)
        return parsed.hostname or "127.0.0.1", parsed.port or (443 if parsed.scheme == "https" else 80)

    def _new_conn(self):
        host, port = self._host_port
        cls = http_client.HTTPSConnection if self.base_url.startswith("https://") else http_client.HTTPConnection
        return cls(host, port, timeout=self.timeout)

    def _drop_conn(self, conn=None) -> None:
        """Close one pooled connection (default: the whole pool)."""
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - teardown is best-effort
                return
            return
        while True:
            try:
                stale = self._idle.get_nowait()
            except queue.Empty:
                return
            try:
                stale.close()
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        """Close every pooled connection. Called on plugin unload."""
        self._drop_conn()

    def _acquire(self):
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            return self._new_conn()

    def _release(self, conn) -> None:
        try:
            self._idle.put_nowait(conn)
        except queue.Full:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    # -- low level ---------------------------------------------------------
    def _request(self, path: str, *, data: bytes | None = None,
                 content_type: str | None = None, method: str = "POST",
                 timeout: float | None = None) -> bytes:
        """One HTTP call, retrying while the server is (re)starting.

        The plugin can restart Voxta to free VRAM, and Voxta cold-starts its
        engine on the first request after idle — both mean a request can arrive
        at a port that is briefly not listening (`Errno 10061`). Retrying a
        connection refusal for a few seconds turns those into a short wait
        instead of a failed read-aloud.

        Reuses one keep-alive connection. A connection can go stale when Voxta
        restarts or drops an idle socket, which surfaces as RemoteDisconnected /
        BadStatusLine / BrokenPipe; that is treated like a refusal (reconnect and
        retry). Both endpoints are idempotent — they regenerate audio from the
        bytes we send — so re-sending after a half-dead socket is safe.
        """
        url_path = path if path.startswith("/") else f"/{path}"
        call_timeout = self.timeout if timeout is None else max(1.0, timeout)
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if content_type:
            headers["Content-Type"] = content_type

        deadline = time.monotonic() + self.connect_retry_seconds
        while True:
            conn = self._acquire()
            healthy = False
            try:
                # A cold Voxta engine can take minutes to answer, so the per-call
                # socket timeout follows the call, not a stream-wide default.
                conn.timeout = call_timeout
                if getattr(conn, "sock", None) is not None:
                    conn.sock.settimeout(call_timeout)
                conn.request(method, url_path, body=data, headers=headers)
                resp = conn.getresponse()
                payload = resp.read()
                status, reason, resp_headers = resp.status, resp.reason, resp.headers
                healthy = not resp.will_close
                if status >= 400:
                    raise urllib.error.HTTPError(
                        self.base_url + url_path, status, reason, resp_headers, io.BytesIO(payload))
                return payload
            except urllib.error.HTTPError:
                # A real answer, not a transport failure — the socket is still
                # reusable when the server did not ask to close.
                raise
            except (http_client.HTTPException, OSError) as exc:
                healthy = False
                # Only transport-level failures retry; an HTTP status already
                # surfaced above.
                if not _is_transient(getattr(exc, "reason", exc)) and not isinstance(
                        exc, (http_client.RemoteDisconnected, http_client.BadStatusLine,
                              http_client.IncompleteRead, ConnectionError)):
                    raise
                self._maybe_start_server()
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)
            finally:
                # Exactly one disposition per attempt: reuse if the socket
                # survived, otherwise discard it.
                if healthy:
                    self._release(conn)
                else:
                    self._drop_conn(conn)

    def _maybe_start_server(self) -> None:
        """Run ``start_command`` at most once per 60s while the server is down."""
        if not self.start_command:
            return
        now = time.monotonic()
        if now - self._start_attempt_at < 60.0:
            return
        self._start_attempt_at = now
        try:
            import subprocess
            subprocess.Popen(self.start_command, shell=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            logger.info("Voxta server unreachable; ran start_command")
        except Exception as exc:  # noqa: BLE001 - best effort
            logger.debug("Voxta start_command failed: %s", exc)

    def _get_json(self, path: str) -> Any:
        raw = self._request(path, method="GET")
        return json.loads(raw.decode("utf-8")) if raw else None

    # -- service discovery -------------------------------------------------
    @property
    def last_error(self) -> str:
        """Message from the most recent failed discovery, "" when it succeeded."""
        return self._last_error

    def services(self) -> dict[str, str]:
        """``{"tts": serviceId, "stt": serviceId}`` from the default configuration.

        Cached for ``_DISCOVERY_TTL_SECONDS``; a failure clears the cache but
        never raises — callers fall back to explicit config.
        """
        now = __import__("time").monotonic()
        with self._lock:
            if self._cache and (now - self._cache_at) < _DISCOVERY_TTL_SECONDS:
                return dict(self._cache)
        try:
            listed = self._get_json("/api/configurations") or {}
            items = listed.get("items") or listed.get("configurations") or []
            default = next((i for i in items if i.get("isDefault")), None) or (items[0] if items else None)
            found: dict[str, str] = {}
            if default and default.get("id"):
                cfg = self._get_json(f"/api/configurations/{default['id']}") or {}
                svc = cfg.get("services") or {}
                for key, wanted in (("tts", "TextToSpeech"), ("stt", "SpeechToText")):
                    block = svc.get(wanted) or {}
                    if block.get("defaultServiceId"):
                        found[key] = block["defaultServiceId"]
            with self._lock:
                self._cache, self._cache_at = found, now
                # A successful round trip means whatever failed before is no
                # longer true; leaving it set made a healthy server report
                # "unreachable" for an unrelated missing-service problem.
                self._last_error = ""
            return dict(found)
        except Exception as exc:  # noqa: BLE001 - discovery is best-effort
            logger.debug("Voxta service discovery failed: %s", exc)
            with self._lock:
                self._cache, self._cache_at = {}, 0.0
                self._last_error = str(exc)
            return {}

    # -- audio endpoints ---------------------------------------------------
    def speak(self, text: str, service_id: str, culture: str,
              parameters: dict[str, Any], *, timeout: float | None = None) -> bytes:
        body = json.dumps({
            "culture": culture,
            "serviceId": service_id,
            "parameters": parameters,
            "text": text,
        }).encode("utf-8")
        return _fix_wav_sizes(self._request("/api/tts/speak", data=body,
                                            content_type="application/json",
                                            timeout=timeout))

    def unload_modules(self) -> None:
        """Ask Voxta to unload resident module instances (needs an admin-scoped key)."""
        self._request("/api/runtime", method="DELETE")

    def transcribe(self, audio: bytes, filename: str, content_type: str,
                   *, timeout: float | None = None) -> str:
        # 8 random bytes is plenty to make the boundary unique per request
        # without constructing a UUID object.
        boundary = f"----hermesvoxta{os.urandom(8).hex()}"
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="audio"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        raw = self._request("/api/transcription", data=head + audio + tail,
                            content_type=f"multipart/form-data; boundary={boundary}",
                            timeout=timeout)
        payload = json.loads(raw.decode("utf-8")) if raw else {}
        return str(payload.get("text") or "").strip()

# ---------------------------------------------------------------- engine state


class EngineState:
    """TTS/STT residency bookkeeping shared by both providers.

    Hermes owns lease semantics (``tts_tool_lifecycle`` / ``stt_lease`` call
    :meth:`warm` while a surface needs speech and :meth:`release` when it lets
    go); this object turns those signals into Voxta-side consequences and keeps
    the numbers a status-bar chip renders.

    Two facts shape the policy:

    * Voxta holds the models in *its* process, so "unload" can only be requested
      from Voxta — and only a ``role:admin`` key may do it (``DELETE
      /api/runtime`` → 403 with an app key). Without that permission the state
      degrades to "released, still resident in Voxta" and says so, instead of
      pretending the VRAM came back.
    * STT is cheap (measured ~0.6 s warm, and its engine is loaded with the
      Voxta server) while TTS cold-starts in tens of seconds, so STT defaults to
      resident and TTS defaults to lease-driven.
    """

    def __init__(self, client: "VoxtaClient", *, tts_unload_after: float = 60.0,
                 stt_unload_after: float = 600.0, stt_always_loaded: bool = True,
                 can_unload: bool = False, restart_command: str = "",
                 restart_timeout: float = 120.0, restart_min_interval: float = 600.0,
                 settings_fn=None, warm_on_lease: bool = True,
                 load_timeout: float = 300.0):
        self.client = client
        self.tts_unload_after = tts_unload_after
        self.stt_unload_after = stt_unload_after
        self.stt_always_loaded = stt_always_loaded
        self.can_unload = can_unload
        self.restart_command = restart_command
        self.restart_timeout = restart_timeout
        # A restart drops every other Voxta client's chat, so never do it more
        # often than this even if the idle window keeps expiring.
        self.restart_min_interval = restart_min_interval
        # Re-read live settings (the status chip can change them at runtime).
        self._settings_fn = settings_fn
        # Acquiring a lease forces a real engine load in the background, so the
        # chip reports what Voxta is doing instead of assuming it is ready.
        self.warm_on_lease = warm_on_lease
        # Voxta's cold TTS load measured 153 s; a normal request timeout would
        # abort the very first utterance, so warm-up gets its own ceiling.
        self.load_timeout = load_timeout
        self._warmup_inflight: dict[str, bool] = {"tts": False, "stt": False}
        self._lock = threading.Lock()
        self._timers: dict[str, threading.Timer] = {}
        # Held, not counted: Hermes's lease model is a *set* — acquire re-warms
        # on every call and release fires exactly once, when the last holder
        # leaves (tools/tts_tool_lifecycle.py). Counting would leak a reference
        # per re-acquire and the unload would never fire again.
        self._held: dict[str, bool] = {"tts": False, "stt": False}
        self.tts_state = "idle"      # idle | loading | warm | unloaded | unsupported | error
        self.stt_state = "idle"
        self.last_tts_use = 0.0
        self.last_stt_use = 0.0
        self.last_restart_at = 0.0
        self.loaded_at: dict[str, float] = {}
        self.last_error = ""

    @property
    def tts_leased(self) -> int:
        """1 while any surface holds TTS, else 0 (Hermes exposes no holder names)."""
        return 1 if self._held["tts"] else 0

    @property
    def stt_leased(self) -> int:
        return 1 if self._held["stt"] else 0

    def _live(self, key: str, fallback: float) -> float:
        """Current value for ``key``, preferring the config the chip wrote."""
        fn = self._settings_fn
        if fn is None:
            return fallback
        try:
            return max(0.0, float(fn(key, fallback)))
        except Exception:  # noqa: BLE001 - settings must never break a release
            return fallback

    def _notify(self) -> None:
        """Publish after a state change so the status chip is never stale."""
        publisher = getattr(self, "_publisher", None)
        if publisher is not None:
            try:
                publisher(self)
            except Exception:  # noqa: BLE001 - telemetry only
                pass

    # -- signals ----------------------------------------------------------
    def warm(self, kind: str) -> None:
        """A lease was taken: cancel a pending unload and mark the engine held.

        Idempotent — Hermes re-warms on every acquire, including for a surface
        that already holds one, so this must not accumulate.

        Deliberately does NOT claim ``"warm"``: a lease being held says nothing
        about whether Voxta has the engine in memory, and claiming it made Read
        aloud look ready while the engine was still cold. ``kick_warmup`` moves
        ``idle``/``unloaded``/``error`` to ``loading`` and then to the real
        outcome.
        """
        with self._lock:
            self._cancel_locked(kind)
            self._held[kind] = True
            self.loaded_at[kind] = time.time()
            current = getattr(self, f"{kind}_state")
            if not self.warm_on_lease:
                setattr(self, f"{kind}_state", "warm")
            elif current in ("idle", "unloaded", "error"):
                setattr(self, f"{kind}_state", "loading")
        self._notify()

    def kick_warmup(self, kind: str, loader: "Callable[[], None]") -> bool:
        """Force the engine to load on a background thread.

        Hermes's ``warm()`` contract is synchronous, and the UI blocks the Read
        aloud toggle on it — but Voxta's engine takes minutes to load (measured
        153 s cold for Chatterbox). So the load is started here and the outcome
        recorded, instead of blocking the toggle or pretending it already
        happened. One in-flight load per engine: a second acquire while
        ``loading`` reuses it rather than queueing another 153 s job.

        Returns True when this call actually started a load.
        """
        with self._lock:
            if not self.warm_on_lease or self._warmup_inflight.get(kind):
                return False
            self._warmup_inflight[kind] = True
            setattr(self, f"{kind}_state", "loading")
        self._notify()

        def _run() -> None:
            ok, err = True, ""
            try:
                loader()
            except Exception as exc:  # noqa: BLE001 - reported through the chip
                ok, err = False, str(exc)
            self.finish_warmup(kind, ok, err)

        threading.Thread(target=_run, name=f"voxta-warm-{kind}", daemon=True).start()
        return True

    def finish_warmup(self, kind: str, ok: bool, error: str = "") -> None:
        """Record the outcome of a background load, then settle the lease.

        A release that arrived mid-load could not arm an unload timer (the
        engine was not loaded yet), so this is where a finished load learns
        that nobody wants it any more.
        """
        unload_now = False
        with self._lock:
            self._warmup_inflight[kind] = False
            setattr(self, f"{kind}_state", "warm" if ok else "error")
            if error:
                self.last_error = error
            if ok and not self._held[kind] and not (kind == "stt" and self._stt_resident()):
                unload_now = self._arm_unload_locked(kind) <= 0
        self._notify()
        if unload_now:
            self.unload(kind)

    def is_loading(self, kind: str) -> bool:
        with self._lock:
            return bool(self._warmup_inflight.get(kind))

    # -- residency policy helpers ------------------------------------------
    def _stt_resident(self) -> bool:
        """True when STT is meant to stay loaded regardless of leases."""
        return self._live("stt_always_loaded", 1.0 if self.stt_always_loaded else 0.0) > 0

    def _unload_window(self, kind: str) -> float:
        return (self._live("tts_unload_after_seconds", self.tts_unload_after)
                if kind == "tts"
                else self._live("stt_unload_after_seconds", self.stt_unload_after))

    def _arm_unload_locked(self, kind: str) -> float:
        """Arm the idle-unload timer for *kind*; returns the window it used.

        Caller holds ``_lock`` and unloads inline when the window is ``0`` (no
        timer can express "now"). Safe to call with the lock held: a positive
        window means the timer thread does nothing until it expires.
        """
        self._cancel_locked(kind)
        window = self._unload_window(kind)
        if window > 0:
            timer = threading.Timer(window, self._unload_after_idle, args=(kind,))
            timer.daemon = True
            self._timers[kind] = timer
            timer.start()
        return window

    def mark_warm(self, kind: str) -> None:
        """Record positive evidence that the engine is resident.

        A successful synthesis or transcription is proof, and it is the *only*
        proof available for STT: the host never calls ``warm()``/``release()``
        on a plugin transcription provider (``tools/stt_lease.py`` only handles
        the built-in ``local``/``local_command`` names), so no lease signal ever
        arrives. State therefore follows evidence for both engines.
        """
        rearm = False
        with self._lock:
            setattr(self, f"{kind}_state", "warm")
            self.loaded_at[kind] = time.time()
            if kind == "tts":
                self.last_tts_use = time.time()
            else:
                self.last_stt_use = time.time()
            # A call that just succeeded disproves whatever the last failure said.
            self.last_error = ""
            # Use inside a running idle window restarts it: unloading an engine
            # moments after it spoke is not what "idle" means. Only an already
            # armed window is refreshed — this never arms one on a hot engine.
            if not self._held[kind] and kind in self._timers:
                rearm = self._arm_unload_locked(kind) <= 0
        self._notify()
        if rearm:
            self.unload(kind)

    def release(self, kind: str) -> None:
        """The last lease went away: schedule an unload after the idle window."""
        unload_now = False
        with self._lock:
            was_held = self._held[kind]
            self._held[kind] = False
            if kind == "stt" and self._stt_resident():
                return
            # A release for something never acquired is a no-op: surfaces are
            # allowed to call it unconditionally.
            if not was_held:
                return
            # Nothing is loaded yet, so there is nothing to unload: a timer
            # armed now would fire while the load is still running. The release
            # is deferred instead — finish_warmup() re-checks the lease and arms
            # the timer once the load lands. Returning here without that
            # re-check left the engine loaded, unleased and timer-less forever.
            if not self._warmup_inflight.get(kind):
                unload_now = self._arm_unload_locked(kind) <= 0
        if unload_now:
            self.unload(kind)
            return
        self._notify()

    def _unload_after_idle(self, kind: str) -> None:
        with self._lock:
            if self._held[kind]:
                return
        self.unload(kind)

    def _cancel_locked(self, kind: str) -> None:
        timer = self._timers.pop(kind, None)
        if timer is not None:
            timer.cancel()

    # -- Voxta side -------------------------------------------------------
    def unload(self, kind: str) -> bool:
        """Free the engine's VRAM using whichever mechanism the server permits.

        Three tiers, tried in order, because Voxta gates unloading differently at
        each layer (all verified against a live 1.12 server):

        1. ``DELETE /api/runtime`` — the server's own "stop unused instances".
           **Role-gated**: an API key gets 403 even with every scope granted, so
           this only works for a key that carries the admin role.
        2. Restart the Voxta server (``restart_command``). This is the only
           mechanism an app-scoped key can use, and it does free the VRAM
           (measured 6.5 GB → 2.7 GB). Disruptive: it drops any other client's
           chat, so it is opt-in.
        3. Nothing — report ``unsupported`` rather than pretend.

        Never kills the engine's Python worker: Voxta treats that as a crash and
        refuses to respawn until the server restarts ("The chatterbox process
        stopped... restart Voxta to start it again").
        """
        attempted = False
        if self.can_unload:
            attempted = True
            try:
                self.client.unload_modules()
                self._finish_unload(kind)
                return True
            except Exception as exc:  # noqa: BLE001 - fall through to the next tier
                with self._lock:
                    self.last_error = str(exc)
        if self.restart_command:
            attempted = True
            # A restart is the sledgehammer: it drops every other Voxta client's
            # chat and costs a cold start. Without this gate, a zero idle window
            # restarted Voxta after *every* utterance.
            now = time.time()
            if now - self.last_restart_at < self.restart_min_interval:
                logger.debug(
                    "voxta-voice: skipping restart unload for %s (last restart %.0fs ago)",
                    kind, now - self.last_restart_at)
            elif self._run_restart_command():
                self.last_restart_at = now
                self._finish_unload(kind)
                return True
        with self._lock:
            setattr(self, f"{kind}_state", "unsupported" if not attempted else "warm")
        self._notify()
        return False

    def _finish_unload(self, kind: str) -> None:
        with self._lock:
            setattr(self, f"{kind}_state", "unloaded")
            self.loaded_at.pop(kind, None)
        self._notify()

    def _run_restart_command(self) -> bool:
        """Run ``restart_command`` (a shell one-liner). False on non-zero exit."""
        try:
            import subprocess
            proc = subprocess.run(
                self.restart_command, shell=True, timeout=self.restart_timeout,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            if proc.returncode != 0:
                with self._lock:
                    self.last_error = (proc.stderr or b"").decode("utf-8", "replace")[:200]
                return False
            return True
        except Exception as exc:  # noqa: BLE001 - reported to the chip
            with self._lock:
                self.last_error = str(exc)
            return False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "tts": self.tts_state, "stt": self.stt_state,
                "tts_leases": self.tts_leased, "stt_leases": self.stt_leased,
                "tts_unload_after": self.tts_unload_after,
                "stt_unload_after": self.stt_unload_after,
                "stt_always_loaded": self.stt_always_loaded,
                "can_unload": self.can_unload,
                "warm_on_lease": self.warm_on_lease,
                "tts_loading": bool(self._warmup_inflight.get("tts")),
                "stt_loading": bool(self._warmup_inflight.get("stt")),
                "last_error": self.last_error,
            }

# ----------------------------------------------------------------- TTS provider


class VoxtaTTS(TTSProvider):
    """Voxta text-to-speech (Chatterbox, Kitten, OmniVoice, … via Voxta)."""

    name = "voxta"
    display_name = "Voxta"

    def __init__(self, client: VoxtaClient, *, service_id: str = "",
                 culture: str = DEFAULT_CULTURE, parameters: dict[str, Any] | None = None,
                 state: "EngineState | None" = None,
                 postprocess_speed: bool = _DEFAULT_POSTPROCESS_SPEED):
        self._client = client
        self._service_id = service_id
        self._culture = culture
        self._parameters = dict(parameters or {})
        self._state = state
        self._postprocess_speed = postprocess_speed

    def warm(self) -> None:
        """Lease taken by a speech surface — bring Voxta's engine up.

        Hermes calls this synchronously from the Read aloud toggle, so it only
        *starts* the load (Voxta's cold load measured 153 s) and reports
        ``loading`` through the status chip. The warm-up is a one-character
        utterance: it is the cheapest request that makes Voxta instantiate the
        engine, and it is discarded.
        """
        if self._state is None:
            return
        self._state.warm("tts")
        # Only a cold engine needs a load. Re-toggling Read aloud used to fire
        # another full synthesis every time, because nothing checked whether the
        # engine was already up ("warm" or an unload Voxta refused).
        with self._state._lock:
            already = self._state.tts_state in ("warm", "unsupported")
            inflight = self._state._warmup_inflight.get("tts")
        if already or inflight:
            return
        self._state.kick_warmup("tts", self._load_engine)

    def _load_engine(self, text: str = ".") -> None:
        """Force Voxta to instantiate the TTS engine (blocking; runs off-thread).

        ``text`` is the prefix to synthesise. Warm-up passes ``"."`` (the cheapest
        request that forces a load). The prefix route passes the first sentence
        the user is about to hear, so the engine load produces audio that is
        actually played instead of a throwaway period.
        """
        service_id = self._resolved_service_id()
        if not service_id:
            raise RuntimeError(
                "Voxta TTS service id is unknown: no TextToSpeech service in the "
                "server's default configuration. Set plugins.entries.voxta-voice."
                "settings.tts_service_id."
            )
        self._client.speak(text or ".", service_id, self._culture,
                           {k: str(v) for k, v in self._parameters.items()},
                           timeout=self._state.load_timeout if self._state else None)

    def release(self) -> None:
        """Last speech surface let go — schedule the idle unload."""
        if self._state is not None:
            self._state.release("tts")

    def is_ready(self) -> bool:
        """True when the engine is loaded or Voxta refused to unload it.

        Part of the provider contract the host's streaming paths probe for;
        ``mark_warm`` keeps it honest after a real synthesis.
        """
        if self._state is None:
            return True
        with self._state._lock:
            return self._state.tts_state in ("warm", "unsupported")

    # Voxta returns 24 kHz mono WAV. Hermes converts to Opus for voice bubbles
    # when a provider opts in, so declare it: the audio is ordinary speech and
    # Telegram renders it as a voice bubble instead of a file attachment.
    @property
    def voice_compatible(self) -> bool:
        return True

    def is_available(self) -> bool:
        return bool(self._client.api_key)

    def _resolved_service_id(self) -> str:
        if self._service_id:
            return self._service_id
        return self._client.services().get("tts", "")

    def synthesize(self, text: str, output_path: str, *, voice: Optional[str] = None,
                   model: Optional[str] = None, speed: Optional[float] = None,
                   format: str = "mp3", **extra: Any) -> str:
        service_id = self._resolved_service_id()
        if not service_id:
            detail = self._client.last_error
            if detail:
                raise RuntimeError(
                    f"Voxta server unreachable at {self._client.base_url}: {detail}"
                )
            raise RuntimeError(
                "Voxta TTS service id is unknown: no TextToSpeech service in the "
                "server's default configuration. Set plugins.entries.voxta-voice."
                "settings.tts_service_id."
            )
        parameters = {k: str(v) for k, v in self._parameters.items()}
        if voice:
            parameters["voice"] = str(voice)
        if speed is not None:
            # Voxta's `parameters` is a Dictionary<string,string>; a JSON number
            # is rejected with HTTP 400 "The JSON value could not be converted to
            # System.String". Engines that declare a speed knob read it; the rest
            # ignore the key, and the atempo path below covers them.
            parameters.setdefault("speed", f"{float(speed):g}")
        # Voxta TTS accepts a per-request voice affect ("Angry", "Sad", …); it is
        # silently ignored by engines that declare none (see /api/tts/affects).
        affect = extra.get("affect")
        if affect:
            parameters["affect"] = str(affect)
        # A cold engine makes the first real utterance wait as long as the load,
        # so it gets the same ceiling as warm-up instead of the request default.
        audio = self._client.speak(text, service_id, self._culture, parameters,
                                   timeout=self._state.load_timeout if self._state else None)
        if not audio:
            raise RuntimeError("Voxta returned no audio for the request")
        # Chatterbox ignores `parameters.speed` outright (measured: 3.0 and 1.0
        # give the same duration), so rate has to be applied to the rendered
        # audio. Opt out with `postprocess_speed: false` on an engine that
        # already honours the key, or it would be sped up twice.
        if speed is not None and float(speed) != 1.0 and self._postprocess_speed:
            audio = _apply_speed(audio, float(speed))
        # Voxta's /api/tts/speak always answers WAV, so the extension must follow
        # the bytes rather than the caller's `format` hint — returning a .mp3
        # path that holds WAV data broke players that trust the suffix.
        out = Path(output_path).with_suffix(".wav")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(audio)
        if self._state is not None:
            # Audio came back: the engine is demonstrably resident. Recording
            # only a timestamp left the state "idle" after a real synthesis,
            # so is_ready() lied and the next warm() paid for a load it did not
            # need.
            self._state.mark_warm("tts")
        return str(out)


def _atempo_filter(factor: float) -> str:
    """ffmpeg ``atempo`` chain for *factor*, which may exceed atempo's 0.5-2.0 range.

    atempo only accepts 0.5-2.0 per instance, so a 3x request becomes 1.5*2.0.
    Tempo (not resampling) is what keeps the pitch natural while changing rate.
    """
    factor = max(0.25, min(4.0, float(factor)))
    if abs(factor - 1.0) < 1e-3:
        return ""
    parts = []
    while factor > 2.0:
        parts.append("atempo=2.0")
        factor /= 2.0
    while factor < 0.5:
        parts.append("atempo=0.5")
        factor /= 0.5
    parts.append(f"atempo={factor:.6g}")
    return ",".join(parts)


def _apply_speed(wav: bytes, factor: float) -> bytes:
    """Re-render *wav* at *factor* speed via ffmpeg. Returns the input on failure.

    Chatterbox has no rate control at all (its kernel takes exaggeration,
    temperature, cfg_weight, top_p, top_k, min_p, repetition_penalty and
    normalize_loudness — measured: speed=3.0 produced the same duration as
    speed=1.0), so a speed request has to happen after synthesis. Other engines
    may honour ``parameters.speed`` themselves; applying it again here would
    double the effect, so callers pass ``already_applied`` for those.
    """
    filt = _atempo_filter(factor)
    if not filt:
        return wav
    import subprocess
    import tempfile

    ffmpeg = _ffmpeg_for_stt()
    if not ffmpeg:
        logger.debug("voxta-voice: no ffmpeg; ignoring speed=%s", factor)
        return wav
    with tempfile.TemporaryDirectory(prefix="voxta-speed-") as tmp:
        src, dst = Path(tmp) / "in.wav", Path(tmp) / "out.wav"
        src.write_bytes(wav)
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
             "-filter:a", filt, "-c:a", "pcm_s16le", str(dst)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
        )
        if proc.returncode != 0 or not dst.exists():
            logger.warning("voxta-voice: atempo failed for speed=%s: %s", factor,
                           (proc.stderr or b"").decode("utf-8", "replace")[:200])
            return wav
        return dst.read_bytes()


# ----------------------------------------------------------------- STT provider


# Voxta's /api/transcription decodes with NAudio plus its own container sniffing
# and answers HTTP 500 `{"message":"The byte stream type is not supported."}` for
# anything it cannot open. Measured against a live 1.12 server with a real
# Telegram voice note: wav, mp3, m4a, flac and webm all transcribe; **ogg/opus
# does not** — which is exactly the format every Telegram voice message arrives
# in, so the default path used to fail on the most common input.
_STT_PASSTHROUGH_SUFFIXES = frozenset({".wav", ".mp3", ".m4a", ".flac", ".webm", ".aac", ".wma"})
_STT_TRANSCODE_SUFFIXES = frozenset({".ogg", ".opus", ".oga", ".weba", ".caf", ".amr", ".3gp", ".mp4", ".mkv"})


def _ffmpeg_for_stt() -> Optional[str]:
    """Path to an ffmpeg binary, or None.

    Prefers the host's own resolver (it knows about Hermes's bundled ffmpeg), then
    PATH. ``shutil.which`` alone is not enough: a bare ``hermes`` on a machine with
    no system ffmpeg still has one under ``$HERMES_HOME/tools``.
    """
    try:
        from tools.transcription_audio import _find_ffmpeg_binary  # type: ignore
        found = _find_ffmpeg_binary()
        if found:
            return str(found)
    except Exception:  # noqa: BLE001 - helper absent or moved on some builds
        pass
    return shutil.which("ffmpeg")


def _transcode_to_wav(raw: bytes) -> bytes:
    """Decode *raw* to 16 kHz mono PCM WAV via ffmpeg. Raises on failure."""
    import subprocess
    import tempfile

    ffmpeg = _ffmpeg_for_stt()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is required to convert this audio for Voxta's transcription "
            "endpoint (it cannot read ogg/opus)"
        )
    with tempfile.TemporaryDirectory(prefix="voxta-stt-") as tmp:
        src = Path(tmp) / "in.audio"
        dst = Path(tmp) / "out.wav"
        src.write_bytes(raw)
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
             "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
        )
        if proc.returncode != 0 or not dst.exists():
            detail = (proc.stderr or b"").decode("utf-8", "replace").strip()[:200]
            raise RuntimeError(f"ffmpeg could not decode this audio: {detail}")
        return dst.read_bytes()


def _looks_like_ogg(raw: bytes) -> bool:
    """True for OGG/Opus/'OggS' streams and raw Opus ('OpusHead') payloads."""
    return raw[:4] == b"OggS" or raw[:8] == b"OpusHead"


def _prepare_stt_upload(path: Path) -> tuple[bytes, str, str]:
    """``(bytes, filename, content_type)`` Voxta's transcription endpoint accepts.

    Suffix drives the normal case; the magic bytes override the suffix, because a
    ``.ogg`` recording is not always OGG and an extension-less temp file is common.
    """
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    needs_transcode = _looks_like_ogg(raw) or (
        suffix in _STT_TRANSCODE_SUFFIXES and suffix not in _STT_PASSTHROUGH_SUFFIXES)
    if needs_transcode:
        return _transcode_to_wav(raw), f"{path.stem or 'audio'}.wav", "audio/wav"
    content_type = {
        ".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg",
        ".opus": "audio/ogg", ".m4a": "audio/mp4", ".flac": "audio/flac",
        ".webm": "audio/webm", ".aac": "audio/aac",
    }.get(suffix, "application/octet-stream")
    return raw, path.name, content_type


class VoxtaSTT(TranscriptionProvider):
    """Voxta speech-to-text (SenseVoice, Whisper, Parakeet, … via Voxta)."""

    name = "voxta"
    display_name = "Voxta"

    def __init__(self, client: VoxtaClient, *, state: "EngineState | None" = None):
        self._client = client
        self._state = state

    def warm(self) -> None:
        """Mic surface opened — bring Voxta's recognizer up in the background.

        Idempotent, mirroring ``VoxtaTTS.warm``: Hermes re-warms on every
        acquire, so without this guard each mic open fired another silence
        transcription. Under ``stt_always_loaded`` (the default) the recognizer
        ships loaded with Voxta, so every one of those requests was wasted.
        """
        if self._state is None:
            return
        self._state.warm("stt")
        with self._state._lock:
            already = self._state.stt_state in ("warm", "unsupported")
            inflight = self._state._warmup_inflight.get("stt")
        if already or inflight:
            return
        self._state.kick_warmup("stt", self._load_engine)

    def _load_engine(self) -> None:
        """Force Voxta to instantiate the STT engine (blocking; runs off-thread).

        A silent 100 ms of 16 kHz mono PCM is the cheapest request that makes
        Voxta load the recognizer; the transcript is discarded.

        Kept even though the host does not currently call a plugin provider's
        ``warm()``: ``stt.always_loaded``/``stt_unload_after_seconds`` are part
        of the provider surface, and a host build that does signal leases gets a
        working cold start instead of nothing.
        """
        _rate = 16000
        silence = b"\x00" * (_rate * 2 // 10)   # 100 ms, 16-bit mono
        self._client.transcribe(silence, "warmup.wav", "audio/wav",
                                timeout=self._state.load_timeout if self._state else None)

    def release(self) -> None:
        """Mic surface closed — schedule the idle unload (unless kept resident)."""
        if self._state is not None:
            self._state.release("stt")

    def is_available(self) -> bool:
        return bool(self._client.api_key)

    def transcribe(self, file_path: str, *, model: Optional[str] = None,
                   language: Optional[str] = None, **extra: Any) -> dict[str, Any]:
        try:
            path = Path(file_path)
            audio, filename, content_type = _prepare_stt_upload(path)
            text = self._client.transcribe(audio, filename, content_type)
            if self._state is not None:
                # The recognizer answered: it is resident. This is the only
                # residency evidence STT ever produces (see mark_warm).
                self._state.mark_warm("stt")
            return {"success": True, "transcript": text, "provider": self.name, "error": ""}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            return {"success": False, "transcript": "", "provider": self.name,
                    "error": f"Voxta transcription failed: HTTP {exc.code} {detail}".strip()}
        except Exception as exc:  # noqa: BLE001 - envelope must not raise
            return {"success": False, "transcript": "", "provider": self.name,
                    "error": f"Voxta transcription failed: {exc}"}

# ------------------------------------------------------------------ registration


def _setting(ctx, key: str, default: Any = None) -> Any:
    try:
        value = ctx.get_config(key, None)
    except Exception:  # noqa: BLE001 - config absence must not break loading
        return default
    return default if value in (None, "") else value


def _make_client(ctx) -> VoxtaClient:
    base_url = _setting(ctx, "base_url", "") or os.environ.get("VOXTA_BASE_URL", DEFAULT_BASE_URL)
    api_key = (_setting(ctx, "api_key", "")
               or os.environ.get("VOXTA_API_KEY", "")
               or os.environ.get("VOXTA_KEY", ""))
    timeout = float(_setting(ctx, "timeout_seconds", 180.0) or 180.0)
    # `start_command` is used only when the port refuses a connection, so a
    # server that was stopped (or whose restart did not take) is brought back
    # automatically instead of failing read-aloud.
    start_command = str(_setting(ctx, "start_command", "") or "").strip()
    return VoxtaClient(str(base_url), str(api_key), timeout=timeout,
                       start_command=start_command)


def _float_setting(ctx, key: str, default: float) -> float:
    try:
        return max(0.0, float(_setting(ctx, key, default)))
    except (TypeError, ValueError):
        return default


def _bool_setting(ctx, key: str, default: bool) -> bool:
    raw = _setting(ctx, key, default)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in {"0", "false", "no", "off", ""}


def _live_setting_fn(ctx):
    """Settings reader for :class:`EngineState` so the status chip takes effect
    without restarting the agent (it writes config, then the next release reads it).

    ``ctx.get_config`` re-parses the whole ``config.yaml`` (measured 12.8 ms for a
    132 KB file), and a release reads 2-3 keys, so this memoizes the values for a
    short window. The TTL is long enough to collapse one release's reads and short
    enough that a chip change still lands on the next unrelated release.
    """
    ttl = 2.0
    cache: dict[str, Any] = {}
    cache_at = 0.0
    lock = threading.Lock()

    def _read(key: str, fallback: Any) -> Any:
        nonlocal cache_at
        now = time.monotonic()
        with lock:
            if key in cache and (now - cache_at) < ttl:
                return cache[key]
        if key == "stt_always_loaded":
            value = _bool_setting(ctx, key, bool(fallback))
        else:
            value = _float_setting(ctx, key, float(fallback))
        with lock:
            if (now - cache_at) >= ttl:
                cache.clear()
            cache[key] = value
            cache_at = now
        return value
    return _read


def register(ctx) -> None:  # noqa: ANN001 - host-provided plugin context
    client = _make_client(ctx)

    parameters = _setting(ctx, "parameters", None)
    if isinstance(parameters, str):
        try:
            parameters = json.loads(parameters)
        except json.JSONDecodeError:
            logger.warning("voxta-voice: settings.parameters is not valid JSON; ignoring")
            parameters = None

    state = EngineState(
        client,
        tts_unload_after=_float_setting(ctx, "tts_unload_after_seconds", 60.0),
        stt_unload_after=_float_setting(ctx, "stt_unload_after_seconds", 600.0),
        # STT measured ~0.6s warm and its engine ships loaded with Voxta, so it
        # stays resident by default. Set stt_always_loaded=false to make it
        # follow the same lease/idle policy as TTS.
        stt_always_loaded=_bool_setting(ctx, "stt_always_loaded", True),
        # Unloading Voxta's modules needs an admin *role* (not just scopes):
        # DELETE /api/runtime is 403 for an app key even with every scope granted.
        can_unload=_bool_setting(ctx, "allow_unload", False),
        # The mechanism that actually frees VRAM from an app key: restart Voxta.
        # Opt-in, because it interrupts any other client's chat.
        restart_command=str(_setting(ctx, "restart_command", "") or "").strip(),
        restart_timeout=_float_setting(ctx, "restart_timeout_seconds", 120.0),
        # Live re-read so a chip change applies on the next release, not restart.
        restart_min_interval=_float_setting(ctx, "restart_min_interval_seconds", 600.0),
        settings_fn=_live_setting_fn(ctx),
        warm_on_lease=_bool_setting(ctx, "warm_on_lease", True),
        load_timeout=_float_setting(ctx, "load_timeout_seconds", 300.0),
    )

    tts = VoxtaTTS(
        client,
        service_id=str(_setting(ctx, "tts_service_id", "") or ""),
        culture=str(_setting(ctx, "culture", DEFAULT_CULTURE) or DEFAULT_CULTURE),
        parameters=parameters if isinstance(parameters, dict) else None,
        state=state,
        postprocess_speed=_bool_setting(ctx, "postprocess_speed", _DEFAULT_POSTPROCESS_SPEED),
    )
    stt = VoxtaSTT(client, state=state)

    ctx.register_tts_provider(tts)
    ctx.register_transcription_provider(stt)

    # Exposed for the desktop half's status chip (harmless if the host ignores it).
    try:
        ctx._voxta_engine_state = state
    except Exception:  # noqa: BLE001 - host context may be slotted
        pass

    # Publisher first, so the initial write and every later notify take the same path.
    state._publisher = _publish_state
    _publish_state(state)

    # Keep the file fresh while idle: a chip that only sees writes on state
    # changes cannot distinguish a quiet agent from a dead one.
    stop_heartbeat = threading.Event()

    def _heartbeat() -> None:
        while not stop_heartbeat.wait(_heartbeat_seconds()):
            _publish_state(state)

    threading.Thread(target=_heartbeat, name="voxta-state-heartbeat", daemon=True).start()

    def _shutdown() -> None:
        stop_heartbeat.set()
        client.close()

    # Release the pooled HTTP connection when the plugin is disabled/reloaded.
    try:
        ctx.on_unload(_shutdown)
    except Exception:  # noqa: BLE001 - older hosts may not expose the hook
        pass

    if not client.api_key:
        logger.warning(
            "voxta-voice: no API key configured — set plugins.entries.voxta-voice."
            "settings.api_key or the VOXTA_API_KEY environment variable."
        )


def _publish_state(state: "EngineState") -> None:
    """Write the residency facts the status chip reads.

    The chip renders in the dashboard process while the leases run in the agent
    process, so the handoff is a small JSON file under ``cache/voxta-voice``.
    Best-effort by design: a failed write must never break plugin loading.
    """
    try:
        home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
        out_dir = home / "cache" / "voxta-voice"
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            **state.snapshot(),
            "updated_at": time.time(),
            # Identifies THIS process. The chip uses it to tell a live agent
            # apart from a dead one whose last write is still on disk — a stale
            # file used to render as a live "TTS loading…" forever.
            "agent_pid": os.getpid(),
            "base_url": state.client.base_url,
        }
        target = out_dir / "_engine_state.json"
        # Write beside the target and replace, so a poll never reads half a file.
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001 - telemetry only
        logger.debug("voxta-voice: could not publish engine state: %s", exc)


def _heartbeat_seconds() -> float:
    """How often to re-publish while nothing changes (``state_heartbeat_seconds``).

    Without this the file only changes when a lease or engine state does, so a
    healthy idle agent looks identical to a dead one.
    """
    return 20.0


def engine_state(ctx) -> EngineState | None:  # noqa: ANN001 - for the dashboard half
    """Accessor used by the plugin's HTTP routes to render the status chip."""
    return getattr(ctx, "_voxta_engine_state", None)
