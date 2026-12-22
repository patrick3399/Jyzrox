import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { LoggingStorage } from '@/components/settings/LoggingStorage'

const mocks = vi.hoisted(() => ({ apiFetch: vi.fn() }))

vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => ({ locale: 'en' }) }))
vi.mock('@/lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/client')>()),
  apiFetch: mocks.apiFetch,
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const patches = () => mocks.apiFetch.mock.calls.filter(([, options]) => options?.method === 'PATCH')

describe('LoggingStorage', () => {
  beforeEach(() => {
    mocks.apiFetch
      .mockReset()
      .mockImplementation((path: string) =>
        Promise.resolve(path.includes('retention') ? { days: 180 } : { enabled: false }),
      )
  })

  it('saves a changed retention and reverts one outside 7..3650 without saving', async () => {
    render(<LoggingStorage />)
    const input = screen.getByLabelText('Keep activity (days)')
    await waitFor(() => expect(input).toHaveValue(180))
    expect(
      await screen.findByText('Trace storage is not configured (TELEMETRY_URL)'),
    ).toBeInTheDocument()

    for (const bad of ['', '0', '6', '3651', '7.5']) {
      fireEvent.change(input, { target: { value: bad } })
      fireEvent.blur(input)
      expect(input).toHaveValue(180)
    }
    expect(patches()).toHaveLength(0)

    fireEvent.change(input, { target: { value: '30' } })
    fireEvent.blur(input)
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]?.[1]?.body).toBe(JSON.stringify({ days: 30 }))
  })
})
