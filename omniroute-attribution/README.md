# OmniRoute vendor rows + combo attribution

Two plugin components that make [OmniRoute](https://github.com/mobidian/omniroute)
first-class in Hermes.

OmniRoute is one OpenAI-compatible endpoint that fronts ~2,150 models from ~26
upstream providers (`cline`, `nvidia`, `openrouter`, `command-code`, …) plus its own
`auto/*` routing combos. Two things go wrong if you just point Hermes at it:

1. **The model list collapses.** Hermes renders one `om` row containing every model
   in one flat list — a Cline model sits next to an NVIDIA one with nothing saying
   which is which.
2. **Combo replies don't say who answered.** Ask for `auto/best-coding` and the reply
   may come from `gpt-reserve` via `cx`. Nothing in Hermes reports that, because the
   model you requested is the only model Hermes knows about.

These plugins fix both.

## What you get

**`model-providers/omniroute-vendors/`** (kind: `model-provider`) — one picker row
per upstream vendor:

```
OmniRoute · Cline           1,250 models
OmniRoute · Nous Research     178
OmniRoute · Routeway          125
OmniRoute · CommandCode       110
OmniRoute · NVIDIA NIM         71
OmniRoute · OpenRouter         32
OmniRoute · OmniRoute Combos   46   <- the auto/* + Hand Picked routing ids
…
```

In the interactive pickers (`hermes model`, setup wizard, Telegram `/model`) these
fold into a single **OmniRoute** group with a vendor sub-picker
(they share `picker_group`). The Desktop picker shows them as flat rows.

**`omniroute-attribution/`** (general plugin) — appends the resolved route to the
end of any reply that a combo produced:

```
Sure — here's the fix …
◆ openrouter / baidu/ernie-5.5-flash-preview:free
```

Only combo replies get a footer. A pinned model already names itself, so it stays
clean.

## How it works

OmniRoute stamps the real route on every response:

```
x-omniroute-model:    openrouter/free
x-omniroute-provider: openrouter
x-omniroute-decision: strategy=auto; provider=openrouter; latency_ms=679
```

The OpenAI SDK's parsed object drops headers, and the body's `model` field carries
the *upstream provider's own* id — measured over 8 live combo calls, **0** of those
served ids existed in OmniRoute's catalog, and 149 catalog suffixes map to more than
one vendor. So the header is the only trustworthy source, and it has to be read at
the HTTP layer:

- `omniroute-vendors` supplies an `http_client` through its
  `build_client_kwargs_extras` profile hook with an httpx response hook attached
  (the same seam Hermes uses for LiteLLM routes in `agent/served_model.py`).
- The hook parks the route on a `threading.local`, so concurrent sessions can't
  cross-contaminate.
- `omniroute-attribution` reads it inside `llm_execution` middleware (which runs on
  the calling thread, right around the request) and stores it under
  `(session_id, turn_id)`.
- `transform_llm_output` appends the footer once, at the end of the turn.

The rewrite is **append-only** so the already-streamed deltas remain a valid prefix
of the final text. (`hold_stream=True` would disable streaming for the profile,
which is why it isn't used.)

## Install

```bash
# the provider rows (picked up by provider discovery, no restart needed)
cp -r plugins/model-providers/omniroute-vendors "$HERMES_HOME/plugins/model-providers/"

# the footer plugin
cp -r plugins/omniroute-attribution "$HERMES_HOME/plugins/"
hermes plugins enable omniroute-attribution
```

Then reload a running gateway so it re-discovers providers:

```bash
hermes gateway restart        # or, for plugins only:
python -c "from gateway.control_socket import reload_gateway_plugins; \
from hermes_constants import get_hermes_home; \
print(reload_gateway_plugins(get_hermes_home()))"
```

## Configuration

| Env var | Purpose | Default |
|---|---|---|
| `HERMES_CUSTOM_OM_API_KEY` | Bearer token (also `OMNIROUTE_API_KEY`, `OM_API_KEY`) | none |
| `OMNIROUTE_BASE_URL` | Router base URL (also `HERMES_CUSTOM_OM_BASE_URL`) | `http://localhost:20128/v1` |

The catalog is read once per process and cached for 5 minutes. A vendor you enable
inside OmniRoute appears in Hermes after a restart (provider rows are registered at
discovery).

## Notes and limits

- **Chat models only.** OmniRoute's catalog also advertises image, video and speech
  models. Those are filtered out of the vendor rows — Hermes routes chat
  completions, and listing a TTS model promises a call the router rejects with 400.
- **Combos have their own row** (`om-combos`) rather than living under a vendor,
  because they are the router itself, not an upstream provider.
- **Idle providers stay listed.** A model can appear and still fail at call time
  (402 no credits, 403 quota, 404 delisted). The catalog is what OmniRoute
  advertises; the plugins don't probe every model.
- **Calling a vendor row directly** uses OmniRoute's namespaced id
  (`om-openrouter` + `openrouter/baidu/x:free`). Ask for a bare upstream id without
  the vendor namespace and OmniRoute may 404 — that's router behavior, not the
  plugin's.
- Attribution needs the response headers, so it works for requests made through a
  client built by Hermes. A turn that bypasses the profile's client construction
  gets no footer (fail-open, never a wrong one).
