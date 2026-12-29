import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ServiceCredential from './ServiceCredential.vue'
import { prepareCredential } from '@/utils/service-credential'

vi.mock('vue-router', () => ({ useRoute: () => ({ fullPath: '/extensions/service-credential',
  query: { module: 'test.app', service: 'sample', entry: 'admin', source: 'source', build: 'build' } }) }))
vi.mock('@/utils/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/utils/runtime-config', () => ({ getBackendUrl: async () => '' }))
vi.mock('@/utils/service-credential', () => ({ credentialOrigin: () => 'https://test', prepareCredential: vi.fn() }))
vi.mock('@/utils/compiled-ui', () => ({ getCompiledUiCatalog: async () => [
  { module_id: 'test.app', name: 'Sample', source_sha256: 'source', built_ui_sha256: 'build',
    entrypoints: [{ entrypoint_id: 'admin', route: '/sample', kind: 'route', application_audience: 'administrator' }] },
] }))
beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('isSecureContext', true)
})
afterEach(() => vi.unstubAllGlobals())

it('does not request a key or show a password input on plain LAN HTTP', async () => {
  vi.stubGlobal('isSecureContext', false)
  const wrapper = mount(ServiceCredential)
  await flushPromises()
  expect(wrapper.text()).toContain('credential.insecure')
  expect(wrapper.find('input').exists()).toBe(false)
  expect(prepareCredential).not.toHaveBeenCalled()
  wrapper.unmount()
})

it.each([true, false])('clears immediately and does not replay; confirmed=%s', async confirmed => {
  const stage = vi.fn(async () => { if (!confirmed) throw Error('timeout') })
  vi.mocked(prepareCredential).mockResolvedValueOnce({ version: '1.2.3', stage })
  const wrapper = mount(ServiceCredential)
  await flushPromises()
  expect(wrapper.text()).toContain('1.2.3')
  const field = wrapper.get('input')
  expect(field.attributes('type')).toBe('password')
  await field.setValue('sample-only')
  const form = wrapper.get('form')
  await Promise.all([form.trigger('submit'), form.trigger('submit')])
  expect(field.element.value).toBe('')
  await flushPromises()
  expect(stage).toHaveBeenCalledTimes(1)
  expect(wrapper.text()).toContain(confirmed ? 'credential.staged' : 'credential.unconfirmed')
  expect(wrapper.get('a').attributes('href')).toBe('/sample')
  expect(wrapper.html()).not.toContain('sample-only')
  wrapper.unmount()
})
