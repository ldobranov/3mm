import { mount } from '@vue/test-utils'
import { describe, it, expect } from 'vitest'
import { UiLocalizedField, localizedText } from './v1'

describe('localized records', () => {
  it('preserves hidden translations through edits and exposes English first', async () => {
    const modelValue = { en: 'Water', translations: { bg: 'Вода', de: 'Wasser' } }
    const field = mount(UiLocalizedField, { props: {
      id: 'name', label: 'Name', languages: ['bg', 'en', 'bg', 'invalid'], modelValue,
    } })
    expect(field.findAll('input').map(input => input.element.id)).toEqual(['name-en', 'name-bg'])
    expect(field.get('#name-en').attributes('required')).toBeDefined()
    expect(field.get('#name-bg').attributes('required')).toBeUndefined()
    await field.get('#name-bg').setValue('')
    expect(field.emitted('update:modelValue')).toEqual([[{ en: 'Water', translations: { de: 'Wasser' } }]])
    expect(modelValue.translations.bg).toBe('Вода')
    await field.setProps({ languages: ['en', 'de'], readonly: true })
    expect((field.get('#name-de').element as HTMLInputElement).value).toBe('Wasser')
    await field.get('#name-de').setValue('blocked')
    await field.setProps({ readonly: false, disabled: true })
    await field.get('#name-en').setValue('blocked')
    expect(field.emitted('update:modelValue')).toHaveLength(1)
    field.unmount()
  })

  it('selects the exact locale, then base language, then English', () => {
    const value = { en: 'Name', translations: { 'de-AT': 'Titel', de: 'Bezeichnung', fr: ' ' } }
    expect(localizedText(value, 'de_AT')).toBe('Titel')
    expect(localizedText(value, 'de-CH')).toBe('Bezeichnung')
    expect(localizedText(value, 'fr')).toBe('Name')
    expect(localizedText(value, 'es')).toBe('Name')
  })
})
