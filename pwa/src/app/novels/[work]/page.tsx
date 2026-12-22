'use client'

import { useMemo, useState } from 'react'
import Link from 'next/link'
import { useParams, useRouter } from 'next/navigation'
import { BookText, ArrowLeft, Check, Pencil, Plus, SpellCheck } from 'lucide-react'
import useSWR, { mutate } from 'swr'
import { api } from '@/lib/api'
import { NOVEL_READ_DONE_PCT, novelChapterHref, parseProgressPosition } from '@/lib/novels'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { useScrollRestore } from '@/hooks/useScrollRestore'
import { useProfile } from '@/hooks/useProfile'
import { hasRole } from '@/lib/pageRegistry'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { EmptyState } from '@/components/EmptyState'
import { BackButton } from '@/components/BackButton'
import { LazyNovelCreateDialog } from '@/components/LazyDialogs'
import { WorkCategorySection } from '@/components/novels/WorkCategorySection'
import { ChapterSummaryEditor } from '@/components/novels/ChapterSummaryEditor'
import { OutlineSection } from '@/components/novels/OutlineSection'
import { PageContainer } from '@/components/layout/PageContainer'
import { PageHeader } from '@/components/layout/PageHeader'
import { Button, buttonVariants } from '@/components/ui/button'

export default function NovelWorkPage() {
  useLocale()
  const params = useParams<{ work: string }>()
  const router = useRouter()
  const work = decodeURIComponent(params?.work ?? '')
  const { data, isLoading } = useSWR(work ? ['novel-chapters', work] : null, ([, w]) =>
    api.novels.listChapters(w),
  )
  const { data: profile } = useProfile()
  const canEdit = hasRole(profile?.role, 'member')
  const [showCreate, setShowCreate] = useState(false)
  const [editingSummary, setEditingSummary] = useState<string | null>(null)
  const [lintOn, setLintOn] = useState(false)
  const { data: lint } = useSWR(lintOn && work ? ['novel-lint-work', work] : null, ([, w]) =>
    api.novels.lintWork(w as string),
  )
  const issueCounts = useMemo(
    () => new Map((lint?.files ?? []).map((f) => [f.path, f.issues.length])),
    [lint],
  )
  const chapters = useMemo(() => data?.chapters ?? [], [data?.chapters])
  const { data: progress } = useSWR(work ? ['novel-progress', work] : null, ([, w]) =>
    api.novels.listProgress(w),
  )
  // path -> pct (undefined for legacy positions without a percentage).
  const pctByPath = useMemo(() => {
    const m = new Map<string, number | undefined>()
    for (const i of progress?.items ?? []) m.set(i.path, parseProgressPosition(i.position).pct)
    return m
  }, [progress])
  // Resume point: the most recently read main-list chapter, or the one after it once done.
  const continueTarget = useMemo(() => {
    const index = new Map(chapters.map((c, i) => [c.path, i]))
    const latest = [...(progress?.items ?? [])]
      .filter((i) => index.has(i.path))
      .sort((a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0))[0]
    if (!latest) return null
    const idx = index.get(latest.path) ?? 0
    const pct = parseProgressPosition(latest.position).pct
    const done = pct !== undefined && pct >= NOVEL_READ_DONE_PCT
    return chapters[done ? idx + 1 : idx] ?? null
  }, [progress, chapters])
  useScrollRestore(`novel-scroll:work:${work}`, !!data, { persist: true })
  const categories = data?.categories
  const hasAnyCategory = categories ? Object.values(categories).some((n) => n > 0) : false

  return (
    <PageContainer variant="secondary">
      <Link
        href="/novels"
        className="mb-4 inline-flex items-center gap-1 text-sm text-vault-text-muted hover:text-vault-text"
      >
        <ArrowLeft className="size-4" />
        {t('novels.works')}
      </Link>
      <PageHeader
        title={work}
        icon={<BookText className="size-6" />}
        actions={
          <div className="flex shrink-0 items-center gap-2">
            {continueTarget && (
              <Link
                href={novelChapterHref(work, continueTarget.name, continueTarget.path)}
                data-testid="continue-reading"
                title={continueTarget.title ?? continueTarget.name}
                className={buttonVariants({ variant: 'primary', size: 'md' })}
              >
                {t('novels.continueReading')}
              </Link>
            )}
            {/* Linting reads every chapter, so it is opt-in rather than automatic. */}
            <Button
              variant="secondary"
              size="md"
              className="shrink-0"
              aria-pressed={lintOn}
              onClick={() => setLintOn((v) => !v)}
            >
              <SpellCheck className="size-4" />
              {t('novels.checkFormat')}
            </Button>
            {canEdit && (
              <Button
                variant="secondary"
                size="md"
                className="shrink-0"
                onClick={() => setShowCreate(true)}
              >
                <Plus className="size-4" />
                {t('novels.newChapter')}
              </Button>
            )}
          </div>
        }
      />

      {isLoading ? (
        <LoadingSpinner />
      ) : chapters.length === 0 && !hasAnyCategory ? (
        <EmptyState icon={BookText} title={t('novels.noWorks')} />
      ) : (
        <ul className="flex flex-col gap-1">
          {chapters.map((c) => (
            <li
              key={c.path}
              className="rounded-lg border border-vault-border bg-vault-card transition-colors hover:border-vault-accent"
            >
              <div className="flex items-center gap-2 px-4 py-3">
                <Link href={novelChapterHref(work, c.name, c.path)} className="min-w-0 flex-1">
                  <span className="block truncate font-medium text-vault-text">
                    {c.title ?? c.name}
                  </span>
                  {c.title && (
                    <span
                      data-testid={`chapter-stem-${c.name}`}
                      className="block truncate text-xs text-vault-text-muted"
                    >
                      {c.name}
                    </span>
                  )}
                  {c.summary && (
                    <span className="block truncate text-xs text-vault-text-muted">
                      {c.summary}
                    </span>
                  )}
                </Link>
                {pctByPath.has(c.path) && (
                  <ProgressBadge name={c.name} pct={pctByPath.get(c.path)} />
                )}
                {lintOn && issueCounts.has(c.path) && (
                  <span
                    data-testid={`lint-count-${c.name}`}
                    className={`shrink-0 rounded px-1.5 py-0.5 text-xs ${
                      issueCounts.get(c.path)
                        ? 'bg-amber-500/15 text-amber-500'
                        : 'text-vault-text-muted'
                    }`}
                  >
                    {t('novels.formatIssueCount', { count: issueCounts.get(c.path) ?? 0 })}
                  </span>
                )}
                <span className="shrink-0 text-xs text-vault-text-muted">
                  {t('novels.charCount', { count: c.chars.toLocaleString() })}
                </span>
                {canEdit && (
                  <Button
                    variant="secondary"
                    size="icon-sm"
                    className="shrink-0"
                    aria-label={t('novels.editSummary')}
                    title={t('novels.editSummary')}
                    onClick={() => setEditingSummary(editingSummary === c.path ? null : c.path)}
                  >
                    <Pencil className="size-3" />
                  </Button>
                )}
              </div>
              {editingSummary === c.path && (
                <ChapterSummaryEditor
                  path={c.path}
                  initial={c.summary}
                  onSaved={() => {
                    setEditingSummary(null)
                    mutate(['novel-chapters', work])
                  }}
                  onCancel={() => setEditingSummary(null)}
                />
              )}
            </li>
          ))}
        </ul>
      )}

      <OutlineSection work={work} />

      {categories &&
        (['extra', 'draft', 'reference', 'scrap'] as const).map((cat) => (
          <WorkCategorySection key={cat} work={work} category={cat} count={categories[cat]} />
        ))}

      {showCreate && (
        <LazyNovelCreateDialog
          mode="chapter"
          work={work}
          onClose={() => setShowCreate(false)}
          onCreated={(createdWork, chapter, path) => {
            setShowCreate(false)
            mutate(['novel-chapters', work])
            router.push(novelChapterHref(createdWork, chapter, path))
          }}
        />
      )}

      <BackButton fallback="/novels" toParent />
    </PageContainer>
  )
}

function ProgressBadge({ name, pct }: { name: string; pct?: number }) {
  const done = pct !== undefined && pct >= NOVEL_READ_DONE_PCT
  return (
    <span
      data-testid={`chapter-progress-${name}`}
      className={`inline-flex shrink-0 items-center gap-1 text-xs ${
        done ? 'text-vault-success' : 'text-vault-text-muted'
      }`}
    >
      {done && <Check className="size-3" />}
      {done
        ? t('novels.progressRead')
        : !pct
          ? t('novels.progressStarted')
          : t('novels.progressPercent', { pct })}
    </span>
  )
}
