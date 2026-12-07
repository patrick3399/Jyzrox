import { afterEach, describe, expect, it, vi } from 'vitest'
import { isAppleWebKit, isIOS } from '@/lib/platform'

function stubNavigator(userAgent: string, platform: string, maxTouchPoints: number) {
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(userAgent)
  vi.spyOn(navigator, 'platform', 'get').mockReturnValue(platform)
  Object.defineProperty(navigator, 'maxTouchPoints', { configurable: true, value: maxTouchPoints })
}

afterEach(() => vi.restoreAllMocks())

const MAC_SAFARI =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15'
const MAC_CHROME =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'

describe('platform detection', () => {
  it('ipados_reporting_a_mac_user_agent_counts_as_ios', () => {
    stubNavigator(MAC_SAFARI, 'MacIntel', 5)

    expect(isIOS()).toBe(true)
    expect(isAppleWebKit()).toBe(true)
  })

  it('mac_safari_is_apple_webkit_but_not_ios', () => {
    stubNavigator(MAC_SAFARI, 'MacIntel', 0)

    expect(isIOS()).toBe(false)
    expect(isAppleWebKit()).toBe(true)
  })

  it('mac_chrome_is_not_apple_webkit_despite_safari_in_its_user_agent', () => {
    stubNavigator(MAC_CHROME, 'MacIntel', 0)

    expect(isAppleWebKit()).toBe(false)
  })
})
