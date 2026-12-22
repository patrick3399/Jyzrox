import { act, renderHook, waitFor } from '@testing-library/react'
import { mutate } from 'swr'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useInfiniteGalleryImages } from '@/hooks/useLibraryGalleries'
import { api } from '@/lib/api'
import { invalidateAfterCleanup } from '@/lib/cleanupCache'

vi.mock('@/lib/api', () => ({ api: { library: { getImages: vi.fn() } } }))

let hidden = new Set<number>()

beforeEach(async () => {
  hidden = new Set()
  await mutate(() => true, undefined, { revalidate: false })
  vi.mocked(api.library.getImages).mockImplementation((async (
    _source: string,
    _id: string,
    { page, limit }: { page: number; limit: number },
  ) => {
    const active = [1, 2, 3, 4, 5, 6].filter((id) => !hidden.has(id))
    return {
      images: active.slice((page - 1) * limit, page * limit).map((id) => ({ id })),
      total: active.length,
      has_next: page * limit < active.length,
    }
  }) as never)
})

describe('invalidateAfterCleanup', () => {
  it('drops hidden images from later pages of a gallery that is not open', async () => {
    const open = () =>
      renderHook(() => useInfiniteGalleryImages('x', 'cleanup-cache', { limit: 2 }))
    const first = open()
    await waitFor(() => expect(first.result.current.images).toHaveLength(2))
    await act(async () => void first.result.current.setSize(3))
    await waitFor(() => expect(first.result.current.images).toHaveLength(6))
    first.unmount()

    hidden = new Set([3, 4])
    await act(async () => void (await invalidateAfterCleanup()))

    const second = open()
    await act(async () => void second.result.current.setSize(3))
    await waitFor(() =>
      expect(second.result.current.images.map((image) => image.id)).toEqual([1, 2, 5, 6]),
    )
  })
})
