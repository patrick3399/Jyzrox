'use client'

import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { useParams, useRouter } from 'next/navigation'
import Link from 'next/link'
import { toast } from 'sonner'
import { copyText } from '@/lib/clipboard'
import useSWR from 'swr'
import { useLibraryGallery, useInfiniteGalleryImages, useUpdateGallery } from '@/hooks/useGalleries'
import { useCategoryRegistry } from '@/hooks/useCategoryRegistry'
import { useTagTranslations } from '@/hooks/useTagTranslations'
import { useLinkGallerySync } from '@/hooks/useLinkGallerySync'
import { useGalleryEventRefresh } from '@/hooks/useGalleryEventRefresh'
import { api } from '@/lib/api'
import { useWsConnection, useWsJobs } from '@/lib/ws'
import { pollingRefreshInterval } from '@/lib/wsPolling'
import { createRequestCoalescer } from '@/lib/requestCoalescer'
import { decodeRouteSegment, readerHref } from '@/lib/galleryRoutes'
import { galleryStatusAction } from '@/lib/galleryUtils'
import { sourceDisplayName } from '@/lib/sourceStyle'
import { detailHotkey } from '@/lib/detailHotkeys'
import { smartBack } from '@/lib/navBack'
import { GalleryTagSection } from '@/components/library/GalleryTagSection'
import { ThumbPlaceholder } from '@/components/library/ThumbPlaceholder'
import { AddToCollectionMenu } from '@/components/library/AddToCollectionMenu'
import { useGallerySubscriptionActions } from '@/hooks/useGallerySubscription'
import { SubscribeAccountDialog } from '@/components/library/SubscribeAccountDialog'
import { GalleryActionsSheet, type GalleryAction } from '@/components/library/GalleryActionsSheet'
import { RepairGalleryDialog } from '@/components/download/DownloadActionDialogs'
import { useProfile } from '@/hooks/useProfile'
import { useCleanupMarks } from '@/hooks/useCleanupMarks'
import { CleanupMark } from '@/components/cleanup/CleanupMark'
import { AppImage } from '@/components/AppImage'
import { MediaBadge } from '@/components/MediaBadge'
import type { GalleryImage } from '@/lib/types'
import { ImageContextMenu } from '@/components/Reader/ImageContextMenu'
import { useLongPress } from '@/hooks/useLongPress'
import { LoadingSpinner } from '@/components/LoadingSpinner'
import { RatingStars } from '@/components/RatingStars'
import { t, formatDate, formatBytes } from '@/lib/i18n'
import { BackButton } from '@/components/BackButton'
import {
  Heart,
  Bookmark,
  BookmarkCheck,
  X,
  Share2,
  History,
  FolderHeart,
  MoreHorizontal,
  ChevronDown,
  ExternalLink,
  Users,
  Trash2,
  Eraser,
} from 'lucide-react'
import { SimilarImagesPanel } from '@/components/SimilarImagesPanel'
import { LazySauceNaoModal } from '@/components/LazyDialogs'
import { VirtualGrid } from '@/components/VirtualGrid'
import { estimateGalleryThumbRowHeight } from '@/lib/gridRowHeight'
import { PageContainer } from '@/components/layout/PageContainer'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'

const DOWNLOAD_REFRESH_INTERVAL_MS = 3000

function getSourceLink(sourceUrl: string, source: string): { href: string; external: boolean } {
  if (source === 'ehentai') {
    const match = sourceUrl.match(/\/g\/(\d+)\/([a-f0-9]+)/)
    if (match) return { href: `/e-hentai/${match[1]}/${match[2]}`, external: false }
  }
  if (source === 'pixiv') {
    const match = sourceUrl.match(/artworks\/(\d+)/)
    if (match) return { href: `/pixiv/illust/${match[1]}`, external: false }
  }
  return { href: sourceUrl, external: true }
}

function getArtistDisplayName(gallery: {
  artist_id?: string | null
  artist_name?: string | null
}): string {
  if (gallery.artist_name?.trim()) return gallery.artist_name.trim()
  const artistId = gallery.artist_id?.trim()
  if (!artistId) return ''
  const separatorIndex = artistId.indexOf(':')
  return separatorIndex >= 0 ? artistId.slice(separatorIndex + 1) : artistId
}

// The artist page lists the same galleries and offers the read-everything entry point.
function artistPageHref(artistId: string): string {
  return `/artists/${encodeURIComponent(artistId)}`
}
const ACTION_BUTTON_CLASS =
  'flex items-center justify-center gap-1.5 h-10 min-w-10 px-2.5 md:px-4 rounded border text-sm font-medium transition-colors disabled:opacity-50'

const DOWNLOAD_STATUS_LABELS: Record<string, { labelKey: string; className: string }> = {
  complete: {
    labelKey: 'library.statusComplete',
    className: 'bg-green-900/40 border-green-700/50 text-green-400',
  },
  partial: {
    labelKey: 'library.statusPartial',
    className: 'bg-yellow-900/40 border-yellow-700/50 text-yellow-400',
  },
  proxy_only: {
    labelKey: 'library.statusProxyOnly',
    className: 'bg-gray-800 border-gray-600 text-gray-400',
  },
  downloading: {
    labelKey: 'library.statusDownloading',
    className: 'bg-blue-900/40 border-blue-700/50 text-blue-400',
  },
  importing: {
    labelKey: 'library.statusImporting',
    className: 'bg-blue-900/40 border-blue-700/50 text-blue-400',
  },
  missing: {
    labelKey: 'library.statusMissing',
    className: 'bg-red-900/40 border-red-700/50 text-red-400',
  },
}

function GalleryDetailPageInner() {
  const params = useParams<{ source: string; sourceId: string }>()
  const router = useRouter()
  const source = decodeRouteSegment(params?.source)
  const sourceId = decodeRouteSegment(params?.sourceId)
  const { connected } = useWsConnection()
  const { lastJobUpdate } = useWsJobs()
  // Every write on this page is member-only on the backend. Until the profile
  // loads, treat the viewer as read-only rather than flashing write actions.
  const { data: profile } = useProfile()
  const canEdit = profile?.role === 'member' || profile?.role === 'admin'
  const [moreOpen, setMoreOpen] = useState(false)
  const closeMoreSheet = useCallback(() => setMoreOpen(false), [])
  const [infoOpen, setInfoOpen] = useState(false)
  const [tagPopoverOpen, setTagPopoverOpen] = useState(false)
  const [collectionMenuOpen, setCollectionMenuOpen] = useState(false)

  const {
    data: gallery,
    isLoading: galleryLoading,
    error: galleryError,
    mutate: mutateGallery,
  } = useLibraryGallery(source, sourceId)
  const {
    data: imagesData,
    isLoading: imagesLoading,
    isLoadingMore: imagesLoadingMore,
    isReachingEnd: imagesReachingEnd,
    loadMore: loadMoreImages,
    mutate: mutateImages,
  } = useInfiniteGalleryImages(source, sourceId, { limit: 120 })
  const { markedIds, refreshMarks } = useCleanupMarks(gallery?.id, canEdit)
  useLinkGallerySync(gallery, () => {
    void mutateGallery()
    void mutateImages()
  })
  // SWR's global mutate(filter) skips useSWRInfinite keys, so the grid has to
  // refetch itself when the backend finishes hashing pages in the background.
  useGalleryEventRefresh(gallery?.id, () => {
    void mutateImages()
  })
  const { trigger: updateGallery, isMutating: isUpdating } = useUpdateGallery(
    source ?? '',
    sourceId ?? '',
  )
  const { data: tagTranslations } = useTagTranslations(gallery?.tags_array ?? [])
  const { data: featureSettings } = useSWR('settings/features', () => api.settings.getFeatures(), {
    revalidateOnFocus: false,
    dedupingInterval: 300000, // 5 min cache
  })
  // Plugin health, sharing, and version data are only read by panels the user has
  // to open first. Fetching them on mount cost three requests on every gallery
  // view for data most views never showed.
  const [versionsOpen, setVersionsOpen] = useState(false)
  const { data: versionData, mutate: mutateVersions } = useSWR(
    gallery?.id && versionsOpen ? ['gallery-versions', gallery.id] : null,
    () => api.galleryManagement.versions(gallery!.id),
    { revalidateOnFocus: false },
  )
  const [isCheckingUpdate, setIsCheckingUpdate] = useState(false)
  const [pagesOutdated, setPagesOutdated] = useState<{ old: number; new: number } | null>(null)
  const updateCheckedRef = useRef<boolean>(false)
  const [isEnqueueingUpdate, setIsEnqueueingUpdate] = useState(false)
  const [repairDialogOpen, setRepairDialogOpen] = useState(false)
  const [activeJobId, setActiveJobId] = useState<string | null>(null)
  const [isDeleting, setIsDeleting] = useState(false)
  const [tagData, setTagData] = useState<
    Array<{ namespace: string; name: string; confidence: number; source: string }>
  >([])
  const images = imagesData?.images ?? []

  // Image multi-select & exclusion state
  const [selectMode, setSelectMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  // Index (into `images`) of the last toggled tile — anchor for range selection
  const selectAnchorRef = useRef<number | null>(null)
  const [isHiding, setIsHiding] = useState(false)
  const [excludedBlobs, setExcludedBlobs] = useState<
    Array<{ blob_sha256: string; excluded_at: string | null }>
  >([])
  const [hiddenImages, setHiddenImages] = useState<GalleryImage[]>([])
  const [showExcluded, setShowExcluded] = useState(false)
  const [restoringHash, setRestoringHash] = useState<string | null>(null)
  const [restoringImageId, setRestoringImageId] = useState<number | null>(null)

  // Image context menu state
  const [imageMenu, setImageMenu] = useState<{
    open: boolean
    position: { x: number; y: number }
    imageUrl: string
    imageName: string
    imageId: number
    pageNum: number
  } | null>(null)

  const activeImageRef = useRef<GalleryImage | null>(null)

  // Similar images modal state
  const [similarImageId, setSimilarImageId] = useState<number | null>(null)
  // SauceNAO modal state
  const [saucenaoImageId, setSaucenaoImageId] = useState<number | null>(null)

  // Track favorited image IDs from API response + optimistic overrides
  const [localFavOverrides, setLocalFavOverrides] = useState<Map<number, boolean>>(new Map())

  const favoritedImageIds = useMemo(() => {
    const set = new Set(imagesData?.favorited_image_ids ?? [])
    for (const [id, fav] of localFavOverrides) {
      if (fav) set.add(id)
      else set.delete(id)
    }
    return set
  }, [imagesData?.favorited_image_ids, localFavOverrides])

  const isFavorited = useCallback(
    (imageId: number) => favoritedImageIds.has(imageId),
    [favoritedImageIds],
  )

  // Inline-edit state
  const [editingTitle, setEditingTitle] = useState(false)
  const [editTitleValue, setEditTitleValue] = useState('')
  const [editingTitleJpn, setEditingTitleJpn] = useState(false)
  const [editTitleJpnValue, setEditTitleJpnValue] = useState('')

  // Record browse history once when gallery data is loaded
  const historyRecordedRef = useRef(false)
  useEffect(() => {
    if (!gallery || historyRecordedRef.current) return
    try {
      if (typeof window !== 'undefined' && localStorage.getItem('history_enabled') !== 'false') {
        historyRecordedRef.current = true
        api.history
          .record({
            source: gallery.source,
            source_id: gallery.source_id,
            title: gallery.title,
            thumb: gallery.cover_thumb || undefined,
          })
          .catch(() => {})
      }
    } catch {
      // localStorage may be unavailable in some contexts
    }
  }, [gallery])

  // Auto-check gallery metadata update (once per page visit)
  useEffect(() => {
    if (!gallery || !featureSettings || updateCheckedRef.current) return
    // Applying source metadata is a write (member + gallery write access on the
    // backend). Viewers would only get a 403; wait for the profile instead of
    // latching the ref so a member's check still runs once it loads.
    if (!canEdit) return
    // Only EH and Pixiv galleries support metadata check
    if (!['ehentai', 'pixiv'].includes(gallery.source)) {
      updateCheckedRef.current = true
      return
    }
    const checkDays: number =
      (featureSettings as unknown as Record<string, number>).gallery_update_check_days ?? -1
    if (checkDays === -1) {
      updateCheckedRef.current = true
      return
    }
    let shouldCheck = false
    if (checkDays === 0) {
      shouldCheck = true
    } else {
      const updatedAt = gallery.metadata_updated_at
      if (!updatedAt) {
        shouldCheck = true
      } else {
        const diffMs = Date.now() - new Date(updatedAt).getTime()
        const diffDays = diffMs / (1000 * 60 * 60 * 24)
        if (diffDays >= checkDays) shouldCheck = true
      }
    }
    if (!shouldCheck) {
      updateCheckedRef.current = true
      return
    }
    setIsCheckingUpdate(true)
    api.library
      .checkUpdate(gallery.source, gallery.source_id)
      .then((result) => {
        if (result.status === 'updated') {
          mutateGallery()
          if (result.pages_diff) {
            toast.success(
              t('library.metadataPagesChanged', {
                old: String(result.pages_diff.old),
                new: String(result.pages_diff.new),
              }),
            )
            if (result.pages_diff.new > result.pages_diff.old) {
              setPagesOutdated(result.pages_diff)
            }
          } else {
            const fields = result.changed_fields?.join(', ') ?? ''
            toast.success(t('library.metadataFieldsUpdated', { fields }))
          }
        }
      })
      .catch(() => {})
      .finally(() => {
        setIsCheckingUpdate(false)
        updateCheckedRef.current = true
      })
  }, [gallery, featureSettings, mutateGallery, canEdit])

  // "Update" (outdated) and "repair" go through the gallery action endpoint: the
  // server knows whether this gallery belongs to a subscription (an update is
  // then a subscription check, a repair inherits its download options).
  const handleEnqueueUpdate = useCallback(
    async (kind: 'repair' | 'update', includeExcluded = false) => {
      const galleryId = gallery?.id
      if (galleryId === undefined || !gallery?.source_url || isEnqueueingUpdate || activeJobId) {
        return
      }
      setIsEnqueueingUpdate(true)
      try {
        const result = await api.download.galleryAction(galleryId, kind, includeExcluded)
        toast.success(
          t(
            result.kind === 'subscription_check'
              ? 'library.subscriptionCheckQueued'
              : result.kind === 'repair'
                ? 'library.repairQueued'
                : 'library.updateEnqueued',
          ),
        )
        setPagesOutdated(null)
        setRepairDialogOpen(false)
        // A subscription check enqueues its job later, so there is no job to follow yet;
        // the gallery's own download status takes over once that job starts.
        if (result.kind !== 'subscription_check') setActiveJobId(result.job_id)
      } catch (err) {
        toast.error(err instanceof Error && err.message ? err.message : t('library.updateFailed'))
      } finally {
        setIsEnqueueingUpdate(false)
      }
    },
    [gallery?.id, gallery?.source_url, isEnqueueingUpdate, activeJobId],
  )

  const refetchTagData = useCallback(() => {
    if (!source || !sourceId) return
    api.library
      .getGalleryTags(source, sourceId)
      .then((res) => setTagData(res.tags))
      .catch(() => {})
  }, [source, sourceId])

  useEffect(() => {
    refetchTagData()
  }, [refetchTagData])

  const handleUpdateTag = useCallback(
    async (tagStr: string, action: 'add' | 'remove') => {
      if (!gallery) return
      try {
        await api.tags.updateGalleryTags(gallery.id, { tags: [tagStr], action })
        toast.success(t(action === 'add' ? 'library.tagAdded' : 'library.tagRemoved'))
        mutateGallery()
        refetchTagData()
      } catch {
        toast.error(t(action === 'add' ? 'library.tagAddFailed' : 'library.tagRemoveFailed'))
      }
    },
    [gallery, mutateGallery, refetchTagData],
  )

  // Select mode, sheets, menus and image panels own the keyboard while open:
  // nothing may open the reader or leave the page underneath them. Overlays
  // that close on Escape also mark it handled, because the close can commit
  // (and re-bind this listener without the overlay) before the key gets here.
  const subscriptionActions = useGallerySubscriptionActions({
    galleryId: gallery?.id,
    enabled: canEdit,
    busy:
      isEnqueueingUpdate ||
      !!activeJobId ||
      gallery?.download_status === 'downloading' ||
      gallery?.download_status === 'importing',
    onJobStarted: setActiveJobId,
  })

  const overlayOpen =
    selectMode ||
    moreOpen ||
    repairDialogOpen ||
    subscriptionActions.confirm.open ||
    tagPopoverOpen ||
    collectionMenuOpen ||
    imageMenu !== null ||
    similarImageId !== null ||
    saucenaoImageId !== null ||
    showExcluded
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      const action = detailHotkey(e)
      if (!action || overlayOpen) return
      if (action === 'open') {
        if (!gallery?.source || !gallery?.source_id) return
        e.preventDefault()
        router.push(readerHref(gallery.source, gallery.source_id))
        return
      }
      e.preventDefault()
      smartBack(router, '/library')
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [gallery?.source, gallery?.source_id, router, overlayOpen])

  // `importing` (link pages registered, hash pass running) is in progress too.
  const isDownloading =
    gallery?.download_status === 'downloading' || gallery?.download_status === 'importing'
  // Fallback poll — only runs when WS is down. While connected, the effect
  // below reacts to WS job-progress events instead (see wsInvalidation.tsx
  // module docstring for why download.* can't drive this via lastEvent).
  useEffect(() => {
    if (!isDownloading || connected) return
    const interval = setInterval(() => {
      mutateGallery()
      mutateImages()
    }, 5000)
    return () => clearInterval(interval)
  }, [isDownloading, connected, mutateGallery, mutateImages])

  // WS-driven refresh while downloading: progressive import sets
  // progress.gallery_id on job_update events (see worker/download.py) so a
  // matching update means new pages may have arrived for this gallery.
  // A fast download sends several job_updates a second, so refreshes are
  // coalesced. The effect keys on the gallery id, not the gallery object:
  // each refetch returns a new object while pages grow, and re-running on it
  // refetched again for the same job_update in a loop until nginx and the API
  // rate-limited the client.
  const downloadRefresh = useMemo(
    () =>
      createRequestCoalescer(async () => {
        await Promise.all([mutateGallery(), mutateImages()])
      }, DOWNLOAD_REFRESH_INTERVAL_MS),
    [mutateGallery, mutateImages],
  )
  useEffect(() => () => downloadRefresh.cancel(), [downloadRefresh])
  const galleryId = gallery?.id
  useEffect(() => {
    if (!isDownloading || galleryId == null || !lastJobUpdate) return
    const progressGalleryId = lastJobUpdate.progress?.gallery_id
    if (progressGalleryId !== galleryId) return
    downloadRefresh.trigger()
  }, [lastJobUpdate, isDownloading, galleryId, downloadRefresh])

  const { data: activeJob, mutate: mutateActiveJob } = useSWR(
    activeJobId ? ['download/job', activeJobId] : null,
    ([, id]) => api.download.getJob(id),
    { refreshInterval: pollingRefreshInterval(connected, 3000), revalidateOnFocus: false },
  )
  // While connected, a matching job_update is a more precise (and instant)
  // signal than the polling fallback above.
  useEffect(() => {
    if (!activeJobId || !lastJobUpdate || lastJobUpdate.job_id !== activeJobId) return
    mutateActiveJob()
  }, [lastJobUpdate, activeJobId, mutateActiveJob])
  useEffect(() => {
    if (!activeJob) return
    const terminal = ['done', 'failed', 'cancelled', 'partial']
    if (terminal.includes(activeJob.status)) {
      setActiveJobId(null)
      mutateGallery()
      mutateImages()
    }
  }, [activeJob, mutateGallery, mutateImages])

  const getDeleteConfirmKey = () => {
    if (gallery?.import_mode === 'link') return 'library.delete.link.confirm'
    if (gallery?.import_mode === 'copy') return 'library.delete.copy.confirm'
    return 'library.delete.download.confirm'
  }

  const handleDelete = async () => {
    if (!gallery || !source || !sourceId) return
    const confirmMsg = t(getDeleteConfirmKey(), { title: gallery.title })
    if (!confirm(confirmMsg)) return
    setIsDeleting(true)
    try {
      await api.library.deleteGallery(source, sourceId)
      toast.success(t('library.deleted'))
      router.push('/library')
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : t('library.deleteFailed')
      toast.error(msg)
    } finally {
      setIsDeleting(false)
    }
  }

  const handleTitleSave = useCallback(
    async (field: 'title' | 'title_jpn', value: string) => {
      if (!gallery) return
      const original = field === 'title' ? gallery.title : (gallery.title_jpn ?? '')
      if (value === original) return
      try {
        await updateGallery({ [field]: value })
        toast.success(t('library.titleUpdated'))
      } catch {
        toast.error(t('library.updateFailed'))
      }
    },
    [gallery, updateGallery],
  )

  const { data: categoryRegistry } = useCategoryRegistry()
  const categoryOptions = useMemo(() => {
    const names = (categoryRegistry?.categories ?? []).map((c) => c.name)
    const current = gallery?.category ?? ''
    // Keep an out-of-registry value (e.g. from a remote source) selectable so
    // the control never shows a blank for a gallery that does have one.
    return current && !names.some((n) => n.toLowerCase() === current.toLowerCase())
      ? [...names, current]
      : names
  }, [categoryRegistry, gallery?.category])

  const handleCategoryChange = useCallback(
    async (category: string) => {
      if (!gallery || category === gallery.category) return
      try {
        await updateGallery({ category })
        toast.success(t('library.categoryUpdated'))
      } catch {
        toast.error(t('library.updateFailed'))
      }
    },
    [gallery, updateGallery],
  )

  const handleFavoriteToggle = async () => {
    if (!gallery) return
    try {
      await updateGallery({ favorited: !gallery.is_favorited })
    } catch {
      toast.error(t('library.favoriteError'))
    }
  }

  const handleRatingChange = async (newRating: number) => {
    if (!gallery) return
    try {
      await updateGallery({ rating: newRating })
    } catch {
      toast.error(t('library.ratingError'))
    }
  }

  const handleReadingListToggle = async () => {
    if (!gallery || !source || !sourceId) return
    try {
      await updateGallery({ in_reading_list: !gallery.in_reading_list })
      toast.success(
        gallery.in_reading_list
          ? t('contextMenu.removeFromReadingList')
          : t('contextMenu.addToReadingList'),
      )
    } catch {
      toast.error(t('common.failedToLoad'))
    }
  }

  const handleShare = async () => {
    if (!gallery) return
    // Start the clipboard write inside this tap with the link still pending:
    // iOS rejects a write that starts after the API call returns.
    const link = api.galleryManagement
      .createShare(gallery.id, 168, true)
      .then((result) => `${window.location.origin}${result.url}`)
    const copied = copyText(link)
    let absolute: string
    try {
      absolute = await link
    } catch (error) {
      copied.catch(() => {})
      toast.error(error instanceof Error ? error.message : String(error))
      return
    }
    try {
      await copied
      toast.success(t('library.shareCopied'))
    } catch {
      // The link exists now; hand it over for a manual copy instead of losing it.
      window.prompt(t('library.shareCopyFailed'), absolute)
    }
  }

  const handleManageAccess = async () => {
    if (!gallery) return
    try {
      const sharing = await api.galleryManagement.sharing(gallery.id)
      const raw = window.prompt(
        t('library.accessUserIds'),
        sharing.permissions.map((item) => item.user_id).join(','),
      )
      if (raw === null) return
      const permissions = raw
        .split(',')
        .map((value) => Number(value.trim()))
        .filter(Number.isInteger)
        .map((user_id) => ({ user_id, can_edit: false }))
      const visibility = window.confirm(t('library.privateVisibilityConfirm'))
        ? 'private'
        : 'public'
      await api.galleryManagement.updateSharing(gallery.id, { visibility, permissions })
      toast.success(t('library.accessUpdated'))
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error))
    }
  }

  const handleLinkVersion = async () => {
    if (!gallery) return
    const value = window.prompt(t('library.linkVersionPrompt'))
    const linkedId = Number(value)
    if (!value || !Number.isInteger(linkedId)) return
    try {
      await api.galleryManagement.linkVersion(gallery.id, linkedId)
      await mutateVersions()
      toast.success(t('library.versionLinked'))
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error))
    }
  }

  // Toggle a single image and move the range anchor to it
  const toggleSelect = (image: GalleryImage, idx: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(image.id)) next.delete(image.id)
      else next.add(image.id)
      return next
    })
    selectAnchorRef.current = idx
  }

  // Select everything between the anchor and idx (shift-click / long-press)
  const rangeSelectTo = (idx: number) => {
    const anchor = selectAnchorRef.current
    const lo = anchor === null ? idx : Math.min(anchor, idx)
    const hi = anchor === null ? idx : Math.max(anchor, idx)
    setSelectedIds((prev) => {
      const next = new Set(prev)
      for (let i = lo; i <= hi; i++) {
        const img = images[i]
        if (img) next.add(img.id)
      }
      return next
    })
    selectAnchorRef.current = idx
  }

  const selectAllLoaded = () => {
    setSelectedIds(new Set(images.map((img) => img.id)))
  }

  const invertSelection = () => {
    setSelectedIds(
      (prev) => new Set(images.filter((img) => !prev.has(img.id)).map((img) => img.id)),
    )
  }

  const exitSelectMode = () => {
    setSelectMode(false)
    setSelectedIds(new Set())
    selectAnchorRef.current = null
  }

  const enterSelectModeWith = (imageId: number) => {
    setSelectMode(true)
    setSelectedIds(new Set([imageId]))
    const idx = images.findIndex((img) => img.id === imageId)
    selectAnchorRef.current = idx >= 0 ? idx : null
  }

  // Batch hide selected images in one request, with undo instead of confirm
  const handleHideSelected = async () => {
    if (!source || !sourceId || selectedIds.size === 0) return
    const src = source
    const sid = sourceId
    const ids = [...selectedIds]
    setIsHiding(true)
    try {
      const res = await api.library.hideImagesBatch(src, sid, ids)
      exitSelectMode()
      toast.success(t('library.imagesHidden', { count: res.hidden }), {
        action: {
          label: t('common.undo'),
          onClick: async () => {
            try {
              await api.library.restoreImagesBatch(src, sid, ids)
              toast.success(t('library.hiddenRestored'))
              mutateGallery()
              mutateImages()
              void refreshMarks()
              fetchHidden()
            } catch {
              toast.error(t('library.restoreFailed'))
            }
          },
        },
      })
      mutateGallery()
      mutateImages()
      void refreshMarks()
      fetchExcluded()
      fetchHidden()
    } catch {
      toast.error(t('library.hideImageFailed'))
    } finally {
      setIsHiding(false)
    }
  }

  // Restoring the last entry closes the list for good, so a later exclusion
  // does not pop it open again on its own.
  const excludedCount = hiddenImages.length + excludedBlobs.length
  if (showExcluded && excludedCount === 0) setShowExcluded(false)

  // Fetch excluded blobs
  const fetchExcluded = useCallback(async () => {
    if (!source || !sourceId) return
    try {
      const res = await api.library.listExcluded(source, sourceId)
      setExcludedBlobs(res.excluded ?? [])
    } catch {
      setExcludedBlobs([])
    }
  }, [source, sourceId])

  const fetchHidden = useCallback(async () => {
    if (!source || !sourceId) return
    try {
      const res = await api.library.listHidden(source, sourceId)
      setHiddenImages(res.images ?? [])
    } catch {
      setHiddenImages([])
    }
  }, [source, sourceId])

  useEffect(() => {
    fetchExcluded()
    fetchHidden()
  }, [fetchExcluded, fetchHidden])

  // Restore excluded blob
  const handleRestore = async (sha256: string) => {
    if (!source || !sourceId) return
    if (!confirm(t('library.restoreConfirm'))) return
    setRestoringHash(sha256)
    try {
      await api.library.restoreExcluded(source, sourceId, sha256)
      toast.success(t('library.restored'))
      setExcludedBlobs((prev) => prev.filter((b) => b.blob_sha256 !== sha256))
    } catch {
      toast.error(t('library.restoreFailed'))
    } finally {
      setRestoringHash(null)
    }
  }

  const handleRestoreImage = async (imageId: number) => {
    setRestoringImageId(imageId)
    try {
      await api.library.restoreImage(imageId)
      toast.success(t('library.hiddenRestored'))
      setHiddenImages((prev) => prev.filter((img) => img.id !== imageId))
      mutateGallery()
      mutateImages()
      void refreshMarks()
    } catch {
      toast.error(t('library.restoreFailed'))
    } finally {
      setRestoringImageId(null)
    }
  }

  // Long-press handler to open image context menu (non-select mode)
  const handleImageLongPress = useCallback((e: React.TouchEvent | React.MouseEvent) => {
    const img = activeImageRef.current
    if (!img) return
    const pos =
      'touches' in e
        ? { x: e.touches[0].clientX, y: e.touches[0].clientY }
        : { x: (e as React.MouseEvent).clientX, y: (e as React.MouseEvent).clientY }
    setImageMenu({
      open: true,
      position: pos,
      imageUrl: img.file_path || img.thumb_path || '',
      imageName: img.filename || `page_${img.page_num}`,
      imageId: img.id,
      pageNum: img.page_num,
    })
  }, [])

  const {
    onTouchStart: lpStart,
    onTouchMove: lpMove,
    onTouchEnd: lpEnd,
    onContextMenu: lpCtx,
  } = useLongPress({ onLongPress: handleImageLongPress })

  // In select mode, long-press (touch) or right-click extends the selection
  // from the anchor to the pressed tile — touch parity with shift-click.
  const selectLpTargetRef = useRef<number | null>(null)
  const handleSelectLongPress = () => {
    const idx = selectLpTargetRef.current
    if (idx !== null) rangeSelectTo(idx)
  }
  const {
    onTouchStart: selLpStart,
    onTouchMove: selLpMove,
    onTouchEnd: selLpEnd,
    onContextMenu: selLpCtx,
  } = useLongPress({ onLongPress: handleSelectLongPress })

  const handleImageToggleFavorite = useCallback(async () => {
    if (!imageMenu) return
    const { imageId } = imageMenu
    const wasFavorited = isFavorited(imageId)
    setImageMenu(null)

    // Optimistic update
    setLocalFavOverrides((prev) => new Map(prev).set(imageId, !wasFavorited))

    try {
      if (wasFavorited) {
        await api.library.unfavoriteImage(imageId)
      } else {
        await api.library.favoriteImage(imageId)
      }
      toast.success(wasFavorited ? t('reader.imageUnfavorited') : t('reader.imageFavorited'))
      mutateImages()
    } catch {
      // Revert optimistic update
      setLocalFavOverrides((prev) => {
        const next = new Map(prev)
        next.delete(imageId)
        return next
      })
      toast.error(t('reader.favoriteFailed'))
    }
  }, [imageMenu, isFavorited, mutateImages])

  const handleImageHide = useCallback(async () => {
    if (!imageMenu || !source || !sourceId) return
    const { imageId } = imageMenu
    setImageMenu(null)

    try {
      await api.library.hideImage(imageId)
      toast.success(t('reader.imageHidden'), {
        action: {
          label: t('common.undo'),
          onClick: async () => {
            try {
              await api.library.restoreImage(imageId)
              toast.success(t('library.hiddenRestored'))
              mutateGallery()
              mutateImages()
              void refreshMarks()
              fetchHidden()
            } catch {
              toast.error(t('library.restoreFailed'))
            }
          },
        },
      })
      mutateGallery()
      mutateImages()
      void refreshMarks()
      fetchExcluded()
      fetchHidden()
    } catch {
      toast.error(t('common.error'))
    }
  }, [
    imageMenu,
    source,
    sourceId,
    mutateGallery,
    mutateImages,
    refreshMarks,
    fetchExcluded,
    fetchHidden,
  ])

  if (galleryLoading) {
    return (
      <div className="min-h-screen bg-vault-bg flex items-center justify-center">
        <LoadingSpinner />
      </div>
    )
  }

  if (galleryError) {
    return (
      <>
        <div className="min-h-screen bg-vault-bg flex items-center justify-center">
          <div className="bg-red-900/30 border border-red-700 rounded-lg p-6 text-red-400 max-w-md text-center">
            <p className="font-semibold mb-2">{t('library.failedToLoad')}</p>
            <p className="text-sm">{galleryError.message}</p>
            <Button
              variant="secondary"
              size="md"
              onClick={() => smartBack(router, '/library')}
              className="mt-4"
            >
              {t('common.goBack')}
            </Button>
          </div>
        </div>
        <BackButton fallback="/library" />
      </>
    )
  }

  if (!gallery) return null

  const statusInfo =
    DOWNLOAD_STATUS_LABELS[gallery.download_status] ?? DOWNLOAD_STATUS_LABELS.proxy_only
  const statusAction = galleryStatusAction({
    downloadStatus: gallery.download_status,
    hasSourceUrl: !!gallery.source_url,
    pagesOutdated: !!pagesOutdated,
  })
  const artistDisplayName = getArtistDisplayName(gallery)
  const pageCount = gallery.pages ?? images.length
  const favoriteLabel = gallery.is_favorited ? t('library.favorited') : t('library.unfavorited')
  const readingListLabel = gallery.in_reading_list
    ? t('library.inReadingList')
    : t('library.readLater')
  const sourceLink = gallery.source_url ? getSourceLink(gallery.source_url, gallery.source) : null
  const moreActionGroups: GalleryAction[][] = [
    sourceLink
      ? [
          {
            id: 'source',
            label: t('library.viewSource'),
            icon: ExternalLink,
            href: sourceLink.href,
            external: sourceLink.external,
          },
        ]
      : [],
    subscriptionActions.actions,
    markedIds.size > 0
      ? [
          {
            id: 'cleanup',
            label: t('cleanup.title'),
            description: t('cleanup.galleryCount', { count: markedIds.size }),
            icon: Eraser,
            href: `/cleanup?gallery=${gallery.id}`,
          },
        ]
      : [],
    canEdit
      ? [
          { id: 'share', label: t('library.share'), icon: Share2, onSelect: handleShare },
          {
            id: 'access',
            label: t('library.manageAccess'),
            icon: Users,
            onSelect: handleManageAccess,
          },
          {
            id: 'versions',
            label: t('library.versions'),
            icon: History,
            onSelect: () => setVersionsOpen(true),
          },
        ]
      : [],
    canEdit
      ? [
          {
            id: 'delete',
            label: isDeleting
              ? t('library.deleting')
              : gallery.import_mode === 'link'
                ? t('library.delete.link.button')
                : t('library.delete'),
            icon: Trash2,
            danger: true,
            disabled: isDeleting,
            onSelect: handleDelete,
          },
        ]
      : [],
  ]
  const hasMoreActions = moreActionGroups.some((group) => group.length > 0)

  return (
    <div>
      {/* Back */}
      <BackButton fallback="/library" />

      {/* Header — compact on phones: small cover beside the title, one action
          row, the rest of the metadata behind "More info". */}
      <div className="bg-vault-card border border-vault-border rounded-xl p-4 md:p-5 mb-5">
        <div className="grid grid-cols-[5rem_minmax(0,1fr)] md:grid-cols-[10rem_minmax(0,1fr)] gap-x-4 md:gap-x-5 gap-y-3">
          {/* Thumbnail preview from first image */}
          <div className="md:row-span-4">
            {images[0]?.thumb_path ? (
              <AppImage
                src={images[0].thumb_path}
                alt={gallery.title}
                className="w-20 h-28 md:w-40 md:h-56 object-cover rounded"
                sizes="(min-width: 768px) 160px, 80px"
              />
            ) : (
              <ThumbPlaceholder
                category={gallery.category}
                categories={categoryRegistry?.categories}
                className="w-20 h-28 md:w-40 md:h-56 rounded"
              >
                {t('library.noCover')}
              </ThumbPlaceholder>
            )}
          </div>

          {/* Title, artist */}
          <div className="min-w-0">
            <div className="flex flex-col md:flex-row md:items-start md:justify-between gap-1.5 md:gap-2">
              {editingTitle ? (
                <input
                  autoFocus
                  value={editTitleValue}
                  onChange={(e) => setEditTitleValue(e.target.value)}
                  onBlur={async () => {
                    await handleTitleSave('title', editTitleValue)
                    setEditingTitle(false)
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') e.currentTarget.blur()
                    if (e.key === 'Escape') setEditingTitle(false)
                  }}
                  className="text-base md:text-xl font-bold text-vault-text leading-tight bg-vault-input border border-vault-border rounded px-2 py-1 w-full focus:outline-none focus:border-vault-accent"
                />
              ) : (
                <h1
                  onClick={
                    canEdit
                      ? () => {
                          setEditTitleValue(gallery.title)
                          setEditingTitle(true)
                        }
                      : undefined
                  }
                  className={`text-base md:text-xl font-bold text-vault-text leading-tight break-words md:line-clamp-none ${
                    infoOpen ? '' : 'line-clamp-4'
                  } ${canEdit ? 'cursor-pointer hover:text-vault-accent transition-colors' : ''}`}
                  title={canEdit ? t('library.editTitle') : undefined}
                >
                  {gallery.title}
                </h1>
              )}
              <div className="flex items-center gap-1.5 shrink-0">
                {statusAction.kind === 'outdated' ? (
                  <span className="px-2 py-0.5 rounded border text-xs font-medium bg-orange-900/40 border-orange-700/50 text-orange-400">
                    {t('library.statusOutdated')}
                  </span>
                ) : (
                  <span
                    className={`px-2 py-0.5 rounded border text-xs font-medium ${statusInfo.className}`}
                  >
                    {t(statusInfo.labelKey)}
                  </span>
                )}
                {statusAction.canEnqueue && canEdit && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      if (statusAction.kind !== 'repair') {
                        void handleEnqueueUpdate('update')
                      } else if (excludedBlobs.length > 0) {
                        // Purged images stay out of a repair unless the user asks for them back.
                        setRepairDialogOpen(true)
                      } else {
                        void handleEnqueueUpdate('repair')
                      }
                    }}
                    disabled={isEnqueueingUpdate || !!activeJobId}
                    className="h-auto px-2 py-0.5 text-xs border border-vault-accent/50 bg-vault-accent/20 text-vault-accent hover:bg-vault-accent/30 hover:text-vault-accent"
                  >
                    {isEnqueueingUpdate
                      ? '...'
                      : t(
                          statusAction.kind === 'repair'
                            ? 'library.repairNow'
                            : 'library.updateNow',
                        )}
                  </Button>
                )}
              </div>
            </div>
            {(gallery.title_jpn || editingTitleJpn) &&
              (editingTitleJpn ? (
                <input
                  autoFocus
                  value={editTitleJpnValue}
                  onChange={(e) => setEditTitleJpnValue(e.target.value)}
                  onBlur={async () => {
                    await handleTitleSave('title_jpn', editTitleJpnValue)
                    setEditingTitleJpn(false)
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') e.currentTarget.blur()
                    if (e.key === 'Escape') setEditingTitleJpn(false)
                  }}
                  className="mt-1 text-sm text-vault-text-secondary bg-vault-input border border-vault-border rounded px-2 py-1 w-full focus:outline-none focus:border-vault-accent"
                />
              ) : (
                <p
                  onClick={
                    canEdit
                      ? () => {
                          setEditTitleJpnValue(gallery.title_jpn ?? '')
                          setEditingTitleJpn(true)
                        }
                      : undefined
                  }
                  className={`${infoOpen ? 'block' : 'hidden'} md:block mt-1 text-sm text-vault-text-secondary break-words ${
                    canEdit ? 'cursor-pointer hover:text-vault-accent transition-colors' : ''
                  }`}
                  title={canEdit ? t('library.editTitle') : undefined}
                >
                  {gallery.title_jpn}
                </p>
              ))}
            {/* Artist and uploader have distinct meanings on E-Hentai. */}
            {gallery.artist_id && artistDisplayName && (
              <Link
                href={artistPageHref(gallery.artist_id)}
                className="block truncate py-2.5 md:mt-1 md:py-0 text-sm text-vault-text-secondary hover:text-vault-accent hover:underline transition-colors"
              >
                {artistDisplayName}
              </Link>
            )}
          </div>

          {/* Rating — a full-width row on phones, where five tappable stars outgrow the title column */}
          <div
            className={`col-span-2 md:col-span-1 md:col-start-2 -my-1 md:my-0 flex items-center gap-2 ${
              canEdit ? '-ml-2.5 md:ml-0' : ''
            }`}
          >
            <span className="hidden md:inline text-sm text-vault-text-muted">
              {t('library.metaRating')}
            </span>
            <RatingStars
              rating={gallery.my_rating ?? 0}
              readonly={!canEdit}
              disabled={isUpdating}
              onChange={handleRatingChange}
            />
            <span className="text-xs md:text-sm text-vault-text-secondary">
              {(gallery.my_rating ?? 0).toFixed(1)}
            </span>
            {/* The site's own rating (E-Hentai only): secondary to the viewer's stars, compact on phones */}
            {gallery.rating > 0 && (
              <span
                data-testid="source-rating"
                role="img"
                aria-label={t('library.sourceRatingLabel', {
                  source: sourceDisplayName(gallery.source),
                  rating: String(Math.round(gallery.rating)),
                })}
                className={`ml-auto shrink-0 whitespace-nowrap text-xs text-vault-text-muted ${
                  canEdit ? 'pr-1 md:pr-0' : ''
                }`}
              >
                <span className="hidden md:inline">{sourceDisplayName(gallery.source)} </span>★
                {Math.round(gallery.rating)}
              </span>
            )}
          </div>

          {/* Action row — labels collapse to icons on phones */}
          <div className="col-span-2 md:col-span-1 md:col-start-2 flex items-center gap-2">
            <Link
              href={readerHref(gallery.source, gallery.source_id)}
              className="flex-1 md:flex-none flex items-center justify-center h-10 px-4 bg-blue-600 hover:bg-blue-700 rounded text-white text-sm font-medium transition-colors"
            >
              {t('browse.read')}
            </Link>
            {canEdit && (
              <button
                type="button"
                onClick={handleFavoriteToggle}
                disabled={isUpdating}
                aria-label={favoriteLabel}
                aria-pressed={!!gallery.is_favorited}
                title={favoriteLabel}
                className={`${ACTION_BUTTON_CLASS} ${
                  gallery.is_favorited
                    ? 'bg-red-900/40 border-red-600 text-red-400 hover:bg-red-900/60'
                    : 'bg-vault-input border-vault-border text-vault-text-secondary hover:border-red-600 hover:text-red-400'
                }`}
              >
                <Heart size={16} className={gallery.is_favorited ? 'fill-current' : undefined} />
                <span className="hidden md:inline">{favoriteLabel}</span>
              </button>
            )}
            {canEdit && (
              <button
                type="button"
                onClick={handleReadingListToggle}
                disabled={isUpdating}
                aria-label={readingListLabel}
                aria-pressed={!!gallery.in_reading_list}
                title={readingListLabel}
                className={`${ACTION_BUTTON_CLASS} ${
                  gallery.in_reading_list
                    ? 'bg-blue-900/40 border-blue-600 text-blue-400 hover:bg-blue-900/60'
                    : 'bg-vault-input border-vault-border text-vault-text-secondary hover:border-blue-600 hover:text-blue-400'
                }`}
              >
                {gallery.in_reading_list ? <BookmarkCheck size={16} /> : <Bookmark size={16} />}
                <span className="hidden md:inline">{readingListLabel}</span>
              </button>
            )}
            <AddToCollectionMenu
              galleryId={gallery.id}
              ariaLabel={t('collections.addToCollection')}
              onOpenChange={setCollectionMenuOpen}
              className={`${ACTION_BUTTON_CLASS} bg-vault-input border-vault-border text-vault-text-secondary hover:border-vault-accent hover:text-vault-accent`}
            >
              <FolderHeart size={16} />
              <span className="hidden md:inline">{t('collections.addToCollection')}</span>
            </AddToCollectionMenu>
            {hasMoreActions && (
              <button
                type="button"
                onClick={() => setMoreOpen(true)}
                aria-label={t('library.moreActions')}
                aria-haspopup="dialog"
                title={t('library.moreActions')}
                className={`${ACTION_BUTTON_CLASS} bg-vault-input border-vault-border text-vault-text-secondary hover:border-vault-accent hover:text-vault-accent`}
              >
                <MoreHorizontal size={16} />
                <span className="hidden md:inline">{t('common.more')}</span>
              </button>
            )}
          </div>

          {/* Metadata — all shown from md; phones keep pages and category beside the
              toggle, and the rest behind it. */}
          <div className="col-span-2 md:col-span-1 md:col-start-2">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm md:grid md:grid-cols-3 md:items-start">
              {[
                { labelKey: 'library.metaSource', value: sourceDisplayName(gallery.source) },
                { labelKey: 'library.metaLanguage', value: gallery.language || 'N/A' },
                {
                  labelKey: 'library.metaPages',
                  value:
                    gallery.source_pages && gallery.source_pages > pageCount
                      ? `${pageCount}/${gallery.source_pages}`
                      : String(pageCount),
                },
                {
                  labelKey: 'library.metaAdded',
                  value: formatDate(gallery.added_at),
                },
                ...(gallery.posted_at
                  ? [{ labelKey: 'library.metaPosted', value: formatDate(gallery.posted_at) }]
                  : []),
                ...(gallery.content_updated_at
                  ? [
                      {
                        labelKey: 'library.metaUpdated',
                        value: formatDate(gallery.content_updated_at),
                      },
                    ]
                  : []),
                ...(gallery.media_stats && gallery.media_stats.total_size > 0
                  ? [
                      {
                        labelKey: 'library.metaSize',
                        value: formatBytes(gallery.media_stats.total_size),
                      },
                    ]
                  : []),
                ...(gallery.media_stats &&
                (gallery.media_stats.gif_count > 0 || gallery.media_stats.video_count > 0)
                  ? [
                      {
                        labelKey: 'library.metaMedia',
                        value: [
                          t('library.mediaImages', {
                            count: String(gallery.media_stats.image_count),
                          }),
                          ...(gallery.media_stats.gif_count > 0
                            ? [
                                t('library.mediaGifs', {
                                  count: String(gallery.media_stats.gif_count),
                                }),
                              ]
                            : []),
                          ...(gallery.media_stats.video_count > 0
                            ? [
                                t('library.mediaVideos', {
                                  count: String(gallery.media_stats.video_count),
                                }),
                              ]
                            : []),
                        ].join(' · '),
                      },
                    ]
                  : []),
                { labelKey: 'library.metaUploader', value: gallery.uploader || 'N/A' },
              ].map(({ labelKey, value }) => (
                <div
                  key={labelKey}
                  className={`min-w-0 truncate md:order-none md:block ${
                    labelKey === 'library.metaPages'
                      ? 'order-1 shrink-0'
                      : `order-4 ${
                          labelKey === 'library.metaMedia'
                            ? 'basis-full'
                            : 'basis-[calc(50%-0.5rem)]'
                        } ${infoOpen ? '' : 'hidden'}`
                  }`}
                >
                  <span className="text-vault-text-muted">{t(labelKey)}: </span>
                  <span className="text-vault-text">{value}</span>
                </div>
              ))}
              {/* Category — inline select for members */}
              <div className="order-2 min-w-0 md:order-none">
                <span className="text-vault-text-muted">{t('library.metaCategory')}: </span>
                {canEdit ? (
                  <select
                    value={gallery.category ?? ''}
                    onChange={(e) => handleCategoryChange(e.target.value)}
                    className="h-9 md:h-auto max-w-full bg-vault-input border border-vault-border rounded px-1 md:py-0.5 text-vault-text text-sm focus:outline-none"
                  >
                    <option value="">{t('library.categoryUncategorized')}</option>
                    {categoryOptions.map((cat) => (
                      <option key={cat} value={cat}>
                        {cat}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span className="text-vault-text">
                    {gallery.category || t('library.categoryUncategorized')}
                  </span>
                )}
              </div>
              <Button
                variant="ghost"
                size="sm"
                type="button"
                onClick={() => setInfoOpen((open) => !open)}
                aria-expanded={infoOpen}
                className="order-3 ml-auto h-9 gap-1 px-1 text-xs md:hidden hover:bg-transparent"
              >
                <ChevronDown
                  size={14}
                  className={`transition-transform ${infoOpen ? 'rotate-180' : ''}`}
                />
                {infoOpen ? t('library.lessInfo') : t('library.moreInfo')}
              </Button>
              {canEdit && gallery.source === 'local' && (
                <p className="order-3 w-full md:order-none md:col-span-3 text-xs text-vault-text-muted">
                  {t('categories.localFolderNote')}
                </p>
              )}
            </div>
            {versionsOpen && (
              <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
                <span className="text-vault-text-muted">{t('library.versions')}:</span>
                {(versionData?.versions ?? []).length > 1 &&
                  versionData?.versions.map((version) => (
                    <Link
                      key={version.id}
                      href={`/library/${encodeURIComponent(version.source)}/${encodeURIComponent(version.source_id)}`}
                      className={`rounded border px-2 py-1 ${version.id === gallery.id ? 'border-vault-accent text-vault-accent' : 'border-vault-border text-vault-text-secondary'}`}
                    >
                      {version.title || `#${version.id}`}
                    </Link>
                  ))}
                <Button
                  variant="secondary"
                  size="sm"
                  type="button"
                  className="h-auto px-2 py-1 hover:border-vault-accent"
                  onClick={handleLinkVersion}
                >
                  <History size={14} /> {t('library.linkVersion')}
                </Button>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  type="button"
                  onClick={() => setVersionsOpen(false)}
                  aria-label={t('common.close')}
                >
                  <X size={14} />
                </Button>
              </div>
            )}
          </div>
        </div>
      </div>

      <GalleryActionsSheet open={moreOpen} onClose={closeMoreSheet} groups={moreActionGroups} />
      <SubscribeAccountDialog {...subscriptionActions.confirm} />

      {repairDialogOpen && (
        <RepairGalleryDialog
          excludedCount={excludedBlobs.length}
          busy={isEnqueueingUpdate}
          onConfirm={(includeExcluded) => void handleEnqueueUpdate('repair', includeExcluded)}
          onClose={() => setRepairDialogOpen(false)}
        />
      )}

      {isCheckingUpdate && (
        <p className="text-xs text-vault-text-muted animate-pulse mb-2">
          {t('library.checkingMetadata')}
        </p>
      )}

      {activeJobId && !isDownloading && (
        <div className="bg-vault-accent/10 border border-vault-accent/30 rounded-lg p-3 mb-5 flex items-center gap-2 text-vault-accent text-sm">
          <span className="flex gap-0.5">
            <span className="w-1.5 h-1.5 rounded-full bg-vault-accent animate-bounce [animation-delay:0ms]" />
            <span className="w-1.5 h-1.5 rounded-full bg-vault-accent animate-bounce [animation-delay:150ms]" />
            <span className="w-1.5 h-1.5 rounded-full bg-vault-accent animate-bounce [animation-delay:300ms]" />
          </span>
          {t('library.checkingForUpdates')}
        </div>
      )}

      {isDownloading && (
        <div className="bg-blue-500/10 border border-blue-500/30 rounded-lg p-3 mb-5 flex items-center gap-2 text-blue-400 text-sm">
          <span className="flex gap-0.5">
            <span className="w-1.5 h-1.5 rounded-full bg-blue-400 animate-bounce [animation-delay:0ms]" />
            <span className="w-1.5 h-1.5 rounded-full bg-blue-400 animate-bounce [animation-delay:150ms]" />
            <span className="w-1.5 h-1.5 rounded-full bg-blue-400 animate-bounce [animation-delay:300ms]" />
          </span>
          {t('library.downloadingBanner')}
        </div>
      )}

      <GalleryTagSection
        source={gallery.source}
        tags={gallery.tags_array}
        translations={tagTranslations}
        tagData={tagData}
        onUpdateTag={handleUpdateTag}
        canEdit={canEdit}
        onPopoverOpenChange={setTagPopoverOpen}
      />

      {/* Image Thumbnails */}
      <div className="bg-vault-card border border-vault-border rounded-xl p-5">
        <div className="flex min-h-7 items-center justify-between gap-3 mb-3">
          <h2 className="min-w-0 text-sm font-semibold text-vault-text-secondary uppercase tracking-wide">
            {t('library.images')} ({pageCount}
            {gallery.source_pages && gallery.source_pages > pageCount
              ? `/${gallery.source_pages}`
              : ''}{' '}
            {t('library.metaPages')})
          </h2>
          {/* Select-mode actions live in the fixed bar below, so the header
              keeps one height (the grid's scrollMargin is only re-read on
              resize) and never has to fit five buttons on a phone. */}
          {!selectMode && (
            <div className="flex flex-wrap items-center justify-end gap-2">
              {canEdit && images.length > 0 && (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setSelectMode(true)}
                  className="h-auto py-1 text-xs"
                >
                  {t('library.selectImages')}
                </Button>
              )}
              {canEdit && (hiddenImages.length > 0 || excludedBlobs.length > 0) && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setShowExcluded(true)}
                  className="h-auto py-1 text-xs border border-yellow-700/50 bg-yellow-900/30 text-yellow-400 hover:bg-yellow-900/50 hover:text-yellow-400"
                >
                  {t('library.showExcluded', {
                    count: hiddenImages.length + excludedBlobs.length,
                  })}
                </Button>
              )}
            </div>
          )}
        </div>

        {imagesLoading && (
          <div className="flex justify-center py-10">
            <LoadingSpinner />
          </div>
        )}

        {!imagesLoading && (
          <>
            <VirtualGrid
              items={images}
              columns={{ base: 4, sm: 6, md: 8, lg: 10 }}
              gap={8}
              estimateHeight={estimateGalleryThumbRowHeight}
              measureRows={false}
              overscan={4}
              onLoadMore={loadMoreImages}
              hasMore={!imagesReachingEnd}
              isLoading={imagesLoadingMore}
              renderItem={(image, idx) => {
                const isSelected = selectMode && selectedIds.has(image.id)
                const tileModeClass = !selectMode
                  ? ''
                  : isSelected
                    ? 'border-2 transition-colors border-red-500 ring-2 ring-red-500/30'
                    : 'border-2 transition-colors border-vault-border hover:border-vault-border-hover'
                const openReader = () =>
                  router.push(readerHref(gallery.source, gallery.source_id, image.page_num))
                // One element in both modes: swapping the tile between a <div> and a
                // <button> on toggle made React remount every tile, so all thumbnails
                // reloaded and the grid flashed. Only handlers and classes change.
                return (
                  <div
                    key={image.id}
                    role="button"
                    tabIndex={0}
                    aria-pressed={selectMode ? isSelected : undefined}
                    onClick={(e) => {
                      if (!selectMode) openReader()
                      else if (e.shiftKey) rangeSelectTo(idx)
                      else toggleSelect(image, idx)
                    }}
                    onKeyDown={(e) => {
                      if (!selectMode) {
                        if (e.key === 'Enter') openReader()
                        return
                      }
                      if (e.key !== 'Enter' && e.key !== ' ') return
                      e.preventDefault()
                      if (e.shiftKey) rangeSelectTo(idx)
                      else toggleSelect(image, idx)
                    }}
                    onTouchStart={(e) => {
                      if (selectMode) {
                        selectLpTargetRef.current = idx
                        selLpStart(e)
                      } else {
                        activeImageRef.current = image
                        lpStart(e)
                      }
                    }}
                    onTouchMove={selectMode ? selLpMove : lpMove}
                    onTouchEnd={selectMode ? selLpEnd : lpEnd}
                    onContextMenu={(e) => {
                      if (selectMode) {
                        selectLpTargetRef.current = idx
                        selLpCtx(e)
                      } else {
                        activeImageRef.current = image
                        lpCtx(e)
                      }
                    }}
                    className={`relative group block w-full rounded cursor-pointer select-none [-webkit-touch-callout:none] ${tileModeClass}`}
                  >
                    {image.thumb_path ? (
                      <AppImage
                        src={image.thumb_path}
                        alt={`Page ${image.page_num}`}
                        loading={idx < 20 ? undefined : 'lazy'}
                        className={
                          selectMode
                            ? `w-full aspect-[3/4] object-cover rounded ${isSelected ? 'opacity-60' : ''}`
                            : 'w-full aspect-[3/4] object-cover rounded border border-vault-border group-hover:border-vault-border-hover transition-colors'
                        }
                      />
                    ) : (
                      <ThumbPlaceholder
                        category={gallery.category}
                        categories={categoryRegistry?.categories}
                        className={
                          selectMode
                            ? 'w-full aspect-[3/4] rounded'
                            : 'w-full aspect-[3/4] rounded border border-vault-border group-hover:border-vault-border-hover transition-colors'
                        }
                      >
                        {image.page_num}
                      </ThumbPlaceholder>
                    )}
                    {/* Absolute: the grid uses fixed row heights. */}
                    {markedIds.has(image.id) && <CleanupMark />}
                    <div className="absolute bottom-1 left-1 pointer-events-none">
                      <MediaBadge mediaType={image.media_type} duration={image.duration} />
                    </div>
                    {isSelected && (
                      <div className="absolute top-1 right-1 w-5 h-5 bg-red-500 rounded-full flex items-center justify-center">
                        <svg
                          className="w-3 h-3 text-white"
                          fill="none"
                          stroke="currentColor"
                          viewBox="0 0 24 24"
                        >
                          <path
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            strokeWidth={3}
                            d="M5 13l4 4L19 7"
                          />
                        </svg>
                      </div>
                    )}
                    {!selectMode && isFavorited(image.id) && (
                      <div className="absolute top-1 right-1">
                        <Heart className="w-4 h-4 fill-current text-red-400 drop-shadow" />
                      </div>
                    )}
                    {!selectMode && imageMenu?.imageId === image.id && (
                      <div className="absolute inset-0 rounded border-2 border-vault-accent pointer-events-none" />
                    )}
                  </div>
                )
              }}
            />

            {images.length === 0 && (
              <div className="grid grid-cols-4 sm:grid-cols-6 md:grid-cols-8 lg:grid-cols-10 gap-2">
                {Array.from({ length: Math.min(pageCount, 40) }).map((_, i) => (
                  <Link key={i} href={readerHref(gallery.source, gallery.source_id, i + 1)}>
                    <ThumbPlaceholder
                      category={gallery.category}
                      categories={categoryRegistry?.categories}
                      className="w-full aspect-[3/4] rounded border border-vault-border hover:border-vault-border-hover transition-colors"
                    >
                      {i + 1}
                    </ThumbPlaceholder>
                  </Link>
                ))}
              </div>
            )}
          </>
        )}
      </div>

      {selectMode && (
        <>
          {/* Keeps the last thumbnail row scrollable above the fixed bar. */}
          <div aria-hidden className="h-28 lg:h-16" />
          <div
            data-testid="image-select-bar"
            className="fixed bottom-[calc(4rem+var(--sab))] lg:bottom-0 left-0 right-0 z-50 bg-vault-card border-t border-vault-border p-3 flex flex-wrap items-center justify-end gap-2"
          >
            <span className="mr-auto text-sm text-vault-text font-medium">
              {t('library.selectedCount', { count: String(selectedIds.size) })}
            </span>
            <Button
              variant="secondary"
              size="sm"
              onClick={async () => {
                const ids = [...selectedIds].slice(0, 6)
                if (!ids.length) return
                try {
                  const result = await api.saucenao.batch(ids, true, 80)
                  const applied = result.results.filter((item) => item.source_applied).length
                  toast.success(t('library.sourceLookupComplete', { count: applied }))
                  await mutateGallery()
                } catch (error) {
                  toast.error(error instanceof Error ? error.message : String(error))
                }
              }}
              disabled={selectedIds.size === 0 || selectedIds.size > 6}
              title={t('library.sourceLookupLimit')}
              className="h-auto py-1 text-xs"
            >
              {t('library.findSources', { count: selectedIds.size })}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={handleHideSelected}
              disabled={selectedIds.size === 0 || isHiding}
              className="h-auto py-1 text-xs border border-red-700/50 bg-red-900/30 text-red-400 hover:bg-red-900/50 hover:text-red-400"
            >
              {isHiding
                ? t('library.hidingImages')
                : t('library.hideSelected', { count: selectedIds.size })}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={selectAllLoaded}
              className="h-auto py-1 text-xs"
            >
              {t('library.selectAll')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={invertSelection}
              className="h-auto py-1 text-xs"
            >
              {t('library.invertSelection')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={exitSelectMode}
              className="h-auto py-1 text-xs"
            >
              {t('library.cancelSelect')}
            </Button>
          </div>
        </>
      )}

      <Dialog
        open={showExcluded && excludedCount > 0}
        onOpenChange={setShowExcluded}
        title={`${t('library.excludedImages')} (${excludedCount})`}
      >
        <div data-testid="excluded-list" className="space-y-2">
          {hiddenImages.map((image) => (
            <div
              key={image.id}
              className="flex items-center justify-between bg-vault-input border border-vault-border rounded px-3 py-2"
            >
              <div className="flex items-center gap-3 min-w-0 mr-3">
                {image.thumb_path && (
                  <AppImage
                    src={image.thumb_path}
                    alt=""
                    className="h-12 w-9 object-cover rounded border border-vault-border"
                    sizes="36px"
                  />
                )}
                <div className="flex flex-col min-w-0">
                  <span className="text-xs text-vault-text-muted truncate">
                    {image.filename || `Page ${image.source_position ?? image.page_num}`}
                  </span>
                  {image.hidden_at && (
                    <span className="text-[10px] text-vault-text-muted">
                      {formatDate(image.hidden_at)}
                    </span>
                  )}
                </div>
              </div>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => handleRestoreImage(image.id)}
                disabled={restoringImageId === image.id}
                className="h-auto py-1 text-xs shrink-0 border border-green-700/50 bg-green-900/30 text-green-400 hover:bg-green-900/50 hover:text-green-400"
              >
                {restoringImageId === image.id ? '...' : t('library.restoreHidden')}
              </Button>
            </div>
          ))}
          {excludedBlobs.map((blob) => (
            <div
              key={blob.blob_sha256}
              className="flex items-center justify-between bg-vault-input border border-vault-border rounded px-3 py-2"
            >
              <div className="flex flex-col min-w-0 mr-3">
                <span className="text-xs text-vault-text-muted font-mono truncate">
                  {blob.blob_sha256.slice(0, 16)}...
                </span>
                {blob.excluded_at && (
                  <span className="text-[10px] text-vault-text-muted">
                    {formatDate(blob.excluded_at)}
                  </span>
                )}
              </div>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => handleRestore(blob.blob_sha256)}
                disabled={restoringHash === blob.blob_sha256}
                className="h-auto py-1 text-xs shrink-0 border border-green-700/50 bg-green-900/30 text-green-400 hover:bg-green-900/50 hover:text-green-400"
              >
                {restoringHash === blob.blob_sha256 ? '...' : t('library.restoreExcluded')}
              </Button>
            </div>
          ))}
        </div>
      </Dialog>

      {imageMenu?.open && (
        <ImageContextMenu
          open={true}
          onClose={() => setImageMenu(null)}
          position={imageMenu.position}
          imageUrl={imageMenu.imageUrl}
          imageName={imageMenu.imageName}
          onHide={handleImageHide}
          onSelect={() => enterSelectModeWith(imageMenu.imageId)}
          isFavorited={isFavorited(imageMenu.imageId)}
          onToggleFavorite={handleImageToggleFavorite}
          onFindSimilar={() => {
            setSimilarImageId(imageMenu.imageId)
            setImageMenu(null)
          }}
          onFindSource={() => {
            setSaucenaoImageId(imageMenu.imageId)
            setImageMenu(null)
          }}
        />
      )}

      {similarImageId && (
        <SimilarImagesPanel imageId={similarImageId} onClose={() => setSimilarImageId(null)} />
      )}

      {saucenaoImageId && (
        <LazySauceNaoModal imageId={saucenaoImageId} onClose={() => setSaucenaoImageId(null)} />
      )}
    </div>
  )
}

export default function GalleryDetailPage() {
  return (
    <PageContainer>
      <GalleryDetailPageInner />
    </PageContainer>
  )
}
