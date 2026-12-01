/**
 * The artist page's order: it drives the galleries grid, the images grid and the
 * artist reader. The reader takes it from its URL, so the Nth thumbnail and
 * reader position N are the same image.
 */

import { defaultSortDirection } from '@/lib/queryParser'
import type { ArtistOrder, ArtistSort } from '@/lib/types'

// Predates the order covering the galleries grid; kept so stored choices survive.
const STORAGE_KEY = 'artist_images_order'

export const ARTIST_SORTS: readonly ArtistSort[] = ['posted_at', 'title', 'added_at']

const DEFAULT_ARTIST_SORT: ArtistSort = 'posted_at'

/**
 * Validate untrusted values (URL, storage). An invalid sort falls back to posted
 * date, an invalid direction to the default of the resulting sort.
 */
export function parseArtistOrder(sort: unknown, dir: unknown): ArtistOrder {
  const parsedSort = ARTIST_SORTS.find((value) => value === sort) ?? DEFAULT_ARTIST_SORT
  return {
    sort: parsedSort,
    dir: dir === 'asc' || dir === 'desc' ? dir : defaultSortDirection(parsedSort),
  }
}

/** The raw stored string, so that it is a stable `useSyncExternalStore` snapshot. */
export function readStoredArtistOrder(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY)
  } catch {
    return null
  }
}

export function parseStoredArtistOrder(raw: string | null): ArtistOrder {
  try {
    const stored = JSON.parse(raw ?? 'null') as Partial<ArtistOrder> | null
    return parseArtistOrder(stored?.sort, stored?.dir)
  } catch {
    return parseArtistOrder(null, null)
  }
}

export function storeArtistOrder(order: ArtistOrder): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(order))
  } catch {
    // Storage unavailable (private mode / quota): the choice just does not persist.
  }
}

/** `start` is the 1-based position in the whole ordered list. */
export function artistReaderHref(artistId: string, order: ArtistOrder, start?: number): string {
  const params = new URLSearchParams({ sort: order.sort, dir: order.dir })
  if (start !== undefined) params.set('start', String(start))
  return `/reader/artist/${encodeURIComponent(artistId)}?${params}`
}
