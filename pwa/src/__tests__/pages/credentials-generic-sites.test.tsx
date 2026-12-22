/**
 * Credentials page — the generic site list must only hold gallery-dl sites.
 *
 * SauceNAO's API key has its own section; listing it under generic site
 * cookies as well made it look like a login cookie with an account panel.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

vi.mock('@/lib/i18n', () => ({
  t: (key: string, vars?: Record<string, string | number>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}))
vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => 'en' }))
vi.mock('@/hooks/useProfile', () => ({
  useProfile: () => ({ data: { role: 'admin' }, isLoading: false }),
}))
vi.mock('@/lib/api', () => ({
  api: {
    plugins: {
      list: async () => ({
        plugins: ['ehentai', 'pixiv', 'fanbox'].map((source_id) => ({
          source_id,
          name: source_id,
          credential_flows: [{ type: 'cookies', fields: [] }],
        })),
      }),
    },
    settings: {
      getCredentials: async () => ({
        saucenao: { configured: true, account: 'default', accounts: 1 },
        ehentai: { configured: true, account: 'default', accounts: 1 },
        pixiv: { configured: true, account: 'default', accounts: 1 },
        fanbox: { configured: true, account: 'default', accounts: 1 },
        twitter: { configured: true, account: 'default', accounts: 1 },
      }),
      listCredentialAccounts: async () => ({ source: 'x', accounts: [] }),
      getEhSite: async () => ({ use_ex: false }),
    },
  },
}))

import CredentialsPage from '@/app/credentials/page'

beforeEach(() => vi.clearAllMocks())

describe('CredentialsPage generic site list', () => {
  it('lists only twitter as a generic site when fanbox, ehentai and pixiv have plugin sections', async () => {
    const { container } = render(<CredentialsPage />)
    await userEvent.click(await screen.findByRole('button', { name: /credentials.genericCookies/ }))

    // The generic list names the site like every other page does.
    await screen.findByText('Twitter')
    expect(container.querySelector('[data-site="twitter"]')).not.toBeNull()
    expect(container.querySelector('[data-site="fanbox"]')).toBeNull()
    expect(container.querySelector('[data-site="saucenao"]')).toBeNull()
    expect(container.querySelector('[data-site="ehentai"]')).toBeNull()
    expect(container.querySelector('[data-site="pixiv"]')).toBeNull()
  })
})
