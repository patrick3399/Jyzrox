import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import { api } from '@/lib/api'
import ApiTokensSettingsPage from '@/app/settings/api-tokens/page'

vi.mock('@/components/LocaleProvider', () => ({ useLocale: () => ({ locale: 'en' }) }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
  usePathname: () => '/settings/api-tokens',
}))
vi.mock('@/lib/api', () => ({ api: { tokens: { list: vi.fn(), create: vi.fn() } } }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const token = {
  id: 'a',
  name: 'bot',
  scope: 'suggestions' as const,
  created_at: null,
  last_used_at: null,
  expires_at: null,
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(api.tokens.list).mockResolvedValue({ tokens: [] })
  vi.mocked(api.tokens.create).mockResolvedValue(token)
})

async function create(scope?: string) {
  render(<ApiTokensSettingsPage />)
  fireEvent.change(screen.getByPlaceholderText(/./), { target: { value: 'bot' } })
  if (scope) {
    fireEvent.change(screen.getByLabelText('Token type'), { target: { value: scope } })
  }
  await screen.findByText('No API tokens created yet.')
  fireEvent.click(screen.getByRole('button', { name: 'Create Token' }))
  await waitFor(() => expect(api.tokens.create).toHaveBeenCalled())
}

describe('API token scope', () => {
  it('creates a full token unless another type is chosen', async () => {
    await create()
    expect(api.tokens.create).toHaveBeenCalledWith('bot', undefined, 'full')
  })

  it('sends the chosen scope and shows it in the list', async () => {
    await create('suggestions')
    expect(api.tokens.create).toHaveBeenCalledWith('bot', undefined, 'suggestions')
    expect(await screen.findByTestId('token-scope')).toHaveTextContent('Suggestions')
  })
})
