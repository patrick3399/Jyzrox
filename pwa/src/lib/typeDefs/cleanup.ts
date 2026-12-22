// ── Clean-up page (hide suggestions, hidden images) ───────────────────

export interface CleanupSummary {
  suggested_images: number
  suggested_galleries: number
  hidden_images: number
  hidden_reclaimable_bytes: number
  as_of: string
}

export interface CleanupGallery {
  gallery_id: number
  source: string
  source_id: string
  title: string | null
  count: number
}

export interface CleanupGalleryList {
  total: number
  items: CleanupGallery[]
}

export interface CleanupImage {
  image_id: number
  page_num: number | null
  media_type: string
  width: number | null
  height: number | null
  score: number
  reason: string | null
  thumb_path: string | null
  thumb_srcset: string | null
  file_path: string | null
}

export interface CleanupImageList {
  gallery: Pick<CleanupGallery, 'source' | 'source_id' | 'title'>
  total: number
  items: CleanupImage[]
}

export interface CleanupDecideResult {
  hidden_ids: number[]
  kept_ids: number[]
  remaining_pages: number
}

export interface CleanupUndoResult {
  restored: number
  unkept: number
  remaining_pages: number
}

export interface CleanupHiddenGallery extends CleanupGallery {
  reclaimable_bytes: number
}

export interface CleanupHiddenList {
  total: number
  as_of: string
  items: CleanupHiddenGallery[]
}
