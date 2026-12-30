/** Same data shape as LocalizedTextV1. The application owns the complete record. */
export interface LocalizedText {
  en: string
  translations?: Readonly<Record<string, string>>
}

export function localizedText(value: LocalizedText, locale: string): string {
  const [base, region] = locale.replace('_', '-').toLowerCase().split('-')
  if (!value.translations || (base === 'en' && !region)) return value.en
  const exact = region ? value.translations[base + '-' + region.toUpperCase()] : undefined
  return exact?.trim() || (base !== 'en' && Object.prototype.hasOwnProperty.call(value.translations, base)
    ? value.translations[base]?.trim() : '') || value.en
}
