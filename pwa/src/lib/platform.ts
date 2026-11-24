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

/**
 * Apple's WebKit: every iOS browser, plus Safari on macOS. It honours
 * navigator.share() and clipboard writes only while the tap itself is being
 * handled, where Chromium keeps the activation for seconds.
 */
export function isAppleWebKit(): boolean {
  if (isIOS()) return true
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent
  return /Macintosh/.test(ua) && /Safari\//.test(ua) && !/Chrome|Chromium|Edg|OPR|Firefox/.test(ua)
}
