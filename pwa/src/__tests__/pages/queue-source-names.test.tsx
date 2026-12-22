import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mockJobs = vi.fn()

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}))

vi.mock('@/lib/i18n', () => ({
  t: (key: string, params?: Record<string, string>) =>
    params ? `${key}:${Object.values(params).join(',')}` : key,
}))

vi.mock('@/lib/ws', () => ({
  useWsConnection: () => ({ connected: true }),
}))

vi.mock('@/lib/api', () => ({ api: {} }))

vi.mock('@/hooks/useDownloadQueue', () => {
  const trigger = { trigger: vi.fn(), isMutating: false }
  return {
    useDownloadJobs: () => ({
      data: mockJobs(),
      isLoading: false,
      error: undefined,
      mutate: vi.fn(),
    }),
    useEnqueueDownload: () => trigger,
    useCancelJob: () => trigger,
    useStopJob: () => trigger,
    useClearFinishedJobs: () => trigger,
    usePauseJob: () => trigger,
    useRetryJob: () => trigger,
    useCheckUrl: () => ({ data: undefined }),
    useSupportedSites: () => ({ data: undefined }),
    useDownloadPreview: () => ({ data: undefined, isLoading: false }),
  }
})

const job = (overrides: Record<string, unknown>) => ({
  id: 'job-1',
  url: 'https://www.fanbox.cc/@someone',
  source: 'fanbox',
  status: 'running' as const,
  progress: {},
  error: null,
  created_at: '2026-10-15T14:08:13Z',
  finished_at: null,
  retry_count: 0,
  max_retries: 3,
  gallery_id: null,
  ...overrides,
})

async function renderQueue() {
  const { default: QueuePage } = await import('@/app/queue/page')
  render(<QueuePage />)
}

describe('queue job source names', () => {
  beforeEach(() => {
    mockJobs.mockReset()
  })

  it('names a fanbox job Fanbox in its detail panel, not the raw key', async () => {
    mockJobs.mockReturnValue({ total: 1, jobs: [job({})] })
    await renderQueue()
    fireEvent.click(screen.getAllByText('https://www.fanbox.cc/@someone')[0])
    expect(screen.getAllByText('Fanbox').length).toBeGreaterThan(0)
    expect(screen.queryByText('fanbox')).not.toBeInTheDocument()
  })

  it('names the site in the waiting-for-slot text when the semaphore key is a plain site', async () => {
    mockJobs.mockReturnValue({
      total: 1,
      jobs: [
        job({
          status: 'queued',
          progress: { wait_reason: 'source_slot', semaphore_key: 'fanbox' },
        }),
      ],
    })
    await renderQueue()
    fireEvent.click(screen.getAllByText('https://www.fanbox.cc/@someone')[0])
    expect(screen.getAllByText('queue.waitingForSourceSlot:Fanbox')[0]).toBeInTheDocument()
  })

  it('leaves a persona capacity key as is in the waiting-for-slot text', async () => {
    mockJobs.mockReturnValue({
      total: 1,
      jobs: [
        job({
          status: 'queued',
          progress: { wait_reason: 'source_slot', semaphore_key: 'gallery_dl:twitter.com#p1' },
        }),
      ],
    })
    await renderQueue()
    fireEvent.click(screen.getAllByText('https://www.fanbox.cc/@someone')[0])
    expect(
      screen.getAllByText('queue.waitingForSourceSlot:gallery_dl:twitter.com#p1')[0],
    ).toBeInTheDocument()
  })
})
