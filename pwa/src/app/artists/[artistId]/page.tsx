'use client'

import { useState, useEffect, useSyncExternalStore } from 'react'
import { useParams, useRouter } from 'next/navigation'
import { Grid, Image as ImageIcon, BookOpen, Users, Heart, Download } from 'lucide-react'
import { BackButton } from '@/components/BackButton'
import { useArtistSummary, useArtistImages } from '@/hooks/useArtists'
import { useInfiniteLibraryGalleries } from '@/hooks/useGalleries'
import { useGridKeyboard } from '@/hooks/useGridKeyboard'
import { Pagination } from '@/components/Pagination'
import { VirtualGrid } from '@/components/VirtualGrid'
import { estimateArtistGalleryRowHeight } from '@/lib/gridRowHeight'
import { AppImage } from '@/components/AppImage'
import { t } from '@/lib/i18n'
import { galleryHref } from '@/lib/galleryRoutes'
import { useLocale } from '@/components/LocaleProvider'
import {
  useFollowedArtists,
  useFollowArtist,
  useUnfollowArtist,
  usePatchFollow,
} from '@/hooks/useFollowedArtists'
import { toast } from 'sonner'
import { PageContainer } from '@/components/layout/PageContainer'
import { Button } from '@/components/ui/button'
import { sourceColorClass, sourceDisplayName } from '@/lib/sourceStyle'
import {
  ARTIST_SORTS,
  artistReaderHref,
  parseArtistOrder,
  parseStoredArtistOrder,
  readStoredArtistOrder,
  storeArtistOrder,
} from '@/lib/artistOrder'
import type { ArtistOrder, ArtistSort } from '@/lib/types'

function getGalleryColCount() {
  if (typeof window === 'undefined') return 4
  const w = window.innerWidth
  if (w >= 1536) return 12
  if (w >= 1280) return 10
  if (w >= 1024) return 8
  if (w >= 768) return 6
  if (w >= 640) return 5
  return 4
}

type ViewTab = 'galleries' | 'images'

const GALLERY_PAGE_SIZE = 48
const IMAGE_PAGE_SIZE = 40

const SORT_LABELS: Record<ArtistSort, () => string> = {
  posted_at: () => t('artists.sortPostedDate'),
  title: () => t('artists.sortTitle'),
  added_at: () => t('artists.sortDateAdded'),
}

/** Keeps the grid's window shortcuts off the keys a focused control uses itself. */
function keepKeysInControl(e: React.KeyboardEvent) {
  if (e.key === 'Enter' || e.key.startsWith('Arrow')) e.stopPropagation()
}

// The stored order is only read, never watched: this page is its only writer.
const subscribeToNothing = () => () => {}

/** The viewer's artist page order, remembered in localStorage. */
function useArtistOrder() {
  // The server snapshot is "nothing stored", so hydration matches the server
  // HTML and the stored order is applied right after it.
  const stored = useSyncExternalStore(subscribeToNothing, readStoredArtistOrder, () => null)
  // Held in state too, so a choice still applies when storage cannot be written.
  const [chosen, setChosen] = useState<ArtistOrder | null>(null)
  const order = chosen ?? parseStoredArtistOrder(stored)
  const setOrder = (next: ArtistOrder) => {
    setChosen(next)
    storeArtistOrder(next)
  }
  return [order, setOrder] as const
}

function ArtistDetailPageInner() {
  useLocale()
  const router = useRouter()
  const params = useParams()
  const rawArtistId = Array.isArray(params.artistId) ? params.artistId[0] : params.artistId
  const artistId = decodeURIComponent(rawArtistId ?? '')

  const [activeTab, setActiveTab] = useState<ViewTab>('galleries')
  const [imagePage, setImagePage] = useState(0)
  const [order, setOrder] = useArtistOrder()
  const [colCount, setColCount] = useState(getGalleryColCount)

  useEffect(() => {
    const handler = () => setColCount(getGalleryColCount())
    window.addEventListener('resize', handler)
    return () => window.removeEventListener('resize', handler)
  }, [])

  const { data: summary, isLoading: summaryLoading } = useArtistSummary(artistId)

  const { data: followedData } = useFollowedArtists()
  const { trigger: followArtist, isMutating: isFollowing } = useFollowArtist()
  const { trigger: unfollowArtist, isMutating: isUnfollowing } = useUnfollowArtist()
  const { trigger: patchFollow } = usePatchFollow()

  const followEntry = followedData?.artists?.find((a) => a.artist_id === artistId)
  const isFollowed = !!followEntry

  const {
    galleries,
    isLoading: galleriesLoading,
    isLoadingMore: galleriesLoadingMore,
    isReachingEnd: galleriesReachingEnd,
    loadMore: loadMoreGalleries,
  } = useInfiniteLibraryGalleries({
    artist: artistId,
    limit: GALLERY_PAGE_SIZE,
    sort: order.sort,
    dir: order.dir,
  })

  // Also keys the grid: VirtualGrid asks for more once per item count, so a
  // cached order with the same count would inherit that closed gate.
  const orderKey = `${order.sort}:${order.dir}`

  const { focusedIndex } = useGridKeyboard({
    totalItems: galleries.length,
    colCount,
    onEnter: (i) => {
      const g = galleries[i]
      if (g) router.push(galleryHref(g.source, g.source_id))
    },
    enabled: activeTab === 'galleries',
    resetKey: orderKey,
  })

  const {
    data: imagesData,
    isLoading: imagesLoading,
    isValidating: imagesValidating,
  } = useArtistImages(artistId, {
    page: imagePage,
    limit: IMAGE_PAGE_SIZE,
    sort: order.sort,
    dir: order.dir,
  })

  const changeOrder = (next: ArtistOrder) => {
    setOrder(next)
    setImagePage(0)
  }

  const handleReadAll = () => {
    router.push(artistReaderHref(artistId, order))
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-start gap-4">
        <BackButton fallback="/artists" />

        <div className="flex-1 min-w-0">
          {summaryLoading ? (
            <div className="h-8 w-48 bg-vault-card rounded animate-pulse" />
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-2xl font-bold text-vault-text truncate">
                {summary?.artist_name || artistId}
              </h1>
              {summary?.source && (
                <span
                  className={`px-2 py-0.5 rounded-full border text-[10px] font-bold uppercase ${sourceColorClass(summary.source)}`}
                >
                  {sourceDisplayName(summary.source)}
                </span>
              )}
            </div>
          )}

          {summary && (
            <p className="text-sm text-vault-text-secondary mt-1">
              {t('artists.galleryCount', { count: String(summary.gallery_count) })}
              {' · '}
              {t('artists.totalPages', { count: String(summary.total_pages) })}
              {' · '}
              {t('artists.totalImages', { count: String(summary.total_images) })}
            </p>
          )}
        </div>

        <Button variant="primary" size="md" onClick={handleReadAll} className="shrink-0">
          <BookOpen size={16} />
          {t('artists.readAll')}
        </Button>

        {/* Follow/Unfollow button */}
        <Button
          variant={isFollowed ? 'ghost' : 'primary'}
          size="md"
          onClick={async () => {
            try {
              if (isFollowed) {
                await unfollowArtist({ artistId, source: followEntry?.source ?? 'local' })
                toast.success(t('artists.unfollowSuccess', { name: artistId }))
              } else {
                await followArtist({
                  source: summary?.source ?? 'local',
                  artist_id: artistId,
                  artist_name: summary?.artist_name ?? artistId,
                })
                toast.success(t('artists.followSuccess', { name: artistId }))
              }
            } catch {
              toast.error(t('common.error'))
            }
          }}
          disabled={isFollowing || isUnfollowing}
          className={`shrink-0 ${
            isFollowed
              ? 'bg-vault-accent/20 text-vault-accent hover:bg-red-500/20 hover:text-red-400'
              : ''
          }`}
        >
          <Heart size={14} className={isFollowed ? 'fill-current' : ''} />
          {isFollowed ? t('artists.following') : t('artists.follow')}
        </Button>

        {/* Auto-download toggle when followed */}
        {isFollowed && (
          <button
            onClick={async () => {
              try {
                await patchFollow({
                  artistId,
                  data: { auto_download: !followEntry.auto_download },
                  source: followEntry.source,
                })
                toast.success(
                  followEntry.auto_download
                    ? t('artists.autoDownloadOff')
                    : t('artists.autoDownloadOn'),
                )
              } catch {
                toast.error(t('common.error'))
              }
            }}
            className={`flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-medium transition-colors shrink-0 ${
              followEntry.auto_download
                ? 'bg-green-500/20 text-green-400'
                : 'bg-vault-accent text-vault-text-muted'
            }`}
          >
            <Download size={12} />
            {t('artists.autoDownload')}
          </button>
        )}
      </div>

      {/* Tab switcher and the order shared by both tabs */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-1 bg-vault-card border border-vault-border rounded-lg p-1 w-fit">
          <button
            onClick={() => setActiveTab('galleries')}
            className={`flex items-center gap-2 px-4 py-2 rounded-md text-sm font-medium transition-colors ${
              activeTab === 'galleries'
                ? 'bg-vault-accent text-white'
                : 'text-vault-text-secondary hover:text-vault-text'
            }`}
          >
            <Grid size={15} />
            {t('artists.viewGalleries')}
          </button>
          <button
            onClick={() => setActiveTab('images')}
            className={`flex items-center gap-2 px-4 py-2 rounded-md text-sm font-medium transition-colors ${
              activeTab === 'images'
                ? 'bg-vault-accent text-white'
                : 'text-vault-text-secondary hover:text-vault-text'
            }`}
          >
            <ImageIcon size={15} />
            {t('artists.viewImages')}
          </button>
        </div>

        {/* ml-auto keeps it right-aligned when it wraps below the tabs. */}
        <div className="flex gap-2 ml-auto" onKeyDown={keepKeysInControl}>
          <select
            aria-label={t('library.sort')}
            value={order.sort}
            // A new sort field starts at that field's default direction.
            onChange={(e) => changeOrder(parseArtistOrder(e.target.value, null))}
            className="px-3 py-2 bg-vault-input border border-vault-border rounded-lg text-sm text-vault-text focus:outline-none focus:ring-1 focus:ring-vault-accent"
          >
            {ARTIST_SORTS.map((sort) => (
              <option key={sort} value={sort}>
                {SORT_LABELS[sort]()}
              </option>
            ))}
          </select>
          <Button
            variant="secondary"
            size="icon"
            aria-label={t('library.sortDirection')}
            title={order.dir === 'asc' ? t('library.sortAscending') : t('library.sortDescending')}
            onClick={() => changeOrder({ ...order, dir: order.dir === 'asc' ? 'desc' : 'asc' })}
          >
            {order.dir === 'asc' ? '↑' : '↓'}
          </Button>
        </div>
      </div>

      {/* Galleries Tab */}
      {activeTab === 'galleries' && (
        <div className="space-y-4">
          {galleriesLoading ? (
            <div className="text-center py-12 text-vault-text-secondary">{t('common.loading')}</div>
          ) : !galleries.length ? (
            <div className="flex flex-col items-center py-16 gap-3 text-vault-text-secondary">
              <Users size={48} className="opacity-30" />
              <p>{t('library.noGalleries')}</p>
            </div>
          ) : (
            <VirtualGrid
              key={orderKey}
              items={galleries}
              columns={{ base: 4, sm: 5, md: 6, lg: 8, xl: 10, xxl: 12 }}
              gap={6}
              estimateHeight={estimateArtistGalleryRowHeight}
              measureRows={false}
              focusedIndex={focusedIndex}
              onColCountChange={setColCount}
              onLoadMore={loadMoreGalleries}
              hasMore={!galleriesReachingEnd}
              isLoading={galleriesLoadingMore}
              renderItem={(gallery) => (
                <button
                  onClick={() => router.push(galleryHref(gallery.source, gallery.source_id))}
                  className="w-full bg-vault-card border border-vault-border rounded-lg overflow-hidden hover:border-vault-accent/50 hover:shadow-lg transition-all text-left group focus:outline-none focus:ring-2 focus:ring-vault-accent"
                >
                  <div className="aspect-[3/4] bg-vault-bg relative overflow-hidden">
                    {gallery.cover_thumb ? (
                      <AppImage
                        src={gallery.cover_thumb}
                        alt={gallery.title}
                        className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                        loading="lazy"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center">
                        <BookOpen size={24} className="text-vault-text-secondary/30 sm:size-8" />
                      </div>
                    )}
                  </div>
                  <div className="p-2 sm:p-2.5 space-y-0.5 sm:space-y-1">
                    <p className="font-medium text-[11px] sm:text-xs text-vault-text line-clamp-2 leading-snug">
                      {gallery.title || gallery.title_jpn}
                    </p>
                    <p className="text-[10px] sm:text-xs text-vault-text-secondary">
                      {gallery.pages}p
                    </p>
                  </div>
                </button>
              )}
            />
          )}
        </div>
      )}

      {/* Images Tab */}
      {activeTab === 'images' && (
        <div className="space-y-4">
          {imagesLoading ? (
            <div className="text-center py-12 text-vault-text-secondary">{t('common.loading')}</div>
          ) : !imagesData?.images?.length ? (
            <div className="flex flex-col items-center py-16 gap-3 text-vault-text-secondary">
              <ImageIcon size={48} className="opacity-30" />
              <p>{t('artists.noImages')}</p>
            </div>
          ) : (
            <>
              <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6 xl:grid-cols-8 gap-1.5">
                {imagesData.images.map((image, idx) => {
                  const globalIndex = imagePage * IMAGE_PAGE_SIZE + idx
                  return (
                    <button
                      key={image.id}
                      onClick={() =>
                        router.push(artistReaderHref(artistId, order, globalIndex + 1))
                      }
                      className="aspect-square bg-vault-card border border-vault-border rounded-lg overflow-hidden hover:border-vault-accent/50 hover:shadow-md transition-all group relative"
                      title={t('artists.fromGallery', { title: image.gallery_title })}
                    >
                      {image.thumb_path ? (
                        <AppImage
                          src={image.thumb_path}
                          alt={image.filename ?? ''}
                          className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                          loading="lazy"
                        />
                      ) : (
                        <div className="w-full h-full flex items-center justify-center">
                          <ImageIcon size={20} className="text-vault-text-secondary/30" />
                        </div>
                      )}
                      {/* Hover overlay with gallery title */}
                      <div className="absolute inset-0 bg-black/60 opacity-100 can-hover:opacity-0 can-hover:group-hover:opacity-100 transition-opacity flex items-end p-1.5">
                        <p className="text-white text-[10px] line-clamp-2 leading-tight">
                          {image.gallery_title}
                        </p>
                      </div>
                    </button>
                  )
                })}
              </div>

              {imagesData.total !== undefined && (
                <Pagination
                  page={imagePage}
                  total={imagesData.total}
                  pageSize={IMAGE_PAGE_SIZE}
                  onChange={(p) => setImagePage(p)}
                  isLoading={imagesValidating}
                />
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

export default function ArtistDetailPage() {
  return (
    <PageContainer>
      <ArtistDetailPageInner />
    </PageContainer>
  )
}
