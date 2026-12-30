import { beforeEach, describe, expect, it, vi } from 'vitest'
const api = vi.hoisted(() => ({ available: vi.fn(), translations: vi.fn(), save: vi.fn() }))
vi.mock('@/utils/language-api', () => ({ readAvailableLanguages: api.available,
  readLanguageCatalog: async (code: string) => ({ frontend: await api.translations(code), extensions: {} }),
  saveCurrentUserLanguage: api.save }))
beforeEach(() => { vi.resetModules(); vi.clearAllMocks(); localStorage.clear(); api.available.mockResolvedValue(['en','de']); api.translations.mockResolvedValue({ custom: { title: 'First package' } }); api.save.mockResolvedValue(undefined) })
describe('current language extension data', () => {
  it('re-reads active languages on another tab’s signal, never accepting its payload as data', async () => {
    const { i18n, watchLanguagePackages } = await import('./i18n')
    await i18n.refreshLanguages(true)
    const stop = watchLanguagePackages()
    try {
      const key = localStorage.key(0)!
      api.available.mockResolvedValue(['en'])
      window.dispatchEvent(new StorageEvent('storage', { key, newValue: 'fr' }))
      await vi.waitFor(() => expect(i18n.getAvailableLanguages()).toEqual(['en']))
      expect(api.save).not.toHaveBeenCalled()
    } finally { stop() }
  })
  it('discovers generic installed languages without importing a bundled locale', async () => {
    const { i18n, initializeI18n } = await import('./i18n')
    localStorage.setItem('preferredLanguage','de')
    await initializeI18n()
    expect(i18n.getAvailableLanguages()).toEqual(['en','de'])
    expect(i18n.t('custom.title')).toBe('First package')
    expect(api.translations).toHaveBeenCalledWith('de')
  })
  it('replaces old keys on a package change and returns to English after disable', async () => {
    const { i18n } = await import('./i18n')
    await i18n.refreshLanguages(); await i18n.setLanguage('de',false)
    api.translations.mockResolvedValue({ replacement: { title: 'Replacement' } })
    await i18n.refreshLanguages()
    expect(i18n.t('custom.title')).toBe('custom.title')
    expect(i18n.t('replacement.title')).toBe('Replacement')
    api.available.mockResolvedValue(['en'])
    await i18n.refreshLanguages()
    expect(i18n.getCurrentLanguage()).toBe('en')
    expect(i18n.t('replacement.title')).toBe('replacement.title')
    expect(api.save).not.toHaveBeenCalled()
  })
  it('starts the English administration if optional language discovery fails', async () => {
    api.available.mockRejectedValue(new Error('unavailable'))
    const { i18n, initializeI18n } = await import('./i18n')
    localStorage.setItem('preferredLanguage','de')
    await initializeI18n()
    expect(i18n.getCurrentLanguage()).toBe('en')
    expect(i18n.getAvailableLanguages()).toEqual(['en'])
  })
})
