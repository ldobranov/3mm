/**
 * Clean, simple internationalization (i18n) utilities
 */

import { ref, computed } from 'vue'
import { readAvailableLanguages, readLanguageCatalog, saveCurrentUserLanguage } from '@/utils/language-api'
import coreEnglish from '@/locales/en.json'

const packagesChanged = '3mm:language-packages-changed'

interface Translations {
  [key: string]: any
}

class FrontendI18n {
  private translations: Map<string, Translations> = new Map()
  private currentLanguage = ref('en')
  private available = ref<string[]>(['en'])
  private version = ref(0)
  private languageGeneration = 0
  private discoveryGeneration = 0
  private discovered = false
  private applications = new Map<string, Translations>()

  constructor() {
    this.translations.set('en', coreEnglish)
  }

  // Deep merge function for nested objects
  private deepMerge(target: any, source: any): any {
    const result = { ...target }
    for (const key in source) {
      if (['__proto__', 'prototype', 'constructor'].includes(key)) continue;
      if (source[key] && typeof source[key] === 'object' && !Array.isArray(source[key])) {
        result[key] = this.deepMerge(result[key] || {}, source[key])
      } else {
        result[key] = source[key]
      }
    }
    return result
  }

  async refreshLanguages(notifyOtherTabs = false) {
    if (notifyOtherTabs) {
      // Only signal invalidation. Other tabs read the validated list from Core.
      try { localStorage.setItem(packagesChanged, String(Date.now())) } catch { /* Storage is optional. */ }
    }
    const discovery = ++this.discoveryGeneration
    const languages = await readAvailableLanguages()
    if (discovery !== this.discoveryGeneration) return
    this.discovered = true
    ++this.languageGeneration
    this.available.value = languages
    for (const code of this.translations.keys()) {
      if (!languages.includes(code)) {
        this.translations.delete(code)
        this.applications.delete(code)
      }
    }
    const current = this.currentLanguage.value
    if (!languages.includes(current)) await this.setLanguage('en', false)
    else if (current !== 'en') await this.setLanguage(current, false, true)
    else this.version.value++
  }

  private async catalog(code: string) {
    const base = code.split('-')[0]
    const codes = base !== code && base !== 'en' && this.isLanguageAvailable(base) ? [base, code] : [code]
    const catalogs = await Promise.all(codes.map(readLanguageCatalog))
    let frontend: Translations = coreEnglish, applications: Translations = {}
    for (const catalog of catalogs) {
      frontend = this.deepMerge(frontend, catalog.frontend)
      applications = this.deepMerge(applications, catalog.extensions)
    }
    return { frontend, applications }
  }

  applicationText(moduleId: string, key: string, english: string): string {
    void this.version.value
    const catalog = this.applications.get(this.currentLanguage.value)?.[moduleId]
    const message = this.getNestedValue(catalog, key)
    return message?.trim() ? message : english
  }

  async setLanguage(languageCode: string, persistPreference = true, reload = false) {
    if (this.discovered && !this.isLanguageAvailable(languageCode)) languageCode = 'en'
    const generation = ++this.languageGeneration
    if (!reload && languageCode === this.currentLanguage.value && this.translations.has(languageCode)) return
    if (languageCode !== 'en') {
      try {
        const catalog = await this.catalog(languageCode)
        if (generation !== this.languageGeneration) return
        this.translations.set(languageCode, catalog.frontend)
        this.applications.set(languageCode, catalog.applications)
      } catch {
        if (generation !== this.languageGeneration) return
        languageCode = 'en'
      }
    }
    const changed = languageCode !== this.currentLanguage.value
    this.currentLanguage.value = languageCode
    this.version.value++
    if (persistPreference) {
      localStorage.setItem('preferredLanguage', languageCode)
      try { await saveCurrentUserLanguage(languageCode) } catch { /* Local language remains usable. */ }
    }
    if (changed && generation === this.languageGeneration) {
      window.dispatchEvent(new CustomEvent('language-changed', { detail: { language: languageCode } }))
    }
  }

  // Get current language
  getCurrentLanguage() {
    return this.currentLanguage.value
  }

  // Get version for reactivity
  getVersion() {
    return this.version.value
  }

  // Get available languages
  getAvailableLanguages() {
    return [...this.available.value]
  }

  // Translate a key
  t(key: string, defaultValue?: string, params?: Record<string, string>): string {
    const translations = this.translations.get(this.currentLanguage.value) || {}

    // Resolve each key independently.
    let translation = this.getNestedValue(translations, key)

    if (!translation) {
      // Try English as fallback if current language is not English
      if (this.currentLanguage.value !== 'en') {
        const englishTranslations = this.translations.get('en') || {}
        translation = this.getNestedValue(englishTranslations, key)
      }

      if (!translation) {
        return defaultValue || key
      }
    }

    // Replace parameters
    if (params) {
      for (const [param, value] of Object.entries(params)) {
        translation = translation.replace(`{${param}}`, value)
      }
    }

    return translation
  }

  // Get nested value using dot notation
  private getNestedValue(obj: any, key: string): string | null {
    const keys = key.split('.')
    let current = obj

    for (const k of keys) {
      if (current && typeof current === 'object' && Object.prototype.hasOwnProperty.call(current, k)) {
        current = current[k]
      } else {
        return null
      }
    }

    return typeof current === 'string' ? current : null
  }

  // Check if language is available
  isLanguageAvailable(languageCode: string): boolean {
    return this.available.value.includes(languageCode)
  }
}

// Create global instance
export const i18n = new FrontendI18n()

export function watchLanguagePackages() {
  const refresh = (event: StorageEvent) => {
    if (event.key !== packagesChanged) return
    void i18n.refreshLanguages()
      .then(() => window.dispatchEvent(new Event('menu-refresh')))
      .catch(() => { /* Keep the last working presentation if Core is offline. */ })
  }
  window.addEventListener('storage', refresh)
  return () => window.removeEventListener('storage', refresh)
}

// Helper function for components
export const useI18n = () => {
  const currentLanguage = computed(() => i18n.getCurrentLanguage())
  const availableLanguages = computed(() => i18n.getAvailableLanguages())
  const version = computed(() => i18n.getVersion())

  const t = (key: string, defaultValue?: string, params?: Record<string, string>) => {
    const _ = currentLanguage.value
    const __ = version.value
    return i18n.t(key, defaultValue, params)
  }

  const setLanguage = (language: string) => i18n.setLanguage(language)
  const setPreviewLanguage = (language: string) => i18n.setLanguage(language, false)

  return {
    t,
    setLanguage,
    setPreviewLanguage,
    currentLanguage,
    availableLanguages
  }
}

// Initialize i18n
export const initializeI18n = async () => {
  try { await i18n.refreshLanguages() } catch { /* Core English remains usable offline. */ }
  const savedLanguage = localStorage.getItem('preferredLanguage')
  await i18n.setLanguage(savedLanguage && i18n.isLanguageAvailable(savedLanguage) ? savedLanguage : 'en')
}
