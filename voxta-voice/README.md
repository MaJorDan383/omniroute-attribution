# voxta-voice

Use a running [Voxta](https://voxta.ai) server as Hermes's speech engine — its TTS
voices and its speech recognition — over Voxta's own HTTP API. No SignalR, no chat
orchestration, no model files moved: Voxta stays the owner of models and engines.

## Why this works

Voxta's voice stack is reachable over plain HTTP (bearer-authenticated):

| Endpoint | Purpose |
|---|---|
| `POST /api/tts/speak` | `{culture, serviceId, parameters, text}` → `audio/wav` |
| `POST /api/transcription` | multipart field `audio` → `{"text": "..."}` |
| `GET /api/tts/affects` | supported emotion affects per service |
| `GET /api/configurations/{id}` | `services.TextToSpeech.defaultServiceId`, `services.SpeechToText.defaultServiceId` |

The plugin talks to those two and nothing else, so latency is one HTTP round trip
per utterance with no session or connection state to manage.

## Setup

1. In Voxta: **Profile menu → API keys → Create** (keep *Chats* ticked; name it `hermes`).
   Copy the key — it is shown once.
2. Configure Hermes:

```bash
hermes config set tts.provider voxta
hermes config set stt.provider voxta
hermes config set plugins.entries.voxta-voice.settings.base_url "http://127.0.0.1:5384"
hermes plugins enable voxta-voice
```

Put the key in `.env` rather than `config.yaml`, so it is not stored in plaintext
alongside ordinary settings:

```bash
echo 'VOXTA_API_KEY=<voxta key>' >> "$HERMES_HOME/.env"
```

The API key may also come from `VOXTA_API_KEY` (or `VOXTA_KEY`) in the environment,
and the base URL from `VOXTA_BASE_URL`.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `base_url` | `http://127.0.0.1:5384` | Voxta server root |
| `api_key` | — | Voxta API key (bearer) |
| `tts_service_id` | auto | Pin the TTS service instead of reading the default configuration |
| `culture` | `en-US` | Voice culture passed to `/api/tts/speak` |
| `parameters` | `{}` | Extra `parameters` forwarded to `/api/tts/speak`. Values are coerced to strings — Voxta's field is `Dictionary<string,string>`, and a bare number is rejected with HTTP 400 |
| `postprocess_speed` | `true` | Apply a `speed` request to the rendered audio with ffmpeg `atempo`. Chatterbox ignores the `speed` parameter entirely, so without this a speed request does nothing. Set `false` for an engine that honours `parameters.speed` itself, or it is applied twice |
| `timeout_seconds` | `180` | Per-request timeout; Voxta cold-starts its engine on first use |
| `tts_unload_after_seconds` | `60` | Idle window before releasing TTS after the last lease (`0` = unload at once) |
| `stt_unload_after_seconds` | `600` | Idle window for STT when `stt_always_loaded` is false |
| `stt_always_loaded` | `true` | Keep STT resident regardless of leases — see latency below |
| `allow_unload` | `false` | Try Voxta's own `DELETE /api/runtime` (needs the **admin role**, not just scopes — see below) |
| `restart_command` | — | Command that restarts Voxta; the only unload an app key can do |
| `restart_min_interval_seconds` | `600` | Never restart more often than this, however the idle window expires |
| `warm_on_lease` | `true` | Acquiring a TTS/STT lease forces a real engine load in the background (see below) |
| `load_timeout_seconds` | `300` | Ceiling for a cold engine load; Voxta's TTS cold start measured **153 s**, so a normal request timeout aborts the first utterance |
| `restart_timeout_seconds` | `120` | Timeout for `restart_command` |

Service ids are discovered from the server's default configuration and cached for
five minutes, so a normal install needs only `base_url` + `api_key`.

## Engine residency (leases)

Hermes owns the policy: `tools/tts_tool_lifecycle.py` and `tools/stt_lease.py`
call a provider's `warm()` when a surface needs speech and `release()` when it
lets go. This plugin subscribes to both, so:

- **TTS follows the lease.** Read-aloud / conversation mode on → `warm()` cancels
  any pending unload. Last lease released → an unload is scheduled
  `tts_unload_after_seconds` later; taking a lease inside that window cancels it.
- **STT is resident by default** (`stt_always_loaded: true`). Measured on this
  host: **94 s cold vs ~0.6 s warm**. A 94-second first utterance is unusable, so
  the default keeps it loaded. Set `stt_always_loaded: false` to make STT follow
  the lease like TTS; it then unloads after `stt_unload_after_seconds` of no use.

  **But on current Hermes builds no STT lease is ever signalled.** The host's
  `tools/stt_lease.py` only warms the built-in `local`/`local_command` engines and
  returns `noop` for a plugin provider, and `POST /api/audio/stt-lease` routes
  through that same function. Verified live: `acquire_stt_lease()` on this plugin
  returns `{"provider": "voxta", "warmed": false, "action": "noop"}`. So `warm()`
  and `release()` here are forward-compatibility, not a working control surface:
  STT residency is driven by *evidence* (a transcription that actually succeeded),
  and the chip shows `idle` until the first real transcription regardless of
  `stt_always_loaded`. `stt_unload_after_seconds` has no effect today for the same
  reason — nothing ever calls `release("stt")`.
  (The "load on demand if cold start is under 3 s" rule does not apply here: cold
  start is two orders of magnitude above it.)

### The unload caveat, stated plainly

Voxta holds the models in *its* process, so freeing VRAM means asking Voxta.
Checked against the 1.12 docs and the live server:

- **`DELETE /api/runtime`** ("stop unused instances") is the documented route, and
  the server exposes it — but it is **role-gated**: an API key gets `403` even
  after granting every scope in the catalog (`chat`, `inference`,
  `resources.write`, `sessions.read`, `sessions.write`, `tools.write`,
  `tools.dangerous`). None of the documented scopes covers it. Only a session
  authenticated as the admin *user* can call it.
- **Killing the engine's Python worker does NOT work.** Voxta treats it as a
  crash: *"The chatterbox process stopped (exit code 1). Unload the module or
  restart Voxta to start it again."* Every later request fails until restart.
- **`restart_command` does work**, and is the default mechanism here. It restarts
  the Voxta server: measured **6.5 GB → 2.7 GB** resident, back up in ~2 s, next
  request cold-starts the engine. Cost: it interrupts any other Voxta client's
  chat, which is why it is opt-in rather than the default.
- With neither configured, the state reads `unsupported` and the chip says so
  instead of implying the memory came back.

`scripts/restart-voxta.cmd` ships the restart and handles the three things that
bite when doing this from a plugin: it starts Voxta in its own directory (else it
dies with *"No Serilog:Using configuration section is defined"*), it uses
`Start-Process` rather than `start /B` (else the child inherits the caller's pipe
and the plugin blocks until the server exits), and it never pattern-matches
`python.exe` (Hermes's own gateway runs on that image name).

**One interaction to know about:** the restart takes the whole server down, so it
frees *both* engines — an STT unload is not separable from a TTS one when they
share a Voxta process. With `stt_always_loaded: true` the next transcription
therefore pays the ~94 s cold start, exactly like the TTS one. If that matters,
prefer a long `tts_unload_after_seconds` (e.g. 900) over an aggressive one.

## Engine loading and the status chip

Voxta owns the models, and they are expensive to start: **TTS measured 153 s cold**,
2-3 s warm; STT ~94 s cold, ~0.2 s warm. Hermes calls a provider's `warm()` from the
Read aloud / conversation toggle and expects it to be quick, so this plugin cannot do
the load inline and must not pretend the load happened.

The contract:

- `warm()` returns in ~1 ms. It marks the engine **held**, and (with
  `warm_on_lease`, the default) kicks off a background load.
- The engine state moves `idle` -> **`loading`** -> `warm` or `error`. `loading` is a
  real state the status chip renders (spinning icon, "loading…"), because reporting
  `warm` during the load was the original bug: Read aloud looked ready while the
  engine was still cold.
- The warm-up is the cheapest request that forces an instantiation — a one-character
  TTS utterance (`.`), or 100 ms of silence for STT — and its output is discarded.
- One in-flight load per engine: repeated acquires reuse it instead of queueing
  another multi-minute job.
- A `release()` during a load cannot arm a timer (there is nothing loaded to
  unload yet), so the release is **deferred**: when the load lands,
  `finish_warmup()` sees the engine is unleased and arms the idle timer then.
  Without that re-check the engine finished loading and stayed resident with zero
  leases and no timer — leaked VRAM that nothing would ever reclaim.
- Loads use `load_timeout_seconds` (300 s) rather than the request timeout, and the
  first real utterance uses it too — otherwise the first Read aloud after a Voxta
  restart dies at the socket timeout before the engine answers.
- A lease on an engine that is already `warm` (or `unsupported`, i.e. Voxta refused
  the unload so it is still resident) does **not** re-run the load. Re-toggling Read
  aloud used to fire another full synthesis every time.
- **A real synthesis or transcription is residency evidence.** `synthesize()` and
  `transcribe()` call `mark_warm()`, so the state reflects an engine that is
  demonstrably answering rather than only one that was leased. Before this, a
  successful synthesis left the state at `idle`: `is_ready()` returned False on a
  hot engine and the next `warm()` paid for a load it did not need.
- `is_ready()` is part of the provider surface the host probes before streaming
  speech. This build's `speak-stream` path does **not** call it (nor `warm()` per
  reply — the `/api/audio/tts-lease` toggle is what warms), so a cold engine still
  pays its load inside the first sentence of a reply that never toggled Read aloud.
  Do not add a per-reply warmth mechanism to this plugin; it would have no caller.

### What does NOT help (measured, don't retry)

- **More VRAM.** The cold load took 146 s with 20 GB free and 6.2 GB free — it is not
  a VRAM-pressure problem.
- **Warming the OS page cache.** Reading the 3.5 GB of `Models/Speech` +
  `Models/Transcription` weights first (2.5 GB/s, so 1.4 s) then loading still took
  151.8 s — identical to cold-disk 146 s. An earlier 146 -> 77 s observation was a
  coincidence (it tracked *how recently the engine had run*, not the file cache).
  That code was written, measured, and removed rather than shipped as a placebo.
- **Unloading TTS to save VRAM.** The engine costs ~3.6 GB (4.2 -> 7.7 GB measured)
  but costs 70-150 s to bring back, so `restart_command` stays empty by default.

### Concurrency

The HTTP connection is pooled (`LifoQueue`, max 8) rather than shared. A single
shared connection serialized callers, so a 70 s engine load blocked the status-chip
poll and STT behind it (measured 3.03 s of blocking, now 0.04 s).

Set `warm_on_lease: false` to go back to pure bookkeeping (no forced load) on a host
where Voxta keeps its engines resident anyway.

## Why there is no SignalR client

The chat pipeline (emotion-in, turn detection) is only reachable over SignalR, and
it does not work from a plugin, so nothing here tries. Kept as findings, because
rediscovering them is expensive:

| Blocker | Detail |
|---|---|
| Ticket is single-use | One ticket per connection. The hub consumes one, the audio socket needs its own. |
| Audio socket needs a session | `?sessionId=<id>&access_token=<ticket>` — without `sessionId` the socket closes on the first frame. |
| Frames are not raw PCM-first | First frame is JSON `{"contentType":"audio/wav","sampleRate":16000,"channels":1,"bitsPerSample":16,"bufferMilliseconds":30}`, then 30 ms of 16-bit mono PCM. |
| `audio:read` is a real scope | Not in the API-key scope catalog. `inspectAudioInput` is refused without it. |
| The scope comes from the **role** | Probing every role: `role:app` → no `audio:read`; **`role:inspector` has both `audio:read` and `broadcast:read`**; `role:provider` → no. Granting `audio:read` to the API key does nothing — the role gates it. |
| `subscribeToChat` needs `broadcast:read` | So a single `role:app` connection cannot subscribe to its own chat's audio. |

A two-connection arrangement (one `role:app` to start the chat, one `role:inspector`
for audio) does flip `recordingStatus` to `true`, but the server then produced
**zero** `speechRecognition*` messages. The log explains why:

```
[Voxta.Modules.NAudio INF] Recording with NAudio using device Voicemeeter Out B2
[Voxta.Core INF] Starting speech transcription (Playground)
Cannot enable speech to text because the input service is missing or disabled
```

The configured `AudioInput` is **NAudio** (the server's own capture device), not the
client stream, so streamed audio is accepted and discarded while the chat's STT keeps
listening to the local mic. Fixing that means pointing Voxta's **Audio Input** at the
client (`WebSocketStream`) — a server-side setting, not a plugin change — which is why
the client was removed rather than shipped half-working.

## Emotion and turn detection: what actually comes through

Verified against a live server, not inferred from docs:

- **TTS affect: works.** `synthesize(..., affect="Angry")` forwards
  `parameters.affect` and the audio changes. `GET
  /api/tts/affects?culture=en-US&parameters={}` returns a real list for
  Chatterbox — **`neutral, afraid, angry, annoyed, crying, furious, grunting,
  moaning, soothing, thrilled, whispering`** — so the earlier note that this
  endpoint is empty was wrong: it requires `culture` *and* `parameters` as query
  parameters (a missing one is a 400, and a missing `serviceId` resolves to
  `00000000-…`, which is a 500).
- **Chatterbox's own knobs** (read from the module's Python worker, which builds
  the request as `exaggeration, temperature, cfg_weight, top_p, top_k, min_p,
  repetition_penalty, normalize_loudness`) are the real expressiveness controls.
  All are strings in `parameters`, e.g. `{"exaggeration": "0.9", "cfg_weight":
  "0.4"}`. **There is no speed or rate parameter** — see below.
- **`speed` does nothing on Chatterbox.** Measured over three runs each on the
  same text: `speed=1.0` → 4.45 s average, `speed=3.0` → 4.53 s. Identical within
  sampling noise. The `postprocess_speed` setting (default on) therefore applies
  the rate with ffmpeg `atempo` after synthesis; measured 1.20x / 1.45x / 1.83x
  actual for requested 1.25 / 1.5 / 2.0. atempo changes tempo without shifting
  pitch, and factors beyond 2.0 are chained (3.0 → `atempo=2.0,atempo=1.5`).
- **Chatterbox is non-deterministic.** Two identical requests differ by up to
  ~0.4 s and change crest factor by ~0.1. Any A/B of a "dynamics" parameter needs
  repeats; single-render comparisons are noise, which is why an earlier
  exaggeration sweep here looked inconclusive.
- **`exaggeration` does change delivery but is not a measurable dial.** Two
  independent metrics disagree at single-render precision: a 4-way loudness-range
  sweep gave 75/58/64/79 dB (no trend), and a crest-factor sweep gave
  2.68/2.30/2.30/1.99 — which *looks* monotonic, but re-running it with 5
  repetitions per setting gives 2.19/2.57/2.42/2.54 with standard deviations of
  0.22-0.69, i.e. spread between settings no larger than the noise within one
  setting. So the apparent trend was sampling variance. Set it by ear if the
  character suits you, one value at a time; do not expect a predictable response.
  The same applies to `cfg_weight`.
- **The reliable expressiveness levers**, in order of effect: `affect`
  (`angry`, `thrilled`, `whispering`, … — measured to change both duration and
  output bytes), paralinguistic tags in the text (`<laugh>`, `<sigh>` — +0.12 s on
  a test line), and punctuation/line structure, which the sentence chunker honours
  directly.
- **TTS paralinguistic tags: work.** Text containing `<laugh>`, `<sigh>`,
  `<gasp>` etc. is rendered (Voxta maps `*laugh*` → `<laugh>` and similar).
- **STT emotion annotations: do NOT come through.** SenseVoice has
  `AnnotateEmotions: true` and `AnnotateAudioEvents: true` in its own config, but
  `POST /api/transcription` returns bare `{"text": ...}` — no emotion or audio
  event fields, and no query parameter changes that.
- **Turn detection: not exposed.** It is a chat-session module (it decides when
  the user stopped speaking inside Voxta's own chat loop). The standalone
  transcription endpoint takes a file and returns text; there is no turn
  boundary to detect.

### Audio formats the transcription endpoint accepts

Measured on a live 1.12 server by uploading the same 5 s clip in each container,
all with the matching `Content-Type`:

| Container | Result |
|---|---|
| wav (16 kHz mono PCM) | 200, transcript |
| mp3 | 200, transcript |
| m4a / mp4 | 200, transcript |
| flac | 200, transcript |
| webm | 200, transcript |
| **ogg / opus** | **500 `{"message":"The byte stream type is not supported."}`** |

OGG/Opus is what every Telegram voice note arrives as, so the plugin now detects
it (by suffix *and* by magic bytes — `OggS` / `OpusHead`, since a `.wav` name can
hide OGG content) and transcodes to 16 kHz mono WAV with ffmpeg before upload.
Everything else is passed through untouched. ffmpeg comes from the host's own
resolver (`tools/transcription_audio._find_ffmpeg_binary`) with `PATH` as the
fallback.

So: emotion *out* of TTS is available; emotion *in* from STT and turn detection
are not, on this API surface. Both of the latter live in Voxta's **chat pipeline**:

- SenseVoice's emotion/audio-event annotations are consumed by the chat session and
  applied to the reply's TTS; they are not returned by the standalone
  transcription endpoint (confirmed: `{"text": "..."}` only, with and without
  `?annotate`/`?emotions`/`?format=detailed`).
- Turn detection is documented as living under **Speech Transcription → Turn
  Detection** and exists to extend/replace the *silence* wait on a live mic. It
  needs a live stream and a chat session; a file→text call has no turn boundary.

Using either from Hermes means driving Voxta's chat session (SignalR) instead of
these two endpoints — the larger build scoped separately.

## Status bar

The desktop chip (`desktop/plugin.js`, `statusBar.right`, order 30) shows which
engine is resident and how many leases hold it, and carries the idle-unload
timers as menu items. It reads `GET /api/plugins/voxta-voice/status`, which
serves the JSON file the agent half writes on every lease change
(`cache/voxta-voice/_engine_state.json`) — the chip renders in the dashboard
process while leases run in the agent process.

That file is a cross-process handoff, so it can outlive its writer. Two guards
keep the chip honest, and both matter on a host where the agent process is
restarted more often than the dashboard:

- The agent half republishes every 20 s even when nothing changes (a heartbeat),
  and writes with `write-then-rename` so a poll never reads a half-written file.
- The route rejects a state older than 90 s, or whose `agent_pid` is no longer
  running (`OpenProcess`/`GetExitCodeProcess` on Windows — `os.kill(pid, 0)` kills
  the process there, so it is never used as a liveness probe).

Without those, a dead agent's final write rendered as a live `TTS loading…`
indefinitely: the file said `loading` with one lease, and the chip believed it.

When the state is stale the chip reads **Voxta offline** and its menu names the
reason instead of showing numbers from the fossil file.

## Behaviour

- **TTS** returns 24 kHz mono WAV; the file extension is corrected to `.wav`
  regardless of what the caller asked for. Failures raise, so Hermes reports them.
- **TTS audio is voice-bubble eligible** (`voice_compatible = True`): Hermes
  converts the WAV to Opus when the platform wants a bubble, so Telegram gets a
  native voice message instead of a file attachment. Verified through the real
  tool path: `text_to_speech_tool` returns an `.ogg` with `[[audio_as_voice]]`.
- **STT** always returns the standard envelope and never raises; a down server or a
  rejected key becomes `{"success": false, "error": "..."}`.
- `is_available()` is credential-only — no network call — so pickers stay fast.

## Testing

`tests/test_voxta_voice.py` runs fully offline — the HTTP client is faked, so no
Voxta server is needed. It covers the things that broke here and would break again
silently:

```bash
python -m pytest tests/ -q          # 34 passed
```

- WAV placeholder-size repair (including the odd-length body and honest-file
  cases) using bytes captured from a live server.
- `release()` arriving mid-load still leads to an unload, with both a zero and a
  positive idle window.
- A successful `synthesize()` / `transcribe()` marks the engine warm, and a
  `warm()` on an engine that just spoke does not re-synthesise.
- OGG/Opus is transcoded before upload while wav/mp3/m4a/flac/webm pass through
  untouched, and OGG content is detected despite a misleading suffix.
- `speed` reaches Voxta as a string, and `postprocess_speed` gates the atempo
  stage; the atempo chain stays inside ffmpeg's 0.5-2.0 per-stage limit.
- The dashboard route rejects a stale file and a dead `agent_pid`, and serves a
  fresh one.
- `plugin.yaml` and `dashboard/manifest.json` versions match.

The suite needs `pytest` and `fastapi`; it does not use the plugin's runtime deps.

## Notes

- Voxta cold-starts a TTS engine on the first request after idle; that one call can
  take tens of seconds. Later calls are fast. Cold starts **vary with how recently
  the engine ran** — measured 153 s on one day, 113 s on another, 3.3 s warm, with
  no code change. Treat the numbers above as order-of-magnitude, not constants.
- Both providers register under the name `voxta`; a built-in with that name would
  win, but none exists.

