'use client'

import { useState, useMemo, useEffect, Suspense } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import { Users, RefreshCw } from 'lucide-react'
import { useArtistSources, useInfiniteArtists } from '@/hooks/useArtists'
import { VirtualGrid } from '@/components/VirtualGrid'
import { estimateArtistRowHeight } from '@/lib/gridRowHeight'
import { t } from '@/lib/i18n'
import { useLocale } from '@/components/LocaleProvider'
import { useGridKeyboard } from '@/hooks/useGridKeyboard'
import { useScrollRestore } from '@/hooks/useScrollRestore'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { AppImage } from '@/components/AppImage'
import { getSourceStyle } from '@/lib/galleryUtils'
import { useInfiniteFollowedArtists, useCheckArtistUpdates } from '@/hooks/useFollowedArtists'
import { toast } from 'sonner'
import { PageContainer } from '@/components/layout/PageContainer'
import { PageHeader } from '@/components/layout/PageHeader'
import { Button } from '@/components/ui/button'

// Column count inferred from CSS breakpoints:
// grid-cols-3 sm:4 md:5 lg:7 xl:8 2xl:10
function getColCount(): number {
  if (typeof window === 'undefined') return 3
  const w = window.innerWidth
  if (w >= 1536) return 10
  if (w >= 1280) return 8
  if (w >= 1024) return 7
  if (w >= 768) return 5
  if (w >= 640) return 4
  return 3
}

const DEFAULT_ARTIST_SORT = 'gallery_count' as const

function ArtistsPageInner() {
  useLocale()
  const router = useRouter()
  const searchParams = useSearchParams()

  const [viewMode, setViewMode] = useState<'all' | 'followed'>('all')
  const {
    artists: followedArtists,
    total: followedTotal,
    isLoading: followedLoading,
    isLoadingMore: followedLoadingMore,
    isReachingEnd: followedReachingEnd,
    loadMore: loadMoreFollowed,
  } = useInfiniteFollowedArtists({ limit: 48 })
  const { trigger: checkUpdates, isMutating: isChecking } = useCheckArtistUpdates()

  const [query, setQuery] = useState(searchParams.get('q') ?? '')
  const [debouncedQuery, setDebouncedQuery] = useState(searchParams.get('q') ?? '')
  const [source, setSource] = useState(searchParams.get('source') ?? '')
  const [sort, setSort] = useState<'latest' | 'gallery_count' | 'total_pages'>(
    (searchParams.get('sort') as 'latest' | 'gallery_count' | 'total_pages') ?? DEFAULT_ARTIST_SORT,
  )
  const limit = 48

  // Derived col count for keyboard nav
  const [colCount, setColCount] = useState(getColCount)
  useEffect(() => {
    const onResize = () => setColCount(getColCount())
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  const debounceRef = useMemo(() => ({ timer: null as ReturnType<typeof setTimeout> | null }), [])
  const handleSearch = (val: string) => {
    setQuery(val)
    if (debounceRef.timer) clearTimeout(debounceRef.timer)
    debounceRef.timer = setTimeout(() => {
      setDebouncedQuery(val)
    }, 300)
  }

  const {
    artists,
    isLoading,
    isLoadingMore,
    isReachingEnd,
    loadMore: loadMoreArtists,
  } = useInfiniteArtists({
    q: debouncedQuery || undefined,
    source: source || undefined,
    sort,
    limit,
  })

  // The active filter stays listed even when the library does not report it (still
  // loading, or its last gallery is gone); otherwise the select would claim "All".
  const { data: sourceData } = useArtistSources()
  const sourceOptions = useMemo(() => {
    const sources = sourceData?.sources ?? []
    return source && !sources.includes(source) ? [...sources, source] : sources
  }, [sourceData, source])

  // URL sync
  useEffect(() => {
    const params = new URLSearchParams()
    if (query) params.set('q', query)
    if (source) params.set('source', source)
    if (sort !== DEFAULT_ARTIST_SORT) params.set('sort', sort)
    const qs = params.toString()
    router.replace(qs ? `/artists?${qs}` : '/artists', { scroll: false })
  }, [query, source, sort, router])

  // Scroll restoration
  const isReady = artists.length > 0
  const { saveScroll } = useScrollRestore('artists_scrollY', isReady)

  // Grid keyboard navigation
  const { focusedIndex } = useGridKeyboard({
    totalItems: artists.length,
    colCount,
    onEnter: (i) => {
      saveScroll()
      router.push(`/artists/${encodeURIComponent(artists[i].artist_id)}`)
    },
    enabled: viewMode === 'all' && artists.length > 0,
  })

  // Focus the card element when focusedIndex changes
  useEffect(() => {
    if (focusedIndex == null) return
    const el = document.querySelector<HTMLElement>(`[data-grid-index="${focusedIndex}"]`)
    el?.focus()
  }, [focusedIndex])

  return (
    <div className="space-y-6">
      <PageHeader title={t('artists.title')} spacing="none" />

      {/* View Mode Tabs */}
      <div className="flex items-center gap-2 flex-wrap">
        <div className="flex gap-1 bg-vault-card border border-vault-border rounded-lg p-1">
          <button
            onClick={() => setViewMode('all')}
            className={`px-4 py-2 rounded-md text-sm font-medium transition-colors ${
              viewMode === 'all'
                ? 'bg-vault-accent text-white'
                : 'text-vault-text-secondary hover:text-vault-text'
            }`}
          >
            {t('artists.viewAll')}
          </button>
          <button
            onClick={() => setViewMode('followed')}
            className={`px-4 py-2 rounded-md text-sm font-medium transition-colors ${
              viewMode === 'followed'
                ? 'bg-vault-accent text-white'
                : 'text-vault-text-secondary hover:text-vault-text'
            }`}
          >
            {t('artists.viewFollowed')}
            {followedTotal ? (
              <span className="ml-2 px-1.5 py-0.5 text-xs rounded-full bg-vault-accent/20 text-vault-accent">
                {followedTotal}
              </span>
            ) : null}
          </button>
        </div>

        {viewMode === 'followed' && (
          <Button
            variant="primary"
            size="sm"
            onClick={async () => {
              try {
                await checkUpdates()
                toast.success(t('artists.updatesChecked'))
              } catch {
                toast.error(t('common.error'))
              }
            }}
            disabled={isChecking}
          >
            <RefreshCw size={14} className={isChecking ? 'animate-spin' : ''} />
            {isChecking ? t('artists.checkingUpdates') : t('artists.checkUpdates')}
          </Button>
        )}
      </div>

      {viewMode === 'all' && (
        <>
          {/* Filters */}
          <div className="flex flex-wrap gap-3">
            <input
              type="text"
              value={query}
              onChange={(e) => handleSearch(e.target.value)}
              placeholder={t('artists.searchPlaceholder')}
              className="flex-1 min-w-[200px] px-3 py-2 bg-vault-input border border-vault-border rounded-lg text-sm text-vault-text placeholder:text-vault-text-secondary focus:outline-none focus:ring-1 focus:ring-vault-accent"
            />
            <select
              aria-label={t('library.source')}
              value={source}
              onChange={(e) => {
                setSource(e.target.value)
              }}
              className="px-3 py-2 bg-vault-input border border-vault-border rounded-lg text-sm text-vault-text focus:outline-none focus:ring-1 focus:ring-vault-accent"
            >
              <option value="">{t('common.all')}</option>
              {sourceOptions.map((value) => (
                <option key={value} value={value}>
                  {getSourceStyle({ source: value, import_mode: null }).label}
                </option>
              ))}
            </select>
            <select
              value={sort}
              onChange={(e) => {
                setSort(e.target.value as typeof sort)
              }}
              className="px-3 py-2 bg-vault-input border border-vault-border rounded-lg text-sm text-vault-text focus:outline-none focus:ring-1 focus:ring-vault-accent"
            >
              <option value="latest">{t('artists.sortLatest')}</option>
              <option value="gallery_count">{t('artists.sortGalleryCount')}</option>
              <option value="total_pages">{t('artists.sortTotalPages')}</option>
            </select>
          </div>

          {/* Grid */}
          {isLoading ? (
            <div className="text-center py-12 text-vault-text-secondary">{t('common.loading')}</div>
          ) : !artists.length ? (
            <div className="text-center py-12 text-vault-text-secondary">
              {t('artists.noArtists')}
            </div>
          ) : (
            <VirtualGrid
              items={artists}
              columns={{ base: 3, sm: 4, md: 5, lg: 7, xl: 8, xxl: 10 }}
              gap={8}
              estimateHeight={estimateArtistRowHeight}
              measureRows={false}
              focusedIndex={focusedIndex}
              onColCountChange={setColCount}
              onLoadMore={loadMoreArtists}
              hasMore={!isReachingEnd}
              isLoading={isLoadingMore}
              renderItem={(a, index) => (
                <button
                  data-grid-index={index}
                  tabIndex={0}
                  onClick={() => {
                    saveScroll()
                    router.push(`/artists/${encodeURIComponent(a.artist_id)}`)
                  }}
                  className="w-full bg-vault-card border border-vault-border rounded-xl overflow-hidden hover:border-vault-accent/50 hover:shadow-lg transition-all text-left group focus:outline-none focus:ring-2 focus:ring-vault-accent focus:ring-offset-1 focus:ring-offset-vault-bg"
                >
                  <div className="aspect-square bg-vault-bg relative overflow-hidden">
                    {a.cover_thumb ? (
                      <AppImage
                        src={a.cover_thumb}
                        alt={a.artist_name}
                        className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                        loading="lazy"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center">
                        <Users size={48} className="text-vault-text-secondary/30" />
                      </div>
                    )}
                    {(() => {
                      const s = getSourceStyle({ source: a.source, import_mode: null })
                      return (
                        <span
                          className={`absolute top-2 right-2 px-1.5 py-0.5 rounded border text-[10px] font-bold uppercase backdrop-blur-sm ${s.className}`}
                        >
                          {s.label}
                        </span>
                      )
                    })()}
                  </div>
                  <div className="p-3 space-y-1">
                    <p className="font-medium text-sm text-vault-text truncate">
                      {a.artist_name || a.artist_id}
                    </p>
                    <p className="text-xs text-vault-text-secondary truncate">
                      {t('artists.galleryCount', { count: String(a.gallery_count) })}
                      {' · '}
                      {t('artists.totalPages', { count: String(a.total_pages) })}
                    </p>
                  </div>
                </button>
              )}
            />
          )}
        </>
      )}

      {viewMode === 'followed' && (
        <>
          {followedLoading ? (
            <div className="text-center py-12 text-vault-text-secondary">{t('common.loading')}</div>
          ) : !followedArtists.length ? (
            <div className="flex flex-col items-center py-16 gap-3 text-vault-text-secondary">
              <Users size={48} className="opacity-30" />
              <p>{t('artists.noFollowed')}</p>
            </div>
          ) : (
            <VirtualGrid
              items={followedArtists}
              columns={{ base: 2, sm: 3, md: 4, lg: 5, xl: 6 }}
              gap={16}
              estimateHeight={estimateArtistRowHeight}
              measureRows={false}
              onLoadMore={loadMoreFollowed}
              hasMore={!followedReachingEnd}
              isLoading={followedLoadingMore}
              renderItem={(a) => (
                <button
                  onClick={() => router.push(`/artists/${encodeURIComponent(a.artist_id)}`)}
                  className="w-full bg-vault-card border border-vault-border rounded-xl overflow-hidden hover:border-vault-accent/50 hover:shadow-lg transition-all text-left group focus:outline-none focus:ring-2 focus:ring-vault-accent focus:ring-offset-1 focus:ring-offset-vault-bg"
                >
                  <div className="aspect-square bg-vault-bg relative overflow-hidden">
                    {a.cover_thumb || a.artist_avatar ? (
                      <AppImage
                        src={a.cover_thumb || a.artist_avatar || ''}
                        alt={a.artist_name ?? a.artist_id}
                        className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                        loading="lazy"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center">
                        <Users size={48} className="text-vault-text-secondary/30" />
                      </div>
                    )}
                    {(() => {
                      const s = getSourceStyle({ source: a.source, import_mode: null })
                      return (
                        <span
                          className={`absolute top-2 right-2 px-1.5 py-0.5 rounded border text-[10px] font-bold uppercase backdrop-blur-sm ${s.className}`}
                        >
                          {s.label}
                        </span>
                      )
                    })()}
                    {a.auto_download && (
                      <span className="absolute bottom-2 right-2 px-1.5 py-0.5 rounded text-[10px] font-bold bg-green-500/20 text-green-400 border border-green-500/30">
                        {t('artists.autoDownload')}
                      </span>
                    )}
                  </div>
                  <div className="p-3 space-y-1">
                    <p className="font-medium text-sm text-vault-text truncate">
                      {a.artist_name || a.artist_id}
                    </p>
                    <p className="text-xs text-vault-text-secondary truncate">
                      {a.last_checked_at
                        ? t('artists.lastChecked', {
                            date: new Date(a.last_checked_at).toLocaleDateString(),
                          })
                        : t('artists.neverChecked')}
                    </p>
                  </div>
                </button>
              )}
            />
          )}
        </>
      )}
    </div>
  )
}

export default function ArtistsPage() {
  return (
    <PageContainer>
      <Suspense
        fallback={
          <div className="flex items-center justify-center min-h-[60vh]">
            <LoadingSpinner size="lg" />
          </div>
        }
      >
        <ArtistsPageInner />
      </Suspense>
    </PageContainer>
  )
}
