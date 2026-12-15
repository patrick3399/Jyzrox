'use client'

import { Suspense, useState } from 'react'
import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import { ArrowLeft, Search } from 'lucide-react'
import useSWR from 'swr'
import { api } from '@/lib/api'
import { novelChapterHref } from '@/lib/novels'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { useScrollRestore } from '@/hooks/useScrollRestore'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { BackButton } from '@/components/BackButton'
import { CATEGORY_LABEL_KEYS, type WorkCategory } from '@/components/novels/WorkCategorySection'
import { PageContainer } from '@/components/layout/PageContainer'
import { Button } from '@/components/ui/button'

function hitHref(path: string, category: string | undefined, line: number): string {
  const parts = path.split('/')
  const work = parts[0] ?? ''
  const chapter = (parts[parts.length - 1] ?? '').replace(/\.(md|txt)$/, '')
  // hit.line is 0-based; the reader wants the 1-based source line.
  return novelChapterHref(work, chapter, path, category, line + 1)
}

function isWorkCategoryKey(value: string): value is WorkCategory {
  return value in CATEGORY_LABEL_KEYS
}

export default function NovelSearchPage() {
  // useSearchParams needs a Suspense boundary for static prerender.
  return (
    <Suspense fallback={null}>
      <NovelSearchContent />
    </Suspense>
  )
}

function NovelSearchContent() {
  useLocale()
  const router = useRouter()
  const searchParams = useSearchParams()
  // The query lives in the URL so leaving and coming back restores it.
  const query = searchParams?.get('q') ?? ''
  const [input, setInput] = useState(query)
  const { data, isLoading } = useSWR(query ? ['novel-search', query] : null, ([, q]) =>
    api.novels.search(q as string),
  )
  const hits = data?.hits ?? []
  useScrollRestore(`novel-scroll:search:${query}`, !!query && !!data, { persist: true })

  return (
    <PageContainer variant="secondary">
      <Link
        href="/novels"
        className="mb-4 inline-flex items-center gap-1 text-sm text-vault-text-muted hover:text-vault-text"
      >
        <ArrowLeft className="size-4" />
        {t('novels.works')}
      </Link>

      <form
        className="mb-4 flex gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          const q = input.trim()
          router.replace(q ? `/novels/search?q=${encodeURIComponent(q)}` : '/novels/search')
        }}
      >
        <input
          type="search"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder={t('novels.searchPlaceholder')}
          className="flex-1 rounded-lg border border-vault-border bg-vault-input px-3 py-2 text-sm text-vault-text"
        />
        <Button variant="primary" size="md" type="submit">
          <Search className="size-4" />
          {t('novels.search')}
        </Button>
      </form>

      {isLoading ? (
        <LoadingSpinner />
      ) : query && hits.length === 0 ? (
        <p className="py-10 text-center text-vault-text-muted">{t('novels.noResults')}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {hits.map((hit, i) => (
            <li key={`${hit.path}-${hit.line}-${i}`}>
              <Link
                href={hitHref(hit.path, hit.category, hit.line)}
                className="block rounded-lg border border-vault-border bg-vault-card px-3 py-2 hover:border-vault-accent"
              >
                <span className="flex items-center text-xs text-vault-text-muted">
                  {hit.path}:{hit.line + 1}
                  {hit.category && hit.category !== 'main' && isWorkCategoryKey(hit.category) && (
                    <span className="ml-2 shrink-0 rounded border border-vault-border px-1.5 py-0.5 text-[10px] text-vault-text-muted">
                      {t(CATEGORY_LABEL_KEYS[hit.category])}
                    </span>
                  )}
                </span>
                <span className="block truncate text-sm text-vault-text">{hit.text}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}

      <BackButton fallback="/novels" toParent />
    </PageContainer>
  )
}
