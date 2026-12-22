'use client'

import { useCallback, useMemo, useState, useSyncExternalStore } from 'react'

const subscribeNever = () => () => {}

/**
 * `useState` for a preference kept in web storage, safe during hydration.
 *
 * Reading storage in a `useState` initializer renders something other than the
 * server HTML: React then drops that HTML (error #418), or, when only attributes
 * differ, leaves the wrong ones on screen. This returns `serverValue` while
 * hydrating and the stored value right after; a later client-side mount reads
 * storage on its first render. The caller still writes to storage itself.
 *
 * `load` and `serverValue` must be stable (module-level or primitive).
 */
export function useStoredState<T>(
  load: () => T,
  serverValue: T,
): [T, (next: T | ((previous: T) => T)) => void] {
  const hydrated = useSyncExternalStore(
    subscribeNever,
    () => true,
    () => false,
  )
  const stored = useMemo(() => (hydrated ? load() : serverValue), [hydrated, load, serverValue])
  const [changed, setChanged] = useState<{ value: T } | null>(null)
  const setValue = useCallback(
    (next: T | ((previous: T) => T)) =>
      setChanged((previous) => ({
        value:
          typeof next === 'function'
            ? (next as (previous: T) => T)(previous ? previous.value : stored)
            : next,
      })),
    [stored],
  )
  return [changed ? changed.value : stored, setValue]
}
