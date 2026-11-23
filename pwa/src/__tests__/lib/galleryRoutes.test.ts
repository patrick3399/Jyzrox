/**
 * galleryRoutes — Vitest test suite
 *
 * Covers:
 *   decodeRouteSegment — null input returns null
 *   decodeRouteSegment — undefined input returns null
 *   decodeRouteSegment — empty string returns null (falsy)
 *   decodeRouteSegment — percent-encoded ASCII returns decoded string
 *   decodeRouteSegment — percent-encoded multibyte returns decoded string
 *   decodeRouteSegment — malformed URI returns original value (catch branch)
 *   galleryHref        — simple source and sourceId produces correct path
 *   galleryHref        — special characters in args are encoded
 *   readerHref         — no page argument produces path without suffix
 *   readerHref         — page > 0 appends ?page= suffix
 *   readerHref         — page = 0 is falsy, no suffix appended
 *   readerHref         — special characters in args are encoded
 *   readerHref         — local Pixiv galleries never use the remote-artwork reader
 */

import { describe, it, expect } from 'vitest'
import { decodeRouteSegment, galleryHref, readerHref } from '@/lib/galleryRoutes'

// ── decodeRouteSegment ────────────────────────────────────────────────

describe('decodeRouteSegment', () => {
  it('test_decodeRouteSegment_null_returnsNull', () => {
    expect(decodeRouteSegment(null)).toBeNull()
  })

  it('test_decodeRouteSegment_undefined_returnsNull', () => {
    expect(decodeRouteSegment(undefined)).toBeNull()
  })

  it('test_decodeRouteSegment_emptyString_returnsNull', () => {
    expect(decodeRouteSegment('')).toBeNull()
  })

  it('test_decodeRouteSegment_encodedAscii_returnsDecodedString', () => {
    expect(decodeRouteSegment('hello%20world')).toBe('hello world')
  })

  it('test_decodeRouteSegment_encodedMultibyte_returnsDecodedString', () => {
    expect(decodeRouteSegment('%E4%B8%AD%E6%96%87')).toBe('中文')
  })

  it('test_decodeRouteSegment_malformedUri_returnsOriginalValue', () => {
    expect(decodeRouteSegment('invalid%2')).toBe('invalid%2')
  })
})

// ── galleryHref ───────────────────────────────────────────────────────

describe('galleryHref', () => {
  it('test_galleryHref_simpleArgs_producesCorrectPath', () => {
    expect(galleryHref('pixiv', '123')).toBe('/library/pixiv/123')
  })

  it('test_galleryHref_specialChars_encodesSourceAndSourceId', () => {
    const result = galleryHref('e-hentai', 'g/1234/abcdef')
    expect(result).toBe('/library/e-hentai/g%2F1234%2Fabcdef')
  })
})

// ── readerHref ────────────────────────────────────────────────────────

describe('readerHref', () => {
  it('test_readerHref_noPage_producesPathWithoutSuffix', () => {
    expect(readerHref('ehentai', '123')).toBe('/reader/ehentai/123')
  })

  it('test_readerHref_pageGreaterThanZero_appendsPageSuffix', () => {
    expect(readerHref('ehentai', '123', 5)).toBe('/reader/ehentai/123?page=5')
  })

  it('test_readerHref_pageZero_isFalsyNoSuffix', () => {
    expect(readerHref('ehentai', '123', 0)).toBe('/reader/ehentai/123')
  })

  it('test_readerHref_specialChars_encodesSourceAndSourceId', () => {
    expect(readerHref('e-hentai', 'g/1234/abcdef')).toBe('/reader/e-hentai/g%2F1234%2Fabcdef')
  })

  // `/reader/pixiv/[id]` is the remote-artwork reader: it fetches pages from
  // Pixiv and needs a working credential. A downloaded Pixiv gallery with a
  // numeric illust ID landed there and stopped opening once the credential
  // was revoked, even though its pages were on disk.
  it('test_readerHref_localPixivNumericId_doesNotRouteToRemoteArtworkReader', () => {
    const href = readerHref('pixiv', '102925269')
    expect(href.startsWith('/reader/pixiv/')).toBe(false)
    expect(href).toBe('/reader/gallery/pixiv/102925269')
  })

  it('test_readerHref_localPixivNumericIdWithPage_keepsPageOnGalleryReader', () => {
    expect(readerHref('pixiv', '102925269', 3)).toBe('/reader/gallery/pixiv/102925269?page=3')
  })

  it('routes Pixiv author collections around the numeric artwork reader', () => {
    expect(readerHref('pixiv', 'user:1960050', 2)).toBe(
      '/reader/gallery/pixiv/user%3A1960050?page=2',
    )
  })
})
