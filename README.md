# Hermes plugins (private mirror)

A private snapshot of two plugin sets built for my own Hermes install. Both are
plugin-only — neither patches Hermes itself.

| Path | Kind | What it does |
|---|---|---|
| [`voxta-voice/`](voxta-voice/) | general plugin | Uses a running [Voxta](https://voxta.ai) server as Hermes' TTS/STT engine — Voxta's own voices (Chatterbox, Kitten, OmniVoice, …) and its emotion-aware speech recognition, over Voxta's HTTP API. |
| [`model-providers/omniroute-vendors/`](model-providers/omniroute-vendors/) | `model-provider` | Exposes [OmniRoute](https://github.com/mobidian/omniroute)'s upstream vendors as individual Hermes model-picker rows instead of one flat 2,000-model row. |
| [`omniroute-attribution/`](omniroute-attribution/) | general plugin | Appends the resolved model + provider to the end of replies OmniRoute served via an `auto/*` combo. |

## Install

Copy into `$HERMES_HOME/plugins/`, then restart Hermes.

```bash
# Windows: $HERMES_HOME is usually %LOCALAPPDATA%\hermes
cp -r voxta-voice "$HERMES_HOME/plugins/"
cp -r model-providers/omniroute-vendors "$HERMES_HOME/plugins/model-providers/"
cp -r omniroute-attribution "$HERMES_HOME/plugins/"

hermes plugins enable voxta-voice
hermes plugins enable omniroute-attribution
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
◆ openrouter / baidu/ernie-5.5-flash-preview:free
```

## Configuration

| Env var | Used by | Purpose | Default |
|---|---|---|---|
| `HERMES_CUSTOM_OM_API_KEY` | OmniRoute plugins | Bearer token (also `OMNIROUTE_API_KEY`, `OM_API_KEY`) | none |
| `OMNIROUTE_BASE_URL` | OmniRoute plugins | Router base URL (also `HERMES_CUSTOM_OM_BASE_URL`) | `http://localhost:20128/v1` |
| `VOXTA_API_KEY` | voxta-voice | Voxta API key | none |

No credentials are stored in this repo. `voxta-voice/README.md` covers the Voxta
server setup (ports `5384` HTTP / `5385` audio, session-scoped audio socket).

## Notes

- `voxta-voice/scripts/*.cmd` are Windows helpers that start/restart a local Voxta
  server. They resolve paths from `%LOCALAPPDATA%`, never an absolute user path.
- These are personal installs, not published packages. Expect hard-won plugin
  behavior over generic-library polish.
