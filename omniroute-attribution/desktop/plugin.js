/**
 * OmniRoute Attribution — composer live-route readout (desktop half).
 *
 * Shows the upstream provider/model OmniRoute actually routed the current combo to,
 * immediately before the composer-model-row cluster, so its right end (the ◆)
 * aligns with the beginning of the model row, in a smaller mono readout:
 *
 *     nvidia/moonshotai/kimi-k3.1-pro ◆
 *
 * The SDK has no slot that renders inside the input grid cell next to
 * `composer-model-row` (menu and controls are separate grid cells, and the menu
 * column is shrink-to-fit), so the readout is inserted as a DOM sibling directly
 * before the model row. Data still comes from this plugin's own backend namespace
 * via React Query (ctx.rest -> /api/plugins/omniroute-attribution/*).
 *
 * The readout only appears in sessions whose main model is an OmniRoute combo
 * (host.state.model starting with "auto/" — the same gate the backend capture uses).
 * The poll passes the focused session ids so the backend matches that chat's route,
 * falling back to the global latest when no exact session match exists.
 */

import { COMPOSER_AREAS, host, useQuery, useValue } from '@hermes/plugin-sdk'
import { useEffect } from 'react'
import { jsx } from 'react/jsx-runtime'

const ID = 'omniroute-attribution'
const POLL_MS = 1500
const READOUT_CLASS = 'omniroute-live-route'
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
  // Backend label leads with "◆ provider/model"; show the text first, diamond after.
  const text = route && route.label ? String(route.label).replace(/^◆\s*/, '').trim() : ''
  const display = isCombo && text ? text + ' ◆' : ''

  useEffect(() => {
    const sync = () => {
      let el = document.querySelector('.' + READOUT_CLASS)
      if (!display) {
        if (el) el.remove()
        return
      }
      const modelRow = document.querySelector('[data-slot="composer-model-row"]')
      if (!modelRow || !modelRow.parentNode) return
      if (!el) {
        el = document.createElement('span')
        el.className = READOUT_CLASS
        el.style.cssText = READOUT_STYLE
        modelRow.parentNode.insertBefore(el, modelRow)
      } else if (el.nextSibling !== modelRow) {
        // Model row re-rendered; move the readout back directly before it.
        modelRow.parentNode.insertBefore(el, modelRow)
      }
      if (el.textContent !== display) el.textContent = display
    }
    sync()
    // Re-attach only when the model row or our own span changes; observing every
    // DOM mutation in the app would re-sync on each streamed token.
    const observer = new MutationObserver((mutations) => {
      for (const m of mutations) {
        const touched = [...(m.addedNodes || []), ...(m.removedNodes || [])]
        if (
          touched.some(
            (n) =>
              n &&
              (n.dataset?.slot === 'composer-model-row' ||
                n.classList?.contains(READOUT_CLASS)),
          )
        ) {
          sync()
          break
        }
      }
    })
    if (typeof document !== 'undefined' && document.body) {
      observer.observe(document.body, { childList: true, subtree: true })
    }
    return () => {
      observer.disconnect()
      // Never leave a stale readout behind when the plugin unmounts.
      document.querySelector('.' + READOUT_CLASS)?.remove()
    }
  }, [display])

  // Placement is DOM-driven; the contribution only mounts the data/effect logic.
  return null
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
