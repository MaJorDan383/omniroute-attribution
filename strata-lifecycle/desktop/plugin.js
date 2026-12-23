/**
 * Strata lifecycle — desktop half.
 *
 * A status-bar chip showing whether the local Strata runtime is up and which model it
 * holds. The menu has two things:
 *
 *   1. **Models** — every model Strata has installed (plus what Hermes declares). Each row
 *      is a Load button; the row of the model that is loaded is the Unload button (same
 *      spot, same row). Spinner on the row that is working, plus a phase line while a
 *      start or load runs. There is no other Load/Unload control anywhere in the menu.
 *   2. the auto-unload toggle ("Unload when a turn uses another provider").
 *
 * Why the chip exists next to the Python half: the agent half starts Strata when a turn
 * needs it and unloads after the user moves away. Those are "after the fact" — this chip
 * frees the VRAM at the moment the user switches, or loads the model ahead of the turn so
 * the first turn does not pay the cold-start latency.
 *
 * Data: GET /api/plugins/strata-lifecycle/status (the dashboard half talks to Strata
 * directly). POST /load, POST /unload free/claim VRAM; POST /settings toggles automation.
 *
 * Plain ESM, loaded uncompiled — UI is jsx() calls, not JSX syntax.
 *
 * SDK notes (verified against the installed SDK, same as the Unsloth chip):
 *   - `jsx` comes from 'react/jsx-runtime', not from the SDK.
 *   - Only five DropdownMenu parts ship (Menu/Content/Item/Separator/Trigger); there is
 *     no DropdownMenuLabel, so a styled div is the section label.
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

const ID = 'strata-lifecycle'
// A poll is two local HTTP calls (~4 ms), so waiting 5 s to notice that Strata came up is
// pure delay. Poll hard only while something is actually changing.
const BUSY_POLL_MS = 1000     // a load or a runtime start is in flight
const POLL_MS = 3000          // runtime up
const DOWN_POLL_MS = 2000     // runtime down: notice a fresh launch within ~2 s
const NOTE = 'px-2 pb-1 text-xs text-muted-foreground'
const MENU_LABEL =
  'px-2 py-1 text-[0.6875rem] font-semibold uppercase tracking-wide text-muted-foreground'

/** "qwen4-35b-a3b-compact" -> "qwen4-35b-a3b-compact"; trims a long Windows path too. */
function shortModel(id) {
  if (!id) return ''
  const text = String(id)
  const base = text.split(/[\\/]/).filter(Boolean).pop() || text
  return base.replace(/-GGUF$/i, '')
}

function label(state) {
  if (!state || state.ok === false) return 'Strata ?'
  if (!state.server_up) return 'Strata off'
  if (state.loaded && state.loaded.length) return `Strata ${shortModel(state.loaded[0])}`
  return 'Strata idle'
}

function StrataChip({ ctx }) {
  const [pollMs, setPollMs] = useState(POLL_MS)
  const status = useQuery({
    queryKey: [ID, 'status'],
    queryFn: () => ctx.rest('/status'),
    refetchInterval: pollMs
  })
  const [busyUnload, setBusy] = useState(false)
  const [busyLoad, setBusyLoad] = useState(false)
  const [notice, setNotice] = useState('')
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

  // A refusal is only meaningful for the state it was raised in.
  useEffect(() => {
    setNotice('')
  }, [status.data && status.data.model, status.data && status.data.app_pid])

  const state = status.data || { ok: false }
  const up = Boolean(state.server_up)
  const loaded = state.loaded || []
  const model = loaded[0] || ''
  const resident = loaded.length > 0
  const busy = Boolean(busyUnload)
  const serverBusy = state.busy || {}
  const loadInFlight = Boolean(serverBusy.loading) || busyLoad
  const phase = serverBusy.phase || ''
  const wantModel = state.default_model || state.model || ''
  const onSwitch = state.unload_on_switch !== false

  const unload = () => {
    setBusy(true)
    setNotice('')
    ctx
      // Draining a request queue plus freeing a large expert pack is not a 30 s action,
      // and the bridge's default budget would report failure while it is still running.
      .rest('/unload', {
        method: 'POST',
        body: model ? { model } : {},
        timeoutMs: 210000
      })
      .then((result) => {
        if (!aliveRef.current) return
        if (result && result.ok === false) {
          setBusy(false)
          setNotice(result.error || 'unload failed')
          status.refetch()
          return
        }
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

  // The route accepts the work and returns; progress comes from /status (busy.phase),
  // which this chip already polls at 1 s while that is true.
  const load = (modelId) => {
    const target = String(modelId || wantModel || '').trim()
    setBusyLoad(true)
    setNotice('')
    ctx
      .rest('/load', { method: 'POST', body: { model: target }, timeoutMs: 30000 })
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

  // No separate Load/Unload control: each model row carries its own action (Load, or Unload
  // for the model that is loaded). Only the progress line is global -- one load or unload
  // runs at a time.
  const progressNote = loadInFlight
    ? (phase === 'loading' || phase === 'waiting-resident'
      ? `Loading ${shortModel(serverBusy.target || wantModel)}…`
      : phase === 'waiting'
        ? 'Waiting for Strata…'
        : 'Starting Strata…')
    : null

  return jsx(DropdownMenu, {
    children: [
      jsx(DropdownMenuTrigger, {
        asChild: true,
        children: jsx('button', {
          type: 'button',
          // Native tooltip: the chip label is capped at 22ch, so show the full loaded id.
          title: state.loaded && state.loaded.length ? state.loaded[0] : label(state),
          className: cn(
            'hermes-strata-chip inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem]',
            'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground',
            up && resident && 'hermes-strata-chip-hot',
            !up && 'hermes-strata-chip-off'
          ),
          children: [
            jsx(Codicon, {
              name: busy || loadInFlight ? 'sync' : up ? 'server-process' : 'server',
              spinning: Boolean(busy || loadInFlight),
              className: 'hermes-strata-chip-icon'
            }),
            jsx('span', { className: 'hermes-strata-chip-label', children: label(state) })
          ]
        })
      }),
      jsx(DropdownMenuContent, {
        align: 'end',
        className: 'w-64',
        children: [
          jsx('div', { className: MENU_LABEL, children: 'Models' }),
          // Every model Strata has installed, not only the one Hermes's provider row was
          // synced to. Each row is a Load button; the loaded model's row is the Unload one.
          ...(state.models || []).map((entry) => {
            const rowResident = Boolean(entry.resident)
            const rowDisabled = loadInFlight || busy || (rowResident && !state.can_unload)
            const rowBusy = rowResident ? busy : loadInFlight
            return jsx(DropdownMenuItem, {
              key: `model-${entry.id}`,
              // Tooltip on the whole row: names are truncated to fit the menu width.
              title: entry.id,
              disabled: rowDisabled,
              onSelect: () => {
                if (rowDisabled) return
                if (rowResident) unload()
                else load(entry.id)
              },
              children: [
                jsx(Codicon, {
                  name: rowBusy ? 'sync' : rowResident ? 'debug-stop' : 'play',
                  spinning: Boolean(rowBusy),
                  className: 'mr-2 text-xs'
                }),
                jsx('span', {
                  className: 'font-medium',
                  children: rowResident
                    ? (busy ? 'Freeing VRAM…' : 'Unload')
                    : (loadInFlight ? 'Loading…' : 'Load')
                }),
                jsx('span', {
                  // The pinned row (the model Hermes actually asks for) shows its full id
                  // instead of the short label, so it is unambiguous which model is wired in.
                  title: entry.id,
                  className: 'ml-2 text-muted-foreground'
                    + (entry.default ? '' : ' truncate'),
                  style: entry.default
                    ? { minWidth: 0, whiteSpace: 'normal', wordBreak: 'break-all' }
                    : undefined,
                  children: entry.default ? entry.id : shortModel(entry.id)
                })
              ]
            })
          }),
          !(state.models || []).length
            ? jsx('div', { className: NOTE, children: 'No models found.' })
            : null,
          jsx(DropdownMenuSeparator, {}),
          jsx(DropdownMenuItem, {
            onSelect: () => save(!onSwitch),
            children: [
              jsx(Codicon, { name: onSwitch ? 'check' : 'blank', className: 'mr-2 text-xs' }),
              'Unload when a turn uses another provider'
            ]
          }),
          progressNote ? jsx('div', { className: NOTE, children: progressNote }) : null,
          notice ? jsx('div', { className: NOTE, children: notice }) : null,
          !notice && serverBusy.phase === 'error' && serverBusy.error
            ? jsx('div', { className: NOTE, children: serverBusy.error })
            : null,
          !notice && serverBusy.warning
            ? jsx('div', { className: NOTE, children: serverBusy.warning })
            : null
        ]
      })
    ]
  })
}

const CHIP_CSS = `
.hermes-strata-chip { white-space: nowrap; }
.hermes-strata-chip-icon { font-size: 12px; opacity: .7; }
.hermes-strata-chip-hot .hermes-strata-chip-icon { opacity: 1; }
.hermes-strata-chip-off .hermes-strata-chip-label { opacity: .6; }
.hermes-strata-chip-label {
  white-space: nowrap;
  max-width: 22ch;
  overflow: hidden;
  text-overflow: ellipsis;
}
`

export default {
  id: ID,
  name: 'Strata',
  defaultEnabled: true,
  register(ctx) {
    const style = document.createElement('style')
    style.textContent = CHIP_CSS
    document.head.append(style)
    ctx.onDispose(() => style.remove())

    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 33,
      render: () => jsx(StrataChip, { ctx })
    })
  }
}
