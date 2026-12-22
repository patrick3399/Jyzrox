import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { SWRConfig } from 'swr'
import { ActivityFeed } from '@/components/logs/ActivityFeed'
import type { ActivityItem } from '@/lib/types'

const apiFetch = vi.hoisted(() => vi.fn())
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => ({ locale: 'en' }) }))
vi.mock('@/lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/client')>()),
  apiFetch,
}))

const row = (over: Partial<ActivityItem> = {}): ActivityItem => ({
  id: 10,
  created_at: '2026-11-07T01:00:00+00:00',
  kind: 'event',
  action: 'gallery.deleted',
  user_id: 1,
  username: 'alice',
  actor_kind: 'user',
  resource_type: 'gallery',
  resource_id: '9',
  resource_label: 'Summer set',
  details: { pages: 3 },
  ip: null,
  request_id: 'r1',
  outcome: 'ok',
  ...over,
})

const queries = () =>
  apiFetch.mock.calls.map((c) => new URLSearchParams(String(c[0]).split('?')[1] ?? ''))
const lastQuery = () => queries()[queries().length - 1]

const renderFeed = () =>
  render(
    <SWRConfig
      value={{ provider: () => new Map(), shouldRetryOnError: false, dedupingInterval: 0 }}
    >
      <ActivityFeed />
    </SWRConfig>,
  )

describe('ActivityFeed', () => {
  beforeEach(() => {
    apiFetch.mockReset()
    apiFetch.mockResolvedValue({ items: [row()], next_before_id: null })
  })

  it('sends the selected category and failures-only as the query', async () => {
    renderFeed()
    await screen.findByText(/Summer set/)
    expect(String(apiFetch.mock.calls[0][0]).startsWith('/api/activity/?')).toBe(true)
    expect(lastQuery().get('action')).toBeNull()
    expect(screen.getByRole('button', { name: 'All' })).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'Downloads' }))
    await waitFor(() => expect(lastQuery().get('action')).toBe('download.'))
    expect(screen.getByRole('button', { name: 'Downloads' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )

    const failed = screen.getByRole('button', { name: 'Failures only' })
    fireEvent.click(failed)
    await waitFor(() => expect(lastQuery().get('outcome')).toBe('failed'))
    expect(failed).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'Requests' }))
    await waitFor(() => expect(lastQuery().get('kind')).toBe('http'))
    expect(lastQuery().get('action')).toBeNull()
  })

  it('load more passes before_id from the previous page', async () => {
    apiFetch.mockImplementation(async (url: string) =>
      url.includes('before_id=10')
        ? {
            items: [row({ id: 5, request_id: 'r0', resource_label: 'Older set' })],
            next_before_id: null,
          }
        : { items: [row()], next_before_id: 10 },
    )
    renderFeed()
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }))
    await screen.findByText(/Older set/)
    expect(queries().some((q) => q.get('before_id') === '10')).toBe(true)
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull()
  })

  it('shows an error instead of the empty state when loading fails, and can retry', async () => {
    apiFetch.mockRejectedValue(new Error('boom'))
    renderFeed()
    expect(await screen.findByRole('alert')).toHaveTextContent('Failed to load')
    expect(screen.queryByText('No activity yet')).toBeNull()

    apiFetch.mockResolvedValue({ items: [], next_before_id: null })
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await screen.findByText('No activity yet')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('expands a row to show the grouped records', async () => {
    renderFeed()
    const toggle = await screen.findByRole('button', { name: /Summer set/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText(/rid=r1/)).toBeInTheDocument()
  })
})
