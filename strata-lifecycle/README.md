# strata-lifecycle

Keeps Strata usable from Hermes: its served model stays in the picker, and a turn that
needs Strata starts the local runtime instead of failing with a bare connection error.

Strata's engine is owned by its runtime — the desktop app's **Start** button, or
`strata runtime start`. When no instance is up, the `providers.strata` row is a dead
endpoint and every turn falls back to another provider, silently and expensively.

| Problem | Fix |
|---|---|
| The served model id disappears from / goes stale in the picker | Mirror the server's `/v1/models` into `providers.strata` (`models`, `model`, `context_length`) |
| A turn fails with a connection error because nothing listens | Start the saved profile through Strata's own `strata runtime start` and wait for `/health` |
| A failed local call reads as a bare "connection refused" | `transform_api_error_classification` attaches Strata's own reason and the next step |

## What it talks to (all of it Strata's own surface)

| Route | Use |
|---|---|
| `GET /health` | liveness; `service: "strata"` is how a port is identified as Strata |
| `GET /v1/models` | the served catalog (needs the API key) |
| `GET /v1/status` | `loaded`, context, concurrency, activity |
| `POST /v1/load` | load the model into VRAM |
| `POST /v1/unload` | free VRAM (409 while a request is running) |
| `POST /v1/chat/completions` | inference, by Hermes itself |

`strata launch --status`, `strata profile list --output json` and `strata runtime start`
are the documented CLI calls used for discovery and starting. Nothing reads or writes
Strata's own profile/run-config JSON: a hand-written run config is exactly the second
source of truth this plugin refuses to keep.

## Settings

All optional, under `plugins.entries.strata-lifecycle.settings`:

| Key | Default | Meaning |
|---|---|---|
| `provider` | `strata` | The `providers.<slug>` block to manage |
| `base_url` | from that block | Strata endpoint (control routes derive from its root) |
| `key_env` | from that block | Env var holding the Strata API key |
| `autostart` | `true` | Start the saved profile on demand |
| `sync_models` | `true` | Keep `models`, `model` and `context_length` in sync with the server |
| `unload_on_switch` | `true` | Free VRAM when a turn runs on another provider |
| `profile` | auto | Saved Strata profile to start (configured -> the app's startable `app-*` -> ours -> the only startable one) |
| `provision_profile` | `hermes` | Name of the profile saved from an installed run config when nothing startable exists |
| `strata_home` | auto | A non-default Strata install root |

## Headless: no desktop app

Nothing in the start path needs `strata-desktop.exe`. The plugin spawns Strata's own
documented CLI, `strata runtime start --profile <p>`, which starts the profile under a new
owner host -- "a background service: it is not tied to the terminal or the process that ran
this command" (`strata_control/runtime.py`). The app's `--die-with-pid` tie is only what
the app passes; the plugin never passes it, never launches the app binary, and never shows
a window. With the app closed the app-ownership check reads 0 and the automatic unload is
allowed too.

### It follows Strata's current model -- no profile to make

You never hand-make a profile. When the app's own profile cannot start (no run config on
disk, or the app was closed on a fresh install) the plugin binds its own profile,
`hermes` by default (`provision_profile`), to **the model Strata currently has selected**:

1. `strata models list --output json` -> installed run configs
   (`%LOCALAPPDATA%\Strata\install\strata-*.json`), filtered to files that exist.
2. Pick the selection: the id `providers.strata.model` names (what Hermes last served),
   else what the Strata app loaded last (`native-host.json -> lastLoaded.model`), else the
   first model whose components are `present`.
3. `strata profile create hermes --from-config <run config>` the first time, or
   `strata profile use-config hermes --from-config <run config>` when a different model is
   now selected. Both are documented CLI commands.
4. `strata runtime start --profile hermes` -> serves the selected model.

So switching models in Strata is picked up on the next cold start, and `app-1` (the app's
own profile) is still preferred whenever it can start. Only when **no installed model
exists at all** does the plugin decline, saying exactly that (`no Strata model to start:
no installed model found`).

Measured on this host with the app closed and a CLI-installed model: the spawned server
answered `/health` on **8080** 40 s after the spawn, reporting
`{"model":"qwen4-35b-a3b-compact","max_context":1048576,"loaded":true,"service":"strata"}`,
and a real `hermes chat` turn on provider `strata` answered `OK` with
`billing_base_url = http://127.0.0.1:8080/v1`.

Two consequences of that measurement, both handled:

- **The port is not 18500.** The app takes `18500+`; a headless `runtime start` serves the
  port its run config names (`8080` here). `_ensure_running` polls the candidate ports and
  repoints `providers.strata.base_url` at whatever answers (loopback only), so the next
  turn goes straight there.
- **A cold model load is slower than the hook budget.** The 14 s health wait expires while
  the engine loads, so the *first* turn after a cold start fails, the classification hook
  explains it ("Strata backend at 127.0.0.1:18500 is unreachable — the last start attempt
  failed: ..."), and the runtime keeps loading behind the turn. The next turn finds it up
  and adopts its port. The chip shows `Strata off` → `Strata <model>` when it lands.

A keyless headless server is normal (the run config has no `api_key`; the app supplies its
own). The plugin sends its `key_env` token anyway and the server ignores it when it is
keyless (`/health` says `"api_key": false`).

### Redirected environment

Some tools give child processes a different `USERPROFILE`/`LOCALAPPDATA`/`APPDATA`
(Unsloth Studio's sandbox does this on this host, measured). Strata's install lives under
`%LOCALAPPDATA%`, its profiles under `%APPDATA%\Strata\profiles` and its state under
`%USERPROFILE%\.strata`, so trusting the environment makes the CLI see an empty profile
store and no install. `strata_launch` resolves the real profile through
`SHGetKnownFolderPath(FOLDERID_Profile)` and overrides only the variables that disagree
when spawning the CLI. `find_home` also derives `Profile\AppData\Local` because
`FOLDERID_LocalAppData` returns `0x80070002` in that redirected context.

## How it hooks in

`pre_api_request` fires once per real API call. When the request targets Strata (provider
slug, or the endpoint, so a `model.provider: custom` launch pointed at Strata works too):

1. **Synchronous:** if nothing is listening, spawn
   `strata runtime start --profile <p>` (hidden, no console) and wait up to 14 s for
   `/health`. The CLI is a *background service* child: abandoning the wait does not
   cancel the start, so a cold engine keeps booting behind the turn.
2. **Background:** sync the catalog on a daemon thread — `pre_api_request` is abandoned at
   `plugins.hook_callback_timeout` (30 s default) and the picker reads config on its own
   schedule.

A one-shot probe also runs at plugin load, but only probes (and looks one port over): a
plain Hermes boot must not grab VRAM for a provider you may never select.

## Why the picker needs the sync

A `providers.<slug>` row only live-probes `/v1/models` when it is the current provider (or
on an explicit `?refresh=1`), so a stopped Strata leaves the picker showing whatever
`models:` happened to declare. Keeping that declaration in sync makes the picker right in
every state, and `models_discovered: true` tells Hermes this mapping is its own discovered
catalog rather than a user-curated allowlist.

Two Strata-specific consequences:

- **Strata serves one model at a time**, and Hermes always requests the configured default.
  When the configured id is not in the live catalog the sync repoints `providers.strata.model`
  at the served id. Leaving it stale means every turn 404s (`model_not_found`) and Hermes
  falls back to another provider without saying so.
- **The image model is not a chat model.** An entry whose `architecture.output_modalities`
  has no `text` (Strata's image model) is filtered out of the declared list, so the picker
  cannot offer an id that 400s on `/v1/chat/completions`.

## Two things Strata requires of Hermes

**1. Reasoning effort.** Strata's engine accepts only `xhigh`, `high`, `low` and `off`;
Hermes' `agent.reasoning_effort: medium` is answered with
`400 Unexpected reasoning effort medium`. Declare the route's vocabulary and Hermes clamps
a stronger request down to the nearest supported level:

```yaml
providers:
  strata:
    models:
      qwen4-35b-a3b-balanced:
        reasoning_efforts: [low, high, xhigh]
```

**2. Context floor.** Hermes refuses any window under 64,000 tokens, and only the
`lmstudio` provider is exempt when `model.context_length` is set explicitly. Serve Strata
with at least 64K (`strata launch --context 64k`, or the app's context setting); the sync
copies the served window into `providers.strata.context_length` so Hermes sizes prompts to
it. The chip says `Window: 32K — below Hermes' 64K floor` when it is too small, rather than
letting every turn be refused for an unexplained reason.

## Statusbar chip (desktop app)

One chip in `statusBar.right`: `Strata <model>`, `Strata idle`, `Strata off`, or
`Strata ?` when its backend is unreachable. Its menu has two parts:

- **Models** — every distinct model Strata has installed (`strata models list`, cached 30 s)
  plus whatever `providers.strata` declares. Tier run configs of the same model
  (`-compact`, `-balanced`, `-ultra`) collapse into the declared row, so the one model is
  listed once, not once per tier; a different installed model still gets its own row. Each
  row carries the action for that model: the loaded model's row is **Unload** (`POST
  /v1/unload`, freeing VRAM now, whoever owns the runtime); every other row is **Load**
  (`POST /v1/load` for that id, which starts Strata headlessly first if nothing is
  running). The working row spins, and a phase line below reports `Starting Strata…` →
  `Waiting for Strata…` → `Loading <model>…`. A row's tooltip carries the full model id
  (the row label itself is truncated to one line). There is no separate Load/Unload
  control anywhere else in the menu.
- **Unload when a turn uses another provider** — toggles `unload_on_switch`. The automatic
  path stays gated on app ownership; the manual Unload does not, because freeing memory is
  the point.

Failures surface as a short line under the toggle (a refused unload, a start error with
Strata's own reason, or the "window below Hermes' 64K floor" warning), and disappear once
the state they described is gone.

The chip half is opt-in: enable it once under **Capabilities → Plugins** after a Rescan (or
an app restart). The Python half needs no such toggle, but a *running gateway* keeps the
plugin set it started with — `hermes gateway restart` (or an app restart) is what loads new
hooks into it.

## Unload on provider switch

There is no `on_model_switch` hook, but `pre_api_request` carries the active `provider`,
`turn_id` and `session_id`. The automatic unload is **session-scoped**: a session that
sent a Strata request is remembered, and only when *that* session then sends a turn on
another provider does the plugin issue a background `POST /v1/unload` (clearing the mark).
Changing the provider in another session or chat — one that never had Strata in use —
does nothing, so it cannot evict the model a different chat is still using. A turn that
*did* use Strata never unloads — otherwise the first fallback would yank the model out
from under the same turn. A call with no `session_id` never triggers an unload. While
`strata-desktop.exe` runs it owns the runtime and its model, so the automatic unload is
skipped (the app's own idle unload covers that case).

## Failing loudly

`transform_api_error_classification` explains a transport failure instead of a bare
"connection refused". It **replaces** the built-in verdict, so it declines unless the
failure is transport-level and provably ours — matched on the provider slug, on the model
id `providers.strata` declares (a named custom row reaches the transport as
`provider="custom"`), or on the endpoint appearing in the message. It returns
`reason: "timeout"`, exactly what core's transport verdict already is, so recovery
behaviour is unchanged.

## Tests

```bash
cd "$HERMES_HOME/plugins/strata-lifecycle"
python tests_regress.py          # 178 checks, exit 1 on any failure
```

Offline: stubbed config, stubbed HTTP, stubbed process spawning. It never starts, stops or
unloads a real model, so it is safe against a live install and a live gateway.

## Layout

```
strata-lifecycle/
  plugin.yaml                agent half manifest
  __init__.py                hooks: autostart, catalog sync, unload-on-switch, classification
  strata_launch.py           install discovery, CLI argv/env, hidden spawn, port probe
  strata_catalog.py          chat-vs-image filter and served-context reader (shared)
  desktop/plugin.js          statusbar chip
  dashboard/plugin_api.py    /status, /load, /unload, /settings
  dashboard/manifest.json    api wiring; tab.hidden because the UI is the chip
  tests_regress.py           regression suite
  _runtime.json              agent -> dashboard diagnostics (created at runtime)
  _settings_override.json    dashboard -> agent toggles (created at runtime)
  _strata_start.log          the runtime-start child's output, read back for real reasons
```

## Verification (what was measured)

- Live API on `127.0.0.1:18500` with the configured key: `/health`,
  `/v1/models` (401 without the key), `/v1/load`, `/v1/unload`, and a chat completion.
- A real `hermes chat` turn on provider `strata` completed with
  `billing_base_url = http://127.0.0.1:18500/v1`.
- The catalog sync wrote `models`, `model` and `context_length` into `config.yaml` from the
  live server; the picker reports the provider with `authenticated: true`.
- Autostart against the real install spawned `strata runtime start --profile app-1`, and
  its refusal (`cannot read run config (FileNotFoundError)`) reached both the turn error
  message and the chip's diagnostics.
- The desktop-app guard read `strata-desktop.exe` (pid present) and skipped the automatic
  unload, as designed.
- Headless with the app closed (no `strata-desktop` process): the plugin provisioned the
  `hermes` profile from the installed run config, started `strata runtime start --profile
  hermes`, the server answered on 8080 after 40 s, the provider row was repointed to 8080,
  and a real turn answered `OK` with `billing_base_url = http://127.0.0.1:8080/v1`.
- The start child's log carried Strata's own refusal text ("cannot read run config") up
  into the turn error and the chip diagnostics.
