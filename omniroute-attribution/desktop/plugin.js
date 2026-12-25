/**
 * OmniRoute Attribution — composer live-route readout (desktop half).
 *
 * Shows the upstream provider/model OmniRoute actually routed the current combo to,
 * immediately before the composer-model-row cluster, so its right end (the ◆)
 * aligns with the beginning of the model row, in a smaller mono readout:
 *
 *     nvidia/moonshotai/kimi-k3.1-pro ◆
 *
 * No plugin slot lands inside the input grid cell next to `composer-model-row`, so
 * the SDK contribution mounts a small hidden owner node and the effect manages the
 * visible readout as a DOM sibling. The owner lives in `composer.leading`, which is
 * part of the same composer subtree; the route data still comes from this plugin's
 * backend namespace via `ctx.rest`.
 *
 * The readout only appears in sessions whose main model is an OmniRoute combo
 * (host.state.model starting with "auto/" — the same gate the backend capture uses).
 */

import { COMPOSER_AREAS, host, useQuery, useValue } from '@hermes/plugin-sdk'
import { useEffect } from 'react'
import { jsx } from 'react/jsx-runtime'

const ID = 'omniroute-attribution'
const POLL_MS = 1500
const READOUT_CLASS = 'omniroute-live-route'
const OWNER_CLASS = 'omniroute-live-route-owner'
const READOUT_STYLE =
  'display:inline-flex;align-items:center;gap:0.25rem;pointer-events:none;' +
  'user-select:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;' +
  'max-width:16rem;font-size:0.6875rem;line-height:1;' +
  'font-family:var(--font-mono, ui-monospace, monospace);' +
  'color:var(--ui-text-quaternary, var(--ui-text-secondary, currentColor));opacity:0.92'

function modelIdOf(value) {
  if (typeof value === 'string') return value
  if (value && typeof value === 'object') {
    return String(value.model || value.default || value.id || '')
  }
  return ''
}

function findModelRow() {
  // Portal composer variant (this build): the model pill + effort chip live in
  // `portal-composer-model-slot`. Fallback: the classic `composer-model-row`.
  return (
    document.querySelector('[data-slot="portal-composer-model-slot"]') ||
    document.querySelector('[data-slot="composer-model-row"]')
  )
}

function OmniRouteLive({ ctx }) {
  const currentModel = useValue(host.state.model)
  const activeSessionId = useValue(host.state.activeSessionId)
  const focusedSessionId = useValue(host.state.focusedSessionId)
  const focusedStoredSessionId = useValue(host.state.focusedStoredSessionId)

  const modelId = modelIdOf(currentModel)
  const isCombo = modelId.startsWith('auto/')

  const sids = [activeSessionId, focusedSessionId, focusedStoredSessionId]
    .filter((s) => typeof s === 'string' && s.trim())
  const sessionKey = sids.join('|')

  const query = useQuery({
    queryKey: [ID, 'active-route', sessionKey],
    queryFn: () =>
      ctx.rest('/active-route?session=' + encodeURIComponent(sids.join(','))),
    refetchInterval: POLL_MS,
    staleTime: 1000,
    retry: false,
  })

  const route = query.data && query.data.route
  const text = route && route.label ? String(route.label).replace(/^◆\s*/, '').trim() : ''
  const display = isCombo && text ? text + ' ◆' : ''

  useEffect(() => {
    let owner = null
    // TEMPORARY diagnostic (remove once the readout is confirmed visible):
    // one log line per state change reaches desktop.log as a renderer error.
    let lastSig = ''
    const probeState = (rowFound) => {
      const sig = JSON.stringify({
        model: modelId,
        combo: isCombo,
        route: text || null,
        row: rowFound,
        display: display || null,
      })
      if (sig !== lastSig) {
        lastSig = sig
        console.error('[omni-probe]', sig)
      }
    }
    const sync = () => {
      // If the SDK owner was unmounted, remove any visible orphan and stop.
      owner = document.querySelector('.' + OWNER_CLASS)
      if (!owner) {
        document.querySelector('.' + READOUT_CLASS)?.remove()
        return
      }
      const modelRow = findModelRow()
      if (!display || !modelRow || !modelRow.parentNode) {
        probeState(Boolean(modelRow))
        document.querySelector('.' + READOUT_CLASS)?.remove()
        return
      }

      let el = document.querySelector('.' + READOUT_CLASS)
      if (!el) {
        el = document.createElement('span')
        el.className = READOUT_CLASS
        el.style.cssText = READOUT_STYLE
      }
      if (el.parentNode !== modelRow.parentNode || el.nextSibling !== modelRow) {
        modelRow.parentNode.insertBefore(el, modelRow)
      }
      if (el.textContent !== display) el.textContent = display
    }

    sync()
    // Model row can be replaced by React during render. Observe only while this
    // owner is mounted, and re-sync only when a row/readout node is added or removed.
    const observer = new MutationObserver((mutations) => {
      if (mutations.some((m) => m.addedNodes.length || m.removedNodes.length)) sync()
    })
    const body = document.body
    if (body) observer.observe(body, { childList: true, subtree: true })

    return () => {
      observer.disconnect()
      // Do not remove the span on each data refresh: effects re-run whenever the
      // route label changes. Only remove it when the SDK owner itself disappears.
      if (!document.querySelector('.' + OWNER_CLASS)) {
        document.querySelector('.' + READOUT_CLASS)?.remove()
      }
    }
  }, [display])

  // A real DOM node is required to own this component/effect in the SDK slot.
  return jsx('span', {
    className: OWNER_CLASS,
    'aria-hidden': 'true',
    style: { display: 'none' },
  })
}

export default {
  id: ID,
  name: 'OmniRoute Live Route',
  register(ctx) {
    ctx.register({
      id: 'composer-live-route',
      area: COMPOSER_AREAS.leading,
      order: 20,
      render: () => jsx(OmniRouteLive, { ctx }),
    })
  },
}
