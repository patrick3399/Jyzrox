import { apiFetch, qs } from './client'

import type {
  CleanupDecideResult,
  CleanupGalleryList,
  CleanupHiddenList,
  CleanupImageList,
  CleanupSummary,
  CleanupUndoResult,
} from '../types'

// ── Clean-up page ────────────────────────────────────────────────────

export const cleanup = {
  summary: (min_score: number) =>
    apiFetch<CleanupSummary>(`/api/cleanup/summary${qs({ min_score })}`),

  galleries: (params: { min_score: number; offset: number; limit: number }) =>
    apiFetch<CleanupGalleryList>(`/api/cleanup/galleries${qs(params)}`),

  images: (galleryId: number, params: { min_score: number; limit: number }) =>
    apiFetch<CleanupImageList>(`/api/cleanup/galleries/${galleryId}/images${qs(params)}`),

  imageIds: (galleryId: number, min_score: number) =>
    apiFetch<{ image_ids: number[] }>(
      `/api/cleanup/galleries/${galleryId}/image-ids${qs({ min_score })}`,
    ),

  decide: (galleryId: number, body: { hide_ids: number[]; keep_ids: number[] }) =>
    apiFetch<CleanupDecideResult>(`/api/cleanup/galleries/${galleryId}/decide`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  hideSuggested: (
    galleryId: number,
    body: { min_score: number; suggested_before: string; except_ids: number[] },
  ) =>
    apiFetch<{ hidden_ids: number[] }>(`/api/cleanup/galleries/${galleryId}/hide-suggested`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  undo: (galleryId: number, body: { restore_ids: number[]; unkeep_ids: number[] }) =>
    apiFetch<CleanupUndoResult>(`/api/cleanup/galleries/${galleryId}/undo`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  hidden: (params: { offset: number; limit: number }) =>
    apiFetch<CleanupHiddenList>(`/api/cleanup/hidden${qs(params)}`),
}
