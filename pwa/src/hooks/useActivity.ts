import { useMemo } from 'react'
import useSWRInfinite from 'swr/infinite'
import { api } from '@/lib/api'
import type { ActivityParams } from '@/lib/api/activity'
import type { ActivityPage } from '@/lib/types'

const PAGE_SIZE = 100
/** New activity shows up within 2 s (the backend writes every 0.5 s); SWR pauses polling while the page is hidden. */
const REFRESH_MS = 1250

type ActivityKey = readonly ['activity', ActivityParams]

export function useActivity(filters: Omit<ActivityParams, 'before_id' | 'limit'>) {
  const getKey = (index: number, prev: ActivityPage | null): ActivityKey | null => {
    if (prev && prev.next_before_id === null) return null
    const before_id = index === 0 ? undefined : (prev?.next_before_id ?? undefined)
    return ['activity', { ...filters, limit: PAGE_SIZE, before_id }]
  }
  const { data, error, size, setSize, mutate } = useSWRInfinite<ActivityPage>(
    getKey,
    ([, params]: ActivityKey) => api.activity.list(params),
    { revalidateOnFocus: false, refreshInterval: REFRESH_MS },
  )
  const items = useMemo(() => (data ? data.flatMap((p) => p.items) : []), [data])

  return {
    items,
    error,
    isLoading: !data && !error,
    isLoadingMore: !error && !!data && size > data.length,
    hasMore: Boolean(data?.[data.length - 1]?.next_before_id),
    loadMore: () => setSize(size + 1),
    retry: () => mutate(),
  }
}
