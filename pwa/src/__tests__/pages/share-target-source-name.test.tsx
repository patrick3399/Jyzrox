import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'

let params = new URLSearchParams('')
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn() }),
  useSearchParams: () => params,
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const api = vi.hoisted(() => ({
  download: { checkUrl: vi.fn(), quickDownload: vi.fn(), enqueue: vi.fn() },
}))
vi.mock('@/lib/api', () => ({ api }))

import ShareTargetPage from '@/app/share-target/page'

const share = (url: string) => {
  params = new URLSearchParams({ url })
}

describe('share target source badge', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    Object.defineProperty(window, 'close', { configurable: true, value: vi.fn() })
  })

  it('names a site outside the old Pixiv/E-Hentai list once the check resolves', async () => {
    share('https://www.fanbox.cc/@someone/posts/1')
    api.download.checkUrl.mockResolvedValue({ supported: true, source_id: 'fanbox' })
    render(<ShareTargetPage />)
    // Host first, before the answer arrives.
    expect(screen.getByText('fanbox.cc')).toBeTruthy()
    expect(await screen.findByText('Fanbox')).toBeTruthy()
    expect(screen.queryByText('Unknown')).toBeNull()
  })

  it('keeps the host when the generic gallery_dl handler matches', async () => {
    share('https://www.example-booru.net/post/1')
    api.download.checkUrl.mockResolvedValue({ supported: true, source_id: 'gallery_dl' })
    render(<ShareTargetPage />)
    await waitFor(() => expect(api.download.checkUrl).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.getByText('example-booru.net')).toBeTruthy()
    expect(screen.queryByText('gallery-dl')).toBeNull()
  })

  it('keeps the host when the check fails', async () => {
    share('https://example.org/x')
    api.download.checkUrl.mockRejectedValue(new Error('boom'))
    render(<ShareTargetPage />)
    await act(async () => {})
    expect(screen.getByText('example.org')).toBeTruthy()
  })

  it('lets the user download while the check is still pending', async () => {
    share('https://example.org/x')
    api.download.checkUrl.mockReturnValue(new Promise(() => {}))
    api.download.quickDownload.mockResolvedValue({ job_id: 'offline-1' })
    render(<ShareTargetPage />)
    const button = screen.getByRole('button', { name: /download/i })
    expect((button as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(button)
    await waitFor(() =>
      expect(api.download.quickDownload).toHaveBeenCalledWith('https://example.org/x'),
    )
  })
})
