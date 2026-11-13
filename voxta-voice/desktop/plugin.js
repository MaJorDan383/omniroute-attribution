/**
 * Voxta Voice — desktop half.
 *
 * One status-bar chip reporting which Voxta speech engine is resident, plus the
 * optional idle-unload timers, editable from the chip's menu.
 *
 * Data: GET /api/plugins/voxta-voice/status — a JSON file the agent half writes
 * on every lease change (the chip renders in the dashboard process, the leases
 * run in the agent process, so the file is the handoff).
 *
 * Plain ESM, loaded uncompiled — UI is jsx() calls, not JSX syntax.
 *
 * SDK contract, verified against apps/desktop/src/sdk/index.ts:
 *   - `jsx` is NOT an SDK export; it comes from 'react/jsx-runtime'.
 *   - Only five DropdownMenu parts ship (Menu/Content/Item/Separator/Trigger).
 *     There is no `DropdownMenuLabel` — a styled div is the section label.
 *   - `useAtomValue` does not exist; the atom subscription is `useValue`.
 *     `useQuery` is the sanctioned polling layer.
 *   - `ctx.rest(path, opts)` is the only door to this plugin's backend
 *     namespace; `ctx.api` and `host.fetchJson` are not on the context.
 *   - `PluginRestOptions` is `{ method, body, upload, timeoutMs }`.
 */

import {
  Button,
  cn,
  Codicon,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  useQuery
} from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'

const ID = 'voxta-voice'
const POLL_MS = 4000
const MENU_LABEL =
  'px-2 py-1 text-[0.6875rem] font-semibold uppercase tracking-wide text-muted-foreground'

function label(state) {
  if (!state || !state.ok) {
    // A stale/dead agent half used to render as "Voxta idle", indistinguishable
    // from a healthy quiet engine. Say which it is instead.
    return state && state.reason ? 'Voxta offline' : 'Voxta'
  }
  // `loading` is a real engine load in progress (Voxta takes minutes cold), so
  // it must be visible — reporting "warm" during it is what made Read aloud
  // look ready while the engine was still starting.
  const loading = []
  if (state.tts === 'loading' || state.tts_loading) loading.push('TTS')
  if (state.stt === 'loading' || state.stt_loading) loading.push('STT')
  if (loading.length) return `Voxta ${loading.join('+')} loading…`
  const hot = []
  if (state.tts === 'warm') hot.push('TTS')
  if (state.stt === 'warm') hot.push('STT')
  if (hot.length === 0) return 'Voxta idle'
  return `Voxta ${hot.join('+')}`
}

function VoxtaChip({ ctx }) {
  const status = useQuery({
    queryKey: [ID, 'status'],
    queryFn: () => ctx.rest('/status'),
    refetchInterval: POLL_MS
  })
  const state = status.data || { ok: false }
  const busy = state.ok && (state.tts === 'loading' || state.stt === 'loading'
    || state.tts_loading || state.stt_loading)
  const hot = state.ok && (state.tts === 'warm' || state.stt === 'warm')
  const offline = !state.ok && Boolean(state.reason)

  const save = (patch) => {
    ctx
      .rest('/settings', { method: 'POST', body: patch })
      .then(() => status.refetch())
      .catch(() => {})
  }

  return jsx(DropdownMenu, {
    children: [
      jsx(DropdownMenuTrigger, {
        asChild: true,
        children: jsx(Button, {
          variant: 'ghost',
          size: 'sm',
          className: cn('hermes-voxta-chip', hot && 'hermes-voxta-chip-hot',
            busy && 'hermes-voxta-chip-busy', offline && 'hermes-voxta-chip-offline'),
          title: offline ? `Voxta agent half: ${state.reason}` : undefined,
          children: [
            jsx(Codicon, {
              name: busy ? 'Sync~spin' : hot ? 'Mic' : 'MicOff',
              className: 'hermes-voxta-chip-icon'
            }),
            jsx('span', { className: 'hermes-voxta-chip-label', children: label(state) })
          ]
        })
      }),
      jsx(DropdownMenuContent, {
        align: 'end',
        className: 'w-64',
        children: [
          jsx('div', { className: MENU_LABEL, children: 'Voxta speech engines' }),
          offline
            ? jsx('div', {
              className: 'px-2 pb-1 text-xs text-muted-foreground',
              children: `No agent reporting: ${state.reason}`
            })
            : jsx('div', {
              className: 'px-2 pb-1 text-xs text-muted-foreground space-y-1',
              children: [
                jsx('div', {
                  children: `TTS: ${state.ok ? state.tts : '—'}${
                    state.tts_leases ? ` (${state.tts_leases} lease)` : ''
                  }`
                }),
                jsx('div', {
                  children: `STT: ${state.ok ? state.stt : '—'}${
                    state.stt_leases ? ` (${state.stt_leases} lease)` : ''
                  }`
                })
              ]
            }),
          jsx(DropdownMenuSeparator, {}),
          jsx('div', { className: MENU_LABEL, children: 'Idle unload' }),
          jsx(DropdownMenuItem, {
            onSelect: () => save({ tts_unload_after_seconds: 900 }),
            children: 'TTS: 15 min after last use'
          }),
          jsx(DropdownMenuItem, {
            onSelect: () => save({ tts_unload_after_seconds: 60 }),
            children: 'TTS: 1 min after last use'
          }),
          jsx(DropdownMenuSeparator, {}),
          jsx(DropdownMenuItem, {
            onSelect: () => save({ stt_always_loaded: true }),
            children: 'STT: keep resident (default)'
          }),
          jsx(DropdownMenuItem, {
            onSelect: () => save({ stt_always_loaded: false }),
            children: 'STT: follow leases'
          }),
          state.ok && !state.can_unload
            ? jsx(DropdownMenuItem, { disabled: true, children: 'Unload needs an admin-scoped key' })
            : null
        ]
      })
    ]
  })
}

const CHIP_CSS = `
.hermes-voxta-chip { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; }
.hermes-voxta-chip-icon { font-size: 12px; opacity: .7; }
.hermes-voxta-chip-hot .hermes-voxta-chip-icon { opacity: 1; }
.hermes-voxta-chip-busy .hermes-voxta-chip-icon { opacity: 1; animation: hermes-voxta-spin 1.2s linear infinite; }
.hermes-voxta-chip-offline .hermes-voxta-chip-label { opacity: .6; }
@keyframes hermes-voxta-spin { to { transform: rotate(360deg); } }
.hermes-voxta-chip-label { white-space: nowrap; }
`

export default {
  id: ID,
  name: 'Voxta Voice',
  defaultEnabled: true,
  register(ctx) {
    const style = document.createElement('style')
    style.textContent = CHIP_CSS
    document.head.append(style)
    ctx.onDispose(() => style.remove())

    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 30,
      render: () => jsx(VoxtaChip, { ctx })
    })
  }
}
