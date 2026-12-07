/**
 * useInfiniteLibraryGalleries — changing the order, against the real
 * useSWRInfinite (the artist page's galleries grid).
 *
 * SWR keeps the page count per first-page key. A never-visited order starts at
 * one page, but going back to an order visited earlier restored its old depth,
 * so the grid did not restart at page 1.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { SWRConfig } from 'swr'
import type { ReactNode } from 'react'

import { useInfiniteLibraryGalleries } from '@/hooks/useGalleries'
import type { GallerySearchParams } from '@/lib/types'

const h = vi.hoisted(() => ({ getGalleries: vi.fn() }))

vi.mock('@/lib/api', () => ({ api: { library: { getGalleries: h.getGalleries } } }))
vi.mock('@/lib/ws', () => ({ useWsJobs: () => ({ lastJobUpdate: null }) }))

const LIMIT = 2

type Order = Required<Pick<GallerySearchParams, 'sort' | 'dir'>>

const NEWEST: Order = { sort: 'posted_at', dir: 'desc' }
const BY_TITLE: Order = { sort: 'title', dir: 'asc' }

/** Every order has endless full pages; `posted_at` pages by cursor, `title` by page number. */
function respond(params: GallerySearchParams) {
  const index = params.cursor ? Number(params.cursor.split(':')[2]) : (params.page ?? 0)
  const tag = `${params.sort}:${params.dir}`
  return Promise.resolve({
    galleries: Array.from({ length: LIMIT }, (_, i) => ({ id: `${tag}:${index}:${i}` })),
    ...(params.sort === 'title' ? {} : { next_cursor: `${tag}:${index + 1}` }),
  })
}

const requested = () => h.getGalleries.mock.calls.map((call) => call[0] as GallerySearchParams)

function renderGalleries(cache = new Map()) {
  return renderHook(
    (order: Order) => useInfiniteLibraryGalleries({ artist: 'pixiv:42', limit: LIMIT, ...order }),
    {
      initialProps: NEWEST,
      wrapper: ({ children }: { children: ReactNode }) => (
        <SWRConfig value={{ provider: () => cache }}>{children}</SWRConfig>
      ),
    },
  )
}

type View = ReturnType<typeof renderGalleries>

async function loadThreePages(view: View) {
  await waitFor(() => expect(view.result.current.galleries).toHaveLength(LIMIT))
  for (const pages of [2, 3]) {
    await act(async () => {
      await view.result.current.loadMore()
    })
    await waitFor(() => expect(view.result.current.galleries).toHaveLength(LIMIT * pages))
  }
}

/** Give any deferred revalidation time to run before counting requests. */
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

const ids = (view: View) => view.result.current.galleries.map((g) => String(g.id))

beforeEach(() => {
  vi.clearAllMocks()
  h.getGalleries.mockImplementation(respond)
})

describe('useInfiniteLibraryGalleries order change', () => {
  it('requests only the first page of a never-visited order after three loaded pages', async () => {
    const view = renderGalleries()
    await loadThreePages(view)
    h.getGalleries.mockClear()

    view.rerender(BY_TITLE)
    await settle()

    expect(requested()).toEqual([{ artist: 'pixiv:42', limit: LIMIT, ...BY_TITLE, page: 0 }])
    expect(view.result.current.size).toBe(1)
    expect(ids(view)).toEqual(['title:asc:0:0', 'title:asc:0:1'])
  })

  it('restarts at page 1 when going back to an order that had loaded three pages', async () => {
    const view = renderGalleries()
    await loadThreePages(view)
    view.rerender(BY_TITLE)
    await settle()
    h.getGalleries.mockClear()

    view.rerender(NEWEST)
    await settle()

    expect(view.result.current.size).toBe(1)
    expect(ids(view)).toEqual(['posted_at:desc:0:0', 'posted_at:desc:0:1'])
    expect(requested().filter((p) => p.cursor !== undefined || p.page !== 0)).toEqual([])
  })

  it('can load the second page again after restarting', async () => {
    const view = renderGalleries()
    await loadThreePages(view)
    view.rerender(BY_TITLE)
    await settle()
    view.rerender(NEWEST)
    await settle()

    await act(async () => {
      await view.result.current.loadMore()
    })

    await waitFor(() => expect(view.result.current.galleries).toHaveLength(LIMIT * 2))
    expect(ids(view)[2]).toBe('posted_at:desc:1:0')
  })

  it('keeps the loaded depth when the page is left and mounted again', async () => {
    const cache = new Map()
    const first = renderGalleries(cache)
    await loadThreePages(first)
    first.unmount()

    const second = renderGalleries(cache)
    await settle()

    expect(second.result.current.galleries).toHaveLength(LIMIT * 3)
  })

  it('keeps the loaded depth across a re-render with the same order', async () => {
    const view = renderGalleries()
    await loadThreePages(view)

    view.rerender({ ...NEWEST })
    await settle()

    expect(view.result.current.galleries).toHaveLength(LIMIT * 3)
  })
})
