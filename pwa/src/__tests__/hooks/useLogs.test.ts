/**
 * useLogStream hook — Vitest test suite
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'

// ── Hoisted mock helpers ──────────────────────────────────────────────

const { mockLastLogEntry } = vi.hoisted(() => ({
  mockLastLogEntry: { current: null as unknown },
}))

// ── ws mock ───────────────────────────────────────────────────────────

vi.mock('@/lib/ws', () => ({
  useWsLogs: () => ({ lastLogEntry: mockLastLogEntry.current }),
}))

// ── Import hooks after mocks ──────────────────────────────────────────

import { useLogStream } from '@/hooks/useLogs'

beforeEach(() => {
  mockLastLogEntry.current = null
})

// ── Tests ─────────────────────────────────────────────────────────────

describe('useLogStream', () => {
  it('collects entries newest first and clears them', () => {
    const { result, rerender } = renderHook(() => useLogStream())
    expect(result.current.streamedLogs).toEqual([])
    mockLastLogEntry.current = { id: '1-0' }
    rerender()
    mockLastLogEntry.current = { id: '2-0' }
    rerender()
    expect(result.current.streamedLogs.map((e) => e.id)).toEqual(['2-0', '1-0'])
    act(() => {
      result.current.clearStream()
    })
    expect(result.current.streamedLogs).toEqual([])
  })
})
