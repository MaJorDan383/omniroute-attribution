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

**`omniroute-attribution/`** (general plugin) — shows the resolved route live in the
composer, immediately before the main model field, only while the currently selected
model exactly matches the combo that produced a recent route for one of that composer's
session ids:

```
nara/glm—5.3—flash-free ◆
```

A fallback (a model failed and OmniRoute switched) renders warm with a `/was:`
pointer to the model field, which still names the originally requested model…

## How it works

OmniRoute reports what it routed to, but **not the same way on both wires**:

```
non-streamed reply      x-omniroute-model:    minimaxai/minimax-m3.1-flash
                        x-omniroute-provider: nvidia
                        x-omniroute-decision: strategy=auto; provider=nvidia; latency_ms=679

streamed reply          (no x-omniroute-* headers at all)
                        data: {"id":"chatcmpl-keepalive","model":"keepalive", …}
                        data: {"id":"chatcmpl-…","model":"minimaxai/minimax-m3.1-flash", …}
```

Hermes streams by default, so a header-only design would never fire on the turns
that matter. The OpenAI SDK's parsed objects drop headers, and streamed requests run
on a *worker thread*, so the capture cannot live on a `threading.local` either. What
it does instead:

- `omniroute-vendors` supplies an `http_client` through `build_client_kwargs_extras`
  with an httpx response hook (the same seam Hermes uses for LiteLLM routes in
  `agent/served_model.py`). It is built from Hermes' own keepalive client, so the
  provider keeps core's SSE-safe read timeout, proxy policy and TLS config.
- `omniroute-attribution`'s `llm_execution` middleware stamps each combo request with
  `x-hermes-route-key: <session>|<turn>` and clears that turn's stale route.
- The hook reads the marker back from `response.request.headers` — same request, any
  thread — and records the route. Headers when they exist; otherwise, for
  `text/event-stream`, it sniffs the `model` out of the SSE body as it streams past
  (a pass-through wrapper on `iter_bytes`). The sniff keeps watching after the first
  model, so a mid-stream failover that re-emits a different `model` is captured too,
  and the route is marked as a fallback.
- The desktop half polls `GET /api/plugins/omniroute-attribution/active-route`
  (session-scoped latest route) and renders the readout only when the selected model
  exactly matches the combo recorded for the focused composer's session ids. The API
  returns which id matched; a global-latest or prior-model route is ignored, so switching
  sessions/models hides it. A route with no identifiable requested combo is not shown.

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
- **One route per turn.** Attribution follows the last routed call in the turn, so a
  multi-call tool turn reports the model that produced the final text. When that call
  followed a failed one, the readout is marked with `/was:` (warm) — the original
  model is still visible in the model field beside it.
- **The readout is ephemeral UI.** It lives only in the composer and is not part of
  the reply text or the stored transcript.
- **Streamed attribution is model-first.** OmniRoute sends no provider header on a
  stream, so the vendor comes from the catalog (`nvidia` for
  `minimaxai/minimax-m3.1-flash`); an id the catalog cannot place yields the model
  alone rather than a guessed vendor.
- **One deliberate private import.** `route_capture.build_http_client` asks core for
  its own keepalive client (`agent.process_bootstrap` + `agent.ssl_verify`) so this
  provider keeps core's transport policy instead of replacing it; if those move, it
  falls back to a local `httpx.Client` and attribution keeps working. `hermes plugins
  validate` reports this as a warning, not a failure.


### Mobile app replies

The phone cannot render the composer readout, so when a turn is submitted from the
Hermes mobile app the same live-route text is appended to the reply itself
(`nvidia/moonshotai/kimi-k3.1-pro`, plus ` /was:` only when a non-combo main model was
switched to a combo — the same rules as the composer readout). Replies on every other
surface are untouched. Implemented with the `transform_llm_output` hook reading the
same per-turn route record the chip uses.
