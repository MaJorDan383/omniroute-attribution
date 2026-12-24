/**
 * OmniRoute Attribution — composer live-route readout (desktop half).
 *
 * Shows the upstream provider/model OmniRoute actually routed the current combo to,
 * as the last item in the composer's left menu cluster, so its right end (the ◆)
 * aligns with the beginning of the composer-model-row cluster, in a smaller mono
 * readout:
 *
 *     nvidia/moonshotai/kimi-k3.1-pro ◆
 *
 * Built entirely on the @hermes/plugin-sdk contribution model: registers into the
 * composer's actions slot (COMPOSER_AREAS.actions), polls this plugin's own backend
 * namespace with React Query (ctx.rest -> /api/plugins/omniroute-attribution/*), and
 * renders with jsx() + theme variables. No hand-rolled DOM injection.
 *
 * The readout only appears in sessions whose main model is an OmniRoute combo
 * (host.state.model starting with "auto/" — the same gate the backend capture uses).
 * The poll passes the focused session ids so the backend matches that chat's route,
 * falling back to the global latest when no exact session match exists.
 */

import { COMPOSER_AREAS, host, useQuery, useValue } from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'

const ID = 'omniroute-attribution'
const POLL_MS = 1500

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
  if (!isCombo || !text) return null

  return jsx('span', {
    className: 'omniroute-live-route',
    title: route.provider
      ? `OmniRoute upstream: ${route.provider}${route.model ? ' / ' + route.model : ''}`
      : 'OmniRoute combo route',
    style: {
      display: 'inline-flex',
      alignItems: 'center',
      gap: '0.25rem',
      // Push to the right edge of the menu flex container so the ◆ end aligns
      // with the beginning of the composer-model-row cluster.
      marginLeft: 'auto',
      pointerEvents: 'none',
      userSelect: 'none',
      whiteSpace: 'nowrap',
      overflow: 'hidden',
      textOverflow: 'ellipsis',
      maxWidth: '16rem',
      fontSize: '0.6875rem',
      lineHeight: '1',
      fontFamily: 'var(--font-mono, ui-monospace, monospace)',
      color: 'var(--ui-text-quaternary, var(--ui-text-secondary, currentColor))',
      opacity: 0.92,
    },
    children: text + ' ◆',
  })
}

export default {
  id: ID,
  name: 'OmniRoute Live Route',
  register(ctx) {
    ctx.register({
      id: 'composer-live-route',
      area: COMPOSER_AREAS.leading,
      // Last among leading contributions (peripheral-vision uses order 10), so
      // the readout is the rightmost item in the menu cluster and its ◆ end
      // aligns with the beginning of the composer-model-row cluster.
      order: 20,
      render: () => jsx(OmniRouteLive, { ctx }),
    })
  },
}
