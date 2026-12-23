"""Offline regression suite for strata-lifecycle.

Runs against a normal interpreter, never touches the network, never starts or stops a real
Strata instance, and never writes config.yaml: every Hermes/HTTP/process edge is stubbed.
Safe to run against a live install and live gateway.

    python tests_regress.py

Exit code 0 when every check passes. The suite prints one line per failure with the check
name and what actually happened, so a regression names itself.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
CHECKS: list[str] = []
FAILURES: list[str] = []


def check(name: str, cond: object, detail: str = "") -> None:
    CHECKS.append(name)
    if not cond:
        FAILURES.append(f"{name}{(' — ' + detail) if detail else ''}")


def eq(name: str, got: object, want: object) -> None:
    check(name, got == want, f"got {got!r}, want {want!r}")


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ── the two stdlib halves ────────────────────────────────────────────────────

launch = load("strata_launch_under_test", "strata_launch.py")
catalog = load("strata_catalog_under_test", "strata_catalog.py")
agent = load("strata_lifecycle_under_test", "__init__.py")


# ── URL parsing ──────────────────────────────────────────────────────────────


def test_urls() -> None:
    eq("url/inference-endpoint", agent._host_port("http://127.0.0.1:18500/v1"), ("127.0.0.1", 18500))
    eq("url/root-strips-v1", agent._api_root("http://127.0.0.1:18500/v1"), "http://127.0.0.1:18500")
    eq("url/root-keeps-path", agent._api_root("http://gw.example.com/strata/v1"),
       "http://gw.example.com/strata")
    eq("url/no-port-defaults-18500", agent._host_port("http://127.0.0.1"), ("127.0.0.1", 18500))
    eq("url/schemeless", agent._host_port("127.0.0.1:18501/v1"), ("127.0.0.1", 18501))
    eq("url/https-default-port", agent._host_port("https://gw.example.com", want_root=True)[1], 443)
    eq("url/root-preserves-scheme", agent._api_root("https://gw.example.com:8443/v1"),
       "https://gw.example.com:8443")
    eq("url/garbage-falls-back", agent._host_port("::not a url::")[1], agent.DEFAULT_PORT)
    # A trailing slash and a chat path both resolve to the same root.
    eq("url/trailing-slash", agent._api_root("http://127.0.0.1:18500/v1/"),
       "http://127.0.0.1:18500")
    eq("url/full-chat-path", agent._api_root("http://127.0.0.1:18500/v1/chat/completions"),
       "http://127.0.0.1:18500")


# ── provider matching ────────────────────────────────────────────────────────


def test_matching() -> None:
    m = agent._provider_matches
    check("match/by-slug", m("strata", None, "strata", "http://127.0.0.1:18500"))
    check("match/slug-case", m("Strata", None, "strata", "http://127.0.0.1:18500"))
    check("match/custom-provider-by-endpoint",
          m("custom", "http://localhost:18500/v1", "strata", "http://127.0.0.1:18500/v1"))
    check("match/ipv6-loopback",
          m("custom", "http://[::1]:18500/v1", "strata", "http://127.0.0.1:18500"))
    check("match/other-port", not m("custom", "http://127.0.0.1:18501/v1", "strata",
                                    "http://127.0.0.1:18500"))
    check("match/other-host", not m("custom", "http://10.0.0.5:18500/v1", "strata",
                                    "http://127.0.0.1:18500"))
    check("match/empty", not m("", "", "strata", "http://127.0.0.1:18500"))


def test_endpoint_message() -> None:
    f = agent._mentions_endpoint
    check("msg/root", f("cannot connect to http://127.0.0.1:18500/v1/models",
                        "http://127.0.0.1:18500"))
    check("msg/httpx-shape", f("All connection attempts failed (host='127.0.0.1', port=18500)",
                               "http://127.0.0.1:18500"))
    check("msg/unrelated", not f("host='127.0.0.1', port=8888", "http://127.0.0.1:18500"))
    check("msg/empty", not f("", "http://127.0.0.1:18500"))


# ── settings coercion + declared ids ────────────────────────────────────────


def test_settings_helpers() -> None:
    b = agent._as_bool
    eq("bool/true-string", b("true", default=False), True)
    eq("bool/false-string", b("false", default=True), False)
    eq("bool/off", b("off", default=True), False)
    eq("bool/one", b("1", default=False), True)
    eq("bool/none-default", b(None, default=True), True)
    eq("bool/int", b(0, default=True), False)
    eq("bool/number-str-fallback", b("maybe", default=True), True)

    cfg = {"providers": {"strata": {"models": {"a": {}, "b": {}}}}}
    eq("declared/dict", agent._declared_ids(cfg, "strata"), ["a", "b"])
    eq("declared/list-dicts",
       agent._declared_ids({"providers": {"strata": {"models": [{"id": "x"}, {"id": None}, 7]}}},
                           "strata"), ["x"])
    eq("declared/comma-string",
       agent._declared_ids({"providers": {"strata": {"models": "a, b ,"}}}, "strata"), ["a", "b"])
    eq("declared/missing", agent._declared_ids({}, "strata"), [])
    eq("declared/blank-string",
       agent._declared_ids({"providers": {"strata": {"models": "   "}}}, "strata"), [])


# ── catalog filter ──────────────────────────────────────────────────────────


def test_catalog() -> None:
    is_chat = catalog.is_chat_model
    check("catalog/text-output",
          is_chat({"architecture": {"output_modalities": ["text"]}}, "qwen4-35b-a3b"))
    check("catalog/image-output-rejected",
          not is_chat({"architecture": {"output_modalities": ["image"]}}, "strata-image"))
    check("catalog/missing-architecture",
          is_chat({"id": "qwen4-35b-a3b-balanced"}, "qwen4-35b-a3b-balanced"))
    check("catalog/embedding-name", not is_chat(None, "bge-m3-embedding"))
    check("catalog/tts-name", not is_chat(None, "kittentts-mini"))
    check("catalog/blank", not is_chat(None, ""))

    items = [
        {"id": "qwen4-35b-a3b-balanced", "max_model_len": 262144},
        {"id": "strata-image", "architecture": {"output_modalities": ["image"]}},
        {"id": "qwen4-35b-a3b-balanced"},
    ]
    eq("catalog/chat-ids-dedupe", catalog.chat_ids(items), ["qwen4-35b-a3b-balanced"])
    eq("catalog/context-max-model-len", catalog.context_of(items, "qwen4-35b-a3b-balanced"), 262144)
    eq("catalog/context-limit-nested",
       catalog.context_of([{"id": "m", "limit": {"context": 32768}}], "m"), 32768)
    eq("catalog/context-absent", catalog.context_of([{"id": "m"}], "m"), 0)
    eq("catalog/chat-ids-empty", catalog.chat_ids(None), [])


# ── health / catalog HTTP parsing (stubbed) ─────────────────────────────────


def test_http_parsing() -> None:
    calls: list[str] = []

    def fake_json_get(url, key, timeout):
        calls.append(url)
        if url.endswith("/health"):
            return {"status": "ok", "service": "strata", "model": "m", "loaded": True}
        if url.endswith("/v1/models"):
            return {"object": "list", "data": [{"id": "m"}]}
        return None

    original = agent._json_get
    agent._json_get = fake_json_get
    try:
        health = agent._health("http://127.0.0.1:18500/v1", "k")
        eq("health/parsed", health.get("model"), "m")
        check("health/probes-root-not-v1", calls[-1] == "http://127.0.0.1:18500/health", calls[-1])
        eq("catalog/live-ids", [m["id"] for m in agent._live_catalog("http://127.0.0.1:18500/v1", "k")],
           ["m"])

        # A 200 from something that is NOT Strata must not count as healthy.
        agent._json_get = lambda url, key, timeout: {"status": "ok"}
        check("health/rejects-foreign-server", agent._health("http://127.0.0.1:18500", "") is None)

        # An empty catalog is "up with nothing loaded", not "server down": sync must skip.
        agent._json_get = lambda url, key, timeout: {"object": "list", "data": []}
        eq("catalog/empty-is-not-none", agent._live_catalog("http://127.0.0.1:18500", ""), [])
        agent._json_get = lambda url, key, timeout: None
        check("catalog/down-is-none", agent._live_catalog("http://127.0.0.1:18500", "") is None)
    finally:
        agent._json_get = original


# ── catalog sync (config stubbed) ───────────────────────────────────────────


def test_sync() -> None:
    saved: list[dict] = []

    def fake_load():
        return json.loads(json.dumps(CURRENT["cfg"]))

    def fake_save(cfg):
        CURRENT["cfg"] = json.loads(json.dumps(cfg))
        saved.append(cfg)

    fake_cfg_mod = types.ModuleType("hermes_cli.config")
    fake_cfg_mod.load_config = fake_load
    fake_cfg_mod.save_config = fake_save
    fake_mod = types.ModuleType("hermes_cli")
    fake_mod.config = fake_cfg_mod
    original = sys.modules.get("hermes_cli")
    had = "hermes_cli" in sys.modules
    sys.modules["hermes_cli"] = fake_mod
    sys.modules["hermes_cli.config"] = fake_cfg_mod

    CURRENT = {"cfg": {
        "providers": {"strata": {
            "name": "Strata",
            "base_url": "http://127.0.0.1:18500/v1",
            "model": "old-model-id",
            "models": {"old-model-id": {"reasoning_efforts": ["low", "high", "xhigh"]},
                       "stale-id": {}},
            "key_env": "STRATA_API_KEY",
        }},
    }}

    original_live = agent._live_catalog
    try:
        agent._live_catalog = lambda base_url, key, timeout=0: [
            {"id": "qwen4-35b-a3b-balanced", "max_model_len": 262144,
             "architecture": {"output_modalities": ["text"]}},
            {"id": "strata-image", "architecture": {"output_modalities": ["image"]}},
        ]
        n = agent._sync_models("http://127.0.0.1:18500/v1", "k", "strata")
        prov = CURRENT["cfg"]["providers"]["strata"]
        eq("sync/count", n, 1)
        eq("sync/models-written", list(prov["models"]), ["qwen4-35b-a3b-balanced"])
        eq("sync/default-repointed", prov["model"], "qwen4-35b-a3b-balanced")
        eq("sync/context-written", prov.get("context_length"), 262144)
        eq("sync/discovered-marker", prov.get("models_discovered"), True)
        eq("sync/discovery-off", prov.get("discover_models"), False)
        eq("sync/payload-preserved", prov["name"], "Strata")
        eq("sync/key-env-preserved", prov["key_env"], "STRATA_API_KEY")
        # Per-model metadata follows the repointed id instead of being dropped (the 400
        # "Unexpected reasoning effort" regression when a build id changes).
        eq("sync/efforts-carried",
           prov["models"]["qwen4-35b-a3b-balanced"].get("reasoning_efforts"),
           ["low", "high", "xhigh"])

        # A second identical sync must not rewrite config at all.
        writes = len(saved)
        eq("sync/noop-count", agent._sync_models("http://127.0.0.1:18500/v1", "k", "strata"), 0)
        eq("sync/noop-no-write", len(saved), writes)

        # Server down: nothing pruned, nothing written.
        agent._live_catalog = lambda base_url, key, timeout=0: None
        before = json.dumps(CURRENT["cfg"], sort_keys=True)
        eq("sync/down-count", agent._sync_models("http://127.0.0.1:18500/v1", "k", "strata"), 0)
        eq("sync/down-unchanged", json.dumps(CURRENT["cfg"], sort_keys=True), before)

        # Catalog with only an image model: leave the picker alone.
        agent._live_catalog = lambda base_url, key, timeout=0: [
            {"id": "strata-image", "architecture": {"output_modalities": ["image"]}}]
        eq("sync/image-only-count", agent._sync_models("http://127.0.0.1:18500/v1", "k", "strata"), 0)
        eq("sync/image-only-unchanged", json.dumps(CURRENT["cfg"], sort_keys=True), before)

        # A provider row that does not exist is not invented.
        CURRENT["cfg"]["providers"].pop("strata")
        eq("sync/missing-provider", agent._sync_models("http://127.0.0.1:18500/v1", "k", "strata"), 0)
        check("sync/missing-provider-not-created", "strata" not in CURRENT["cfg"]["providers"])
    finally:
        agent._live_catalog = original_live
        if had:
            sys.modules["hermes_cli"] = original
        else:
            sys.modules.pop("hermes_cli", None)
        sys.modules.pop("hermes_cli.config", None)


# ── start path ──────────────────────────────────────────────────────────────


def test_read_tail() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "_strata_start.log"
        path.write_text('{"schema_version": 1, "ok": false, "error": {"code": 5, '
                        '"message": "cannot read run config (FileNotFoundError)"}}\n',
                        encoding="utf-8")
        eq("tail/json-error", launch.read_tail(path), "cannot read run config (FileNotFoundError)")

        path.write_text("checking the engine\nstarting profile app-1\nport 18500 is held\n",
                        encoding="utf-8")
        eq("tail/last-line", launch.read_tail(path), "port 18500 is held")

        path.write_text("", encoding="utf-8")
        eq("tail/empty", launch.read_tail(path), "")
        eq("tail/missing", launch.read_tail(Path(tmp) / "nope.log"), "")
        eq("tail/none", launch.read_tail(None), "")

        # A long message is truncated so it cannot fill the chip's note.
        path.write_text(json.dumps({"ok": False, "error": {"message": "x" * 500}}), encoding="utf-8")
        eq("tail/truncated", len(launch.read_tail(path, max_chars=60)), 60)


def test_profiles() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        good = Path(tmp) / "good.json"
        good.write_text("{}", encoding="utf-8")
        broken = str(Path(tmp) / "gone.json")
        p = agent

        eq("profile/source-exists", p._source_exists({"source_config": str(good)}), True)
        eq("profile/source-missing", p._source_exists({"source_config": broken}), False)
        eq("profile/source-empty", p._source_exists({}), False)

        # app-* wins over anything else when its run config is readable ...
        eq("profile/prefers-app",
           p._pick_profile([{"id": "hermes", "source_config": str(good)},
                            {"id": "app-1", "source_config": str(good)}]), "app-1")
        # ... but a broken app-* must lose to a startable one (the real Strata state).
        eq("profile/broken-app-loses",
           p._pick_profile([{"id": "app-1", "source_config": broken},
                            {"id": "hermes", "source_config": str(good)}]), "hermes")
        eq("profile/only-startable",
           p._pick_profile([{"id": "one", "source_config": str(good)}]), "one")
        eq("profile/single-broken-used",
           p._pick_profile([{"id": "app-1", "source_config": broken}]), "app-1")
        eq("profile/ambiguous", p._pick_profile([{"id": "a", "source_config": str(good)},
                                                 {"id": "b", "source_config": str(good)}]), "")
        eq("profile/configured-wins",
           p._pick_profile([{"id": "app-1", "source_config": str(good)}], configured="mine"),
           "mine")


def test_provision() -> None:
    created: list[list[str]] = []
    listing: dict = {"profiles": []}
    holder: list = [None]

    def fake_run_cli_json(home, args, timeout=20.0):
        created.append(list(args))
        if args[:2] == ["models", "list"]:
            return True, {"models": [{"id": "m", "component_status": "present",
                                      "source_config": str(holder[0])}]}
        if args[:2] == ["profile", "create"]:
            listing["profiles"] = [{"id": args[2], "source_config": str(holder[0])}]
            return True, {"ok": True}
        if args[:2] == ["profile", "list"]:
            return True, listing
        return False, "unexpected"

    original = (agent._launcher, agent._settings, agent._last_loaded_model)
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "strata-x.json"
        src.write_text("{}", encoding="utf-8")
        holder[0] = src
        agent._launcher = lambda: types.SimpleNamespace(run_cli_json=fake_run_cli_json)
        agent._last_loaded_model = lambda: ""
        try:
            agent._PROFILE_CACHE = None
            name = agent._provision_profile(Path("C:/fake"), "hermes")
            eq("provision/name", name, "hermes")
            check("provision/calls-models-list", ["models", "list", "--output", "json"] in created)
            check("provision/calls-create",
                  any(c[:2] == ["profile", "create"] and c[2] == "hermes" for c in created))

            # No installed model: refuse cleanly instead of inventing a profile.
            agent._launcher = lambda: types.SimpleNamespace(
                run_cli_json=lambda home, args, timeout=20.0: (True, {"models": []}))
            eq("provision/nothing-to-do", agent._provision_profile(Path("C:/fake"), "hermes"), "")

            # Discovery provisions when every saved profile is broken (the real Strata state).
            fresh = Path(tmp) / "fresh.json"
            fresh.write_text("{}", encoding="utf-8")
            listing["profiles"] = [{"id": "app-1", "source_config": str(Path(tmp) / "gone.json")}]
            created.clear()
            agent._PROFILE_CACHE = None

            def discover_cli(home, args, timeout=20.0):
                created.append(list(args))
                if args[:2] == ["profile", "list"]:
                    return True, listing
                if args[:2] == ["models", "list"]:
                    return True, {"models": [{"id": "m", "component_status": "present",
                                              "source_config": str(fresh)}]}
                if args[:2] == ["profile", "create"]:
                    listing["profiles"].append({"id": args[2], "source_config": str(fresh)})
                    return True, {"ok": True}
                return False, "unexpected"

            agent._launcher = lambda: types.SimpleNamespace(run_cli_json=discover_cli)
            agent._settings = lambda: {"profile": "", "provision_profile": "hermes"}
            eq("provision/discovery-uses-it", agent._discover_profile(Path("C:/fake")), "hermes")
        finally:
            agent._launcher, agent._settings, agent._last_loaded_model = original
            agent._PROFILE_CACHE = None


def test_selection() -> None:
    """The plugin should start what Strata has selected, without needing a profile."""
    calls: list[list[str]] = []

    def run_cli_json(home, args, timeout=20.0):
        calls.append(list(args))
        if args[:2] == ["profile", "list"]:
            return True, {"profiles": PROFILES[0]}
        return True, {"ok": True}

    original = (agent._launcher, agent._settings, agent._last_loaded_model,
                agent._installed_models)
    agent._launcher = lambda: types.SimpleNamespace(
        run_cli_json=run_cli_json, real_profile=lambda: Path("C:/fake/profile"))
    agent._last_loaded_model = lambda: ""
    agent._settings = lambda: {"model": "", "provision_profile": "hermes"}
    PROFILES = [[]]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            a_src = Path(tmp) / "strata-a.json"
            b_src = Path(tmp) / "strata-b.json"
            a_src.write_text("{}", encoding="utf-8")
            b_src.write_text("{}", encoding="utf-8")
            models = [{"id": "a", "component_status": "missing", "source_config": str(a_src)},
                      {"id": "b", "component_status": "present", "source_config": str(b_src)}]
            agent._installed_models = lambda home: models

            # Present components win when Hermes has no preference.
            eq("select/present-wins", agent._selected_model()["id"], "b")
            # The id Hermes serves wins over everything (no switching while in use).
            agent._settings = lambda: {"model": "a", "provision_profile": "hermes"}
            eq("select/hermes-model-wins", agent._selected_model()["id"], "a")
            # Else the model the Strata app loaded last.
            agent._settings = lambda: {"model": "zzz", "provision_profile": "hermes"}
            agent._last_loaded_model = lambda: "b"
            eq("select/strata-last-loaded", agent._selected_model()["id"], "b")
            agent._last_loaded_model = lambda: ""

            # No installed model: nothing to select, and the message says so.
            agent._installed_models = lambda home: []
            check("select/none", agent._selected_model() is None)
            eq("select/provision-none", agent._provision_profile(Path("C:/fake"), "hermes"), "")

            # Pinning: create when missing, use-config when it exists, skip when unchanged.
            agent._installed_models = lambda home: models
            PROFILES[0] = []
            calls.clear()
            eq("pin/creates", agent._pin_own_profile(Path("C:/fake"), "hermes", str(b_src)), "hermes")
            check("pin/create-verb", calls[-1][:2] == ["profile", "create"], str(calls[-1]))

            PROFILES[0] = [{"id": "hermes", "source_config": str(b_src)}]
            calls.clear()
            eq("pin/same-no-call", agent._pin_own_profile(Path("C:/fake"), "hermes", str(b_src)),
               "hermes")
            eq("pin/same-no-cli", len(calls), 1)     # only the profile list read

            PROFILES[0] = [{"id": "hermes", "source_config": str(a_src)}]
            calls.clear()
            eq("pin/use-config", agent._pin_own_profile(Path("C:/fake"), "hermes", str(b_src)),
               "hermes")
            check("pin/use-config-verb", calls[-1][:2] == ["profile", "use-config"],
                  str(calls[-1]))
    finally:
        (agent._launcher, agent._settings, agent._last_loaded_model,
         agent._installed_models) = original


def test_adopt_endpoint() -> None:
    saved: list[dict] = []
    cfg = {"providers": {"strata": {"base_url": "http://127.0.0.1:18500/v1"}}}

    def fake_load():
        return json.loads(json.dumps(cfg))

    def fake_save(new):
        saved.append(json.loads(json.dumps(new)))
        cfg.clear()
        cfg.update(new)

    fake_cfg = types.ModuleType("hermes_cli.config")
    fake_cfg.load_config = fake_load
    fake_cfg.save_config = fake_save
    fake_mod = types.ModuleType("hermes_cli")
    fake_mod.config = fake_cfg
    had = "hermes_cli" in sys.modules
    original_mod = sys.modules.get("hermes_cli")
    sys.modules["hermes_cli"] = fake_mod
    sys.modules["hermes_cli.config"] = fake_cfg
    original_settings = agent._settings
    original_publish = agent._publish_runtime
    agent._settings = lambda: {"base_url": "http://127.0.0.1:18500/v1", "provider": "strata"}
    agent._publish_runtime = lambda **fields: None
    try:
        # Same endpoint: nothing written.
        eq("adopt/same", agent._adopt_endpoint("http://127.0.0.1:18500/v1", "strata"),
           "http://127.0.0.1:18500/v1")
        eq("adopt/same-no-write", len(saved), 0)

        # A headless server on 8080: the provider row follows it.
        out = agent._adopt_endpoint("http://127.0.0.1:8080/v1", "strata")
        eq("adopt/returns-new", out, "http://127.0.0.1:8080/v1")
        eq("adopt/writes-config", len(saved), 1)
        eq("adopt/new-base-url", cfg["providers"]["strata"]["base_url"], "http://127.0.0.1:8080/v1")

        # A different host is never adopted on a port sweep.
        before = len(saved)
        eq("adopt/remote-host-ignored",
           agent._adopt_endpoint("http://10.0.0.9:8080/v1", "strata"), "http://127.0.0.1:18500/v1")
        eq("adopt/remote-no-write", len(saved), before)
    finally:
        agent._settings = original_settings
        agent._publish_runtime = original_publish
        if had:
            sys.modules["hermes_cli"] = original_mod
        else:
            sys.modules.pop("hermes_cli", None)
        sys.modules.pop("hermes_cli.config", None)


def test_ensure_running() -> None:
    original_health = agent._health_ok
    original_launcher = agent._launcher
    original_profile = agent._discover_profile
    spawned: list[str] = []
    state: dict = {"ports": set(), "healthy": set(), "tail": "", "spawn_ports": set(),
                   "spawn_healthy": set(), "spawn_result": (True, "")}

    def spawn(home, profile, wait_s=300, log_path=None):
        spawned.append(profile)
        state["ports"].update(state["spawn_ports"])
        state["healthy"].update(state["spawn_healthy"])
        return state["spawn_result"]

    fake_launcher = types.SimpleNamespace(
        port_open=lambda host, port, timeout=0: port in state["ports"],
        spawn_runtime_start=spawn,
        find_home=lambda explicit="": Path("C:/fake/Strata"),
        run_cli_json=lambda *a, **k: (True, {"profiles": [{"id": "app-1"}]}),
        read_tail=lambda path=None, max_chars=240: state["tail"],
        PORT_CANDIDATES=(18500, 18501, 18502, 8080, 8081),
    )

    agent._launcher = lambda: fake_launcher
    agent._strata_home = lambda: Path("C:/fake/Strata")
    agent._discover_profile = lambda home=None: "app-1"
    agent._health_ok = lambda base_url, key, timeout=0: any(
        f":{p}" in base_url for p in state["healthy"])
    agent.HEALTH_DEADLINE_S = 0.5
    agent.START_BACKOFF_S = 0.0
    agent._LAST_FAILED_START = 0.0
    agent._BOUND_UNHEALTHY_UNTIL = 0.0

    def reset(**kw) -> None:
        state.update({"ports": set(), "healthy": set(), "tail": "",
                      "spawn_ports": set(), "spawn_healthy": set(), "spawn_result": (True, "")})
        state.update(kw)
        agent._LAST_FAILED_START = 0.0
        agent._BOUND_UNHEALTHY_UNTIL = 0.0

    try:
        # Healthy on the configured port: no spawn, same URL returned.
        reset(ports={18500}, healthy={18500})
        eq("start/already-up", agent._ensure_running("http://127.0.0.1:18500/v1", "k"),
           "http://127.0.0.1:18500/v1")
        eq("start/no-spawn-when-up", len(spawned), 0)

        # Dead port: one spawn, then the server answers on the configured port.
        reset(spawn_ports={18500}, spawn_healthy={18500})
        eq("start/spawns-and-waits", agent._ensure_running("http://127.0.0.1:18500/v1", "k"),
           "http://127.0.0.1:18500/v1")
        eq("start/spawned-profile", spawned[-1] if spawned else None, "app-1")

        # A headless `runtime start` serves the run config's port (8080): the returned base
        # URL follows the live server, not the configured 18500.
        reset(spawn_ports={8080}, spawn_healthy={8080})
        eq("start/headless-port-followed",
           agent._ensure_running("http://127.0.0.1:18500/v1", "k"), "http://127.0.0.1:8080/v1")

        # Server already answering on another port (a start that finished behind us).
        reset(ports={18500, 8080}, healthy={8080})
        eq("start/finds-other-port",
           agent._ensure_running("http://127.0.0.1:18500/v1", "k"), "http://127.0.0.1:8080/v1")

        # Bound but never healthy: wait, then decline without a duplicate spawn.
        reset(ports={18500})
        before = len(spawned)
        check("start/bound-unhealthy-declines",
              agent._ensure_running("http://127.0.0.1:18500/v1", "k") is None)
        eq("start/bound-no-duplicate", len(spawned), before)
        check("start/bound-remembers", agent._BOUND_UNHEALTHY_UNTIL > time.monotonic())

        # Spawn accepted but never healthy: Strata's own reason is appended to the report.
        reset(tail="cannot read run config (FileNotFoundError)")
        check("start/timeout-reported",
              agent._ensure_running("http://127.0.0.1:18500/v1", "k") is None)
        check("start/timeout-carries-strata-reason",
              "cannot read run config" in agent._LAST_START_ERROR, agent._LAST_START_ERROR)

        # Spawn failure is reported, records the error, and backs off.
        reset(spawn_result=(False, "boom"))
        agent.START_BACKOFF_S = 120.0
        check("start/spawn-failure",
              agent._ensure_running("http://127.0.0.1:18500/v1", "k") is None)
        eq("start/records-error", agent._LAST_START_ERROR, "boom")
        check("start/backoff-armed", agent._LAST_FAILED_START > 0)
        check("start/backoff-blocks-retry",
              agent._ensure_running("http://127.0.0.1:18500/v1", "k") is None)

        # No profile: refuse with a message that says what to set.
        reset()
        agent.START_BACKOFF_S = 0.0
        agent._discover_profile = lambda home=None: ""
        check("start/no-profile",
              agent._ensure_running("http://127.0.0.1:18500/v1", "k") is None)
        check("start/no-profile-message", "profile" in agent._LAST_START_ERROR.lower(),
              agent._LAST_START_ERROR)
    finally:
        agent._health_ok = original_health
        agent._launcher = original_launcher
        agent._discover_profile = original_profile
        agent.HEALTH_DEADLINE_S = 14.0
        agent.START_BACKOFF_S = 120.0


# ── error classification hook ───────────────────────────────────────────────


def test_classification() -> None:
    settings = {"provider": "strata", "base_url": "http://127.0.0.1:18500/v1", "autostart": True}
    original = agent._settings
    original_declared = agent._declared_model_ids
    agent._settings = lambda: dict(settings)
    agent._declared_model_ids = lambda provider: ["qwen4-35b-a3b-balanced"]
    agent._LAST_START_ERROR = ""
    try:
        hook = agent.on_transform_api_error_classification
        base = dict(error_type="APIConnectionError",
                    error_message="All connection attempts failed (host='127.0.0.1', port=18500)",
                    error=OSError("refused"), status_code=None)

        out = hook(**base)
        check("classify/fires", isinstance(out, dict) and out.get("reason") == "timeout")
        check("classify/message-names-endpoint", "127.0.0.1:18500" in (out or {}).get("message", ""))
        check("classify/retryable", (out or {}).get("retryable") is True)

        # A real httpx timeout says only "timed out": the provider slug must be enough.
        out = hook(provider="strata", model="qwen4-35b-a3b-balanced",
                   error_type="ConnectTimeout", error_message="timed out",
                   error=TimeoutError("timed out"), status_code=None)
        check("classify/fires-on-bare-timeout", isinstance(out, dict), str(out))

        # A named custom provider row reaches the transport as provider="custom": the
        # declared model id is the signal that identifies it.
        out = hook(provider="custom", model="qwen4-35b-a3b-balanced",
                   error_type="ConnectTimeout", error_message="timed out",
                   error=TimeoutError("timed out"), status_code=None)
        check("classify/fires-by-model-id", isinstance(out, dict), str(out))

        out = hook(provider="custom", model="some-hosted-model", error_type="ConnectTimeout",
                   error_message="timed out", error=TimeoutError("timed out"), status_code=None)
        check("classify/unknown-model-declined", out is None)
        out = hook(provider="openai", model="gpt-6-luna", error_type="APIConnectionError",
                   error_message="Connection error.", error=OSError("boom"), status_code=None)
        check("classify/other-provider-declined", out is None)

        check("classify/http-verdict-declined",
              hook(**{**base, "status_code": 404}) is None)
        check("classify/other-endpoint-declined",
              hook(**{**base, "error_message": "host='127.0.0.1', port=8888"}) is None)
        check("classify/non-transport-declined",
              hook(error_type="BadRequestError", provider="strata", model="qwen4-35b-a3b-balanced",
                   error_message="host='127.0.0.1', port=18500",
                   error=ValueError("bad"), status_code=None) is None)
        check("classify/no-message-declined",
              hook(provider="other", model="other", error_type="ConnectTimeout",
                   error_message="", error=TimeoutError(""), status_code=None) is None)

        settings["autostart"] = False
        out = hook(**base)
        check("classify/autostart-off-explained", "autostart is disabled" in out["message"])

        settings["autostart"] = True
        agent._LAST_START_ERROR = "cannot read run config"
        agent._LAST_START_AT = time.monotonic()
        out = hook(**base)
        check("classify/last-error-surfaced", "cannot read run config" in out["message"])
    finally:
        agent._settings = original
        agent._declared_model_ids = original_declared
        agent._LAST_START_ERROR = ""


# ── turn hooks ──────────────────────────────────────────────────────────────


def test_turn_hooks() -> None:
    settings = {"provider": "strata", "base_url": "http://127.0.0.1:18500/v1",
                "key_env": "STRATA_API_KEY", "autostart": True, "sync_models": True,
                "unload_on_switch": True, "profile": "app-1", "strata_home": ""}
    original = (agent._settings, agent._api_key, agent._ensure_running,
                agent._schedule_unload, agent._schedule_background_sync)
    seen = {"ensure": 0, "unload": 0, "sync": 0}
    agent._settings = lambda: dict(settings)
    agent._api_key = lambda *_: "k"
    agent._ensure_running = lambda *a, **k: (seen.__setitem__("ensure", seen["ensure"] + 1)
                                             or "http://127.0.0.1:18500/v1")
    agent._schedule_unload = lambda *a, **k: seen.__setitem__("unload", seen["unload"] + 1)
    agent._schedule_background_sync = lambda *a, **k: seen.__setitem__("sync", seen["sync"] + 1)
    try:
        agent._TURN_SAW_STRATA.clear()
        agent._UNLOADED_TURNS.clear()
        agent._SESSIONS_USING_STRATA.clear()

        agent.on_pre_api_request(provider="strata", base_url="http://127.0.0.1:18500/v1",
                                 turn_id="t1", session_id="s1", retry_count=0)
        eq("hook/ensures-once", seen["ensure"], 1)
        eq("hook/syncs", seen["sync"], 1)
        eq("hook/no-unload-on-our-turn", seen["unload"], 0)

        # Same turn, now on another provider (a fallback): must NOT unload.
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="t1",
                                 session_id="s1", retry_count=0)
        eq("hook/no-unload-after-our-turn", seen["unload"], 0)

        # Another session (never used Strata) on another provider: must NOT unload.
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="t2",
                                 session_id="s2", retry_count=0)
        eq("hook/no-unload-other-session", seen["unload"], 0)
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="t2b",
                                 session_id="s2", retry_count=0)
        eq("hook/no-unload-other-session-later", seen["unload"], 0)

        # The Strata session switching to another provider: exactly one unload.
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="t3",
                                 session_id="s1", retry_count=0)
        eq("hook/unloads-session-after-switch", seen["unload"], 1)
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="t3",
                                 session_id="s1", retry_count=0)
        eq("hook/unload-once-per-turn", seen["unload"], 1)
        # Later turns of that session stay quiet until it uses Strata again.
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="t3b",
                                 session_id="s1", retry_count=0)
        eq("hook/no-unload-after-session-left", seen["unload"], 1)

        # A retry of a Strata turn skips the probe.
        before = seen["ensure"]
        agent.on_pre_api_request(provider="strata", base_url=None, turn_id="t4",
                                 session_id="s1", retry_count=1)
        eq("hook/retry-skips-probe", seen["ensure"], before)

        # unload_on_switch=false: nothing fires.
        settings["unload_on_switch"] = False
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="t5",
                                 session_id="s1", retry_count=0)
        eq("hook/toggle-off", seen["unload"], 1)

        # No turn id: never track, never unload.
        settings["unload_on_switch"] = True
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="",
                                 session_id="s1", retry_count=0)
        eq("hook/no-turn-no-unload", seen["unload"], 1)

        # No session id: cannot tell which chat this is, so never unload.
        agent.on_pre_api_request(provider="strata", base_url=None, turn_id="t6",
                                 retry_count=0)
        agent.on_pre_api_request(provider="openai-codex", base_url=None, turn_id="t6",
                                 retry_count=0)
        eq("hook/no-session-no-unload", seen["unload"], 1)

        # Trackers stay bounded, the session map included.
        for i in range(400):
            agent.on_pre_api_request(provider="openai-codex", base_url=None,
                                     turn_id=f"x{i}", session_id=f"y{i}", retry_count=0)
        check("hook/tracks-bounded", len(agent._TURN_SAW_STRATA) <= agent._MAX_TURN_TRACK,
              str(len(agent._TURN_SAW_STRATA)))
        check("hook/unloaded-bounded", len(agent._UNLOADED_TURNS) <= agent._MAX_TURN_TRACK,
              str(len(agent._UNLOADED_TURNS)))
        agent._SESSIONS_USING_STRATA.clear()
        for i in range(300):
            agent._SESSIONS_USING_STRATA[f"sx{i}"] = True
        agent._trim_turn_track_locked()
        check("hook/sessions-bounded",
              len(agent._SESSIONS_USING_STRATA) <= agent._MAX_TURN_TRACK,
              str(len(agent._SESSIONS_USING_STRATA)))
    finally:
        (agent._settings, agent._api_key, agent._ensure_running, agent._schedule_unload,
         agent._schedule_background_sync) = original
        agent._TURN_SAW_STRATA.clear()
        agent._UNLOADED_TURNS.clear()
        agent._SESSIONS_USING_STRATA.clear()


# ── dashboard half ──────────────────────────────────────────────────────────


def test_dashboard() -> None:
    try:
        import fastapi  # noqa: F401
        import pydantic  # noqa: F401
    except Exception:
        CHECKS.append("dashboard/import")
        FAILURES.append("dashboard/import — fastapi/pydantic unavailable in this interpreter")
        return

    api = load("strata_plugin_api_under_test", "dashboard/plugin_api.py")
    settings = {"provider": "strata", "base_url": "http://127.0.0.1:18500/v1",
                "key_env": "STRATA_API_KEY", "autostart": True, "sync_models": True,
                "unload_on_switch": True, "profile": "app-1", "strata_home": ""}
    api._settings = lambda: dict(settings)
    api._api_key = lambda *_: "k"
    api._desktop_app_pid = lambda fresh=False: 0
    api._provider_block = lambda: {"model": "qwen4-35b-a3b-balanced",
                                   "models": {"qwen4-35b-a3b-balanced": {}}}
    cli_calls: list[list[str]] = []

    def fake_cli(home, args, timeout=20.0):
        cli_calls.append(list(args))
        if args[:2] == ["models", "list"]:
            return True, {"models": [{"id": "qwen4-35b-a3b-balanced"},
                                     {"id": "qwen4-35b-a3b-compact"},
                                     {"id": "llama-3-8b-instruct"}]}
        return True, {"models": []}

    api._launcher = lambda: types.SimpleNamespace(
        port_open=lambda *a, **k: True,
        find_home=lambda explicit="": Path("C:/fake/Strata"),
        run_cli_json=fake_cli,
        PORT_CANDIDATES=(18500, 18501, 18502, 8080, 8081))

    # Down.
    api._INSTALLED_AT = 0.0
    api._health_ok = lambda *a, **k: False
    api._json = lambda *a, **k: None
    st = api.status()
    eq("dash/status-down", st["server_up"], False)
    eq("dash/status-down-ok-flag", st["ok"], True)
    eq("dash/status-effective-base-url", st.get("effective_base_url"), "http://127.0.0.1:18500/v1")
    eq("dash/status-model-row", [m["id"] for m in st["models"]],
       ["qwen4-35b-a3b-balanced", "llama-3-8b-instruct"])
    check("dash/status-has-diagnostics", isinstance(st.get("diagnostics"), dict))
    # Installed list is cached: a second status() must not spawn the CLI again.
    calls_before = len(cli_calls)
    api.status()
    eq("dash/installed-cached", len(cli_calls), calls_before)

    # Up with a model.
    api._health_ok = lambda *a, **k: True
    api._json = lambda url, key, timeout=0: {
        "service": "strata", "model": "qwen4-35b-a3b-balanced", "loaded": True,
        "context": {"native": 262144}, "uptime_s": 12}
    st = api.status()
    eq("dash/status-up", st["server_up"], True)
    eq("dash/status-loaded", st["loaded"], ["qwen4-35b-a3b-balanced"])
    eq("dash/status-context", st["context"], 262144)
    eq("dash/status-below-floor", st["context_below_floor"], False)
    eq("dash/status-can-unload", st["can_unload"], True)
    eq("dash/status-resident-row", st["models"][0]["resident"], True)

    # A sub-64K window is flagged, because Hermes will refuse the turn.
    api._json = lambda url, key, timeout=0: {
        "service": "strata", "model": "m", "loaded": True, "context": {"native": 32768}}
    st = api.status()
    eq("dash/status-small-window-flagged", st["context_below_floor"], True)

    # Unload paths: down, busy (409), ok, gone.
    api._health_ok = lambda *a, **k: False
    eq("dash/unload-when-down", api.unload(None)["note"], "backend is not running")

    api._health_ok = lambda *a, **k: True
    api._json = lambda url, key, timeout=0: {"model": "m", "loaded": True}
    api._post_json = lambda *a, **k: (409, {"error": {"message": "busy"}})
    out = api.unload(None)
    eq("dash/unload-busy-not-ok", out["ok"], False)
    check("dash/unload-busy-explained", "running" in out["error"])

    api._post_json = lambda *a, **k: (200, {"status": "unloaded"})
    out = api.unload(None)
    eq("dash/unload-ok", out["ok"], True)
    eq("dash/unload-target", out["unloaded"], ["m"])

    out = api.unload(api._UnloadBody(model="other"))
    eq("dash/unload-not-resident", out["unloaded"], [])
    check("dash/unload-not-resident-note", "not resident" in out["note"])

    # Load accepts and starts a worker; with autostart off and nothing up it refuses.
    api._health_ok = lambda *a, **k: False
    settings["autostart"] = False
    out = api.load_model_route(api._LoadBody(model="m"))
    eq("dash/load-accepted", out.get("accepted"), True)
    time.sleep(0.4)
    eq("dash/load-without-autostart-refuses", api._busy_snapshot()["phase"], "error")
    settings["autostart"] = True

    # Settings land in the override file, not config.yaml.
    with tempfile.TemporaryDirectory() as tmp:
        original_dir = api._PLUGIN_DIR
        api._PLUGIN_DIR = Path(tmp)
        try:
            out = api.settings_write({"unload_on_switch": False})
            eq("dash/settings-ok", out["ok"], True)
            data = json.loads((Path(tmp) / "_settings_override.json").read_text())
            eq("dash/settings-written", data["unload_on_switch"], False)
            eq("dash/settings-bad-body", api.settings_write({}).status_code, 400)
        finally:
            api._PLUGIN_DIR = original_dir


# ── package wiring ──────────────────────────────────────────────────────────


def test_package() -> None:
    import yaml

    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    eq("pkg/name", manifest["name"], "strata-lifecycle")
    eq("pkg/no-pip-deps", manifest.get("pip_dependencies"), [])
    declared = set(manifest.get("provides_hooks") or [])

    registered: list[str] = []

    class Ctx:
        def register_hook(self, name, fn):
            registered.append(name)

    agent._LOAD_SYNC_DONE.set()          # do not let register() spawn the probe thread
    agent.register(Ctx())
    eq("pkg/hooks-declared", declared, set(registered))
    eq("pkg/hook-count", len(registered), 2)

    dash = json.loads((PLUGIN_DIR / "dashboard" / "manifest.json").read_text(encoding="utf-8"))
    eq("pkg/manifest-version", dash["version"], manifest["version"])
    check("pkg/manifest-api-file", (PLUGIN_DIR / "dashboard" / dash["api"]).is_file())
    check("pkg/chip-file", (PLUGIN_DIR / "desktop" / "plugin.js").is_file())
    eq("pkg/tab-hidden", (dash.get("tab") or {}).get("hidden"), True)


def main() -> int:
    for fn in (test_urls, test_matching, test_endpoint_message, test_settings_helpers,
               test_catalog, test_http_parsing, test_sync, test_read_tail, test_profiles,
               test_provision, test_selection, test_adopt_endpoint, test_ensure_running,
               test_classification, test_turn_hooks, test_dashboard, test_package):
        try:
            fn()
        except Exception as exc:  # a crash is a failure, named
            FAILURES.append(f"{fn.__name__} raised {type(exc).__name__}: {exc}")

    total = len(CHECKS)
    failed = len(FAILURES)
    for line in FAILURES:
        print(f"FAIL  {line}")
    print(f"\n{total - failed}/{total} checks passed"
          f"{' — ' + str(failed) + ' failed' if failed else ''}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
