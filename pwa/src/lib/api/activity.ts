import { apiFetch } from './client'

import type { ActivityPage } from '../types'

// ── Activity ──────────────────────────────────────────────────────────

export interface ActivityParams {
  action?: string
  kind?: 'event' | 'http'
  actor_kind?: 'user' | 'system'
  outcome?: 'ok' | 'failed' | 'denied'
  request_id?: string
  before_id?: number
  limit?: number
}

export const activity = {
  list: (params: ActivityParams = {}) => {
    const sp = new URLSearchParams()
    for (const [k, v] of Object.entries(params))
      if (v !== undefined && v !== '') sp.set(k, String(v))
    const qs = sp.toString()
    return apiFetch<ActivityPage>(`/api/activity/${qs ? `?${qs}` : ''}`)
  },
  getRetention: () => apiFetch<{ days: number }>('/api/activity/retention'),
  setRetention: (days: number) =>
    apiFetch<{ days: number }>('/api/activity/retention', {
      method: 'PATCH',
      body: JSON.stringify({ days }),
    }),
}
