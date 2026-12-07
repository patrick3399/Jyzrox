/**
 * The artist page's order: it drives the galleries grid, the images grid and the
 * artist reader. The reader takes it from its URL, so the Nth thumbnail and
 * reader position N are the same image.
 */

import { defaultSortDirection } from '@/lib/queryParser'
import type { ArtistOrder, ArtistSort } from '@/lib/types'

export const ARTIST_SORTS: readonly ArtistSort[] = ['added_at', 'posted_at', 'title']

// Account galleries (and local ones) have no posted date, so import time is the default.
const DEFAULT_ARTIST_SORT: ArtistSort = 'added_at'

/**
 * Validate the order in a reader URL; with no arguments, the default order. An
 * invalid sort falls back to date added, an invalid direction to the default of
 * the resulting sort.
 */
export function parseArtistOrder(sort?: unknown, dir?: unknown): ArtistOrder {
  const parsedSort = ARTIST_SORTS.find((value) => value === sort) ?? DEFAULT_ARTIST_SORT
  return {
    sort: parsedSort,
    dir: dir === 'asc' || dir === 'desc' ? dir : defaultSortDirection(parsedSort),
  }
}

/** `start` is the 1-based position in the whole ordered list. */
export function artistReaderHref(artistId: string, order: ArtistOrder, start?: number): string {
  const params = new URLSearchParams({ sort: order.sort, dir: order.dir })
  if (start !== undefined) params.set('start', String(start))
  return `/reader/artist/${encodeURIComponent(artistId)}?${params}`
}
