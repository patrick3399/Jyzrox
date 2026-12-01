/**
 * FanboxLoginFlow: browser-assisted Fanbox login (get URL -> paste callback -> save).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

const getFanboxLoginUrl = vi.fn()
const fanboxLoginCallback = vi.fn()

vi.mock('@/lib/api', () => ({
  api: {
    settings: {
      getFanboxLoginUrl: (...a: unknown[]) => getFanboxLoginUrl(...a),
      fanboxLoginCallback: (...a: unknown[]) => fanboxLoginCallback(...a),
    },
  },
}))

vi.mock('@/lib/i18n', () => ({ t: (key: string) => key }))

const toastSuccess = vi.fn()
const toastError = vi.fn()
vi.mock('sonner', () => ({
  toast: {
    success: (...a: unknown[]) => toastSuccess(...a),
    error: (...a: unknown[]) => toastError(...a),
  },
}))

import { FanboxLoginFlow } from '@/components/credentials/FanboxFlows'

const CALLBACK = 'https://www.fanbox.cc/auth/callback?code=c1&state=s1'

async function getUrl() {
  fireEvent.click(screen.getByText('credentials.oauthGetUrl'))
  await screen.findByDisplayValue('https://oauth.secure.pixiv.net/auth?state=s1')
}

describe('FanboxLoginFlow', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getFanboxLoginUrl.mockResolvedValue({
      url: 'https://oauth.secure.pixiv.net/auth?state=s1',
      pending: 'pending-token',
    })
  })

  it('shows the callback input only after the login URL was fetched (no pending token before)', async () => {
    render(<FanboxLoginFlow onSaved={vi.fn()} />)
    expect(screen.queryByPlaceholderText('settings.fanboxLoginPaste')).toBeNull()
    await getUrl()
    expect(screen.getByPlaceholderText('settings.fanboxLoginPaste')).toBeTruthy()
  })

  it('sends callback, pending token and saveAs account to the API then calls onSaved with the username', async () => {
    fanboxLoginCallback.mockResolvedValue({ status: 'ok', username: 'Alice' })
    const onSaved = vi.fn()
    render(<FanboxLoginFlow onSaved={onSaved} saveAs="alt" />)
    await getUrl()
    fireEvent.change(screen.getByPlaceholderText('settings.fanboxLoginPaste'), {
      target: { value: `  ${CALLBACK}  ` },
    })
    fireEvent.click(screen.getByText('credentials.oauthExchange'))

    await waitFor(() => expect(onSaved).toHaveBeenCalledWith('Alice'))
    expect(fanboxLoginCallback).toHaveBeenCalledWith(CALLBACK, 'pending-token', 'alt')
    expect(toastSuccess).toHaveBeenCalledWith('settings.fanboxLoginSaved: Alice')
    expect(toastError).not.toHaveBeenCalled()
  })

  it('shows an error toast and does not call onSaved when the callback API rejects', async () => {
    fanboxLoginCallback.mockRejectedValue(new Error('Fanbox did not accept the code'))
    const onSaved = vi.fn()
    render(<FanboxLoginFlow onSaved={onSaved} />)
    await getUrl()
    fireEvent.change(screen.getByPlaceholderText('settings.fanboxLoginPaste'), {
      target: { value: CALLBACK },
    })
    fireEvent.click(screen.getByText('credentials.oauthExchange'))

    await waitFor(() => expect(toastError).toHaveBeenCalledWith('Fanbox did not accept the code'))
    expect(onSaved).not.toHaveBeenCalled()
    expect(toastSuccess).not.toHaveBeenCalled()
  })

  it('keeps Verify & Save disabled while the pasted callback is blank', async () => {
    render(<FanboxLoginFlow onSaved={vi.fn()} />)
    await getUrl()
    fireEvent.change(screen.getByPlaceholderText('settings.fanboxLoginPaste'), {
      target: { value: '   ' },
    })
    const btn = screen.getByText('credentials.oauthExchange').closest('button') as HTMLButtonElement
    expect(btn.disabled).toBe(true)
    fireEvent.click(btn)
    expect(fanboxLoginCallback).not.toHaveBeenCalled()
  })

  it('shows an error toast and no callback input when getting the login URL fails', async () => {
    getFanboxLoginUrl.mockRejectedValue(new Error('Fanbox is unreachable'))
    render(<FanboxLoginFlow onSaved={vi.fn()} />)
    fireEvent.click(screen.getByText('credentials.oauthGetUrl'))
    await waitFor(() => expect(toastError).toHaveBeenCalledWith('Fanbox is unreachable'))
    expect(screen.queryByPlaceholderText('settings.fanboxLoginPaste')).toBeNull()
  })
})
