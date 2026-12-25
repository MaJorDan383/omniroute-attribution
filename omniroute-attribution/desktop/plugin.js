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
 * The app renders MORE THAN ONE composer copy at once (the HUD / secondary instance
 * stays mounted but hidden), so both halves of this lookup are scoped to the composer
 * root this component's owner node lives in, and the anchor row must be laid out.
 * A bare document-wide `querySelector` finds the hidden copy's row first and puts the
 * readout in a subtree nobody can see.
 *
 * The readout only appears in sessions whose main model is an OmniRoute combo
 * (host.state.model starting with "auto/" — the same gate the backend capture uses).
 */

import { COMPOSER_AREAS, host, useQuery, useValue } from '@hermes/plugin-sdk'
import { useEffect, useRef } from 'react'
import { jsx } from 'react/jsx-runtime'

const ID = 'omniroute-attribution'
const POLL_MS = 1500
const READOUT_CLASS = 'omniroute-live-route'
const OWNER_CLASS = 'omniroute-live-route-owner'
// Both composer copies render a model row under one of these slots.
const MODEL_ROW_SELECTOR =
  '[data-slot="portal-composer-model-slot"], [data-slot="composer-model-row"]'
const READOUT_STYLE =
  'display:inline-flex;align-items:center;gap:0.25rem;pointer-events:none;' +
  'user-select:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;' +
  'max-width:16rem;font-size:0.6875rem;line-height:1;' +
  'font-family:var(--font-mono, ui-monospace, monospace);' +
  'color:var(--ui-text-quaternary, var(--ui-text-secondary, currentColor));opacity:0.92'

// One stamp per mounted component instance, so two composer copies never fight over
// the same readout node.
let instanceSeq = 0

function modelIdOf(value) {
  if (typeof value === 'string') return value
  if (value && typeof value === 'object') {
    return String(value.model || value.default || value.id || '')
  }
  return ''
}

function isLaidOut(el) {
  if (!el || !el.isConnected) return false
  const rect = el.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return false
  const style = getComputedStyle(el)
  return style.visibility !== 'hidden' && style.display !== 'none'
}

function findModelRow(scope) {
  // Portal composer variant (this build): the model pill + effort chip live in
  // `portal-composer-model-slot`. Fallback: the classic `composer-model-row`.
  const root = scope || document
  const rows = Array.from(root.querySelectorAll(MODEL_ROW_SELECTOR))
  return rows.find(isLaidOut) || rows[0] || null
}

function OmniRouteLive({ ctx }) {
  const currentModel = useValue(host.state.model)
  const activeSessionId = useValue(host.state.activeSessionId)
  const focusedSessionId = useValue(host.state.focusedSessionId)
  const focusedStoredSessionId = useValue(host.state.focusedStoredSessionId)

  const ownerRef = useRef(null)
  const ownerIdRef = useRef('')
  if (!ownerIdRef.current) {
    instanceSeq += 1
    ownerIdRef.current = `${ID}-${instanceSeq}`
  }
  const ownerId = ownerIdRef.current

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
  const isFallback = Boolean(route && route.fallback)

  useEffect(() => {
    const owningRow = (root) =>
      root.querySelector(`.${READOUT_CLASS}[data-omni-owner="${ownerId}"]`)

    const sync = () => {
      // Leftovers from an older build carry no instance stamp.
      document
        .querySelectorAll(`.${READOUT_CLASS}:not([data-omni-owner])`)
        .forEach((node) => node.remove())

      const owner = ownerRef.current
      // If the SDK owner was unmounted, remove this instance's readout and stop.
      if (!owner || !owner.isConnected) {
        owningRow(document)?.remove()
        return
      }
      // Stay inside the composer this contribution was mounted into.
      const scope = owner.closest('[data-slot="composer-root"]') || document
      const mine = owningRow(scope)
      const modelRow = findModelRow(scope)
      if (!display || !modelRow || !modelRow.parentNode) {
        mine?.remove()
        return
      }

      let el = mine
      if (!el) {
        el = document.createElement('span')
        el.className = READOUT_CLASS
        el.setAttribute('data-omni-owner', ownerId)
        el.style.cssText = READOUT_STYLE
      }
      if (el.parentNode !== modelRow.parentNode || el.nextSibling !== modelRow) {
        modelRow.parentNode.insertBefore(el, modelRow)
      }
      if (el.textContent !== display) el.textContent = display
      // A fallback (model failed, OmniRoute switched) renders warm so it stands out.
      const color = isFallback
        ? 'var(--ui-warning, #d97706)'
        : 'var(--ui-text-quaternary, var(--ui-text-secondary, currentColor))'
      if (el.style.color !== color) el.style.color = color
    }

    sync()
    // Model row can be replaced by React during render. Observe only while there is
    // something to place; with no display the effect is a no-op and never observes.
    let observer = null
    if (display) {
      observer = new MutationObserver((mutations) => {
        if (mutations.some((m) => m.addedNodes.length || m.removedNodes.length)) sync()
      })
      observer.observe(document.body, { childList: true, subtree: true })
    }

    return () => {
      if (observer) observer.disconnect()
      // Do not remove the span on each data refresh: effects re-run whenever the
      // route label changes. Only remove it when the SDK owner itself disappears.
      const owner = ownerRef.current
      if (!display && (!owner || !owner.isConnected)) {
        owningRow(document)?.remove()
      }
    }
  }, [display, isFallback, ownerId])

  // A real DOM node is required to own this component/effect in the SDK slot.
  return jsx('span', {
    ref: ownerRef,
    className: OWNER_CLASS,
    'data-omni-owner': ownerId,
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
