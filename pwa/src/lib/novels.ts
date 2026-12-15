import type { NovelNoteSummary } from '@/lib/api/novels'

/**
 * Repo-relative path for a chapter/canon file, optionally inside a standard
 * canon subfolder (e.g. '草稿'). Shared by api.novels.createFile and callers
 * that need to know the resulting path before/without a round trip (e.g. to
 * navigate to the newly created file).
 */
export function novelFilePath(work: string, name: string, subdir?: string): string {
  return subdir ? `${work}/${subdir}/${name}.md` : `${work}/${name}.md`
}

/** URL for a chapter reader page. `path` is the repo-relative `.md` path.
 * `category` (extra/draft/...) is carried so prev/next stay inside that file list. */
export function novelChapterHref(
  work: string,
  chapter: string,
  path: string,
  category?: string,
  line?: number,
): string {
  let href = `/novels/${encodeURIComponent(work)}/${encodeURIComponent(chapter)}?path=${encodeURIComponent(path)}`
  if (category && category !== 'main') href += `&cat=${encodeURIComponent(category)}`
  // `line` (1-based source line) jumps the reader to a search hit.
  if (line !== undefined && Number.isInteger(line) && line > 0) href += `&line=${line}`
  return href
}

/** A chapter counts as read once this share of the article has been scrolled past. */
export const NOVEL_READ_DONE_PCT = 95

export interface NovelProgressPosition {
  line?: number
  act?: number
  offset?: number
  pct?: number
}

const POSITION_KEYS = ['line', 'act', 'offset', 'pct'] as const

/** Parse `line:12|act:1|pct:40` (or the legacy `act:K|offset:Y`). Unknown keys and
 * non-integer values are ignored. */
export function parseProgressPosition(pos: string | null | undefined): NovelProgressPosition {
  const out: NovelProgressPosition = {}
  if (!pos) return out
  for (const part of pos.split('|')) {
    const m = /^([a-z]+):(\d+)$/.exec(part)
    if (!m) continue
    const key = m[1] as (typeof POSITION_KEYS)[number]
    if (POSITION_KEYS.includes(key)) out[key] = Number(m[2])
  }
  return out
}

export function formatProgressPosition(p: { line?: number; act: number; pct: number }): string {
  const parts = p.line === undefined ? [] : [`line:${p.line}`]
  parts.push(`act:${p.act}`, `pct:${p.pct}`)
  return parts.join('|')
}

/** URL for an entity card page. `path` is the repo-relative note `.md` path. */
export function novelNoteHref(path: string): string {
  return `/novels/note/${path.split('/').map(encodeURIComponent).join('/')}`
}

/** name → note path for one work's entity notes. Names come from the
 * server-derived `aliases` (`設定-` filename + `aliases:` frontmatter); titles
 * are not names. Notes arrive in path order and the first file wins a shared
 * name, so a name carried by both `…v1` and `…v2` opens `…v1`. */
export function buildEntityIndex(notes: NovelNoteSummary[], work: string): Map<string, string> {
  const map = new Map<string, string>()
  for (const n of notes) {
    if (n.path.split('/')[0] !== work) continue
    for (const name of n.aliases ?? []) {
      if (name && !map.has(name)) map.set(name, n.path)
    }
  }
  return map
}
