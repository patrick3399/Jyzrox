import { describe, it, expect } from 'vitest'
import { ApiError } from '@/lib/api/client'
import {
  activeFilterCount,
  formatDuration,
  matchesLogEntry,
  scanState,
  telemetryErrorKind,
  traceQuery,
} from '@/lib/trace'
import type { TraceLogEntry } from '@/lib/types'

describe('traceQuery', () => {
  it('drops empty filters and stringifies numbers, keeping zero', () => {
    expect(
      traceQuery({ stream: 'http', method: 'GET', route: '', statusMin: 500, minMs: undefined }),
    ).toEqual({ stream: 'http', method: 'GET', status_min: '500' })
    expect(traceQuery({ stream: 'http', minMs: 0, userId: 3, rid: 'abc' })).toEqual({
      stream: 'http',
      min_ms: '0',
      user_id: '3',
      rid: 'abc',
    })
  })

  it('holds back half-typed numbers the server would reject', () => {
    expect(traceQuery({ stream: 'http', statusMin: 5, userId: 0, minMs: -1 })).toEqual({
      stream: 'http',
    })
  })

  it('drops filters that do not belong to the stream', () => {
    expect(
      traceQuery({ stream: 'log', method: 'GET', statusMin: 500, level: 'ERROR', minMs: 5 }),
    ).toEqual({ stream: 'log', level: 'ERROR' })
  })
})

describe('formatDuration', () => {
  it('uses ms below one second and seconds above', () => {
    expect([formatDuration(null), formatDuration(12.34), formatDuration(1530)]).toEqual([
      '—',
      '12 ms',
      '1.53 s',
    ])
  })

  it('never prints 1000 ms', () => {
    expect(formatDuration(999.7)).toBe('1.00 s')
  })
})

describe('telemetryErrorKind', () => {
  it('tells an unconfigured store from an unreachable one and from other failures', () => {
    const e = (status: number, detail: string) => new ApiError(detail, status, detail)
    expect(telemetryErrorKind(e(503, 'telemetry_disabled'))).toBe('disabled')
    expect(telemetryErrorKind(e(503, 'telemetry_unavailable'))).toBe('unavailable')
    expect(telemetryErrorKind(e(500, 'boom'))).toBe('failed')
    expect(telemetryErrorKind(new Error('network'))).toBe('failed')
  })
})

describe('scanState', () => {
  const row = { id: '1' }

  it('offers to continue when the scan cap was reached without a match', () => {
    expect(scanState([{ items: [], next_before: '5-0', scanned: 5000 }])).toEqual({
      scanned: 5000,
      empty: true,
      canContinue: true,
    })
  })

  it('sums scanned entries over pages and stops at the last cursor', () => {
    expect(
      scanState([
        { items: [], next_before: '5-0', scanned: 5000 },
        { items: [row], next_before: null, scanned: 20 },
      ]),
    ).toEqual({ scanned: 5020, empty: false, canContinue: false })
  })
})

describe('matchesLogEntry', () => {
  const entry: TraceLogEntry = {
    id: '1-0',
    ts: 1,
    level: 'WARNING',
    logger: 'worker.download',
    src: 'worker',
    msg: 'Fanbox throttled',
    tpl: 'Fanbox throttled',
    rid: 'r1',
  }

  it('mirrors the server filters for the live tail', () => {
    expect(
      matchesLogEntry(entry, {
        stream: 'log',
        level: 'WARNING',
        logger: 'worker',
        search: 'THROTTLE',
        rid: 'r1',
      }),
    ).toBe(true)
    expect(matchesLogEntry(entry, { stream: 'log', level: 'ERROR' })).toBe(false)
    expect(matchesLogEntry(entry, { stream: 'log', logger: 'api' })).toBe(false)
    expect(matchesLogEntry(entry, { stream: 'log', search: 'nope' })).toBe(false)
    expect(matchesLogEntry(entry, { stream: 'log', rid: 'r2' })).toBe(false)
  })
})

describe('activeFilterCount', () => {
  it('counts set filters of the stream without the stream and request id', () => {
    expect(
      activeFilterCount({ stream: 'http', method: 'GET', route: '', statusMin: 500, rid: 'r' }),
    ).toBe(2)
  })
})
