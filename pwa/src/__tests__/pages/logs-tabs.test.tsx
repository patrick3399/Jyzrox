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
vi.mock('@/components/logs/LegacyLogViewer', () => ({
  LegacyLogViewer: () => <div>legacy viewer</div>,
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
    const logsTab = screen.getByRole('tab', { name: 'Logs' })
    expect(activityTab).toHaveAttribute('aria-selected', 'true')
    expect(logsTab).toHaveAttribute('tabindex', '-1')
    await screen.findByText('No activity yet')
    expect(screen.queryByText('legacy viewer')).toBeNull()

    fireEvent.click(logsTab)
    expect(logsTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tabpanel')).toHaveTextContent('legacy viewer')

    fireEvent.keyDown(logsTab, { key: 'ArrowRight' })
    expect(activityTab).toHaveAttribute('aria-selected', 'true')
    expect(activityTab).toHaveFocus()
    fireEvent.keyDown(activityTab, { key: 'End' })
    expect(logsTab).toHaveFocus()
    fireEvent.keyDown(logsTab, { key: 'Home' })
    expect(activityTab).toHaveFocus()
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
    expect(screen.queryByText('legacy viewer')).toBeNull()
    expect(mocks.apiFetch).not.toHaveBeenCalled()
    expect(mocks.replace).not.toHaveBeenCalled()
  })
})
