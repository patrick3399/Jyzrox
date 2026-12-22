import { apiFetch, qs } from './client'

import type { LogIssue, LogLevelConfig, TelemetryInfo, TraceEntry, TracePage } from '../types'

// ── Logs ──────────────────────────────────────────────────────────────

export const logs = {
  trace: (query: Record<string, string>) =>
    apiFetch<TracePage<TraceEntry>>(`/api/logs/trace${qs(query)}`),
  issues: () => apiFetch<{ issues: LogIssue[]; scanned: number }>('/api/logs/issues'),
  telemetry: () => apiFetch<TelemetryInfo>('/api/logs/telemetry'),
  clear: () => apiFetch<{ status: string; deleted: number }>('/api/logs/', { method: 'DELETE' }),
  getLevels: () => apiFetch<LogLevelConfig>('/api/logs/levels'),
  setLevel: (source: string, level: string) =>
    apiFetch<{ source: string; level: string }>('/api/logs/levels', {
      method: 'PATCH',
      body: JSON.stringify({ source, level }),
    }),
}

export const galleryDl = {
  getVersion: () =>
    apiFetch<{
      current: string | null
      latest: string | null
      image: string | null
      image_newer: boolean
    }>('/api/admin/gallery-dl/version'),
  upgrade: (version?: string) =>
    apiFetch<{ job_id: string }>('/api/admin/gallery-dl/upgrade', {
      method: 'POST',
      body: JSON.stringify(version ? { version } : {}),
    }),
  upgradeToMaster: () =>
    apiFetch<{ job_id: string }>('/api/admin/gallery-dl/upgrade', {
      method: 'POST',
      body: JSON.stringify({ source: 'master' }),
    }),
  rollback: () =>
    apiFetch<{ job_id: string }>('/api/admin/gallery-dl/rollback', { method: 'POST' }),
}
