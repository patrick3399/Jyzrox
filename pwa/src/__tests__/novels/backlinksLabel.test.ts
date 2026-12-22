import { describe, it, expect } from 'vitest'
import en from '@/lib/i18n/en'

describe('novels.backlinks label', () => {
  it('reads "Linked notes" (the chips are outgoing [[links]], not backlinks)', () => {
    expect((en as Record<string, string>)['novels.backlinks']).toBe('Linked notes')
  })
})
