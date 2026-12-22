import { ApiError } from '@/lib/api/client'
import type { TraceLogEntry, TracePage, TraceStream } from '@/lib/types'

export interface TraceUiFilters {
  stream: TraceStream
  level?: string
  logger?: string
  search?: string
  method?: string
  route?: string
  statusMin?: number
  minMs?: number
  userId?: number
  rid?: string
  before?: string
}

type FilterKey = Exclude<keyof TraceUiFilters, 'stream' | 'rid' | 'before'>

const PARAMS: Record<FilterKey, string> = {
  level: 'level',
  logger: 'logger',
  search: 'search',
  method: 'method',
  route: 'route',
  statusMin: 'status_min',
  minMs: 'min_ms',
  userId: 'user_id',
}

const STREAM_FILTERS: Record<TraceStream, FilterKey[]> = {
  http: ['method', 'route', 'statusMin', 'minMs', 'userId'],
  job: ['search', 'minMs'],
  log: ['level', 'logger', 'search'],
}

/** The server answers 422 outside these ranges, which a half-typed number would hit. */
const RANGES: Partial<Record<FilterKey, [number, number]>> = {
  statusMin: [100, 599],
  minMs: [0, Number.MAX_SAFE_INTEGER],
  userId: [1, Number.MAX_SAFE_INTEGER],
}

function isSet(value: unknown): boolean {
  return value !== undefined && value !== null && value !== ''
}

function isSendable(key: FilterKey, value: unknown): boolean {
  const range = RANGES[key]
  if (!isSet(value)) return false
  if (!range) return true
  const n = Number(value)
  if (key !== 'minMs' && !Number.isInteger(n)) return false
  return n >= range[0] && n <= range[1]
}

export function activeFilterCount(filters: TraceUiFilters): number {
  return STREAM_FILTERS[filters.stream].filter((key) => isSet(filters[key])).length
}

export function traceQuery(filters: TraceUiFilters): Record<string, string> {
  const out: Record<string, string> = { stream: filters.stream }
  for (const key of STREAM_FILTERS[filters.stream]) {
    if (isSendable(key, filters[key])) out[PARAMS[key]] = String(filters[key])
  }
  if (filters.rid) out.rid = filters.rid
  if (filters.before) out.before = filters.before
  return out
}

export function formatDuration(ms: number | null): string {
  if (ms === null || ms === undefined) return '—'
  const rounded = Math.round(ms)
  return rounded < 1000 ? `${rounded} ms` : `${(ms / 1000).toFixed(2)} s`
}

export type TelemetryErrorKind = 'disabled' | 'unavailable' | 'failed'

export function telemetryErrorKind(error: unknown): TelemetryErrorKind {
  if (error instanceof ApiError && error.status === 503) {
    return error.detail === 'telemetry_disabled' ? 'disabled' : 'unavailable'
  }
  return 'failed'
}

/** A page can be empty while the cursor is set: the server stopped at its scan cap. */
export function scanState(pages: TracePage<unknown>[]) {
  return {
    scanned: pages.reduce((sum, page) => sum + page.scanned, 0),
    empty: pages.every((page) => page.items.length === 0),
    canContinue: Boolean(pages[pages.length - 1]?.next_before),
  }
}

const LEVEL_ORDER = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']

/** The server's log filters, applied to entries that arrive over the WebSocket. */
export function matchesLogEntry(entry: TraceLogEntry, filters: TraceUiFilters): boolean {
  if (filters.rid && entry.rid !== filters.rid) return false
  if (filters.level && LEVEL_ORDER.indexOf(entry.level) < LEVEL_ORDER.indexOf(filters.level)) {
    return false
  }
  if (filters.logger && !entry.logger.startsWith(filters.logger)) return false
  return !filters.search || entry.msg.toLowerCase().includes(filters.search.toLowerCase())
}
