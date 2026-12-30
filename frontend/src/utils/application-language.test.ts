import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { createApplicationHost } from './application-host'
import { i18n } from './i18n'

const api = vi.hoisted(() => ({ available: vi.fn(), catalog: vi.fn(), save: vi.fn() }))
vi.mock('./language-api', () => ({
  readAvailableLanguages: api.available, readLanguageCatalog: api.catalog, saveCurrentUserLanguage: api.save,
}))

const create = (module_id: string) => createApplicationHost({
  module_id, version: '1.0.0', name: 'Sample', source_sha256: 'a'.repeat(64), styles: [], entrypoints: [],
}, { entrypoint_id: 'main', kind: 'route', source: 'source/frontend/Page.vue',
  label: { en: 'Home' }, asset_url: '/asset.mjs', application_audience: 'operator' })

beforeEach(async () => {
  vi.clearAllMocks()
  api.available.mockResolvedValue(['en', 'de', 'de-AT'])
  api.catalog.mockImplementation(async (code: string) => ({ frontend: {}, extensions: {
    'org.example.one': { page: code === 'de' ? { title: 'Eins', back: 'Zurück' } : { title: 'Titel' } },
    'org.example.two': { page: { title: 'Zwei' } },
  } }))
  await i18n.setLanguage('en', false)
  await i18n.refreshLanguages()
})

describe('language packages and the application presentation host', () => {
  it('resolves individual messages only for the bound module and follows a live replacement', async () => {
    const a = create('org.example.one'), b = create('org.example.two')
    const p = a.host.presentation
    const changes = vi.fn()
    p.subscribe(changes)
    expect(Object.isFrozen(p.getInfo().availableLanguages)).toBe(true)
    expect(p.getInfo().availableLanguages).toEqual(['en', 'de', 'de-AT'])
    expect(p.translate('page.title', 'Title')).toBe('Title')
    await i18n.setLanguage('de-AT', false)
    expect(p.translate('page.title', 'Title')).toBe('Titel')
    expect(p.translate('page.back', 'Back')).toBe('Zurück')
    expect(b.host.presentation.translate('page.title', 'Title')).toBe('Zwei')
    expect(b.host.presentation.translate('page.back', 'Back')).toBe('Back')
    expect(() => p.translate('page.title', ' ')).toThrow()
    api.catalog.mockResolvedValue({ frontend: {}, extensions: {} })
    await i18n.refreshLanguages()
    await nextTick()
    expect(changes).toHaveBeenCalledTimes(2)
    expect(p.translate('page.title', 'Title')).toBe('Title')
    a.dispose(); b.dispose()
    await i18n.setLanguage('en', false)
    await nextTick()
    expect(changes).toHaveBeenCalledTimes(2)
    expect(() => p.translate('page.title', 'Title')).toThrow()
    expect(api.save).not.toHaveBeenCalled()
  })

  it('does not resurrect a disabled language when an earlier fetch completes', async () => {
    let finish!: (value: unknown) => void
    api.catalog.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const loading = i18n.setLanguage('de')
    api.available.mockResolvedValue(['en'])
    await i18n.refreshLanguages()
    finish({ frontend: { stale: 'Stale' }, extensions: {} })
    await loading
    expect(i18n.getCurrentLanguage()).toBe('en')
    expect(i18n.getAvailableLanguages()).toEqual(['en'])
    expect(i18n.t('stale', 'Current')).toBe('Current')
    expect(api.save).not.toHaveBeenCalled()
  })
})
