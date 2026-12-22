import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { SWRConfig } from 'swr'
import LogsPage from '@/app/logs/page'

const mocks = vi.hoisted(() => ({
  apiFetch: vi.fn(),
  replace: vi.fn(),
  role: { current: 'admin' as string | undefined },
}))

vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => ({ locale: 'en' }) }))
vi.mock('@/lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/client')>()),
  apiFetch: mocks.apiFetch,
}))
vi.mock('next/navigation', () => ({ useRouter: () => ({ replace: mocks.replace }) }))
vi.mock('@/hooks/useProfile', () => ({
  useProfile: () => ({ data: mocks.role.current ? { role: mocks.role.current } : undefined }),
}))
vi.mock('@/components/logs/IssuesView', () => ({
  IssuesView: () => <div>issues view</div>,
}))
vi.mock('@/components/logs/TraceView', () => ({
  TraceView: ({ filters }: { filters: { stream: string; rid?: string } }) => (
    <div>
      trace view {filters.stream} {filters.rid}
    </div>
  ),
}))

const renderPage = () =>
  render(
    <SWRConfig value={{ provider: () => new Map() }}>
      <LogsPage />
    </SWRConfig>,
  )

describe('/logs tabs', () => {
  beforeEach(() => {
    mocks.apiFetch.mockReset().mockResolvedValue({ items: [], next_before_id: null })
    mocks.replace.mockReset()
    mocks.role.current = 'admin'
  })

  it('switches tabs by click and by keyboard', async () => {
    renderPage()
    const activityTab = screen.getByRole('tab', { name: 'Activity' })
    const logsTab = screen.getByRole('tab', { name: 'Trace' })
    expect(activityTab).toHaveAttribute('aria-selected', 'true')
    expect(logsTab).toHaveAttribute('tabindex', '-1')
    await screen.findByText('No activity yet')
    expect(screen.queryByText('trace view')).toBeNull()

    fireEvent.click(logsTab)
    expect(logsTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tabpanel')).toHaveTextContent('trace view')

    fireEvent.keyDown(logsTab, { key: 'ArrowRight' })
    expect(activityTab).toHaveAttribute('aria-selected', 'true')
    expect(activityTab).toHaveFocus()
    fireEvent.keyDown(activityTab, { key: 'End' })
    expect(logsTab).toHaveFocus()
    fireEvent.keyDown(logsTab, { key: 'Home' })
    expect(activityTab).toHaveFocus()
  })

  it('opens the trace filtered by a request id clicked in the activity feed', async () => {
    mocks.apiFetch.mockResolvedValue({
      items: [
        {
          id: 1,
          created_at: '2026-11-07T01:00:00+00:00',
          kind: 'event',
          action: 'gallery.deleted',
          user_id: 1,
          username: 'alice',
          actor_kind: 'user',
          resource_type: 'gallery',
          resource_id: '9',
          resource_label: null,
          details: null,
          ip: null,
          request_id: 'r1',
          outcome: 'ok',
        },
      ],
      next_before_id: null,
    })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: /Gallery deleted/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Show the trace of request r1' }))
    expect(screen.getByRole('tab', { name: 'Trace' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tabpanel')).toHaveTextContent('trace view http r1')
  })

  it.each(['member', 'viewer'])('redirects a %s and fetches nothing', async (role) => {
    mocks.role.current = role
    renderPage()
    await waitFor(() => expect(mocks.replace).toHaveBeenCalledWith('/'))
    expect(screen.queryByRole('tab')).toBeNull()
    expect(mocks.apiFetch).not.toHaveBeenCalled()
  })

  it('fetches nothing until the role is known', () => {
    mocks.role.current = undefined
    renderPage()
    expect(screen.queryByText('trace view')).toBeNull()
    expect(mocks.apiFetch).not.toHaveBeenCalled()
    expect(mocks.replace).not.toHaveBeenCalled()
  })
})
