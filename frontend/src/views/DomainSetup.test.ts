import { afterEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import DomainSetup from './DomainSetup.vue'

vi.mock('@/utils/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/utils/runtime-config', () => ({ getBackendUrl: async () => '' }))
vi.mock('@/utils/auth', () => ({ getToken: () => 'current-session' }))
vi.mock('@/utils/service-credential', () => ({ credentialOrigin: () => 'https://test' }))
afterEach(() => vi.unstubAllGlobals())

it('refuses to collect a domain credential over insecure HTTP', async () => {
  vi.stubGlobal('isSecureContext', false)
  const send = vi.fn()
  vi.stubGlobal('fetch', send)
  const wrapper = mount(DomainSetup)
  await flushPromises()
  expect(wrapper.text()).toContain('domain.insecure')
  expect(wrapper.find('input').exists()).toBe(false)
  expect(send).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('only sends the secret to preview and never automatically applies or confirms', async () => {
  vi.stubGlobal('isSecureContext', true)
  const plan = 'a'.repeat(64)
  const send = vi.fn(async (url: string, _args: RequestInit) => ({
    ok: true, json: async () => url.endsWith('/status') ? { status: 'idle' }
      : { plan, status: url.endsWith('/preview') ? 'preview' : 'ready' },
  }))
  vi.stubGlobal('fetch', send)
  const wrapper = mount(DomainSetup)
  await flushPromises()
  const token = wrapper.get('input[type=password]')
  await token.setValue('only-in-preview')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(send).toHaveBeenCalledTimes(2)
  expect(wrapper.html()).not.toContain('only-in-preview')
  await wrapper.get('section button').trigger('click')
  await flushPromises()
  expect(send).toHaveBeenCalledTimes(3)
  expect(send.mock.calls[2]![0]).toMatch(/setup\/apply$/)
  expect(JSON.parse(String(send.mock.calls[2]![1].body))).toEqual({ approved: true, plan })
  expect(wrapper.text()).toContain('domain.keep')
  wrapper.unmount()
})
