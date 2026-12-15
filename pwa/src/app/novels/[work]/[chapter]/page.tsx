'use client'

import { useMemo, useRef } from 'react'
import Link from 'next/link'
import { useParams, usePathname, useRouter, useSearchParams } from 'next/navigation'
import { mutate } from 'swr'
import { ArrowLeft, ChevronLeft, ChevronRight, History, Pencil, SpellCheck } from 'lucide-react'
import useSWR from 'swr'
import { api } from '@/lib/api'
import { novelChapterHref } from '@/lib/novels'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { useProfile } from '@/hooks/useProfile'
import { useScrollReveal } from '@/hooks/useScrollReveal'
import { hasRole } from '@/lib/pageRegistry'
import { BackButton } from '@/components/BackButton'
import { Reader } from '@/components/novels/Reader'
import { Editor } from '@/components/novels/Editor'
import { HistoryPanel } from '@/components/novels/HistoryPanel'
import { FormatPanel } from '@/components/novels/FormatPanel'
import { PageContainer } from '@/components/layout/PageContainer'
import { Button } from '@/components/ui/button'

export default function NovelChapterPage() {
  useLocale()
  const params = useParams<{ work: string; chapter: string }>()
  const search = useSearchParams()
  const router = useRouter()
  const pathname = usePathname()
  const work = decodeURIComponent(params?.work ?? '')
  const chapterName = decodeURIComponent(params?.chapter ?? '')
  const path = search?.get('path') ?? ''
  const cat = search?.get('cat') ?? ''
  // 1-based source line from a search hit; junk / non-positive values are ignored.
  const lineParam = Number(search?.get('line') || NaN)
  const targetLine = Number.isInteger(lineParam) && lineParam > 0 ? lineParam : undefined
  // One view at a time: reader, editor, history or the FORMAT.md report. It lives in
  // the URL (?view=, absent = read) so a reload or back navigation keeps it.
  const viewParam = search?.get('view')
  const view: 'read' | 'edit' | 'history' | 'format' =
    viewParam === 'edit' || viewParam === 'history' || viewParam === 'format' ? viewParam : 'read'
  const editing = view === 'edit'
  const setView = (next: 'read' | 'edit' | 'history' | 'format') => {
    const params = new URLSearchParams(search?.toString() ?? '')
    if (next === 'read') params.delete('view')
    else params.set('view', next)
    const qs = params.toString()
    router.replace(qs ? `${pathname}?${qs}` : (pathname ?? ''))
  }
  const { data: profile } = useProfile()
  const canEdit = hasRole(profile?.role, 'member')

  // Neighbour list: the main chapter list, or the category's file list when ?cat= is
  // set (same SWR key as WorkCategorySection, so the cache is shared).
  const { data } = useSWR(work && !cat ? ['novel-chapters', work] : null, ([, w]) =>
    api.novels.listChapters(w),
  )
  const { data: catData } = useSWR(work && cat ? ['novel-files', work, cat] : null, ([, w, c]) =>
    api.novels.listWorkFiles(w, c),
  )

  // Shares the Reader's SWR key, so this costs no extra request.
  const { data: file } = useSWR(path ? ['novel-file', path] : null, ([, p]) =>
    api.novels.readFile(p as string),
  )
  const readOnly = file?.editable === false

  // The status bar is black-translucent (iOS standalone): once the bar sticks at
  // top: var(--sat), the strip above it must be painted or the chapter text scrolls
  // through behind the clock. `locked` keeps the bar from hiding on scroll-down.
  const navSentinelRef = useRef<HTMLDivElement>(null)
  const navRef = useRef<HTMLElement>(null)
  const { stuck: navStuck } = useScrollReveal({
    sentinelRef: navSentinelRef,
    blockRef: navRef,
    locked: true,
  })

  const siblings = useMemo<{ name: string; path: string; title?: string | null }[]>(
    () => (cat ? (catData?.files ?? []) : (data?.chapters ?? [])),
    [cat, catData?.files, data?.chapters],
  )
  const { prev, next, inList } = useMemo(() => {
    const idx = siblings.findIndex((c) => c.path === path)
    return {
      prev: idx > 0 ? siblings[idx - 1] : null,
      next: idx >= 0 && idx < siblings.length - 1 ? siblings[idx + 1] : null,
      inList: idx >= 0,
    }
  }, [siblings, path])

  const chapterHref = (name: string, p: string) => novelChapterHref(work, name, p, cat)
  const navBtn =
    'inline-flex shrink-0 items-center gap-1 rounded-lg border border-vault-border px-3 py-2 text-sm text-vault-text hover:border-vault-accent'

  return (
    <PageContainer variant="secondary">
      <div className="mb-2 flex items-center justify-between gap-2">
        <Link
          href={`/novels/${encodeURIComponent(work)}`}
          className="inline-flex min-w-0 max-w-[35%] shrink items-center gap-1 text-sm text-vault-text-muted hover:text-vault-text"
        >
          <ArrowLeft className="size-4 shrink-0" />
          <span className="truncate">{work}</span>
        </Link>
        <div className="flex min-w-0 items-center gap-2 sm:gap-3">
          <h1 className="truncate text-lg font-semibold text-vault-text">{chapterName}</h1>
          {path && view !== 'edit' && (
            <Button
              variant="secondary"
              size="sm"
              className="shrink-0 text-xs"
              aria-label={t('novels.history')}
              aria-pressed={view === 'history'}
              onClick={() => setView(view === 'history' ? 'read' : 'history')}
            >
              <History className="size-3" />
              <span className="hidden sm:inline">{t('novels.history')}</span>
            </Button>
          )}
          {path && view !== 'edit' && !readOnly && (
            <Button
              variant="secondary"
              size="sm"
              className="shrink-0 text-xs"
              aria-label={t('novels.format')}
              aria-pressed={view === 'format'}
              onClick={() => setView(view === 'format' ? 'read' : 'format')}
            >
              <SpellCheck className="size-3" />
              <span className="hidden sm:inline">{t('novels.format')}</span>
            </Button>
          )}
          {canEdit && !readOnly && view !== 'edit' && path && (
            <Button
              variant="secondary"
              size="sm"
              className="shrink-0 text-xs"
              aria-label={t('novels.edit')}
              onClick={() => setView('edit')}
            >
              <Pencil className="size-3" />
              <span className="hidden sm:inline">{t('novels.edit')}</span>
            </Button>
          )}
        </div>
      </div>

      {path && !editing && (
        <div ref={navSentinelRef} data-testid="chapter-nav-sentinel" aria-hidden="true" />
      )}
      {path && !editing && (
        <nav
          ref={navRef}
          data-testid="chapter-nav-top"
          data-stuck={navStuck || undefined}
          aria-label={t('novels.chapterNav')}
          style={{ top: 'var(--sat)' }}
          className={`sticky z-20 -mx-4 mb-4 flex items-center gap-2 bg-vault-bg px-4 py-2 lg:-mx-6 lg:px-6 xl:-mx-8 xl:px-8 ${
            navStuck ? 'shadow-md shadow-black/30' : ''
          }`}
        >
          {/* Paints the status-bar strip above the stuck bar (same as Library's search block). */}
          {navStuck && (
            <div
              aria-hidden="true"
              data-testid="chapter-nav-status-cover"
              className="absolute inset-x-0 bottom-full h-[var(--sat)] bg-vault-bg"
            />
          )}
          {prev ? (
            <Link
              href={chapterHref(prev.name, prev.path)}
              aria-label={t('novels.prevChapter')}
              className={navBtn}
            >
              <ChevronLeft className="size-4" />
              <span className="hidden sm:inline">{t('novels.prevChapter')}</span>
            </Link>
          ) : (
            <span aria-disabled="true" className={`${navBtn} pointer-events-none opacity-40`}>
              <ChevronLeft className="size-4" />
              <span className="hidden sm:inline">{t('novels.prevChapter')}</span>
            </span>
          )}
          <select
            aria-label={t('novels.jumpToChapter')}
            value={path}
            onChange={(e) => {
              const target = siblings.find((c) => c.path === e.target.value)
              if (target) router.push(chapterHref(target.name, target.path))
            }}
            className="min-w-0 flex-1 truncate rounded-lg border border-vault-border bg-vault-card px-3 py-2 text-sm text-vault-text"
          >
            {!inList && (
              <option value={path} disabled>
                {chapterName}
              </option>
            )}
            {siblings.map((c) => (
              <option key={c.path} value={c.path}>
                {c.title ?? c.name}
              </option>
            ))}
          </select>
          {next ? (
            <Link
              href={chapterHref(next.name, next.path)}
              aria-label={t('novels.nextChapter')}
              className={navBtn}
            >
              <span className="hidden sm:inline">{t('novels.nextChapter')}</span>
              <ChevronRight className="size-4" />
            </Link>
          ) : (
            <span aria-disabled="true" className={`${navBtn} pointer-events-none opacity-40`}>
              <span className="hidden sm:inline">{t('novels.nextChapter')}</span>
              <ChevronRight className="size-4" />
            </span>
          )}
        </nav>
      )}

      {!path ? (
        <p className="py-10 text-center text-vault-text-muted">{t('novels.loadFailed')}</p>
      ) : view === 'edit' ? (
        <Editor
          path={path}
          onSaved={() => {
            setView('read')
            mutate(['novel-file', path])
            mutate(['novel-edit', path])
            mutate(['novel-lint', path])
          }}
          onCancel={() => setView('read')}
        />
      ) : view === 'history' ? (
        <HistoryPanel path={path} canEdit={canEdit && !readOnly} />
      ) : view === 'format' ? (
        <FormatPanel path={path} canEdit={canEdit} />
      ) : (
        <Reader path={path} canEdit={canEdit && !readOnly} targetLine={targetLine} />
      )}

      {!editing && (
        <div
          data-testid="chapter-nav-bottom"
          className="mt-6 mb-[var(--fab-stack-clearance)] flex items-center justify-between"
        >
          {prev ? (
            <Link
              href={chapterHref(prev.name, prev.path)}
              className="inline-flex items-center gap-1 rounded-lg border border-vault-border px-3 py-2 text-sm text-vault-text hover:border-vault-accent"
            >
              <ChevronLeft className="size-4" />
              {t('novels.prevChapter')}
            </Link>
          ) : (
            <span />
          )}
          {next ? (
            <Link
              href={chapterHref(next.name, next.path)}
              className="inline-flex items-center gap-1 rounded-lg border border-vault-border px-3 py-2 text-sm text-vault-text hover:border-vault-accent"
            >
              {t('novels.nextChapter')}
              <ChevronRight className="size-4" />
            </Link>
          ) : (
            <span />
          )}
        </div>
      )}

      {/* Always-reachable back that climbs to the work's chapter list (its
          structural parent), not the browser's previous page — a chapter opened
          from search or an adjacent chapter still goes up to the chapter list. */}
      <BackButton fallback={`/novels/${encodeURIComponent(work)}`} toParent />
    </PageContainer>
  )
}
