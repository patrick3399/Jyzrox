import { mutate } from 'swr'

const PREFIXES = ['cleanup/', 'library/', 'gallery/', 'explorer-', 'dashboard/recent']

/**
 * Revalidate everything that shows image visibility, after a hide, undo or purge.
 * `keepImages` leaves the open proposal grid alone; its owner reloads it itself.
 */
export function invalidateAfterCleanup({ keepImages = false } = {}) {
  // An infinite list only reloads its first page when it mounts again. Dropping
  // the cached pages makes the gallery reload all of them on the way back.
  void mutate((key) => Array.isArray(key) && key[0] === 'gallery/images/infinite', undefined, {
    revalidate: false,
  })
  return mutate((key) => {
    const head = Array.isArray(key) ? key[0] : key
    if (typeof head !== 'string') return false
    if (keepImages && head === 'cleanup/images') return false
    return PREFIXES.some((prefix) => head.startsWith(prefix))
  })
}
