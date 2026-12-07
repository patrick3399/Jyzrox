/**
 * Resolve a markdown image `src` against the repo-relative file that contains
 * it. Returns the repo-relative path, or null when the src is absolute (any
 * scheme, protocol-relative, rooted) or escapes the repo — those never load.
 */
export function resolveNovelAssetPath(filePath: string, src: string): string | null {
  const s = src.trim()
  if (!s || s.startsWith('/') || s.startsWith('\\') || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(s)) {
    return null
  }
  if (s.includes('\\')) return null
  const dir = filePath.includes('/') ? filePath.slice(0, filePath.lastIndexOf('/')) : ''
  const out: string[] = []
  for (const seg of `${dir}/${s}`.split('/')) {
    if (!seg || seg === '.') continue
    if (seg === '..') {
      if (out.length === 0) return null
      out.pop()
    } else {
      out.push(seg)
    }
  }
  return out.length > 0 ? out.join('/') : null
}

export function novelAssetUrl(resolved: string): string {
  return `/api/novels/asset?path=${encodeURIComponent(resolved)}`
}
