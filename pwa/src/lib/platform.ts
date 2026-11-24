/**
 * iPhone, iPod or iPad. iPadOS reports a desktop Mac user agent, so a "Mac"
 * with a touch screen counts too.
 */
export function isIOS(): boolean {
  if (typeof navigator === 'undefined') return false
  return (
    /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  )
}
