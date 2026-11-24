/**
 * Regression: the API token page toasted "copied" without waiting for the
 * clipboard write. The raw token is shown only once, right after creation, so
 * a false "copied" can leave the user without the token.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import ApiTokensSettingsPage from '@/app/settings/api-tokens/page'

const m = vi.hoisted(() => ({ list: vi.fn() }))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('@/components/BackButton', () => ({ BackButton: () => null }))
vi.mock('@/lib/i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/i18n')>()),
  t: (key: string) => key,
}))
vi.mock('@/lib/api', () => ({
  api: { tokens: { list: m.list, create: vi.fn(), delete: vi.fn() } },
}))

const writeText = vi.fn()

beforeEach(() => {
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
  writeText.mockReset()
  m.list.mockResolvedValue({
    tokens: [
      {
        id: 't1',
        name: 'phone',
        token: 'jzx_raw_secret',
        created_at: null,
        last_used_at: null,
        expires_at: null,
      },
    ],
  })
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { write: vi.fn(), writeText },
  })
})

afterEach(() => vi.restoreAllMocks())

describe('API token page copy buttons', () => {
  it('token_copy_rejected_write_reports_failure_instead_of_copied', async () => {
    writeText.mockRejectedValue(new DOMException('not allowed', 'NotAllowedError'))
    render(<ApiTokensSettingsPage />)

    fireEvent.click(await screen.findByTitle('common.copy'))

    expect(writeText).toHaveBeenCalledWith('jzx_raw_secret')
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('common.copyFailed'))
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('token_copy_confirms_after_the_write_succeeds', async () => {
    writeText.mockResolvedValue(undefined)
    render(<ApiTokensSettingsPage />)

    fireEvent.click(await screen.findByTitle('common.copy'))

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('settings.copied'))
  })

  it('rss_url_copy_rejected_write_reports_failure_instead_of_copied', async () => {
    writeText.mockRejectedValue(new DOMException('not allowed', 'NotAllowedError'))
    render(<ApiTokensSettingsPage />)

    fireEvent.click(await screen.findByTitle('rss.copyUrl'))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('common.copyFailed'))
    expect(toast.success).not.toHaveBeenCalled()
  })
})
