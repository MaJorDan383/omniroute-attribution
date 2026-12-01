/**
 * Unsloth lifecycle — desktop half.
 *
 * One status-bar chip showing whether the local Unsloth Studio backend is up and
 * which model is holding VRAM, plus a menu with a manual "free VRAM now".
 *
 * Why a manual unload: the agent half unloads automatically when a turn runs on
 * another provider, but that only fires once a turn *has* run. This chip lets the
 * user free the VRAM at the moment they switch, instead of waiting for the first
 * turn on the new provider.
 *
 * Data: GET /api/plugins/unsloth-lifecycle/status (dashboard half reads Studio
 * directly). POST /unload frees VRAM; POST /settings toggles unload_on_switch.
 *
 * Plain ESM, loaded uncompiled — UI is jsx() calls, not JSX syntax.
 *
 * SDK notes (verified against the installed SDK, same as the ZONOS3 chip):
 *   - `jsx` comes from 'react/jsx-runtime', not from the SDK.
 *   - Only five DropdownMenu parts ship (Menu/Content/Item/Separator/Trigger);
 *     there is no DropdownMenuLabel, so a styled div is the section label.
 *   - Atom subscription is `useValue`; `useQuery` is the polling layer.
 *   - `ctx.rest(path, opts)` is the only door to this plugin's backend.
 */

import {
  cn,
  Codicon,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  useQuery
} from '@hermes/plugin-sdk'
import { useEffect, useRef, useState } from 'react'
import { jsx } from 'react/jsx-runtime'

const ID = 'unsloth-lifecycle'
// A poll is two local HTTP calls (~78 ms), so waiting a whole 5 s to notice that Studio
// finally came up is pure delay. Poll hard only while something is actually changing.
const BUSY_POLL_MS = 1000     // a load or a backend start is in flight
const POLL_MS = 3000          // backend up: switch/unload notices land quickly
const DOWN_POLL_MS = 2000     // backend down: notice a fresh launch within ~2 s
const MAX_MENU_MODELS = 15
// Sentinel for "free everything": a distinct truthy value, because busyUnload is what the
// menu keys its spinners off and '' would read as idle.
const ALL_TARGET = '*all*'
const MENU_LABEL =
  'px-2 py-1 text-[0.6875rem] font-semibold uppercase tracking-wide text-muted-foreground'
const NOTE = 'px-2 pb-1 text-xs text-muted-foreground'

/** "AtomicChat/LFM2.5-24B-A2B-Uncensored-GGUF" -> "LFM2.5-24B-A2B-Uncensored"
 *  Also handles the absolute Windows path Studio reports for an inventory-loaded
 *  model ("C:\models\x\Bar-9B-GGUF"), which would otherwise fill the statusbar. */
/** {bytes,total,percent} -> "Downloading 12.4 / 27.8 GB (45%)" */
function downloadLabel(d) {
  if (!d) return 'Preparing download…'
  const gb = (n) => `${(Number(n || 0) / 1e9).toFixed(1)} GB`
  if (!d.total) return d.quant ? `Downloading ${d.quant}…` : 'Preparing download…'
  return `Downloading ${gb(d.bytes)} / ${gb(d.total)} (${Math.round(Number(d.percent) || 0)}%)`
}

/** Seconds -> "just now" / "4 min ago" / "2 h ago". */
function ago(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0))
  if (s < 45) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}

function shortModel(id) {
  if (!id) return ''
  const text = String(id)
  const base = text.split(/[\\/]/).filter(Boolean).pop() || text
  return base.replace(/-GGUF$/i, '')
}

function label(state) {
  if (!state || state.ok === false) return 'Unsloth ?'
  if (!state.server_up) return 'Unsloth off'
  if (state.loaded && state.loaded.length) return `Unsloth ${shortModel(state.loaded[0])}`
  return 'Unsloth idle'
}

function UnslothChip({ ctx }) {
  // Poll hard only while a model is resident. Choosing the interval through state keeps
  // this working across react-query versions that changed the refetchInterval signature.
  const [pollMs, setPollMs] = useState(POLL_MS)
  const status = useQuery({
    queryKey: [ID, 'status'],
    queryFn: () => ctx.rest('/status'),
    refetchInterval: pollMs
  })
  const [busyUnload, setBusy] = useState(false)
  const [busyLoad, setBusyLoad] = useState(false)
  const [notice, setNotice] = useState('')
  // Bounded poll + unmount safety: a plugin reload during an unload otherwise
  // leaves timers writing into a disposed component.
  const timerRef = useRef(null)
  const aliveRef = useRef(true)

  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      if (timerRef.current) clearTimeout(timerRef.current)
    }
  }, [])

  useEffect(() => {
    const d = status.data || {}
    const serverBusy = Boolean(d.busy && d.busy.loading)
    setPollMs(serverBusy || busyLoad ? BUSY_POLL_MS : d.server_up ? POLL_MS : DOWN_POLL_MS)
  }, [status.data, busyLoad])

  // A refusal ("the app owns it") is only meaningful for the state it was raised in.
  useEffect(() => {
    setNotice('')
  }, [status.data && status.data.loaded && status.data.loaded[0], status.data && status.data.app_pid])

  const state = status.data || { ok: false }
  const up = Boolean(state.server_up)
  const loaded = state.loaded || []
  const model = loaded[0] || ''
  // busyUnload holds the target being freed (a model id, or ALL_TARGET), so each row can
  // show its own spinner instead of every row spinning at once.
  const busy = Boolean(busyUnload)
  const busyTarget = busyUnload || ''
  // The route returns as soon as it accepts the work, so progress is server-reported:
  // starting -> waiting -> loading -> done. Watching that is what lets the chip show a
  // truthful 'Starting Unsloth…' instead of a fake spinner on a request that already
  // returned.
  const serverBusy = state.busy || {}
  const loadInFlight = Boolean(serverBusy.loading) || busyLoad
  const phase = serverBusy.phase || ''
  const loadTarget = serverBusy.target || ''
  const canUnload = Boolean(state.can_unload)
  // Hermes always requests the configured default. Studio keeps whatever was last
  // picked, so "something is resident" is often the WRONG model -- that mismatch is
  // why the Load button used to sit dead.
  const wantModel = state.default_model || ''
  const needsLoad = !loaded.length || (Boolean(wantModel) && model !== wantModel)
  const onSwitch = state.unload_on_switch !== false

  // One teardown for the whole backend, or just the row that asked.
  const unload = (target) => {
    setBusy(target || ALL_TARGET)
    setNotice('')
    ctx
      // The bridge's default request budget is 30 s, but a large GGUF teardown can run
      // for well over two minutes (Studio documents 160 s for a 600 GB model). Without
      // an explicit budget the chip would report a failure while the unload was still
      // progressing. Matches the server-side cap.
      .rest('/unload', {
        method: 'POST',
        // Targeting one model keeps a row's Unload from evicting the other
        // tenants Studio may be holding.
        body: target ? { model: target } : {},
        timeoutMs: 210000
      })
      .then((result) => {
        // A refusal can arrive either as a rejection or as a body with ok:false,
        // depending on the bridge. Treat both as a failure, or a refused unload
        // would poll ten times and then quietly show the model still loaded with
        // no explanation.
        if (result && result.ok === false) {
          if (!aliveRef.current) return
          setBusy(false)
          setNotice(
            result.error
              || (result.failed && result.failed.length ? 'unload failed' : 'nothing to unload')
          )
          status.refetch()
          return
        }
        // Teardown runs on the server's thread; poll promptly rather than
        // refetching once and showing a stale "loaded". The chain is bounded and
        // cancelled on unmount (see timerRef) so a reload mid-unload cannot keep
        // firing state updates into a dead component.
        let tries = 0
        const tick = () => {
          if (!aliveRef.current) return
          tries += 1
          status.refetch()
          if (tries < 10) {
            timerRef.current = setTimeout(tick, 700)
          } else {
            timerRef.current = null
            setBusy(false)
          }
        }
        timerRef.current = setTimeout(tick, 700)
      })
      .catch((err) => {
        if (!aliveRef.current) return
        setBusy(false)
        setNotice(err && err.message ? err.message : 'unload failed')
        status.refetch()
      })
  }

  // Loading a big GGUF takes minutes, so /load accepts the work and returns. Only the
  // accept is waited on here; the progress comes from /status (busy.phase), which the
  // chip already polls at 1 s while that is true.
  const load = (modelId, download) => {
    setBusyLoad(true)
    setNotice('')
    ctx
      // `download: true` for a model whose weights are absent: the worker then fetches the
      // smallest GGUF variant first and loads it, reporting real progress per phase.
      .rest('/load', {
        method: 'POST',
        body: download ? { model: modelId, download: true } : { model: modelId },
        timeoutMs: 30000
      })
      .then((result) => {
        if (!aliveRef.current) return
        setBusyLoad(false)
        if (result && result.ok === false) setNotice(result.error || 'load failed')
        status.refetch()
      })
      .catch((err) => {
        if (!aliveRef.current) return
        setBusyLoad(false)
        setNotice(err && err.message ? err.message : 'load failed')
        status.refetch()
      })
  }

  const save = (value) => {
    ctx
      .rest('/settings', { method: 'POST', body: { unload_on_switch: value } })
      .then(() => status.refetch())
      .catch(() => {})
  }

  return jsx(DropdownMenu, {
    children: [
      jsx(DropdownMenuTrigger, {
        asChild: true,
        children: jsx('button', {
          type: 'button',
          className: cn(
            'hermes-unsloth-chip inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem]',
            'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground',
            up && loaded.length > 0 && 'hermes-unsloth-chip-hot',
            !up && 'hermes-unsloth-chip-off'
          ),
          children: [
            jsx(Codicon, {
              name: busy ? 'sync' : up ? 'server-process' : 'server',
              spinning: Boolean(busy),
              className: 'hermes-unsloth-chip-icon'
            }),
            jsx('span', { className: 'hermes-unsloth-chip-label', children: label(state) })
          ]
        })
      }),
      jsx(DropdownMenuContent, {
        align: 'end',
        className: 'w-64',
        children: [
          jsx('div', { className: MENU_LABEL, children: 'Unsloth Studio' }),
          jsx('div', {
            className: `${NOTE} space-y-1`,
            children: [
              jsx('div', {
                children: state.ok === false
                  ? 'Status unavailable (plugin backend not reachable)'
                  : up ? `Backend: up (${state.base_url})` : 'Backend: not running'
              }),
              up
                ? jsx('div', {
                  children: loaded.length
                    ? `Loaded: ${shortModel(model)}`
                    : 'Loaded: nothing (no VRAM held)'
                })
                : null,
              state.app_owned
                ? jsx('div', { children: 'Owned by: desktop app' })
                : up
                  ? jsx('div', { children: 'Owned by: this Hermes install' })
                  : null
            ]
          }),
          (() => {
            const d = state.diagnostics || {}
            const rows = []
            // Hermes keeps requesting providers.unsloth.model even after that GGUF is
            // deleted, so the picker and this chip would otherwise advertise a model that
            // cannot be served. Say it instead of quietly substituting.
            if (state.default_stale) {
              rows.push(
                `Configured default is gone: ${shortModel(state.configured_model)} — not served any more`
              )
            }
            if (d.last_start_error) {
              rows.push(`Last start failed: ${d.last_start_error}`)
            }
            if (d.catalog_count !== null && d.catalog_count !== undefined) {
              const at = d.last_sync_at ? ` (${ago(Date.now() / 1000 - d.last_sync_at)})` : ''
              rows.push(`Catalog: ${d.catalog_count} model(s)${at}`)
            }
            if (d.last_unload_at) {
              rows.push(`Last unload: ${ago(Date.now() / 1000 - d.last_unload_at)}`)
            }
            if (!rows.length) return null
            return [
              jsx(DropdownMenuSeparator, { key: 'diag-sep' }),
              jsx('div', { key: 'diag-label', className: MENU_LABEL, children: 'Last activity' }),
              jsx('div', {
                key: 'diag-body',
                className: `${NOTE} space-y-1`,
                children: rows.map((text, i) => jsx('div', { key: i, children: text }))
              })
            ]
          })(),
          jsx(DropdownMenuSeparator, {}),
          jsx('div', { className: MENU_LABEL, children: 'Load a model' }),
          // The catalog, not a single guess: picking the model is the user's call, and the
          // backend is started headlessly (--api-only) so this works with the GUI closed.
          // One row per model, with its own action: a resident model offers Unload, anything
          // else offers Load. That is stateful per row rather than one global pair of buttons,
          // so freeing the model you are looking at is one click and never evicts the others.
          ...(state.models || []).slice(0, MAX_MENU_MODELS).map((entry) => {
            const isResident = Boolean(entry.resident)
            const rowBusy = busyTarget === entry.id
            const rowDisabled = loadInFlight || busy
            const drop = entry.local === false
            const verb = isResident
              ? (rowBusy ? 'Unloading…' : 'Unload')
              : drop
                ? 'Load (downloads)'
                : 'Load'
            return jsx(DropdownMenuItem, {
              key: `model-${entry.id}`,
              disabled: rowDisabled,
              onSelect: () => {
                if (rowDisabled) return
                if (isResident) unload(entry.id)
                else load(entry.id, drop)
              },
              children: [
                jsx(Codicon, {
                  name: rowBusy ? 'sync' : isResident ? 'debug-stop' : 'play',
                  spinning: rowBusy,
                  className: 'mr-2 text-xs'
                }),
                // The action comes first so the eye lands on what the row does, then the name.
                jsx('span', { className: 'font-medium', children: verb }),
                jsx('span', {
                  className: 'ml-2 truncate text-muted-foreground',
                  children: shortModel(entry.id)
                }),
                // Weights absent: clicking is honest about it (the route answers 409 with the
                // explanation) rather than appearing to load and hanging.
                drop && !isResident
                  ? jsx('span', {
                    className: 'ml-2 text-[0.6875rem] text-muted-foreground',
                    children: 'not on disk'
                  })
                  : null,
                entry.id === wantModel
                  ? jsx('span', {
                    className: 'ml-2 text-[0.6875rem] text-muted-foreground',
                    children: 'Hermes default'
                  })
                  : null
              ]
            })
          }),
          (state.models || []).length > MAX_MENU_MODELS
            ? jsx('div', {
              className: NOTE,
              children: `…and ${(state.models || []).length - MAX_MENU_MODELS} more (set one as the default to load it)`
            })
            : null,
          !(state.models || []).length
            ? jsx('div', {
              className: NOTE,
              // The list comes from providers.unsloth.models, so a closed Studio is not the
              // reason it would be empty -- say what is actually true.
              children: 'No models configured for the unsloth provider yet. The plugin fills this from Studio the first time it runs; you can also add ids to providers.unsloth.models.'
            })
            : null,
          // /load returns on accept, so this is the only truthful progress signal.
          loadInFlight
            ? jsx('div', {
              className: NOTE,
              children: phase === 'downloading' || phase === 'choosing'
                ? downloadLabel(serverBusy.download)
                : phase === 'loading'
                  ? `Loading ${shortModel(loadTarget || wantModel)}…`
                  : 'Starting Unsloth (headless)…'
            })
            : serverBusy.phase === 'error' && serverBusy.error
              ? jsx('div', { className: NOTE, children: serverBusy.error })
              // A successful load can still be unusable: a saved context under 64000 fails
              // every Hermes turn. Say it here rather than showing a green "loaded".
              : serverBusy.warning
                ? jsx('div', { className: NOTE, children: serverBusy.warning })
                : null,
          // Starting the backend is not the same as serving: Studio answers
          // /v1/chat/completions with 404 while nothing is resident, so a turn silently
          // falls back to another provider. Say it plainly.
          !up && !loadInFlight
            ? jsx('div', {
              className: NOTE,
              children: 'The backend is not running — pick a model and it starts headlessly, no GUI needed.'
            })
            : up && !loaded.length && !loadInFlight
              ? jsx('div', {
                className: NOTE,
                children: 'Nothing is resident, so Unsloth turns 404 and fall back to another provider.'
              })
              : serverBusy.phase === 'error'
                ? null
                : state.default_stale
                  ? jsx('div', {
                    className: NOTE,
                    children: `Hermes' configured default (${shortModel(state.configured_model)}) no longer exists — repoint it in Hermes.`
                  })
                  : needsLoad && !loadInFlight
                    ? jsx('div', {
                      className: NOTE,
                      children: `Resident model is not the one Hermes requests${wantModel ? ` (${shortModel(wantModel)})` : ''}.`
                    })
                    : null,
          // The load/unload actions now live on each row above, so the only global action left
          // is freeing everything at once -- kept because a resident model that is NOT in the
          // configured model list would otherwise have no row to unload it from.
          loaded.length > 1
            ? jsx(DropdownMenuItem, {
              disabled: busy,
              onSelect: () => {
                if (!busy) unload()
              },
              children: [
                jsx(Codicon, {
                  name: busyTarget === ALL_TARGET ? 'sync' : 'debug-stop',
                  spinning: busyTarget === ALL_TARGET,
                  className: 'mr-2 text-xs'
                }),
                busyTarget === ALL_TARGET
                  ? 'Unloading all…'
                  : `Unload all ${loaded.length} resident`
              ]
            })
            : null,
          !up && state.ok !== false
            ? jsx('div', { className: NOTE, children: 'The backend is stopped already — nothing is held.' })
            : null,
          // A resident model missing from the catalog has no row to act on. Say so instead of
          // leaving it invisible: that was the dead end that made a global unload necessary.
          up && loaded.filter((m) => !((state.models || []).some((e) => e.id === m))).length
            ? jsx('div', {
              className: NOTE,
              children: `Resident but not in the model list: ${loaded
                .filter((m) => !((state.models || []).some((e) => e.id === m)))
                .map(shortModel)
                .join(', ')}`
            })
            : null,
          // Ownership is disclosed, not used to block: unloading from here frees VRAM whoever
          // started the backend. Worth saying out loud only because it can evict a model the
          // desktop app is mid-conversation with.
          state.app_owned && loaded.length
            ? jsx('div', {
              className: NOTE,
              children: 'This backend is owned by the desktop app — unloading here frees it anyway, and Studio will reload on demand.'
            })
            : null,
          canUnload && !busy
            ? jsx('div', { className: NOTE, children: 'Unload frees the weights but leaves the server up, so the next turn only reloads them.' })
            : null,
          notice ? jsx('div', { className: NOTE, children: notice }) : null,
          jsx(DropdownMenuSeparator, {}),
          jsx('div', { className: MENU_LABEL, children: 'Automation' }),
          jsx(DropdownMenuItem, {
            onSelect: () => save(!onSwitch),
            children: [
              jsx(Codicon, {
                name: onSwitch ? 'check' : 'blank',
                className: 'mr-2 text-xs'
              }),
              'Unload when a turn uses another provider'
            ]
          }),
          jsx('div', {
            className: NOTE,
            children: 'Applies to the next turn that runs on a different provider.'
          })
        ]
      })
    ]
  })
}

const CHIP_CSS = `
.hermes-unsloth-chip { white-space: nowrap; }
.hermes-unsloth-chip-icon { font-size: 12px; opacity: .7; }
.hermes-unsloth-chip-hot .hermes-unsloth-chip-icon { opacity: 1; }
.hermes-unsloth-chip-off .hermes-unsloth-chip-label { opacity: .6; }
/* Cap the label: a model id can be long, and the statusbar is shared. */
.hermes-unsloth-chip-label {
  white-space: nowrap;
  max-width: 22ch;
  overflow: hidden;
  text-overflow: ellipsis;
}
`

export default {
  id: ID,
  name: 'Unsloth',
  defaultEnabled: true,
  register(ctx) {
    const style = document.createElement('style')
    style.textContent = CHIP_CSS
    document.head.append(style)
    ctx.onDispose(() => style.remove())

    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 32,
      render: () => jsx(UnslothChip, { ctx })
    })
  }
}
