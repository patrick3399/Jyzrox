import { useMemo } from 'react'
import useSWR from 'swr'
import { DEFAULT_MIN_SCORE, loadMinScore } from '@/components/cleanup/sensitivity'
import { useStoredState } from '@/hooks/useStoredState'
import { api } from '@/lib/api'

/** Images of a gallery that wait on the clean-up page, at the level chosen there. */
export function useCleanupMarks(galleryId: number | undefined, enabled: boolean) {
  const [minScore] = useStoredState(loadMinScore, DEFAULT_MIN_SCORE)
  const { data, mutate } = useSWR(
    enabled && galleryId ? ['cleanup/image-ids', galleryId, minScore] : null,
    ([, id, score]) => api.cleanup.imageIds(id, score),
    { revalidateOnFocus: false },
  )
  const markedIds = useMemo(() => new Set(data?.image_ids), [data])
  return { markedIds, refreshMarks: mutate }
}
