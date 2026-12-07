import { afterEach, vi } from 'vitest'
import { cleanup } from '@testing-library/react'
// Registers the matchers and their types (jest-dom 8 supports vitest 5 only).
import '@testing-library/jest-dom/vitest'

// The browser build starts with no dictionary until LocaleProvider loads one.
// Tests render without that provider and assert on the English strings.
vi.mock('@/lib/i18n/initialDictionaries', async () => ({
  initialDictionaries: { en: (await import('@/lib/i18n/en')).default },
}))

afterEach(() => {
  cleanup()
})
