/**
 * One site, one name: these surfaces printed the raw key ("fanbox"), CSS
 * capitalised it ("Ehentai") or kept their own partial name table.
 */
import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TrashFilterBar } from '@/components/trash/TrashFilterBar'
import { GalleryThumb } from '@/components/dashboard/DashboardWidgets'
import { QueuedJobRow } from '@/components/admin/dashboard/JobCards'
import { SiteTable } from '@/components/admin/dashboard/SiteStats'
import type { Gallery } from '@/lib/types'

const noop = () => {}

describe('TrashFilterBar source options', () => {
  it('names a raw source key like fanbox as Fanbox but keeps the raw filter value', () => {
    render(
      <TrashFilterBar
        q=""
        source=""
        reason=""
        sort="deleted_at"
        dir="desc"
        sources={['fanbox', 'ehentai', 'local:copy']}
        onSearchChange={noop}
        onSourceChange={noop}
        onReasonChange={noop}
        onSortChange={noop}
        onDirChange={noop}
      />,
    )
    const fanbox = screen.getByRole('option', { name: 'Fanbox' }) as HTMLOptionElement
    expect(fanbox.value).toBe('fanbox')
    expect((screen.getByRole('option', { name: 'E-Hentai' }) as HTMLOptionElement).value).toBe(
      'ehentai',
    )
    expect(screen.getByRole('option', { name: 'Jyzrox Import' })).toBeTruthy()
    expect(screen.queryByRole('option', { name: 'fanbox' })).toBeNull()
  })
})

describe('GalleryThumb source line', () => {
  it('shows E-Hentai for an ehentai gallery instead of CSS-capitalised Ehentai', () => {
    const gallery = { id: 1, source: 'ehentai', source_id: '1', title: 'T' } as unknown as Gallery
    render(<GalleryThumb gallery={gallery} />)
    const line = screen.getByText('E-Hentai')
    expect(line.className).not.toContain('capitalize')
  })
})

describe('admin dashboard source names', () => {
  it('names a queued job source and the site table row by site', () => {
    const job = {
      id: 'j1',
      url: 'https://x',
      source: 'fanbox',
      status: 'queued',
      progress: null,
    } as never
    const { rerender } = render(<QueuedJobRow job={job} siteStats={{}} />)
    expect(screen.getAllByText('Fanbox').length).toBeGreaterThan(0)
    expect(screen.queryByText('fanbox')).toBeNull()
  })

  it('names a capacity row by site and leaves a persona capacity key untouched', () => {
    const stat = {
      semaphore: { used: 0, max: 1 },
      queued: 0,
      running: 0,
      avg_speed: 0,
      current_delay_ms: 0,
      adaptive: { sleep_multiplier: 1, last_429_at: null },
    } as never
    render(<SiteTable siteStats={{ fanbox: stat, 'gallery_dl:twitter.com#p1': stat }} />)
    expect(screen.getByText('Fanbox')).toBeTruthy()
    expect(screen.getByText('gallery_dl:twitter.com#p1')).toBeTruthy()
    expect(screen.queryByText('fanbox')).toBeNull()
  })
})
