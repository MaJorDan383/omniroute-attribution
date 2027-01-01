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
 * The readout appears only for a recent route that the backend matched to one of the
 * focused session's ids, and only when either the selection IS that combo, or the
 * turn reached the combo through Hermes' runtime fallback (route newer than the last
 * model change). This fails closed across model/session switches instead of reusing
 * a global or stale route.
 */

import { COMPOSER_AREAS, host, useQuery, useValue } from '@hermes/plugin-sdk'
import { useEffect, useRef } from 'react'
import { jsx } from 'react/jsx-runtime'

const ID = 'omniroute-attribution'
const POLL_MS = 10000
const READOUT_CLASS = 'omniroute-live-route'
const OWNER_CLASS = 'omniroute-live-route-owner'
// A session-exact route older than this is stale (the session was switched away, or the
// route belongs to an older conversation); the readout hides instead of showing a dead
// model. Generous: a slow turn can run minutes without a new model decision.
const ROUTE_MAX_AGE_MS = 10 * 60 * 1000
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

  const focusedSids = [focusedSessionId, focusedStoredSessionId]
    .filter((s) => typeof s === 'string' && s.trim())
  // Prefer the focused chat's ids. Use activeSessionId only when focus metadata is
  // not available; it can otherwise point at a different open session.
  const sids = focusedSids.length
    ? focusedSids
    : [activeSessionId].filter((s) => typeof s === 'string' && s.trim())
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
  // The combo id list comes from the backend's shared catalog (the same list the
  // provider menu is built from) — never guessed from the picker label. Membership
  // decides the "was" marking, not a prefix check on the model id.
  const comboSet = query.data && Array.isArray(query.data.combos)
    ? new Set(query.data.combos)
    : null
  // Hermes can surface the picker id with a provider prefix (`om-combos/auto/coding`),
  // so combo detection checks the full id AND its trailing `vendor/model` tail against
  // the authoritative list. `Hand Picked` is a combo by definition even when the
  // catalog snapshot does not list it as an id.
  const tail2 = (s) => { const p = String(s || '').split('/'); return p.slice(-2).join('/') }
  // Strip a provider-qualifier prefix (`om-combos/auto` -> `auto`) so 2-segment
  // prefixed ids and bare `hand-picked` still match the combo list. An UNKNOWN main
  // (empty id) must never read as a fallback destination — that showed a false /was:.
  const mainBase = modelId.replace(/^(om-combos|om)\//i, '')
  const isMainCombo =
    (comboSet
      ? comboSet.has(mainBase) || comboSet.has(tail2(mainBase)) || comboSet.has(tail2(modelId))
      : mainBase.split('/', 1)[0] === 'auto') ||
    /^(Hand[\s_-]?Picked|hand-picked)$/i.test(mainBase) ||
    /^Hand Picked$/i.test(modelId)
  // A route is displayable only while the backend matched it to one of this composer's
  // session ids (never the global-latest guess) and it is fresh — a stale readout after
  // a session/model switch must not leak in.
  const routeAge = route && route.ts ? Date.now() - Number(route.ts) * 1000 : Infinity
  // Show the readout in two cases:
  //  1. the selected model IS the combo that produced the route (direct combo turn), or
  //  2. Hermes' router switched the session to a combo at runtime (fallback destination)
  //     while the configured model stayed non-combo — but only for a route recorded
  //     AFTER the last selection change, so a pre-switch route can't leak in.
  // Prefix-tolerant match: the picker id may carry a provider segment the requested
  // combo id does not (`om-combos/auto/coding` vs `auto/coding`), and vice versa.
  // "/was:" marks ONE case only: the picker's main model is NOT a combo and the router
  // switched that non-combo session to a combo. A model change UNDER a combo — mid-stream
  // failover, per-request rerouting, a different combo taking over the session — is normal
  // combo behavior: the readout shows the new upstream plainly, never "was", never warm.
  // Membership decides; time since the last model change is NOT a /was: signal.
  const isFallbackDestination = Boolean(route && route.requested && modelId && !isMainCombo)
  // Routes are recorded for combo requests only, so a fresh session-matched route plus a
  // combo main means "this session's combo routed somewhere" — show it (plain). A non-
  // combo main reaching here means the router fell back to a combo — show it with /was:.
  const routeMatchesSelection = Boolean(
    route &&
    route.session_match &&
    route.session_id &&
    sids.includes(route.session_id) &&
    route.requested &&
    routeAge < ROUTE_MAX_AGE_MS &&
    (isMainCombo || isFallbackDestination),
  )
  // "/was:" is the user-facing marker for "your main model was X, the router used Y".
  // That only applies when the main model is non-combo and the router fell back to a
  // combo (isFallbackDestination). Inside a direct combo turn the main model already
  // names the combo, so a mid-stream upstream switch must NOT append "/was:".
  const fallbackLabel = isFallbackDestination
    ? ' /was:'
    : ''
  const text = (route && route.label ? String(route.label).replace(/^◆\s*/, '').trim() : '') + fallbackLabel
  const display = routeMatchesSelection && text ? text + ' ◆' : ''

  useEffect(() => {
    const owningRow = (root) =>
      root.querySelector(`.${READOUT_CLASS}[data-omni-owner="${ownerId}"]`)

    // Re-sync when the model row or our readout is touched inside the composer.
    // The row can be replaced by a React render, so the observer re-attaches to
    // whatever parent holds the row now (cheap query per sync, not per mutation).
    let observer = null
    let observedParent = null
    const sync = () => {
      // Leftovers from an older build carry no instance stamp.
      document
        .querySelectorAll(`.${READOUT_CLASS}:not([data-omni-owner])`)
        .forEach((node) => node.remove())

      const owner = ownerRef.current
      // If the SDK owner was unmounted, remove this instance's readout and stop.
      if (!owner || !owner.isConnected) {
        owningRow(document)?.remove()
        if (observer) { observer.disconnect(); observer = null }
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
      // One readout per model row: two composer copies (visible + hidden HUD) can
      // target the same row, and each instance's sync would otherwise insert its own
      // span, duplicating the description text. If this row already shows a readout
      // (ours or another instance's — the route text is identical for both), reuse
      // it and never add a second.
      const existing = modelRow.previousElementSibling
      if (existing && existing.classList.contains(READOUT_CLASS) && existing !== el) {
        el?.remove()   // drop our orphan if it was attached elsewhere
        return
      }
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
      // Warm color only for the fallback-destination case (non-combo main -> combo
      // router switch). Mid-stream upstream switches inside a combo keep the normal
      // label; the main field still shows the combo.
      const color = isFallbackDestination
        ? 'var(--ui-warning, #d97706)'
        : 'var(--ui-text-quaternary, var(--ui-text-secondary, currentColor))'
      if (el.style.color !== color) el.style.color = color

      // Attach (or move) the observer to the row's parent — the only place where a
      // relevant mutation (row replacement, readout insert/remove) can happen.
      const parent = modelRow.parentNode
      if (observer && observedParent === parent) return
      observedParent = parent
      if (observer) observer.disconnect()
      observer = new MutationObserver((mutations) => {
        if (mutations.some((m) => m.addedNodes.length || m.removedNodes.length)) sync()
      })
      observer.observe(parent, { childList: true })
    }

    sync()

    return () => {
      // Always disconnect: the observer observes the row's parent, and without
      // disconnecting on re-run/clean-up a new observer is created each time while
      // the old one keeps firing its stale closure.
      if (observer) { observer.disconnect(); observer = null }
      // Remove this instance's readout on clean-up/re-run so a stale span can never
      // survive into the next render pass.
      const scope = ownerRef.current?.closest('[data-slot="composer-root"]') || document
      owningRow(scope)?.remove()
    }
  }, [display, isFallbackDestination, ownerId])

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
