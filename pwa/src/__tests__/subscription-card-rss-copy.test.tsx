/**
 * Regression: the subscription card's "Subscription Feed" button toasted
 * "copied" without waiting for the clipboard write, so a rejected write (no
 * permission, insecure context) still told the user the URL was copied.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import type { Subscription } from '@/lib/types'
import { SubscriptionCard } from '@/components/subscriptions/SubscriptionCard'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('next/link', () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => (
    <a href={href}>{children}</a>
  ),
}))

const sub: Subscription = {
  id: 283,
  name: 'Fanbox creator',
  url: 'https://www.fanbox.cc/@creator',
  source: 'fanbox',
  source_id: 'creator',
  avatar_url: null,
  enabled: true,
  auto_download: true,
  cron_expr: null,
  last_checked_at: null,
  last_item_id: null,
  last_status: 'ok',
  last_error: null,
  next_check_at: null,
  created_at: null,
  last_job_id: null,
  group_id: null,
  paused_at: null,
  paused_reason: null,
  paused_until: null,
  checking: false,
}

const writeText = vi.fn()

function tapFeedCopy() {
  const noop = vi.fn()
  render(
    <SubscriptionCard
      sub={sub}
      latestJob={null}
      run={null}
      groups={[]}
      onToggle={noop}
      onCheck={noop}
      onBackfill={noop}
      onDelete={noop}
      onAutoDownloadToggle={noop}
      onMoveToGroup={noop}
      onRename={noop}
      checkingId={null}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: 'More' }))
  fireEvent.click(screen.getByRole('button', { name: 'Subscription Feed' }))
}

beforeEach(() => {
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
  writeText.mockReset()
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { write: vi.fn(), writeText },
  })
})

afterEach(() => vi.restoreAllMocks())

describe('SubscriptionCard RSS feed copy', () => {
  it('rss_copy_rejected_write_reports_failure_instead_of_copied', async () => {
    writeText.mockRejectedValue(new DOMException('not allowed', 'NotAllowedError'))

    tapFeedCopy()

    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('rss_copy_confirms_after_the_write_succeeds', async () => {
    writeText.mockResolvedValue(undefined)

    tapFeedCopy()

    expect(writeText).toHaveBeenCalledWith(
      `${window.location.origin}/api/rss/subscriptions/283?token=YOUR_API_TOKEN`,
    )
    await waitFor(() => expect(toast.success).toHaveBeenCalled())
    expect(toast.error).not.toHaveBeenCalled()
  })
})
