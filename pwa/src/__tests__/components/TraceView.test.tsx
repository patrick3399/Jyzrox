import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { useState } from 'react'
import { SWRConfig } from 'swr'
import { TraceView } from '@/components/logs/TraceView'
import { IssuesView } from '@/components/logs/IssuesView'
import { ApiError } from '@/lib/api/client'
import type { TraceUiFilters } from '@/lib/trace'

const mocks = vi.hoisted(() => ({ apiFetch: vi.fn() }))

vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => ({ locale: 'en' }) }))
vi.mock('@/lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/client')>()),
  apiFetch: mocks.apiFetch,
}))
vi.mock('@/lib/ws', () => ({ useWsLogs: () => ({ lastLogEntry: null }) }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function Harness() {
  const [filters, setFilters] = useState<TraceUiFilters>({ stream: 'http' })
  return <TraceView filters={filters} onFiltersChange={setFilters} />
}

const renderWith = (node: React.ReactNode) =>
  render(
    <SWRConfig value={{ provider: () => new Map(), shouldRetryOnError: false }}>{node}</SWRConfig>,
  )

const row = {
  id: '9-0',
  ts: 1_790_000_000,
  method: 'GET',
  path: '/api/library/galleries',
  route: '/api/library/galleries',
  status: 500,
  dur_ms: 1530,
  user_id: 1,
  ip: '10.0.0.1',
  rid: 'abc123',
}

const paths = () => mocks.apiFetch.mock.calls.map(([path]) => path as string)

describe('TraceView', () => {
  beforeEach(() => {
    mocks.apiFetch.mockReset()
  })

  it('offers to continue when the scan cap returned no items and follows the cursor', async () => {
    mocks.apiFetch.mockImplementation((path: string) =>
      Promise.resolve(
        path.includes('before=5-0')
          ? { items: [row], next_before: null, scanned: 20 }
          : { items: [], next_before: '5-0', scanned: 5000 },
      ),
    )
    renderWith(<Harness />)
    expect(await screen.findByText(/No match in the newest 5000 entries/)).toBeInTheDocument()
    expect(screen.queryByText('No entries found')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Keep searching' }))
    expect(await screen.findByText('/api/library/galleries')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Keep searching' })).toBeNull()
    expect(screen.getByText('1.53 s')).toBeInTheDocument()
  })

  it('filters by a clicked request id and can remove the filter', async () => {
    mocks.apiFetch.mockResolvedValue({ items: [row], next_before: null, scanned: 1 })
    renderWith(<Harness />)
    fireEvent.click(await screen.findByRole('button', { name: 'Show the trace of request abc123' }))
    await waitFor(() => expect(paths().at(-1)).toContain('rid=abc123'))
    fireEvent.click(screen.getByRole('button', { name: 'Log lines' }))
    await waitFor(() => expect(paths().at(-1)).toMatch(/stream=log.*rid=abc123/))
    fireEvent.click(screen.getByRole('button', { name: 'Remove the request ID filter' }))
    await waitFor(() => expect(paths().at(-1)).not.toContain('rid='))
  })

  it.each([
    ['telemetry_disabled', 'Trace storage is not configured (TELEMETRY_URL)', false],
    ['telemetry_unavailable', 'Trace storage is unavailable', true],
  ])('shows %s as its own state, not as an empty list', async (detail, message, retry) => {
    mocks.apiFetch.mockRejectedValue(new ApiError(detail, 503, detail))
    renderWith(<Harness />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(message)
    expect(Boolean(within(alert).queryByRole('button'))).toBe(retry)
    expect(screen.queryByText('No entries found')).toBeNull()
  })

  it('deletes the trace only after the confirmation', async () => {
    mocks.apiFetch.mockResolvedValue({ items: [], next_before: null, scanned: 0 })
    renderWith(<Harness />)
    await screen.findByText('No entries found')
    fireEvent.click(screen.getByRole('button', { name: 'Clear trace' }))
    const dialog = await screen.findByRole('alertdialog')
    const deletes = () =>
      mocks.apiFetch.mock.calls.filter(([, options]) => options?.method === 'DELETE')
    expect(deletes()).toHaveLength(0)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Clear trace' }))
    await waitFor(() => expect(deletes()).toHaveLength(1))
  })
})

describe('IssuesView', () => {
  beforeEach(() => {
    mocks.apiFetch.mockReset()
  })

  it('tells an unreachable store from an empty one', async () => {
    mocks.apiFetch.mockRejectedValue(new ApiError('x', 503, 'telemetry_unavailable'))
    renderWith(<IssuesView />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Trace storage is unavailable')
    expect(screen.queryByText('No warnings or errors in the trace window')).toBeNull()
  })
})
