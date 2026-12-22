import { mutate } from 'swr'

const PREFIXES = ['cleanup/', 'library/', 'gallery/', 'explorer-', 'dashboard/recent']

/**
 * Revalidate everything that shows image visibility, after a hide, undo or purge.
 * `keepImages` leaves the open proposal grid alone; its owner reloads it itself.
 */
export function invalidateAfterCleanup({ keepImages = false } = {}) {
  return mutate((key) => {
    const head = Array.isArray(key) ? key[0] : key
    if (typeof head !== 'string') return false
    if (keepImages && head === 'cleanup/images') return false
    return PREFIXES.some((prefix) => head.startsWith(prefix))
  })
}
