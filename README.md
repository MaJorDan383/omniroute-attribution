# Hermes plugins (private mirror)

A private snapshot of the plugin sets built for my own Hermes install. All are
plugin-only — none patch Hermes itself.

| Path | Kind | What it does |
|---|---|---|
| [`btc-research-lab/`](btc-research-lab/) | general plugin | Self-improving BTC perpetual research lab: discovers ideas from GitHub, TradingView/Pine and channel subtitles, sweeps them on venue-accurate Pionex-costed history, and ships only winners as the live rule. |
| [`model-providers/omniroute-vendors/`](model-providers/omniroute-vendors/) | `model-provider` | Exposes [OmniRoute](https://github.com/mobidian/omniroute)'s upstream vendors as individual Hermes model-picker rows instead of one flat 2,000-model row. |
| [`omniroute-attribution/`](omniroute-attribution/) | general plugin | Appends the resolved model + provider to the end of replies OmniRoute served via one of its routing combos (`auto/*`, `Hand Picked`). |
| [`strata-lifecycle/`](strata-lifecycle/) | general plugin | Connects [Strata](https://github.com/Niko1221/Strata)'s local OpenAI-compatible engine to Hermes: keeps its served model in the picker, starts the runtime on demand, and adds a status-bar chip. **This snapshot is v1.4.5 (headless start); the current app-first v1.5.0 lives in the [`strata-manager`](https://github.com/MaJorDan383/strata-manager) repo.** |
| [`unsloth-lifecycle/`](unsloth-lifecycle/) | general plugin | Keeps every [Unsloth Studio](https://unsloth.ai) model in the picker and starts the Studio API on demand when the desktop app is closed. |

## Install

Copy into `$HERMES_HOME/plugins/`, then restart Hermes.

```bash
# Windows: $HERMES_HOME is usually %LOCALAPPDATA%\hermes
cp -r btc-research-lab "$HERMES_HOME/plugins/"
cp -r model-providers/omniroute-vendors "$HERMES_HOME/plugins/model-providers/"
cp -r omniroute-attribution "$HERMES_HOME/plugins/"
cp -r unsloth-lifecycle "$HERMES_HOME/plugins/"
cp -r strata-lifecycle "$HERMES_HOME/plugins/"

hermes plugins enable btc-research-lab
hermes plugins enable omniroute-attribution
hermes plugins enable unsloth-lifecycle
hermes plugins enable strata-lifecycle
```

`omniroute-vendors` needs no enabling — provider discovery loads it, but a running
gateway keeps its provider registry cached, so restart the gateway after adding it:

```bash
hermes gateway restart
```

## OmniRoute plugin pair

The two OmniRoute components are one feature split in two, because Hermes loads
`kind: model-provider` plugins through provider discovery and those cannot register
general hooks. See [`omniroute-attribution/README.md`](omniroute-attribution/README.md)
for the design notes, measurements, and limits.

Before:

```
om                     2,072 models in one flat list
```

After:

```
OmniRoute · Cline             625 models
OmniRoute · Nous Research      89
OmniRoute · Routeway          125
OmniRoute · CommandCode        55
OmniRoute · NVIDIA NIM         75
OmniRoute · OmniRoute Combos   47
… 25 vendor rows, 1,244 distinct chat models total
```

OmniRoute lists most vendored models twice — once under a short alias prefix
(`cl/…`, `kc/…`, `nous/…`) and once under the full vendor key (`cline/…`,
`kilocode/…`, `nous-research/…`). Both ids carry the same `owned_by`, so a naive
vendor filter lists each model twice in its row (measured: 2,109 chat ids, 865
duplicate twins). The catalog collapses each twin pair to the full-key id; the
alias ids stay resolvable for the attribution footer.

And a combo reply ends with the route it actually took:

```
◆ nvidia / minimaxai/minimax-m3.1-flash
```

Attribution works on streamed replies too. OmniRoute sends no `x-omniroute-*`
headers while streaming, so the served model comes from the SSE body and the vendor
from the catalog — see the attribution README for why a header-only or
`threading.local` design silently produces nothing on the turns Hermes actually
runs.

## Configuration

| Env var | Used by | Purpose | Default |
|---|---|---|---|
| `HERMES_CUSTOM_OM_API_KEY` | OmniRoute plugins | Bearer token (also `OMNIROUTE_API_KEY`, `OM_API_KEY`) | none |
| `OMNIROUTE_BASE_URL` | OmniRoute plugins | Router base URL (also `HERMES_CUSTOM_OM_BASE_URL`) | `http://localhost:20128/v1` |
| `HERMES_CUSTOM_UNSLOTH_API_KEY` | `unsloth-lifecycle` | Bearer token for the local Unsloth Studio API | none |

No credentials are stored in this repo.

## Unsloth lifecycle

Unsloth Studio's server is owned by its desktop app: closing the app shuts the
server down, and nothing restarts it. That produced two annoyances worth fixing
separately:

1. **Models vanished from the picker.** A `providers.<slug>:` row only live-probes
   `/v1/models` when it is the *current* provider, within a 1.5–5 s budget.
   Studio's catalog measured **~43 s cold, ~5 s warm** on this machine, so the
   probe timed out and the picker silently showed a stale subset. The plugin
   mirrors the real catalog into `providers.unsloth.models`.
2. **Turns failed with a connection error.** The plugin starts
   `studio --api-only` on demand, detached and windowless, for any request
   targeting Unsloth — matched by provider slug *or* endpoint, so a
   `model.provider: custom` launch pointed at `:8888` works too.

Measured cold start to healthy: **~10–13 s**, comfortably inside the 30 s
`pre_api_request` hook budget. Catalog refresh runs off the turn path because a
cold `/v1/models` can exceed that budget. See
[`unsloth-lifecycle/README.md`](unsloth-lifecycle/README.md) for the full design
and the bugs it had to work around (`PYTHONPATH` leaking Hermes's venv into the
child, `/api/health` hanging off the URL root rather than `/v1`, Studio's silent
port-fallback producing duplicate servers, and treating an external shutdown as
a start failure).

Both states are verified, with the desktop app closed: 9 models listed while the
server is down, and a real turn that starts it and is served from
`http://127.0.0.1:8888/v1`.

## Notes

- These are personal installs, not published packages. Expect hard-won plugin
  behavior over generic-library polish.
