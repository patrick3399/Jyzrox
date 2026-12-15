'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import useSWR, { mutate } from 'swr'
import { toast } from 'sonner'
import Link from 'next/link'
import { Code, Eye } from 'lucide-react'
import { api, type NovelFile } from '@/lib/api'
import {
  buildEntityIndex,
  formatProgressPosition,
  novelNoteHref,
  parseProgressPosition,
} from '@/lib/novels'
import { t } from '@/lib/i18n'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { MarkdownView, type BlockRange } from './MarkdownView'
import {
  ReaderSettings,
  DEFAULT_READER_PREFS,
  READER_WIDTH_CSS,
  type ReaderPrefs,
  type ReaderTheme,
} from './ReaderSettings'
import { Button } from '@/components/ui/button'

const PREFS_CACHE_KEY = 'novel:prefs'
const VIEWMODE_CACHE_KEY = 'novel:viewmode'

const THEME_STYLES: Record<ReaderTheme, { background: string; color: string }> = {
  light: { background: '#ffffff', color: '#1a1a1a' },
  dark: { background: '#16161a', color: '#e4e4e7' },
  sepia: { background: '#f4ecd8', color: '#433422' },
}

function loadCachedPrefs(): ReaderPrefs {
  if (typeof window === 'undefined') return DEFAULT_READER_PREFS
  try {
    const raw = window.localStorage.getItem(PREFS_CACHE_KEY)
    if (raw) return { ...DEFAULT_READER_PREFS, ...JSON.parse(raw) }
  } catch {
    // ignore malformed cache
  }
  return DEFAULT_READER_PREFS
}

function loadCachedViewMode(): 'render' | 'raw' {
  if (typeof window === 'undefined') return 'render'
  try {
    return window.localStorage.getItem(VIEWMODE_CACHE_KEY) === 'raw' ? 'raw' : 'render'
  } catch {
    return 'render'
  }
}

// Reading line: blocks whose bottom is above it are "already read". Sits below the
// sticky chapter bar.
const READ_LINE_PX = 120
const SEARCH_TARGET_MS = 2500

const articleEl = () => document.querySelector<HTMLElement>('[data-testid="reader-content"]')

function lineBlocks(): HTMLElement[] {
  return Array.from(
    document.querySelectorAll<HTMLElement>('[data-testid="reader-content"] [data-line-start]'),
  )
}

/** 1-based source line of the first block still (partly) below the reading line. */
function readingBlock(): number | undefined {
  const blocks = lineBlocks()
  const el =
    blocks.find((b) => b.getBoundingClientRect().bottom > READ_LINE_PX) ?? blocks[blocks.length - 1]
  const line = Number(el?.dataset.lineStart)
  return line > 0 ? line : undefined
}

/** Integer 0-100 share of the article scrolled past the bottom of the viewport. */
function readPct(): number {
  const article = articleEl()
  if (!article) return 0
  const rect = article.getBoundingClientRect()
  if (rect.bottom <= window.innerHeight || rect.height <= 0) return 100
  const topAbs = rect.top + window.scrollY
  const ratio = (window.scrollY + window.innerHeight - topAbs) / rect.height
  return Math.round(Math.min(1, Math.max(0, ratio)) * 100)
}

/** Scroll to the last block starting at or before `line`; returns it (null in raw mode). */
function scrollToLine(line: number): HTMLElement | null {
  const blocks = lineBlocks()
  let target: HTMLElement | null = blocks[0] ?? null
  for (const b of blocks) {
    if (Number(b.dataset.lineStart) <= line) target = b
  }
  target?.scrollIntoView({ block: 'start' })
  return target
}

function scrollToAct(index: number): boolean {
  const el = document.getElementById(`act-${index}`)
  el?.scrollIntoView({ block: 'start' })
  return !!el
}

/** Index of the last act heading above the reading line (0 before any has passed). */
function currentActIndex(acts: NovelFile['acts']): number {
  let current = 0
  for (const act of acts) {
    const el = document.getElementById(`act-${act.index}`)
    if (el && el.getBoundingClientRect().top < READ_LINE_PX) current = act.index
  }
  return current
}

async function saveProgress(path: string, acts: NovelFile['acts']) {
  const current = currentActIndex(acts)
  const position = formatProgressPosition({ line: readingBlock(), act: current, pct: readPct() })
  try {
    await api.novels.putProgress(path, position)
  } catch {
    return
  }
  // Keep the work page / works list "read" state and continue links fresh.
  mutate(['novel-progress', path.split('/')[0]])
  mutate('novel-progress-all')
}

export function Reader({
  path,
  canEdit = false,
  targetLine,
}: {
  path: string
  canEdit?: boolean
  /** 1-based source line to open at (search hit); wins over saved progress. */
  targetLine?: number
}) {
  const { data, isLoading } = useSWR<NovelFile>(path ? ['novel-file', path] : null, ([, p]) =>
    api.novels.readFile(p as string),
  )

  // Knowledge-index entity linking: recognized names in this work's notes become
  // clickable links to their cards. Scoped to the current work to avoid linking a
  // name that only belongs to another work; names come from the server-derived aliases. Empty/unindexed → no behavior change.
  const { data: notesData } = useSWR('novel-notes-all', () => api.novels.notes())
  const work = path.split('/')[0]
  const entityIndex = useMemo(
    () => buildEntityIndex(notesData?.notes ?? [], work),
    [notesData, work],
  )
  const entityNames = useMemo(() => Array.from(entityIndex.keys()), [entityIndex])
  const entityHrefFor = useCallback(
    (name: string) => {
      const p = entityIndex.get(name)
      return p ? novelNoteHref(p) : '#'
    },
    [entityIndex],
  )

  const [prefs, setPrefs] = useState<ReaderPrefs>(loadCachedPrefs)
  const [viewMode, setViewMode] = useState<'render' | 'raw'>(loadCachedViewMode)
  const [editingRange, setEditingRange] = useState<BlockRange | null>(null)
  const [saving, setSaving] = useState(false)
  const [currentAct, setCurrentAct] = useState(0)
  const actRafPending = useRef(false)
  const scrollTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  // Path whose restore step has finished; nothing is saved before that (a Next.js
  // scroll-to-top on chapter change would otherwise overwrite progress with act:0).
  const restoredRef = useRef<string | null>(null)
  const highlightRef = useRef<{ el: HTMLElement; timer: ReturnType<typeof setTimeout> } | null>(
    null,
  )

  const clearHighlight = useCallback(() => {
    const h = highlightRef.current
    if (!h) return
    clearTimeout(h.timer)
    h.el.removeAttribute('data-search-target')
    h.el.classList.remove('novel-search-target')
    highlightRef.current = null
  }, [])
  useEffect(() => clearHighlight, [clearHighlight])

  // Load server prefs once (localStorage acts as the fast first paint).
  useEffect(() => {
    let alive = true
    api.novels
      .getPrefs()
      .then((res) => {
        if (!alive) return
        const p = res.preferences as Partial<ReaderPrefs>
        if (p && (p.fontSize || p.theme || p.lineHeight || p.width)) {
          setPrefs((prev) => ({ ...prev, ...p }))
        }
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [])

  const persistPrefs = useCallback((next: ReaderPrefs) => {
    setPrefs(next)
    try {
      window.localStorage.setItem(PREFS_CACHE_KEY, JSON.stringify(next))
    } catch {
      // ignore quota errors
    }
    api.novels.putPrefs(next as unknown as Record<string, unknown>).catch(() => {})
  }, [])

  const toggleViewMode = useCallback(() => {
    setViewMode((prev) => {
      const next = prev === 'render' ? 'raw' : 'render'
      try {
        window.localStorage.setItem(VIEWMODE_CACHE_KEY, next)
      } catch {
        // ignore quota
      }
      return next
    })
    setEditingRange(null)
  }, [])

  // Restore position once content is available: ?line= target > saved line > saved act.
  useEffect(() => {
    if (!data || restoredRef.current === path) return
    const acts = data.acts
    let alive = true
    const finish = () => {
      if (!alive) return
      restoredRef.current = path
      setCurrentAct(currentActIndex(acts))
      // A chapter shorter than the viewport never scrolls: mark it read right away.
      if (readPct() >= 100) void saveProgress(path, acts)
    }
    if (targetLine) {
      const el = scrollToLine(targetLine)
      if (el) {
        clearHighlight()
        el.setAttribute('data-search-target', 'true')
        el.classList.add('novel-search-target')
        highlightRef.current = { el, timer: setTimeout(clearHighlight, SEARCH_TARGET_MS) }
      }
      finish()
      return () => {
        alive = false
      }
    }
    api.novels.getProgress(path).then((res) => {
      if (!alive) return
      const pos = parseProgressPosition(res.position)
      const landed = pos.line !== undefined && scrollToLine(pos.line) !== null
      if (!landed && pos.act !== undefined) scrollToAct(pos.act)
      finish()
    }, finish)
    return () => {
      alive = false
    }
  }, [data, path, targetLine, clearHighlight])

  const handleScroll = useCallback(() => {
    if (restoredRef.current !== path) return
    // Highlight the current act in the TOC (rAF-throttled; not behind the save debounce).
    if (!actRafPending.current) {
      actRafPending.current = true
      window.requestAnimationFrame(() => {
        actRafPending.current = false
        setCurrentAct(currentActIndex(data?.acts ?? []))
      })
    }
    if (scrollTimer.current) clearTimeout(scrollTimer.current)
    scrollTimer.current = setTimeout(() => {
      void saveProgress(path, data?.acts ?? [])
    }, 1000)
  }, [data?.acts, path])

  useEffect(() => {
    window.addEventListener('scroll', handleScroll, { passive: true })
    return () => {
      window.removeEventListener('scroll', handleScroll)
      if (scrollTimer.current) clearTimeout(scrollTimer.current)
    }
  }, [handleScroll])

  const handleSaveBlock = useCallback(
    async (range: BlockRange, text: string) => {
      if (!data) return
      setSaving(true)
      try {
        const lines = data.content.split('\n')
        const before = lines.slice(0, range.start - 1)
        const after = lines.slice(range.end)
        const nextContent = [...before, ...text.split('\n'), ...after].join('\n')
        const result = await api.novels.writeFile({
          path,
          content: nextContent,
          base_sha: data.base_sha,
          message: `edit: ${path}`,
        })
        if (result.ok || result.conflict) {
          // Both close the editor and refetch; a conflict just also warns.
          toast[result.ok ? 'success' : 'error'](
            result.ok ? t('novels.saved') : t('novels.staleConflict'),
          )
          setEditingRange(null)
          mutate(['novel-file', path])
        } else {
          toast.error(result.message || t('novels.saveFailed'))
        }
      } catch {
        toast.error(t('novels.saveFailed'))
      } finally {
        setSaving(false)
      }
    },
    [data, path],
  )

  if (isLoading) return <LoadingSpinner />
  if (!data)
    return <p className="py-10 text-center text-vault-text-muted">{t('novels.loadFailed')}</p>

  const themeStyle = THEME_STYLES[prefs.theme]
  // Read-only reference files (.txt) render as preformatted text, never markdown.
  const readOnly = data.editable === false

  const tocList = (
    <ul className="flex flex-col gap-1">
      {data.acts.map((act) => {
        const current = act.index === currentAct
        return (
          <li key={act.index}>
            <a
              href={`#act-${act.index}`}
              aria-current={current ? 'location' : undefined}
              onClick={(e) => {
                const details = e.currentTarget.closest('details')
                if (details) details.open = false
              }}
              className={`block truncate text-sm hover:text-vault-accent ${
                current ? 'font-medium text-vault-accent' : 'text-vault-text-muted'
              }`}
            >
              {act.title}
            </a>
          </li>
        )
      })}
    </ul>
  )

  return (
    <div className="flex flex-col gap-4 lg:flex-row">
      {/* Act TOC: collapsible above the article on mobile, sticky sidebar on desktop */}
      {data.acts.length > 0 && (
        <>
          <details
            data-testid="reader-toc-mobile"
            className="rounded-lg border border-vault-border bg-vault-card px-3 py-2 lg:hidden"
          >
            <summary className="cursor-pointer text-sm font-semibold text-vault-text-muted">
              {t('novels.tableOfContents')} ({data.acts.length})
            </summary>
            <div className="mt-2 max-h-64 overflow-y-auto">{tocList}</div>
          </details>
          <nav
            aria-label={t('novels.tableOfContents')}
            data-testid="reader-toc"
            className="hidden shrink-0 lg:sticky lg:top-[calc(var(--sat)+4.5rem)] lg:block lg:max-h-[calc(100dvh-6rem)] lg:w-48 lg:self-start lg:overflow-y-auto"
          >
            <p className="mb-2 text-xs font-semibold text-vault-text-muted">
              {t('novels.tableOfContents')}
            </p>
            {tocList}
          </nav>
        </>
      )}

      <div className="min-w-0 flex-1">
        <div className="mb-4 flex items-center justify-between gap-2">
          <ReaderSettings prefs={prefs} onChange={persistPrefs} />
          {!readOnly && (
            <Button
              variant="secondary"
              size="sm"
              className="shrink-0 text-xs"
              aria-pressed={viewMode === 'raw'}
              onClick={toggleViewMode}
            >
              {viewMode === 'raw' ? <Eye className="size-3" /> : <Code className="size-3" />}
              {viewMode === 'raw' ? t('novels.viewRendered') : t('novels.viewRaw')}
            </Button>
          )}
        </div>
        <article
          data-theme={prefs.theme}
          data-testid="reader-content"
          className="-mx-4 rounded-none px-5 py-6 sm:mx-auto sm:rounded-lg"
          style={{
            background: themeStyle.background,
            color: themeStyle.color,
            fontSize: `${prefs.fontSize}px`,
            lineHeight: prefs.lineHeight,
            maxWidth: READER_WIDTH_CSS[prefs.width],
          }}
        >
          {readOnly || viewMode === 'raw' ? (
            <pre className="overflow-x-auto whitespace-pre-wrap font-mono text-sm">
              {data.content}
            </pre>
          ) : (
            <MarkdownView
              content={data.content}
              acts={data.acts}
              editable={canEdit && !readOnly}
              path={path}
              baseSha={data.base_sha}
              editingRange={editingRange}
              saving={saving}
              onRequestEdit={setEditingRange}
              onSaveBlock={handleSaveBlock}
              onCancelEdit={() => setEditingRange(null)}
              entityNames={entityNames}
              entityHrefFor={entityHrefFor}
            />
          )}
        </article>

        {data.backlinks.length > 0 && (
          <div className="mt-4">
            <p className="mb-1 text-xs font-semibold text-vault-text-muted">
              {t('novels.backlinks')}
            </p>
            <div className="flex flex-wrap gap-2">
              {data.backlinks.map((name) => {
                const chip = 'rounded border border-vault-border px-2 py-0.5 text-xs'
                const notePath = entityIndex.get(name)
                return notePath ? (
                  <Link
                    key={name}
                    href={novelNoteHref(notePath)}
                    data-testid={`linked-note-${name}`}
                    className={`${chip} text-vault-accent hover:border-vault-accent`}
                  >
                    {name}
                  </Link>
                ) : (
                  <span key={name} className={`${chip} text-vault-text-muted`}>
                    {name}
                  </span>
                )
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
