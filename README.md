# Hermes plugins (private mirror)

A private snapshot of the OmniRoute plugin pair and a Strata snapshot. All are
plugin-only — none patch Hermes itself.

| Path | Kind | What it does |
|---|---|---|
| [`model-providers/omniroute-vendors/`](model-providers/omniroute-vendors/) | `model-provider` | Exposes [OmniRoute](https://github.com/mobidian/omniroute)'s upstream vendors as individual Hermes model-picker rows instead of one flat 2,000-model row. |
| [`omniroute-attribution/`](omniroute-attribution/) | general plugin | Appends the resolved model + provider to the end of replies OmniRoute served via one of its routing combos (`auto/*`, `Hand Picked`). |
| [`strata-lifecycle/`](strata-lifecycle/) | general plugin | Connects [Strata](https://github.com/Niko1221/Strata)'s local OpenAI-compatible engine to Hermes: keeps its served model in the picker, starts the runtime on demand, and adds a status-bar chip. **This snapshot is v1.4.5 (headless start); the current app-first v1.5.0 lives in the [`strata-manager`](https://github.com/MaJorDan383/strata-manager) repo.** |

`btc-research-lab` and `unsloth-lifecycle` used to live here too; they now have
their own public repos: [`MaJorDan383/btc-research-lab`](https://github.com/MaJorDan383/btc-research-lab)
and [`MaJorDan383/unsloth-lifecycle`](https://github.com/MaJorDan383/unsloth-lifecycle).

## Install

Copy into `$HERMES_HOME/plugins/`, then restart Hermes.

```bash
# Windows: $HERMES_HOME is usually %LOCALAPPDATA%\hermes
cp -r model-providers/omniroute-vendors "$HERMES_HOME/plugins/model-providers/"
cp -r omniroute-attribution "$HERMES_HOME/plugins/"
cp -r strata-lifecycle "$HERMES_HOME/plugins/"

hermes plugins enable omniroute-attribution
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

## Notes

- These are personal installs, not published packages. Expect hard-won plugin
  behavior over generic-library polish.
- `btc-research-lab` and `unsloth-lifecycle` moved to their own public repos
  (see above); the Unsloth lifecycle design notes live in the
  [`unsloth-lifecycle`](https://github.com/MaJorDan383/unsloth-lifecycle) repo.
