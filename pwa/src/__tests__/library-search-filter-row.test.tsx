/**
 * Library header + one-row search/filter bar.
 */
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const emptyParsed = {
  tags: [],
  nameOnlyTags: [],
  excludeTags: [],
  title: null,
  sources: [],
  excludeSources: [],
  rating: null,
  favorited: false,
  readingList: false,
  collection: null,
  artistId: null,
  categories: [],
  excludeCategories: [],
  importMode: null,
  sort: null,
  dir: null,
} as Record<string, unknown>

const search = vi.hoisted(() => ({
  inputValue: '',
  parsed: {} as Record<string, unknown>,
  setFilter: vi.fn(),
  clearSearch: vi.fn(),
  clearFilters: vi.fn(),
  commitSearch: vi.fn(),
  handleInputChange: vi.fn(),
  setSelectMode: vi.fn(),
  selectMode: false,
  total: 0,
  sources: [] as { value: string; label: string; count: number }[],
}))

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/lib/i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/i18n')>()),
  t: (key: string, params?: Record<string, string | number>) =>
    params ? `${key} ${Object.values(params).join(' ')}` : key,
}))
vi.mock('@/hooks/useUnifiedSearch', () => ({
  useUnifiedSearch: () => ({
    rawQuery: search.inputValue,
    inputValue: search.inputValue,
    parsed: search.parsed,
    setFilter: search.setFilter,
    commitSearch: search.commitSearch,
    clearSearch: search.clearSearch,
    clearFilters: search.clearFilters,
    handleInputChange: search.handleInputChange,
    selectMode: search.selectMode,
    setSelectMode: search.setSelectMode,
    selectedIds: new Set<number>(),
    setSelectedIds: vi.fn(),
  }),
}))
vi.mock('@/hooks/useLibraryBrowseSession', () => ({
  useLibraryBrowseSession: () => ({
    state: {
      identityKey: 'library:A',
      items: [],
      total: search.total,
      status: 'idle',
      error: null,
      hasMore: false,
    },
    loadMore: vi.fn(),
    refresh: vi.fn(),
    retry: vi.fn(),
    checkpoint: vi.fn(),
    updateView: vi.fn(),
    restoreInstruction: null,
    acknowledgeRestore: vi.fn(),
  }),
}))
vi.mock('@/hooks/useProfile', () => ({
  useProfile: () => ({ data: { username: 'member', role: 'member' } }),
}))
vi.mock('@/hooks/useLibraryFacets', () => ({
  useLibraryFacets: () => ({ data: { sources: search.sources, categories: [], uncategorized: 0 } }),
}))
vi.mock('@/hooks/useGalleries', () => ({
  useGalleryCategories: () => ({ data: { categories: [] } }),
  useLibrarySources: () => ({ data: [] }),
}))
vi.mock('@/hooks/useCollections', () => ({
  useCollections: () => ({ data: { collections: [] } }),
}))
vi.mock('@/hooks/useDatasets', () => ({
  useDatasets: () => ({ data: { datasets: [] } }),
  useAddDatasetMembers: () => ({ trigger: vi.fn() }),
}))
vi.mock('@/hooks/useDisplayPreferences', () => ({
  useDisplayPreferences: () => ({ gallery_grid_density: 'comfortable', gallery_grid_columns: 4 }),
}))
vi.mock('@/hooks/useGridKeyboard', () => ({
  useGridKeyboard: () => ({ focusedIndex: null, registerElement: vi.fn() }),
}))
vi.mock('@/components/VirtualGrid', () => ({ VirtualGrid: () => null }))
vi.mock('@/components/GalleryCard', () => ({ LibraryGalleryCard: () => null }))
vi.mock('@/components/GalleryListCard', () => ({ GalleryListCard: () => null }))
vi.mock('@/lib/api', () => ({ api: { library: {} } }))

import LibraryPage from '@/app/library/page'

const PLACEHOLDER = 'library.searchPlaceholder'
const removeButtons = () => screen.queryAllByRole('button', { name: /^library\.removeFilter/ })

beforeEach(() => {
  vi.clearAllMocks()
  search.inputValue = ''
  search.parsed = { ...emptyParsed }
  search.selectMode = false
  search.total = 0
  search.sources = []
})

describe('Library source filter names', () => {
  // The facets API labels come from the download site catalog ("Pixiv Fanbox",
  // "Twitter/X", raw keys), which differ from the names on the gallery cards.
  it.each([
    ['fanbox', 'Pixiv Fanbox', 'Fanbox'],
    ['twitter', 'Twitter/X', 'Twitter'],
    ['xiuren7', 'xiuren7', 'Xiuren7'],
    ['local:link', 'local:link', 'explorer.externalFolders'],
    ['local:copy', 'local:copy', 'explorer.jyzroxImport'],
  ])('source_%s_labelled_%s_by_the_api_shows_the_card_name_%s', (value, label, shown) => {
    search.sources = [{ value, label, count: 1 }]
    search.parsed = { ...emptyParsed, sources: [value] }
    render(<LibraryPage />)

    expect(screen.getByTitle(`library.source: ${shown}`)).toHaveTextContent(shown)
    expect(removeButtons().map((b) => b.getAttribute('aria-label'))).toEqual([
      `library.removeFilter library.source: ${shown}`,
    ])
  })
})

describe('Library sort direction toggle', () => {
  it('toggle_writes_the_opposite_direction_for_a_non_default_result', () => {
    search.parsed = { ...emptyParsed, sort: 'rating' }
    render(<LibraryPage />)
    fireEvent.click(screen.getAllByTestId('library-sort-direction')[0])
    expect(search.setFilter).toHaveBeenCalledWith('dir', 'asc')
  })

  it('toggle_writes_null_when_the_new_direction_equals_the_sort_default', () => {
    search.parsed = { ...emptyParsed, sort: 'rating', dir: 'asc' }
    render(<LibraryPage />)
    fireEvent.click(screen.getAllByTestId('library-sort-direction')[0])
    expect(search.setFilter).toHaveBeenCalledWith('dir', null)
  })

  it('toggle_uses_ascending_as_the_title_default', () => {
    search.parsed = { ...emptyParsed, sort: 'title' }
    render(<LibraryPage />)
    fireEvent.click(screen.getAllByTestId('library-sort-direction')[0])
    expect(search.setFilter).toHaveBeenCalledWith('dir', 'desc')
  })
})

describe('Library header', () => {
  it('test_header_holds_select_button_and_count_while_view_toggle_lives_in_the_search_block', () => {
    search.total = 1234
    render(<LibraryPage />)

    const heading = screen.getByRole('heading', { name: 'library.title' })
    const header = heading.closest('header') as HTMLElement
    expect(header).not.toBeNull()
    // The view toggle moved out of the header into the sticky search block.
    expect(within(header).queryByTitle('browse.gridView')).toBeNull()
    expect(within(header).queryByTitle('browse.listView')).toBeNull()
    expect(within(header).queryByTestId('library-view-inline')).toBeNull()
    const block = screen.getByTestId('library-search-block')
    const inline = within(block).getByTestId('library-view-inline')
    expect(within(inline).getByRole('radio', { name: 'browse.gridView' })).toBeInTheDocument()
    expect(within(inline).getByRole('radio', { name: 'browse.listView' })).toBeInTheDocument()

    const select = within(header).getByRole('button', { name: 'library.select' })
    expect(select).toHaveAttribute('aria-pressed', 'false')
    expect(header).toHaveTextContent('library.galleries')

    fireEvent.click(select)
    expect(search.setSelectMode).toHaveBeenCalled()
  })

  it('test_select_button_reflects_pressed_state_when_select_mode_is_on', () => {
    search.selectMode = true
    render(<LibraryPage />)

    expect(screen.getByRole('button', { name: 'library.select' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  })
})

describe('Library filter chips', () => {
  it('test_no_chip_row_without_active_filters', () => {
    render(<LibraryPage />)

    expect(removeButtons()).toHaveLength(0)
    expect(screen.queryByText('library.clearAllFilters')).toBeNull()
    expect(screen.getByRole('button', { name: 'library.filters' })).toBeInTheDocument()
  })

  it('test_filter_badge_counts_active_filters_except_the_toggles', () => {
    search.parsed = {
      ...emptyParsed,
      sources: ['pixiv'],
      rating: 4,
      favorited: true,
      readingList: true,
    }
    render(<LibraryPage />)

    const button = screen.getByRole('button', { name: 'library.filters' })
    expect(within(button).getByText('2')).toBeInTheDocument()
    expect(removeButtons()).toHaveLength(2)
  })

  it('test_filter_badge_absent_without_active_filters', () => {
    render(<LibraryPage />)

    const button = screen.getByRole('button', { name: 'library.filters' })
    expect(button).toHaveTextContent('')
  })

  it('test_chip_remove_clears_only_that_filter', () => {
    search.parsed = { ...emptyParsed, sources: ['local:link'], rating: 4 }
    render(<LibraryPage />)
    expect(removeButtons()).toHaveLength(2)

    const sourceRemove = removeButtons()[0] // source precedes rating in chip order
    fireEvent.click(sourceRemove)

    expect(search.setFilter).toHaveBeenCalledTimes(2)
    expect(search.setFilter).toHaveBeenCalledWith('source', null)
    expect(search.setFilter).toHaveBeenCalledWith('import', null)
    expect(search.setFilter).not.toHaveBeenCalledWith('rating', null)
    expect(search.clearFilters).not.toHaveBeenCalled()
  })

  it('test_clear_all_hidden_with_single_chip_and_shown_with_two', () => {
    search.parsed = { ...emptyParsed, rating: 4, favorited: true, readingList: true }
    const view = render(<LibraryPage />)
    expect(screen.queryByText('library.clearAllFilters')).toBeNull()
    view.unmount()

    search.parsed = { ...emptyParsed, sources: ['pixiv'], rating: 4 }
    render(<LibraryPage />)
    fireEvent.click(screen.getByText('library.clearAllFilters'))
    expect(search.clearFilters).toHaveBeenCalledTimes(1)
  })

  it('test_clear_all_leads_the_chip_row_outside_the_scroller_so_overflowing_chips_cannot_push_it_away', () => {
    search.parsed = { ...emptyParsed, sources: ['pixiv'], rating: 4 }
    render(<LibraryPage />)
    const clear = screen.getByText('library.clearAllFilters')
    const scroller = screen.getByTestId('library-filter-chips')

    expect(scroller).not.toContainElement(clear)
    expect(clear.compareDocumentPosition(scroller) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(removeButtons().every((button) => scroller.contains(button))).toBe(true)
  })

  it('test_chip_row_scrolls_sideways_without_a_native_scrollbar', () => {
    search.parsed = { ...emptyParsed, sources: ['pixiv'], rating: 4 }
    render(<LibraryPage />)
    const scroller = screen.getByTestId('library-filter-chips')

    expect(scroller.className).toMatch(/(^|\s)overflow-x-auto(\s|$)/)
    expect(scroller.className).toContain('[scrollbar-width:none]')
    expect(scroller.className).toContain('[&::-webkit-scrollbar]:hidden')
  })
})

describe('Library favorite and reading-list toggles', () => {
  const FAVORITES = 'library.favoritesOnly'
  const READING_LIST = 'library.readingListOnly'

  it('test_toggles_sit_between_search_input_and_filter_button', () => {
    render(<LibraryPage />)
    const input = screen.getByPlaceholderText(PLACEHOLDER)
    const favorites = screen.getByRole('button', { name: FAVORITES })
    const readingList = screen.getByRole('button', { name: READING_LIST })
    const filters = screen.getByRole('button', { name: 'library.filters' })

    const follows = (a: Element, b: Element) =>
      a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING
    expect(follows(input, favorites)).toBeTruthy()
    expect(follows(favorites, readingList)).toBeTruthy()
    expect(follows(readingList, filters)).toBeTruthy()
  })

  it('test_off_toggle_turns_only_its_own_filter_on', () => {
    render(<LibraryPage />)

    fireEvent.click(screen.getByRole('button', { name: FAVORITES }))
    expect(search.setFilter).toHaveBeenCalledTimes(1)
    expect(search.setFilter).toHaveBeenLastCalledWith('favorited', 'true')

    fireEvent.click(screen.getByRole('button', { name: READING_LIST }))
    expect(search.setFilter).toHaveBeenCalledTimes(2)
    expect(search.setFilter).toHaveBeenLastCalledWith('rl', 'true')
  })

  it('test_on_toggle_clears_only_its_own_filter', () => {
    search.parsed = { ...emptyParsed, favorited: true, readingList: true }
    render(<LibraryPage />)

    fireEvent.click(screen.getByRole('button', { name: READING_LIST }))

    expect(search.setFilter).toHaveBeenCalledTimes(1)
    expect(search.setFilter).toHaveBeenCalledWith('rl', null)
  })

  it('test_toggle_pressed_state_follows_the_parsed_query', () => {
    search.parsed = { ...emptyParsed, favorited: true }
    render(<LibraryPage />)

    expect(screen.getByRole('button', { name: FAVORITES })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: READING_LIST })).toHaveAttribute(
      'aria-pressed',
      'false',
    )
  })

  it('test_active_toggles_add_no_chip_or_filter_badge', () => {
    search.parsed = { ...emptyParsed, favorited: true, readingList: true }
    render(<LibraryPage />)

    expect(removeButtons()).toHaveLength(0)
    expect(screen.getByRole('button', { name: 'library.filters' })).toHaveTextContent('')
  })

  it('test_pointer_press_does_not_move_focus_so_the_scroll_reveal_stays_unlocked', () => {
    render(<LibraryPage />)

    // The search block locks its scroll reveal while it contains focus.
    expect(fireEvent.mouseDown(screen.getByRole('button', { name: FAVORITES }))).toBe(false)
    expect(fireEvent.mouseDown(screen.getByRole('button', { name: READING_LIST }))).toBe(false)
  })

  it('test_filter_panel_no_longer_holds_the_favorite_and_reading_list_checkboxes', () => {
    const { container } = render(<LibraryPage />)

    expect(container.querySelectorAll('#library-filter-panel input[type="checkbox"]')).toHaveLength(
      0,
    )
  })
})

describe('Library view controls placement', () => {
  const follows = (a: Element, b: Element) =>
    a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING

  it('test_view_controls_sit_left_of_the_search_input_apart_from_the_filters', () => {
    render(<LibraryPage />)
    const input = screen.getByPlaceholderText(PLACEHOLDER)
    const favorites = screen.getByRole('button', { name: 'library.favoritesOnly' })

    for (const testId of [
      'library-view-menu-button',
      'library-view-inline',
      'library-density-button',
    ]) {
      const control = screen.getByTestId(testId)
      expect(follows(control, input)).toBeTruthy()
      // Not inside the filter group's wrapper.
      expect(favorites.parentElement?.contains(control)).toBe(false)
    }
  })

  it('test_focusing_the_input_collapses_the_view_controls_too', () => {
    render(<LibraryPage />)
    const control = screen.getByTestId('library-view-menu-button')
    const wrapper = () => control.closest('[aria-hidden="true"]')

    expect(wrapper()).toBeNull()

    fireEvent.focus(screen.getByPlaceholderText(PLACEHOLDER))

    expect(wrapper()).not.toBeNull()
    expect(wrapper()).toHaveAttribute('inert')
  })
})

describe('Library search focus behaviour', () => {
  it('test_focus_hides_toolbar_buttons_and_shows_cancel', () => {
    render(<LibraryPage />)
    const input = screen.getByPlaceholderText(PLACEHOLDER)
    const buttons = () =>
      ['library.favoritesOnly', 'library.readingListOnly', 'library.filters'].map((name) =>
        screen.getByRole('button', { name, hidden: true }),
      )

    for (const button of buttons()) expect(button.closest('[aria-hidden="true"]')).toBeNull()
    expect(screen.queryByRole('button', { name: 'common.cancel' })).toBeNull()

    fireEvent.focus(input)

    for (const button of buttons()) {
      expect(button.closest('[aria-hidden="true"]')).not.toBeNull()
      expect(button).toHaveAttribute('tabindex', '-1')
    }
    expect(screen.getByRole('button', { name: 'common.cancel' })).toBeInTheDocument()
  })

  it('test_cancel_clears_text', () => {
    search.inputValue = 'rem'
    render(<LibraryPage />)
    const input = screen.getByPlaceholderText(PLACEHOLDER)
    act(() => input.focus())
    expect(document.activeElement).toBe(input)

    const cancel = screen.getByRole('button', { name: 'common.cancel' })
    fireEvent.click(cancel)

    expect(search.clearSearch).toHaveBeenCalledTimes(1)
    expect(document.activeElement).not.toBe(input)
  })

  it('test_enter_commits_and_blurs', () => {
    search.inputValue = 'rem source:pixiv'
    render(<LibraryPage />)
    const input = screen.getByPlaceholderText(PLACEHOLDER)
    act(() => input.focus())

    fireEvent.keyDown(input, { key: 'Enter' })

    expect(search.commitSearch).toHaveBeenCalledWith('rem source:pixiv')
    expect(document.activeElement).not.toBe(input)
  })

  it('test_typing_calls_handle_input_change_with_text', () => {
    render(<LibraryPage />)
    fireEvent.change(screen.getByPlaceholderText(PLACEHOLDER), { target: { value: 'ram' } })

    expect(search.handleInputChange).toHaveBeenCalledWith('ram')
  })
})

function mockViewport(desktop: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn((query: string) => ({
      matches: desktop && query === '(min-width: 64rem)',
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  )
}

describe('Library filter panel', () => {
  // jsdom's own matchMedia reports a 1024px (desktop) viewport; these are phone tests.
  beforeEach(() => mockViewport(false))
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('library_page_mobile_filter_button_expands_inline_panel_not_a_dialog', () => {
    const { container } = render(<LibraryPage />)
    const button = screen.getByRole('button', { name: 'library.filters' })
    const desktopPanel = container.querySelector('#library-filter-panel')
    const panel = container.querySelector('#library-mobile-filter-panel') as HTMLElement

    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(button).toHaveAttribute('aria-controls', 'library-mobile-filter-panel')
    expect(panel).toHaveAttribute('inert')
    expect(panel.className).toMatch(/(^|\s)grid-rows-\[0fr\](\s|$)/)
    expect(panel.className).toMatch(/(^|\s)lg:hidden(\s|$)/)
    // Not a phone control: the desktop panel stays inert and hidden below lg.
    expect(desktopPanel).toHaveAttribute('inert')
    expect(desktopPanel?.className).toMatch(/(^|\s)hidden(\s|$)/)

    fireEvent.click(button)

    expect(screen.queryByRole('dialog')).toBeNull()
    expect(button).toHaveAttribute('aria-expanded', 'true')
    expect(panel).not.toHaveAttribute('inert')
    expect(panel.className).toMatch(/(^|\s)grid-rows-\[1fr\](\s|$)/)
    expect(within(panel).getByText('library.filterCategory')).toBeInTheDocument()
    expect(desktopPanel).toHaveAttribute('inert')
    // Only the pill row: nothing is expanded until a pill is tapped.
    expect(screen.queryByTestId('library-filter-section')).toBeNull()

    fireEvent.click(within(panel).getByText('library.rating'))
    expect(screen.getByTestId('library-filter-section')).toBeInTheDocument()

    fireEvent.click(button)
    expect(panel).toHaveAttribute('inert')
    expect(screen.queryByTestId('library-filter-section')).toBeNull()
  })

  it('test_syntax_help_stays_hidden_until_its_toggle_in_the_panel_is_pressed', () => {
    render(<LibraryPage />)
    expect(screen.queryByText(/library\.syntaxTagSearch/)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /library\.syntaxHelp/ }))

    expect(screen.getByText(/library\.syntaxTagSearch/)).toBeInTheDocument()
    expect(screen.getByText(/library\.syntaxMultiFacet/)).toBeInTheDocument()
    expect(screen.getByText(/library\.syntaxExcludeFacet/)).toBeInTheDocument()
  })
})

describe('Library search block scroll reveal', () => {
  it('test_search_block_is_sticky_below_the_status_bar_and_holds_search_panel_and_chips', () => {
    const { container } = render(<LibraryPage />)
    const block = screen.getByTestId('library-search-block')

    expect(block.className).toMatch(/(^|\s)sticky(\s|$)/)
    expect(block.style.top).toBe('var(--sat)')
    expect(block).toContainElement(screen.getByPlaceholderText(PLACEHOLDER))
    expect(block).toContainElement(container.querySelector('#library-filter-panel') as HTMLElement)
    // At the top of the page nothing is slid away.
    expect(block).not.toHaveAttribute('data-scroll-hidden')
    expect(block.style.transform).toBe('')
  })
})

describe('Library filter panel on desktop', () => {
  function scrollPage(sentinel: HTMLElement, y: number) {
    // The sentinel moves up exactly as far as the page scrolls.
    sentinel.getBoundingClientRect = () => ({ top: 100 - y, bottom: 100 - y }) as DOMRect
    Object.defineProperty(window, 'scrollY', { value: y, configurable: true })
    act(() => {
      window.dispatchEvent(new Event('scroll'))
    })
  }

  beforeEach(() => {
    Object.defineProperty(window, 'scrollY', { value: 0, configurable: true })
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      cb(0)
      return 0
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('test_desktop_viewport_shows_the_filter_panel_expanded_without_a_toggle', () => {
    mockViewport(true)
    const { container } = render(<LibraryPage />)
    const panel = container.querySelector('#library-filter-panel') as HTMLElement

    expect(panel).not.toHaveAttribute('inert')
    expect(panel.className).toMatch(/(^|\s)grid-rows-\[1fr\](\s|$)/)
    // First paint (before matchMedia is read) already expands it at lg.
    expect(panel.className).toMatch(/(^|\s)lg:grid-rows-\[1fr\](\s|$)/)
    expect(panel.querySelectorAll('select').length).toBeGreaterThan(0)
    // Category / Source are facet buttons, not selects, and come first.
    const facetButtons = within(panel).getAllByRole('button', { expanded: false })
    expect(facetButtons[0]).toHaveTextContent('library.filterCategory')
    expect(facetButtons[1]).toHaveTextContent('library.source')
    expect(screen.getByRole('button', { name: 'library.filters' }).className).toMatch(
      /(^|\s)lg:hidden(\s|$)/,
    )
  })

  it('test_desktop_expanded_panel_does_not_pin_the_block_so_scrolling_down_hides_it', () => {
    mockViewport(true)
    render(<LibraryPage />)
    const block = screen.getByTestId('library-search-block')
    const sentinel = block.previousElementSibling as HTMLElement

    scrollPage(sentinel, 400)
    scrollPage(sentinel, 800)
    expect(block).toHaveAttribute('data-scroll-hidden')

    scrollPage(sentinel, 760)
    expect(block).not.toHaveAttribute('data-scroll-hidden')
  })

  it('test_phone_open_panel_does_not_pin_the_block_and_scrolling_down_collapses_the_section', () => {
    mockViewport(false)
    const { container } = render(<LibraryPage />)
    const panel = container.querySelector('#library-mobile-filter-panel') as HTMLElement
    const block = screen.getByTestId('library-search-block')
    const sentinel = block.previousElementSibling as HTMLElement

    fireEvent.click(screen.getByRole('button', { name: 'library.filters' }))
    fireEvent.click(within(panel).getByText('library.rating'))
    expect(screen.getByTestId('library-filter-section')).toBeInTheDocument()

    scrollPage(sentinel, 400)
    scrollPage(sentinel, 800)
    expect(block).toHaveAttribute('data-scroll-hidden')

    // Back up: the pill row is still there, the expanded section is not.
    scrollPage(sentinel, 760)
    expect(block).not.toHaveAttribute('data-scroll-hidden')
    expect(panel).not.toHaveAttribute('inert')
    expect(screen.queryByTestId('library-filter-section')).toBeNull()
  })

  it('test_phone_panel_checkbox_focus_does_not_pin_the_block_but_the_search_input_does', () => {
    mockViewport(false)
    const { container } = render(<LibraryPage />)
    const panel = container.querySelector('#library-mobile-filter-panel') as HTMLElement
    const block = screen.getByTestId('library-search-block')
    const sentinel = block.previousElementSibling as HTMLElement

    fireEvent.click(screen.getByRole('button', { name: 'library.filters' }))
    fireEvent.click(within(panel).getByText('library.source'))
    fireEvent.focus(within(panel).getAllByRole('radio')[0])
    scrollPage(sentinel, 400)
    scrollPage(sentinel, 800)
    expect(block).toHaveAttribute('data-scroll-hidden')

    scrollPage(sentinel, 760)
    fireEvent.focus(screen.getByPlaceholderText(PLACEHOLDER))
    scrollPage(sentinel, 1200)
    expect(block).not.toHaveAttribute('data-scroll-hidden')
  })
})
