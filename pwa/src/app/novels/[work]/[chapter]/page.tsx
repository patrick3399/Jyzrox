'use client'

import { useMemo, useState } from 'react'
import Link from 'next/link'
import { useParams, useSearchParams } from 'next/navigation'
import { mutate } from 'swr'
import { ArrowLeft, ChevronLeft, ChevronRight, History, Pencil, SpellCheck } from 'lucide-react'
import useSWR from 'swr'
import { api } from '@/lib/api'
import { novelChapterHref } from '@/lib/novels'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { useProfile } from '@/hooks/useProfile'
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
  const work = decodeURIComponent(params?.work ?? '')
  const chapterName = decodeURIComponent(params?.chapter ?? '')
  const path = search?.get('path') ?? ''
  // One view at a time: reader, editor, history or the FORMAT.md report.
  const [view, setView] = useState<'read' | 'edit' | 'history' | 'format'>('read')
  const { data: profile } = useProfile()
  const canEdit = hasRole(profile?.role, 'member')

  const { data } = useSWR(work ? ['novel-chapters', work] : null, ([, w]) =>
    api.novels.listChapters(w),
  )

  // Shares the Reader's SWR key, so this costs no extra request.
  const { data: file } = useSWR(path ? ['novel-file', path] : null, ([, p]) =>
    api.novels.readFile(p as string),
  )
  const readOnly = file?.editable === false

  const { prev, next } = useMemo(() => {
    const chapters = data?.chapters ?? []
    const idx = chapters.findIndex((c) => c.path === path)
    return {
      prev: idx > 0 ? chapters[idx - 1] : null,
      next: idx >= 0 && idx < chapters.length - 1 ? chapters[idx + 1] : null,
    }
  }, [data?.chapters, path])

  const chapterHref = (name: string, p: string) => novelChapterHref(work, name, p)

  return (
    <PageContainer variant="secondary">
      <div className="mb-4 flex items-center justify-between gap-2">
        <Link
          href={`/novels/${encodeURIComponent(work)}`}
          className="inline-flex items-center gap-1 text-sm text-vault-text-muted hover:text-vault-text"
        >
          <ArrowLeft className="size-4" />
          {work}
        </Link>
        <div className="flex min-w-0 items-center gap-3">
          <h1 className="truncate text-lg font-semibold text-vault-text">{chapterName}</h1>
          {path && view !== 'edit' && (
            <Button
              variant="secondary"
              size="sm"
              className="shrink-0 text-xs"
              aria-pressed={view === 'history'}
              onClick={() => setView(view === 'history' ? 'read' : 'history')}
            >
              <History className="size-3" />
              {t('novels.history')}
            </Button>
          )}
          {path && view !== 'edit' && !readOnly && (
            <Button
              variant="secondary"
              size="sm"
              className="shrink-0 text-xs"
              aria-pressed={view === 'format'}
              onClick={() => setView(view === 'format' ? 'read' : 'format')}
            >
              <SpellCheck className="size-3" />
              {t('novels.format')}
            </Button>
          )}
          {canEdit && !readOnly && view !== 'edit' && path && (
            <Button
              variant="secondary"
              size="sm"
              className="shrink-0 text-xs"
              onClick={() => setView('edit')}
            >
              <Pencil className="size-3" />
              {t('novels.edit')}
            </Button>
          )}
        </div>
      </div>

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
        <Reader path={path} canEdit={canEdit && !readOnly} />
      )}

      <div className="mt-6 mb-[var(--fab-offset)] flex items-center justify-between">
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

      {/* Always-reachable back that climbs to the work's chapter list (its
          structural parent), not the browser's previous page — a chapter opened
          from search or an adjacent chapter still goes up to the chapter list. */}
      <BackButton fallback={`/novels/${encodeURIComponent(work)}`} toParent />
    </PageContainer>
  )
}
