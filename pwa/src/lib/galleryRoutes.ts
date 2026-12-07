export function decodeRouteSegment(value: string | null | undefined): string | null {
  if (!value) return null
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

export function galleryHref(source: string, sourceId: string): string {
  return `/library/${encodeURIComponent(source)}/${encodeURIComponent(sourceId)}`
}

export function readerHref(source: string, sourceId: string, page?: number): string {
  const suffix = page ? `?page=${page}` : ''
  // `/reader/pixiv/[id]` is the remote-artwork reader: it streams pages from
  // Pixiv and needs a working credential. Every local Pixiv gallery (numeric
  // illust IDs and `user:<id>` author collections alike) reads from disk
  // through the `/reader/gallery/` alias instead.
  if (source === 'pixiv') {
    return `/reader/gallery/${encodeURIComponent(source)}/${encodeURIComponent(sourceId)}${suffix}`
  }
  return `/reader/${encodeURIComponent(source)}/${encodeURIComponent(sourceId)}${suffix}`
}
