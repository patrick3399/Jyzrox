'use client'

import { useMemo, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { BookText, NotebookText, Play, Plus, Search, Share2 } from 'lucide-react'
import useSWR, { mutate } from 'swr'
import { api } from '@/lib/api'
import { novelChapterHref } from '@/lib/novels'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { useScrollRestore } from '@/hooks/useScrollRestore'
import { useProfile } from '@/hooks/useProfile'
import { hasRole } from '@/lib/pageRegistry'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { EmptyState } from '@/components/EmptyState'
import { RepoStatusBar } from '@/components/novels/RepoStatusBar'
import { LazyNovelCreateDialog } from '@/components/LazyDialogs'
import { PageContainer } from '@/components/layout/PageContainer'
import { PageHeader } from '@/components/layout/PageHeader'
import { Button } from '@/components/ui/button'

export default function NovelsPage() {
  useLocale()
  const router = useRouter()
  const { data, isLoading } = useSWR('novel-works', () => api.novels.listWorks())
  const { data: profile } = useProfile()
  const canEdit = hasRole(profile?.role, 'member')
  const [showCreate, setShowCreate] = useState(false)
  const { data: progress } = useSWR('novel-progress-all', () => api.novels.listProgress())
  const works = data?.works ?? []
  // Most recently read file per work (a work's files live under `<work>/`).
  const lastRead = useMemo(() => {
    const items = [...(progress?.items ?? [])].sort((a, b) =>
      a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0,
    )
    const map = new Map<string, string>()
    for (const w of data?.works ?? []) {
      const hit = items.find((i) => i.path.startsWith(`${w.name}/`))
      if (hit) map.set(w.name, hit.path)
    }
    return map
  }, [progress, data?.works])
  useScrollRestore('novel-scroll:works', works.length > 0, { persist: true })

  const goToChapter = (work: string, chapter: string, path: string) => {
    router.push(novelChapterHref(work, chapter, path))
  }

  return (
    <PageContainer variant="secondary">
      <PageHeader
        title={t('novels.title')}
        icon={<BookText className="size-6" />}
        actions={
          <div className="flex flex-wrap items-center justify-end gap-2">
            {canEdit && (
              <Button
                variant="secondary"
                size="md"
                onClick={() => setShowCreate(true)}
                aria-label={t('novels.newWork')}
                title={t('novels.newWork')}
              >
                <Plus className="size-4 shrink-0" />
                <span className="hidden sm:inline">{t('novels.newWork')}</span>
              </Button>
            )}
            <Link
              href="/novels/graph"
              aria-label={t('novels.graph')}
              title={t('novels.graph')}
              className="inline-flex items-center gap-1 rounded-lg border border-vault-border px-3 py-2 text-sm text-vault-text-muted hover:border-vault-accent hover:text-vault-text"
            >
              <Share2 className="size-4 shrink-0" />
              <span className="hidden sm:inline">{t('novels.graph')}</span>
            </Link>
            <Link
              href="/novels/notes"
              aria-label={t('novels.notes')}
              title={t('novels.notes')}
              className="inline-flex items-center gap-1 rounded-lg border border-vault-border px-3 py-2 text-sm text-vault-text-muted hover:border-vault-accent hover:text-vault-text"
            >
              <NotebookText className="size-4 shrink-0" />
              <span className="hidden sm:inline">{t('novels.notes')}</span>
            </Link>
            <Link
              href="/novels/search"
              aria-label={t('novels.search')}
              title={t('novels.search')}
              className="inline-flex items-center gap-1 rounded-lg border border-vault-border px-3 py-2 text-sm text-vault-text-muted hover:border-vault-accent hover:text-vault-text"
            >
              <Search className="size-4 shrink-0" />
              <span className="hidden sm:inline">{t('novels.search')}</span>
            </Link>
          </div>
        }
      />

      <RepoStatusBar />

      {isLoading ? (
        <LoadingSpinner />
      ) : works.length === 0 ? (
        <EmptyState icon={BookText} title={t('novels.noWorks')} />
      ) : (
        <ul className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {works.map((w) => {
            const lastPath = lastRead.get(w.name)
            const stem = lastPath
              ? (lastPath.split('/').pop() ?? lastPath).replace(/\.(md|txt)$/, '')
              : ''
            return (
              <li key={w.name} className="flex items-stretch gap-2">
                <Link
                  href={`/novels/${encodeURIComponent(w.name)}`}
                  className="flex min-w-0 flex-1 items-center justify-between rounded-lg border border-vault-border bg-vault-card px-4 py-3 transition-colors hover:border-vault-accent"
                >
                  <span className="min-w-0">
                    <span className="block truncate font-medium text-vault-text">{w.name}</span>
                    {lastPath && (
                      <span className="block truncate text-xs text-vault-text-muted">
                        {t('novels.lastRead', { chapter: stem })}
                      </span>
                    )}
                  </span>
                  <span className="ml-2 shrink-0 text-sm text-vault-text-muted">
                    {t('novels.chapterCount', { count: w.chapter_count })}
                  </span>
                </Link>
                {lastPath && (
                  <Link
                    href={novelChapterHref(w.name, stem, lastPath)}
                    data-testid={`continue-${w.name}`}
                    aria-label={t('novels.continueReadingWork', { work: w.name })}
                    title={t('novels.continueReadingWork', { work: w.name })}
                    className="flex shrink-0 items-center rounded-lg border border-vault-border bg-vault-card px-3 text-vault-accent transition-colors hover:border-vault-accent"
                  >
                    <Play className="size-4" />
                  </Link>
                )}
              </li>
            )
          })}
        </ul>
      )}

      {showCreate && (
        <LazyNovelCreateDialog
          mode="work"
          onClose={() => setShowCreate(false)}
          onCreated={(work, chapter, path) => {
            setShowCreate(false)
            mutate('novel-works')
            goToChapter(work, chapter, path)
          }}
        />
      )}
    </PageContainer>
  )
}
