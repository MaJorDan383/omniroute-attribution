/**
 * BTC Lab — desktop status-bar chip.
 *
 * One chip reporting the live rule, the loop state and which model runs the
 * research, plus a menu that changes them. The chip renders in the dashboard
 * process; the loop lives in the agent process, so every mutation goes through
 * this plugin's backend (`ctx.rest`) and the backend calls the same code the CLI
 * uses — the chip can never put the system in a state the loop does not know.
 *
 * SDK contract (verified against the installed SDK, same as the ZONOS3 chip):
 *   - `jsx` comes from 'react/jsx-runtime', not the SDK.
 *   - Only five DropdownMenu parts ship (Menu/Content/Item/Separator/Trigger).
 *   - Polling is `useQuery`; `ctx.rest(path, {method, body})` is the only door.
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
import { useState } from 'react'
import { jsx } from 'react/jsx-runtime'

const ID = 'btc-research-lab'
const POLL_MS = 5000
const MENU_LABEL =
  'px-2 py-1 text-[0.6875rem] font-semibold uppercase tracking-wide text-muted-foreground'
const NOTE = 'px-2 pb-1 text-xs text-muted-foreground'
// The owner's account (2026-12-09): 50-80% of equity as margin at 5x-10x. The old ladder
// was RISKS = [1, 2, 3] percent RISKED per trade, a lever the research no longer uses -
// it has no notion of margin or leverage, so it could not express "80% of the account".
// Both bands and the mode switch are offered; settings.update clamps to the same bounds,
// so a stale menu can never store something the engine refuses.
const MARGINS = [50, 65, 80]
const LEVERAGES = [5, 10]

function shortRule(live) {
  if (!live || !live.rule) return 'no rule'
  const name = String(live.rule).split(',')[0]
  return `${name} · ${live.interval}m`
}

/** Two decimals, or a dash — never "undefined" in a menu line. */
function fmt(v) {
  return typeof v === 'number' && isFinite(v) ? v.toFixed(2) : '—'
}

/** 2520 minutes is "42h", not "2520 min": the chip has no room for the latter. */
function fmtHold(mins) {
  if (typeof mins !== 'number' || !isFinite(mins)) return '—'
  return mins >= 180 ? `${(mins / 60).toFixed(1)}h` : `${Math.round(mins)}min`
}

/** Chip label: what the system is doing, in four words or fewer. */
function label(st) {
  if (!st || !st.ok) return 'BTC ?'
  if (st.paused) return 'BTC paused'
  if (st.running) {
    const mins = Math.round((st.running.seconds || 0) / 60)
    return mins >= 1 ? `BTC testing ${mins}m` : 'BTC testing'
  }
  if (st.position === 1) return 'BTC long'
  if (st.position === -1) return 'BTC short'
  // the headline number is distinct tests, not rows: repeats are excluded
  const passed = st.passed_scalp || 0
  return passed ? `BTC ${passed} passed` : `BTC ${st.tested || 0} tested`
}

function icon(st) {
  if (!st || !st.ok) return 'warning'
  if (st.paused) return 'debug-pause'
  if (st.running) return 'sync'
  if (st.position === 1) return 'arrow-up'
  if (st.position === -1) return 'arrow-down'
  return 'graph'
}

function BtcChip({ ctx }) {
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')

  const status = useQuery({
    queryKey: [ID, 'status'],
    queryFn: () => ctx.rest('/status'),
    refetchInterval: POLL_MS
  })
  const models = useQuery({
    queryKey: [ID, 'models'],
    queryFn: () => ctx.rest('/models'),
    refetchInterval: 60000
  })

  const st = status.data || {}
  const live = st.live || {}
  const cfg = st.settings || {}
  const agent = st.agent || {}
  const modelList = (models.data && models.data.models) || []

  async function post(path, body, tag) {
    setBusy(tag)
    setNote('')
    try {
      const res = await ctx.rest(path, { method: 'POST', body })
      if (res && res.ok === false) setNote(res.error || 'refused')
      else if (res && res.messages && res.messages.length) setNote(res.messages[0].slice(0, 120))
      status.refetch && status.refetch()
      models.refetch && models.refetch()
    } catch (err) {
      setNote(String(err).slice(0, 120))
    } finally {
      setBusy('')
    }
  }

  const menuItems = [
    jsx(DropdownMenuItem, {
      key: 'state',
      disabled: true,
      children: [
        jsx(Codicon, { name: icon(st), className: 'mr-2 text-xs' }),
        `${shortRule(live)}${live.stop_atr ? ` · ${live.stop_atr}xATR` : ''}`
      ]
    }),
    jsx('div', {
      key: 'meta',
      className: NOTE,
      children: [
        st.position === 1 ? 'in a long' : st.position === -1 ? 'in a short' : 'flat',
        live.folds ? ` · ${live.folds} periods positive` : '',
        live.confidence ? ` · ${String(live.confidence).toLowerCase()} confidence` : '',
        // Whether the live rule is a scalp at all — the number the lab is graded
        // on. `known: false` (no measurement) is stated, not silently omitted.
        live.scalp && live.scalp.known
          ? (live.scalp.is_scalp
              ? ` · scalp: ${fmt(live.scalp.trades_per_day)}/day, ${fmtHold(live.scalp.median_hold_minutes)}`
              : ` · NOT a scalp: ${fmt(live.scalp.trades_per_day)}/day, ${fmtHold(live.scalp.median_hold_minutes)} hold`)
          : '',
        st.last_bar ? ` · bar ${st.last_bar}` : ''
      ].join('')
    }),
    jsx('div', {
      key: 'discovery',
      className: NOTE,
      children: (() => {
        const src = st.sources || {}
        const bits = [
          `${src.queued_from_sources || 0} ideas found from GitHub / video / TradingView`,
          `${st.tested || 0} distinct tests`,
          st.passed_scalp ? `${st.passed_scalp} passed the scalp bar` : 'none passed the scalp bar yet'
        ]
        const blocked = src.unavailable ? Object.keys(src.unavailable) : []
        if (blocked.length) bits.push(`could not read: ${blocked.join(', ')}`)
        return bits.join(' · ')
      })()
    }),
    jsx(DropdownMenuItem, {
      key: 'discover',
      disabled: Boolean(busy) || Boolean(st.paused),
      onSelect: () => post('/discover', {}, 'discover'),
      children: [
        jsx(Codicon, {
          name: busy === 'discover' ? 'sync' : 'globe',
          spinning: busy === 'discover',
          className: 'mr-2 text-xs'
        }),
        'Search the sources for strategies now'
      ]
    }),
    jsx(DropdownMenuItem, {
      key: 'report',
      disabled: Boolean(busy),
      onSelect: () => post('/report', {}, 'report'),
      children: [
        jsx(Codicon, {
          name: busy === 'report' ? 'sync' : 'graph-line',
          spinning: busy === 'report',
          className: 'mr-2 text-xs'
        }),
        'Open the research report'
      ]
    }),
    jsx(DropdownMenuSeparator, { key: 'sep1' }),
    st.running ? jsx('div', {
      key: 'running',
      className: NOTE,
      children: `running for ${Math.round((st.running.seconds || 0) / 60)}m — the work order is being executed`
    }) : null,
    jsx(DropdownMenuItem, {
      key: 'toggle',
      onSelect: () => post('/loop', { action: st.paused ? 'resume' : 'pause' }, 'toggle'),
      children: [
        jsx(Codicon, { name: st.paused ? 'play' : 'debug-pause', className: 'mr-2 text-xs' }),
        st.paused ? 'Resume research' : 'Pause research'
      ]
    }),
    jsx(DropdownMenuItem, {
      key: 'tick',
      disabled: Boolean(busy) || Boolean(st.paused),
      onSelect: () => post('/loop', { action: 'tick', units: cfg.tick_units || 4 }, 'tick'),
      children: [
        jsx(Codicon, {
          name: busy === 'tick' ? 'sync' : 'beaker',
          spinning: busy === 'tick',
          className: 'mr-2 text-xs'
        }),
        `Run ${cfg.tick_units || 4} experiments now`
      ]
    }),
    jsx(DropdownMenuItem, {
      key: 'wake',
      disabled: Boolean(busy),
      onSelect: () => post('/wake', { reason: 'chip' }, 'wake'),
      children: [
        jsx(Codicon, { name: 'rocket', className: 'mr-2 text-xs' }),
        'Run the agent now'
      ]
    }),
    jsx(DropdownMenuItem, {
      key: 'refit',
      disabled: Boolean(busy),
      onSelect: () => post('/review', {}, 'refit'),
      children: [
        jsx(Codicon, { name: 'refresh', className: 'mr-2 text-xs' }),
        'Re-fit the live rule'
      ]
    }),
    jsx(DropdownMenuSeparator, { key: 'sep2' }),
    jsx('div', { key: 'sizelabel', className: MENU_LABEL, children: 'Account size' }),
    ...MARGINS.map((pct) =>
      jsx(DropdownMenuItem, {
        key: `margin-${pct}`,
        onSelect: () => post('/settings',
          { size_mode: 'margin', margin_pct: pct }, `margin-${pct}`),
        children: [
          jsx(Codicon, {
            name: cfg.size_mode === 'margin' && Number(cfg.margin_pct) === pct
              ? 'check' : 'circle-small',
            className: 'mr-2 text-xs'
          }),
          `${pct}% of equity as margin`
        ]
      })
    ),
    jsx('div', { key: 'levlabel', className: MENU_LABEL, children: 'Leverage' }),
    ...LEVERAGES.map((lev) =>
      jsx(DropdownMenuItem, {
        key: `lev-${lev}`,
        onSelect: () => post('/settings',
          { size_mode: 'margin', max_leverage: lev }, `lev-${lev}`),
        children: [
          jsx(Codicon, {
            name: cfg.size_mode === 'margin' && Number(cfg.max_leverage) === lev
              ? 'check' : 'circle-small',
            className: 'mr-2 text-xs'
          }),
          `${lev}x`
        ]
      })
    ),
    jsx(DropdownMenuItem, {
      key: 'riskmode',
      onSelect: () => post('/settings',
        { size_mode: cfg.size_mode === 'risk' ? 'margin' : 'risk' }, 'riskmode'),
      children: [
        jsx(Codicon, { name: 'symbol-percent', className: 'mr-2 text-xs' }),
        cfg.size_mode === 'risk'
          ? `Risk-based sizing: on (${Number(cfg.risk_pct)}% per trade)`
          : 'Switch to risk-based sizing'
      ]
    }),
    jsx(DropdownMenuItem, {
      key: 'autoship',
      onSelect: () => post('/settings', { autoship: !cfg.autoship }, 'autoship'),
      children: [
        jsx(Codicon, { name: cfg.autoship ? 'check' : 'circle-small', className: 'mr-2 text-xs' }),
        cfg.autoship ? 'Auto-ship new rules: on' : 'Auto-ship new rules: off'
      ]
    }),
    jsx(DropdownMenuItem, {
      key: 'watcher',
      onSelect: () => post('/settings', { watcher_enabled: !cfg.watcher_enabled }, 'watcher'),
      children: [
        jsx(Codicon, {
          name: cfg.watcher_enabled ? 'check' : 'circle-small',
          className: 'mr-2 text-xs'
        }),
        cfg.watcher_enabled ? 'Signal watching: on' : 'Signal watching: off'
      ]
    }),
    jsx(DropdownMenuSeparator, { key: 'sep3' }),
    jsx('div', { key: 'modellabel', className: MENU_LABEL, children: 'Research model' }),
    jsx(DropdownMenuItem, {
      key: 'model-main',
      onSelect: () => post('/model', { model: '' }, 'model-main'),
      children: [
        jsx(Codicon, {
          name: agent.pinned ? 'circle-small' : 'check',
          className: 'mr-2 text-xs'
        }),
        'Follow the main model'
      ]
    }),
    ...modelList.slice(0, 8).map((m) =>
      jsx(DropdownMenuItem, {
        key: `model-${m.provider}-${m.model}`,
        onSelect: () => post('/model', { model: m.model, provider: m.provider }, 'model'),
        children: [
          jsx(Codicon, {
            name: agent.model === m.model ? 'check' : 'circle-small',
            className: 'mr-2 text-xs'
          }),
          `${String(m.model).split('/').pop()}${m.provider ? ` · ${m.provider}` : ''}`
        ]
      })
    ),
    note ? jsx('div', { key: 'note', className: NOTE, children: note.slice(0, 120) }) : null
  ]

  const chipClass = cn(
    'hermes-btc-chip',
    st.paused && 'hermes-btc-chip-muted',
    (st.position === 1 || st.position === -1) && 'hermes-btc-chip-active'
  )

  return jsx(DropdownMenu, {
    children: [
      jsx(DropdownMenuTrigger, {
        className: chipClass,
        children: [
          jsx(Codicon, { name: icon(st), className: 'hermes-btc-chip-icon' }),
          jsx('span', { className: 'hermes-btc-chip-label', children: label(st) })
        ]
      }),
      jsx(DropdownMenuContent, { align: 'end', children: menuItems })
    ]
  })
}

const CHIP_CSS = `
.hermes-btc-chip { display: inline-flex; align-items: center; gap: .35rem; white-space: nowrap; }
.hermes-btc-chip-icon { font-size: 12px; opacity: .7; }
.hermes-btc-chip-active .hermes-btc-chip-icon { opacity: 1; color: #2fb344; }
.hermes-btc-chip-muted .hermes-btc-chip-label { opacity: .6; }
.hermes-btc-chip-label { white-space: nowrap; }
`

export default {
  id: ID,
  name: 'BTC Lab',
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
      render: () => jsx(BtcChip, { ctx })
    })
  }
}
