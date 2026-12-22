/**
 * A saved preference must not change the first (hydration) render: React would
 * drop the server HTML, or keep the server's attributes and show a wrong state.
 */

import { act, render, screen } from '@testing-library/react'
import { hydrateRoot } from 'react-dom/client'
import { renderToString } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/lib/api', () => ({ api: {} }))
vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), replace: vi.fn() }),
  usePathname: () => '/settings/general',
}))
vi.mock('@/components/LocaleProvider', () => ({
  useLocale: () => ({ locale: 'en', setLocale: vi.fn(), isAutomatic: true }),
}))

import GeneralSettingsPage from '@/app/settings/general/page'
import { useStoredState } from '@/hooks/useStoredState'

const load = () => (localStorage.getItem('mode') === 'list' ? 'list' : 'grid')

function View() {
  const [mode, setMode] = useStoredState(load, 'grid')
  return (
    <div>
      {mode === 'grid' && <i>density</i>}
      <button onClick={() => setMode((m) => (m === 'list' ? 'grid' : 'list'))}>{mode}</button>
    </div>
  )
}

/** Server HTML is rendered without `window`, as in Node. */
function serverHtml(node: React.ReactNode) {
  vi.stubGlobal('window', undefined)
  try {
    return renderToString(node)
  } finally {
    vi.unstubAllGlobals()
  }
}

async function hydrate(node: React.ReactNode) {
  const container = document.createElement('div')
  container.innerHTML = serverHtml(node)
  document.body.appendChild(container)
  const onRecoverableError = vi.fn()
  await act(async () => {
    hydrateRoot(container, node, { onRecoverableError })
  })
  return { container, onRecoverableError }
}

beforeEach(() => localStorage.clear())
afterEach(() => {
  document.body.innerHTML = ''
})

describe('useStoredState', () => {
  it('hydrates without a mismatch when the stored value differs from the server value', async () => {
    localStorage.setItem('mode', 'list')
    const { container, onRecoverableError } = await hydrate(<View />)

    expect(onRecoverableError).not.toHaveBeenCalled()
    expect(container.querySelector('button')).toHaveTextContent('list')
    expect(container.querySelector('i')).toBeNull()
  })

  it('reads storage on the first render of a client-side mount', () => {
    localStorage.setItem('mode', 'list')
    const seen: string[] = []
    function Probe() {
      seen.push(useStoredState(load, 'grid')[0])
      return null
    }
    render(<Probe />)
    expect(seen[0]).toBe('list')
  })

  it('updates from the stored value and keeps the choice', async () => {
    localStorage.setItem('mode', 'list')
    render(<View />)
    await act(async () => screen.getByRole('button').click())
    expect(screen.getByRole('button')).toHaveTextContent('grid')
  })
})

describe('General settings after a page reload', () => {
  it('shows both history toggles as on when they are enabled', async () => {
    const { container } = await hydrate(<GeneralSettingsPage />)

    const switches = [...container.querySelectorAll('[role=switch]')]
    expect(switches).toHaveLength(2)
    expect(switches.map((s) => s.getAttribute('aria-checked'))).toEqual(['true', 'true'])
  })
})
