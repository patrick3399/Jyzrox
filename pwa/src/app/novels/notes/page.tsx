'use client'

import { Suspense } from 'react'
import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import { NotebookText } from 'lucide-react'
import useSWR from 'swr'
import { api } from '@/lib/api'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { useScrollRestore } from '@/hooks/useScrollRestore'
import { BackButton } from '@/components/BackButton'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { EmptyState } from '@/components/EmptyState'
import { novelNoteHref } from '@/lib/novels'
import { PageContainer } from '@/components/layout/PageContainer'
import { PageHeader } from '@/components/layout/PageHeader'

const TYPES = ['character', 'location', 'event', 'item', 'concept'] as const

function noteFileName(path: string): string {
  return (path.split('/').pop() ?? path).replace(/\.md$/, '')
}

export default function NovelNotesPage() {
  // useSearchParams needs a Suspense boundary for static prerender.
  return (
    <Suspense fallback={null}>
      <NovelNotesContent />
    </Suspense>
  )
}

function NovelNotesContent() {
  useLocale()
  const router = useRouter()
  const searchParams = useSearchParams()
  // The type filter lives in the URL so leaving and coming back restores it.
  const type = searchParams?.get('type') ?? ''
  const setType = (next: string) =>
    router.replace(next ? `/novels/notes?type=${encodeURIComponent(next)}` : '/novels/notes')
  // Event notes carry a story_order — sorting by it yields the plot timeline.
  const sort = type === 'event' ? 'story_order' : ''

  const { data, isLoading } = useSWR(['novel-notes', type, sort], ([, ty, so]) =>
    api.novels.notes({ type: ty || undefined, sort: so || undefined }),
  )
  const notes = data?.notes ?? []
  useScrollRestore(`novel-scroll:notes:${type}`, !!data, { persist: true })

  return (
    <PageContainer variant="secondary">
      <div className="mx-auto max-w-3xl">
        <PageHeader title={t('novels.notes')} icon={<NotebookText className="size-6" />} />

        <div className="mb-4 flex items-center gap-2">
          <label htmlFor="note-type" className="text-sm text-vault-text-muted">
            {t('novels.filterByType')}
          </label>
          <select
            id="note-type"
            value={type}
            onChange={(e) => setType(e.target.value)}
            className="rounded-lg border border-vault-border bg-vault-card px-3 py-1.5 text-sm text-vault-text"
          >
            <option value="">{t('novels.allTypes')}</option>
            {TYPES.map((ty) => (
              <option key={ty} value={ty}>
                {t(`novels.noteType.${ty}`)}
              </option>
            ))}
          </select>
        </div>

        {isLoading ? (
          <LoadingSpinner />
        ) : notes.length === 0 ? (
          <EmptyState icon={NotebookText} title={t('novels.noNotes')} />
        ) : (
          <ul className="space-y-2">
            {notes.map((n) => (
              <li key={n.path}>
                <Link
                  href={novelNoteHref(n.path)}
                  className="flex items-center justify-between rounded-lg border border-vault-border bg-vault-card px-4 py-3 transition-colors hover:border-vault-accent"
                >
                  <span className="min-w-0">
                    <span className="block truncate font-medium text-vault-text">
                      {noteFileName(n.path)}
                    </span>
                    <span className="block truncate text-xs text-vault-text-muted">
                      {n.path.split('/')[0]} · {n.title}
                    </span>
                  </span>
                  {n.note_type && (
                    <span className="ml-2 shrink-0 text-xs text-vault-text-muted">
                      {t(`novels.noteType.${n.note_type}`)}
                    </span>
                  )}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
      <BackButton fallback="/novels" toParent />
    </PageContainer>
  )
}
