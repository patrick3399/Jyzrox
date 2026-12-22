const keyFor = (galleryId: number) => `cleanup_kept:${galleryId}`

/**
 * Images the user switched to "keep" but has not submitted yet. Stored for the
 * tab session, so looking at the gallery and coming back does not reset them
 * to "hide".
 */
export function loadKept(galleryId: number): Set<number> {
  try {
    const stored: unknown = JSON.parse(sessionStorage.getItem(keyFor(galleryId)) ?? '[]')
    return new Set(Array.isArray(stored) ? stored.filter((id) => typeof id === 'number') : [])
  } catch {
    return new Set()
  }
}

export function saveKept(galleryId: number, kept: ReadonlySet<number>): void {
  try {
    if (kept.size > 0) sessionStorage.setItem(keyFor(galleryId), JSON.stringify([...kept]))
    else sessionStorage.removeItem(keyFor(galleryId))
  } catch {
    // Private mode or a full quota: the choice lasts while the page is open.
  }
}
