import { afterEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import PublisherSetup from './PublisherSetup.vue'

vi.mock('@/utils/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/utils/runtime-config', () => ({ getBackendUrl: async () => '' }))
vi.mock('@/utils/auth', () => ({ getToken: () => 'admin' }))
afterEach(() => {
  vi.unstubAllGlobals()
  window.history.replaceState({}, '', '/')
})

it('requires a separate administrator decision and sends exactly the reviewed targets', async () => {
  history.replaceState({}, '', '/extensions/publisher-setup?entry=control&module=org.test.routes&source='
    + 'a'.repeat(64) + '&build=' + 'b'.repeat(64))
  const send = vi.fn(async (url: string, init: RequestInit) => {
    const { request_id } = JSON.parse(String(init.body))
    return { ok: true, json: async () => url.endsWith('/preview')
      ? { request_id, plan_id: 'a'.repeat(64), expires_at: Math.floor(Date.now()/1000)+60 }
      : { request_id, status: 'ready' } }
  })
  vi.stubGlobal('fetch', send)
  const w = mount(PublisherSetup)
  await w.get('input').setValue('demo.example.org')
  await w.get('textarea').setValue('9100\n192.168.10.12:9101')
  await w.get('form').trigger('submit')
  await flushPromises()
  expect(send).toHaveBeenCalledTimes(1)
  expect(w.get('section').text()).toContain('192.168.10.12:9101')
  const preview = JSON.parse(String(send.mock.calls[0]![1].body))
  expect(preview.endpoints).toEqual([{kind:'local',port:9100},{kind:'lan',ip:'192.168.10.12',port:9101}])
  await w.get('section button').trigger('click')
  await flushPromises()
  expect(JSON.parse(String(send.mock.calls[1]![1].body))).toEqual({...preview, plan_id:'a'.repeat(64), confirmed:true})
  expect(w.text()).toContain('publisher.ready')
  w.unmount()
})
