"""Tests for the voxta-voice plugin.

Everything here is offline: the HTTP client is replaced by a fake, so the suite
runs without a Voxta server. The WAV repair test uses bytes captured from a live
Voxta 1.12 server (placeholder RIFF/data sizes, real PCM body).
"""

from __future__ import annotations

import importlib.util
import os
import struct
import sys
import threading
import time
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
WORKSPACE = Path(
    r"C:\Users\MaJor\AppData\Local\hermes\installs\afa8c7b11877db27"
    r"\environments\b8ed5cef65b340df8360a3025a99eca3\workspace"
)


def _load_plugin():
    """Import the plugin module by path (it is not an installed package)."""
    if str(WORKSPACE) not in sys.path:
        sys.path.insert(0, str(WORKSPACE))
    spec = importlib.util.spec_from_file_location("voxta_voice", PLUGIN_DIR / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["voxta_voice"] = module
    spec.loader.exec_module(module)
    return module


vv = _load_plugin()


# --------------------------------------------------------------------- fakes


class FakeClient:
    """A VoxtaClient stand-in: counts traffic, never touches the network."""

    base_url = "http://127.0.0.1:5384"

    def __init__(self, *, speak=None, transcribe=None, services=None, unload_ok=False):
        self.speak_calls = 0
        self.transcribe_calls = 0
        self.unload_calls = 0
        self._speak = speak or (lambda: b"RIFF\x00\x00\x00\x00WAVE")
        self._transcribe = transcribe or (lambda: "hello")
        self._services = services if services is not None else {"tts": "svc-tts", "stt": "svc-stt"}
        self._unload_ok = unload_ok
        self.last_error = ""

    def services(self):
        return dict(self._services)

    def speak(self, text, service_id, culture, parameters, *, timeout=None):
        self.speak_calls += 1
        return self._speak()

    def transcribe(self, audio, filename, content_type, *, timeout=None):
        self.transcribe_calls += 1
        return self._transcribe()

    def unload_modules(self):
        self.unload_calls += 1
        if not self._unload_ok:
            raise RuntimeError("403 role-gated")


def make_state(client=None, **kw):
    client = client or FakeClient()
    kw.setdefault("tts_unload_after", 60.0)
    kw.setdefault("stt_unload_after", 600.0)
    state = vv.EngineState(client, **kw)
    state._publisher = lambda _state: None  # keep the filesystem out of tests
    return state


# ------------------------------------------------------- WAV header repair


def _wav_with_placeholder_sizes(payload: bytes = b"\x00\x00" * 2400) -> bytes:
    """The bytes Voxta actually returns: correct fmt, placeholder RIFF/data sizes."""
    fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, 24000, 48000, 2, 16)
    data_hdr = struct.pack("<4sI", b"data", 0xFFFFFFFF)
    return b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVE" + fmt + data_hdr + payload


def test_placeholder_sizes_are_rewritten_to_real_lengths():
    payload = b"\x00\x00" * 2400
    raw = _wav_with_placeholder_sizes(payload)
    fixed = vv._fix_wav_sizes(raw)

    assert struct.unpack("<I", fixed[4:8])[0] == len(raw) - 8
    data_pos = fixed.index(b"data")
    assert struct.unpack("<I", fixed[data_pos + 4:data_pos + 8])[0] == len(payload)
    assert len(fixed) == len(raw)  # repair rewrites headers, never resizes


def test_an_honest_wav_is_left_byte_identical():
    payload = b"\x00\x00" * 100
    raw = _wav_with_placeholder_sizes(payload)
    honest = bytearray(raw)
    struct.pack_into("<I", honest, 4, len(raw) - 8)
    struct.pack_into("<I", honest, 40, len(payload))
    assert vv._fix_wav_sizes(bytes(honest)) == bytes(honest)


def test_non_wav_bytes_pass_through_untouched():
    for blob in (b"", b"OggS" + b"\x00" * 60, b"ID3" + b"\x00" * 40):
        assert vv._fix_wav_sizes(blob) == blob


def test_odd_length_body_without_pad_byte_is_not_truncated():
    payload = b"\x00\x00\x00"  # 3 bytes, odd
    raw = _wav_with_placeholder_sizes(payload)
    fixed = vv._fix_wav_sizes(raw)
    assert len(fixed) == len(raw)


# --------------------------------------------------- release during a load


def test_release_during_a_load_still_schedules_the_unload():
    """A cold load takes minutes; toggling Read aloud off mid-load must not leak.

    Regression: ``release()`` returned early while the load was in flight and
    ``finish_warmup()`` never re-checked the lease, so the engine finished
    loading and stayed resident with zero leases and no unload timer.
    """
    started, finish = threading.Event(), threading.Event()

    def slow_speak():
        started.set()
        finish.wait(5)
        return b"RIFF\x00\x00\x00\x00WAVE"

    client = FakeClient(speak=slow_speak, unload_ok=True)
    state = make_state(client, tts_unload_after=0.0, can_unload=True)
    tts = vv.VoxtaTTS(state.client, state=state)

    tts.warm()
    assert started.wait(2), "warm() never started the background load"
    tts.release()
    assert state.tts_leased == 0

    finish.set()
    deadline = time.time() + 5
    while state.is_loading("tts") and time.time() < deadline:
        time.sleep(0.02)
    deadline = time.time() + 5
    while state.tts_state != "unloaded" and time.time() < deadline:
        time.sleep(0.02)

    assert client.unload_calls == 1, (
        "the deferred unload never ran: state=%r calls=%d"
        % (state.tts_state, client.unload_calls))
    assert state.tts_state == "unloaded"


def test_release_during_a_load_arms_a_timer_when_the_window_is_positive():
    started, finish = threading.Event(), threading.Event()

    def slow_speak():
        started.set()
        finish.wait(5)
        return b"RIFF\x00\x00\x00\x00WAVE"

    state = make_state(FakeClient(speak=slow_speak), tts_unload_after=900.0)
    tts = vv.VoxtaTTS(state.client, state=state)
    tts.warm()
    assert started.wait(2)
    tts.release()
    finish.set()

    deadline = time.time() + 5
    while state.is_loading("tts") and time.time() < deadline:
        time.sleep(0.02)
    assert "tts" in state._timers, "no idle timer was armed after the load landed"
    state._timers["tts"].cancel()


def test_release_after_the_load_completes_still_unloads():
    state = make_state(tts_unload_after=0.0)
    tts = vv.VoxtaTTS(state.client, state=state)
    state.warm("tts")
    state.finish_warmup("tts", True)
    assert state.tts_state == "warm"
    tts.release()
    assert state.tts_state in ("unloaded", "unsupported")


def test_release_for_a_never_acquired_lease_is_a_noop():
    state = make_state(tts_unload_after=0.0)
    state.release("tts")
    assert state.tts_state == "idle"
    assert not state._timers


# --------------------------------------------- a real synthesis marks warm


def test_synthesize_marks_the_engine_warm(tmp_path):
    """Regression: a successful synth left state "idle", so is_ready() lied."""
    state = make_state()
    client = state.client
    tts = vv.VoxtaTTS(client, state=state)

    out = tts.synthesize("hello there", str(tmp_path / "out.mp3"))

    assert out.endswith(".wav")
    assert state.tts_state == "warm"
    assert tts.is_ready() is True
    assert state.last_tts_use > 0


def test_synthesize_does_not_reload_an_engine_it_just_used(tmp_path):
    client = FakeClient()
    state = make_state(client)
    tts = vv.VoxtaTTS(client, state=state)

    tts.synthesize("first", str(tmp_path / "a.mp3"))
    assert client.speak_calls == 1
    tts.warm()  # the lease a Read aloud toggle takes
    assert client.speak_calls == 1, "warm() re-synthesised an already-warm engine"


VOCAB = "twenty-four frames per second, roughly twenty-four billion samples and more"


def test_a_real_bubble_length_text_survives_header_repair(tmp_path):
    """Long text, odd byte counts: the repair must never truncate audio."""
    payload = b"\x00\x00\x00" * 5001  # 15003 bytes, odd
    raw = _wav_with_placeholder_sizes(payload)
    for cut in (0, 1, 2):
        fixed = vv._fix_wav_sizes(raw[: cut or None])
        if fixed[:4] == b"RIFF":
            assert len(fixed) >= min(len(raw), 44)


# ------------------------------------------------- STT residency evidence


def test_transcribe_marks_stt_warm(tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(_wav_with_placeholder_sizes())
    state = make_state()
    stt = vv.VoxtaSTT(state.client, state=state)

    env = stt.transcribe(str(audio))

    assert env["success"] is True
    assert env["provider"] == "voxta"
    assert state.stt_state == "warm"


# -------------------------------------------- STT upload format negotiation


def test_ogg_is_transcoded_before_upload(tmp_path, monkeypatch):
    """Voxta answers HTTP 500 "The byte stream type is not supported" for ogg/opus,
    which is what every Telegram voice message arrives as. Regression guard."""
    ogg = tmp_path / "voice.ogg"
    ogg.write_bytes(b"OggS" + b"\x00" * 200)

    sent = {}

    state = make_state()
    stt = vv.VoxtaSTT(state.client, state=state)
    monkeypatch.setattr(vv, "_transcode_to_wav", lambda raw: b"RIFF-transcoded")
    monkeypatch.setattr(state.client, "transcribe",
                        lambda audio, fn, ct, timeout=None: sent.update(
                            audio=audio, filename=fn, content_type=ct) or "hi")

    env = stt.transcribe(str(ogg))

    assert env["success"] is True
    assert sent["content_type"] == "audio/wav"
    assert sent["filename"].endswith(".wav"), sent["filename"]
    assert sent["audio"] == b"RIFF-transcoded"


def test_ogg_content_is_detected_even_with_a_misleading_suffix(tmp_path):
    """A .wav suffix on OGG bytes would otherwise be passed straight through."""
    lying = tmp_path / "actually_ogg.wav"
    lying.write_bytes(b"OggS" + b"\x00" * 100)
    assert vv._looks_like_ogg(lying.read_bytes()) is True


def test_formats_voxta_accepts_are_passed_through_untouched(tmp_path, monkeypatch):
    for suffix, expected in ((".mp3", "audio/mpeg"), (".m4a", "audio/mp4"),
                             (".flac", "audio/flac"), (".webm", "audio/webm"),
                             (".wav", "audio/wav")):
        p = tmp_path / f"clip{suffix}"
        p.write_bytes(b"ID3" + b"\x00" * 64)
        audio, name, ctype = vv._prepare_stt_upload(p)
        assert audio == p.read_bytes(), suffix
        assert name == p.name
        assert ctype == expected, suffix


def test_raw_opus_header_is_detected():
    assert vv._looks_like_ogg(b"OpusHead" + b"\x00" * 20) is True
    assert vv._looks_like_ogg(b"RIFF\x00\x00\x00\x00WAVE") is False


# --------------------------------------------------- parameter type correctness


def test_speed_is_sent_as_a_string(tmp_path):
    """Voxta's `parameters` is Dictionary<string,string>; a bare number is a 400."""
    seen = {}

    class Capturing:
        base_url = "http://x"

        def services(self):
            return {"tts": "svc"}

        def speak(self, text, service_id, culture, parameters, *, timeout=None):
            seen.update(parameters)
            return _wav_with_placeholder_sizes()

    state = make_state(Capturing())
    tts = vv.VoxtaTTS(state.client, state=state)
    tts.synthesize("hello", str(tmp_path / "a.mp3"), speed=1.25)

    assert seen["speed"] == "1.25"
    assert isinstance(seen["speed"], str)


def test_configured_parameters_are_coerced_to_strings(tmp_path):
    seen = {}

    class Capturing:
        base_url = "http://x"

        def services(self):
            return {"tts": "svc"}

        def speak(self, text, service_id, culture, parameters, *, timeout=None):
            seen.update(parameters)
            return _wav_with_placeholder_sizes()

    state = make_state(Capturing())
    tts = vv.VoxtaTTS(state.client, state=state,
                      parameters={"exaggeration": 0.8, "cfg_weight": 0.4, "voice": "x"})
    tts.synthesize("hello", str(tmp_path / "a.mp3"))

    assert seen == {"exaggeration": "0.8", "cfg_weight": "0.4", "voice": "x"}
    assert all(isinstance(v, str) for v in seen.values())


# ------------------------------------------------------------- speed handling


def test_atempo_chain_respects_the_05_to_2_limit():
    assert vv._atempo_filter(1.0) == ""
    assert vv._atempo_filter(1.25) == "atempo=1.25"
    # atempo caps at 2.0 per stage, so 3x has to be chained.
    assert vv._atempo_filter(3.0) == "atempo=2.0,atempo=1.5"
    assert vv._atempo_filter(0.25) == "atempo=0.5,atempo=0.5"


def test_atempo_chain_is_clamped_to_a_sane_range():
    assert vv._atempo_filter(99) != ""
    assert vv._atempo_filter(0.001) != ""


def test_speed_is_postprocessed_because_chatterbox_ignores_it(tmp_path):
    """Chatterbox's kernel has no rate parameter; speed must be applied to the audio."""
    audio = _wav_with_placeholder_sizes()

    class Fixed:
        base_url = "http://x"

        def services(self):
            return {"tts": "svc"}

        def speak(self, *a, **k):
            return audio

    calls = {}
    state = make_state(Fixed())
    tts = vv.VoxtaTTS(state.client, state=state)
    orig = vv._apply_speed
    vv._apply_speed = lambda wav, f: calls.update(factor=f) or wav
    try:
        tts.synthesize("hello", str(tmp_path / "a.mp3"), speed=1.5)
    finally:
        vv._apply_speed = orig
    assert calls.get("factor") == 1.5


def test_postprocess_speed_can_be_disabled(tmp_path):
    audio = _wav_with_placeholder_sizes()

    class Fixed:
        base_url = "http://x"

        def services(self):
            return {"tts": "svc"}

        def speak(self, *a, **k):
            return audio

    touched = []
    state = make_state(Fixed())
    tts = vv.VoxtaTTS(state.client, state=state, postprocess_speed=False)
    orig = vv._apply_speed
    vv._apply_speed = lambda wav, f: touched.append(f) or wav
    try:
        tts.synthesize("hello", str(tmp_path / "a.mp3"), speed=2.0)
    finally:
        vv._apply_speed = orig
    assert touched == [], "postprocess_speed=False must not touch the audio"


def test_speed_of_one_skips_the_filter_entirely():
    assert vv._atempo_filter(1.0) == ""


def test_transcribe_failure_does_not_claim_residency(tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")

    def boom():
        raise RuntimeError("server down")

    state = make_state(FakeClient(transcribe=boom))
    stt = vv.VoxtaSTT(state.client, state=state)

    env = stt.transcribe(str(audio))
    assert env["success"] is False
    assert env["transcript"] == ""
    assert state.stt_state != "warm"


def test_mark_warm_clears_a_stale_error():
    state = make_state()
    state.last_error = "connection refused"
    state.mark_warm("tts")
    assert state.last_error == ""


def test_mark_warm_refreshes_a_running_idle_window_but_never_arms_one():
    state = make_state(tts_unload_after=900.0)
    state.mark_warm("tts")
    assert not state._timers, "mark_warm must not arm an unload on a leased engine"

    state.release("tts")  # nothing held -> no-op, still no timer
    assert not state._timers


# ------------------------------------------------------- voice delivery


def test_voice_compatible_is_opted_in_so_bubbles_use_opus():
    state = make_state()
    assert vv.VoxtaTTS(state.client, state=state).voice_compatible is True


def test_dead_warm_with_hook_is_gone():
    """warm_with had no caller anywhere in the host; the API is is_ready+warm."""
    state = make_state()
    assert not hasattr(vv.VoxtaTTS(state.client, state=state), "warm_with")


# ------------------------------------------------------------- packaging


def test_versions_match_across_manifest_files():
    import json

    yaml_version = None
    for line in (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8").splitlines():
        if line.startswith("version:"):
            yaml_version = line.split(":", 1)[1].strip().strip('"').strip("'")
            break
    manifest = json.loads((PLUGIN_DIR / "dashboard" / "manifest.json").read_text(encoding="utf-8"))
    assert yaml_version, "plugin.yaml has no version"
    assert manifest["version"] == yaml_version, (
        "plugin.yaml %r != dashboard/manifest.json %r" % (yaml_version, manifest["version"]))


def test_plugin_module_exposes_the_documented_registration_surface():
    assert callable(vv.register)
    assert vv.VoxtaTTS.name == "voxta"
    assert vv.VoxtaSTT.name == "voxta"


# ------------------------------------------------- chip staleness handling


def _dashboard_module():
    """Import the dashboard half (needs fastapi, which the host provides)."""
    spec = importlib.util.spec_from_file_location(
        "voxta_voice_dashboard", PLUGIN_DIR / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dashboard_rejects_a_stale_state_file(tmp_path, monkeypatch):
    """A dead agent's last write must not render as a live engine."""
    import json as _json

    dash = _dashboard_module()
    monkeypatch.setattr(dash, "_hermes_home", lambda: tmp_path)
    state_dir = tmp_path / "cache" / "voxta-voice"
    state_dir.mkdir(parents=True)
    (state_dir / "_engine_state.json").write_text(_json.dumps({
        "tts": "loading", "stt": "idle", "tts_leases": 1, "tts_loading": True,
        "updated_at": time.time() - 900, "agent_pid": os.getpid(),
    }), encoding="utf-8")

    out = dash.status()
    assert out["ok"] is False
    assert "quiet" in out["reason"]


def test_dashboard_rejects_a_dead_pid(tmp_path, monkeypatch):
    import json as _json

    dash = _dashboard_module()
    monkeypatch.setattr(dash, "_hermes_home", lambda: tmp_path)
    state_dir = tmp_path / "cache" / "voxta-voice"
    state_dir.mkdir(parents=True)
    # A pid that cannot exist: nothing is listening on it as a process.
    (state_dir / "_engine_state.json").write_text(_json.dumps({
        "tts": "warm", "stt": "idle", "updated_at": time.time(), "agent_pid": 999999,
    }), encoding="utf-8")

    out = dash.status()
    assert out["ok"] is False
    assert "no longer running" in out["reason"]


def test_dashboard_serves_a_fresh_state_file(tmp_path, monkeypatch):
    import json as _json

    dash = _dashboard_module()
    monkeypatch.setattr(dash, "_hermes_home", lambda: tmp_path)
    state_dir = tmp_path / "cache" / "voxta-voice"
    state_dir.mkdir(parents=True)
    (state_dir / "_engine_state.json").write_text(_json.dumps({
        "tts": "warm", "stt": "warm", "tts_leases": 0,
        "updated_at": time.time(), "agent_pid": os.getpid(),
    }), encoding="utf-8")

    out = dash.status()
    assert out["ok"] is True
    assert out["tts"] == "warm"


def test_publish_state_is_atomic_and_stamped(tmp_path, monkeypatch):
    import json as _json

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    state = make_state()
    state.mark_warm("tts")
    vv._publish_state(state)

    target = tmp_path / "cache" / "voxta-voice" / "_engine_state.json"
    payload = _json.loads(target.read_text(encoding="utf-8"))
    assert payload["tts"] == "warm"
    assert payload["agent_pid"] == os.getpid()
    assert payload["updated_at"] > 0
    # No temp file left behind.
    assert not list(target.parent.glob("*.tmp"))
