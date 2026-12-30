import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { nextTick, type Ref } from 'vue'
import { useI18n } from '@/utils/i18n'
import { ConnectorSettingsError } from './connector-settings'
import { connectorSettings, settingsSha } from './connector-settings.fixtures'
import Dialog from './ApplicationConnectorSettingsDialog.vue'

const client = vi.hoisted(() => ({ inspect: vi.fn(), save: vi.fn(), outcome: vi.fn(), prepareUi: vi.fn() }))
vi.mock('./connector-settings', async importOriginal => ({
  ...await importOriginal<typeof import('./connector-settings')>(), createConnectorSettingsClient: () => client,
}))
vi.mock('@/utils/i18n', async () => {
  const { ref } = await import('vue')
  const currentLanguage = ref('en')
  const { movedLanguageLabel } = await import('@/test-utils/language-messages')
  return { useI18n: () => ({ currentLanguage, t: (key: string, fallback: string) => movedLanguageLabel(key, fallback, currentLanguage.value) }) }
})
const wrappers: ReturnType<typeof mount>[] = []
const nativeMethods = ['showModal', 'close'].map(name => ({ name, descriptor: Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, name) }))
const testLanguage = () => useI18n().currentLanguage as Ref<string>
beforeEach(() => {
  testLanguage().value = 'en'
  sessionStorage.clear(); vi.clearAllMocks()
  for (const name of ['showModal', 'close']) Object.defineProperty(HTMLDialogElement.prototype, name, { configurable: true,
    value() { (this as HTMLDialogElement).open = name === 'showModal' } })
  client.inspect.mockResolvedValue(connectorSettings())
  client.outcome.mockImplementation(async request_id => ({ request_id, status: 'unknown' }))
})
afterEach(() => {
  wrappers.splice(0).forEach(w => w.unmount())
  for (const { name, descriptor } of nativeMethods) {
    if (descriptor) Object.defineProperty(HTMLDialogElement.prototype, name, descriptor)
    else delete (HTMLDialogElement.prototype as any)[name]
  }
})
async function render() {
  const wrapper = mount(Dialog, { props: { packageSha: settingsSha, name: 'Connection app' } })
  wrappers.push(wrapper); await flushPromises(); return wrapper
}
async function draft(wrapper: ReturnType<typeof mount>) {
  await wrapper.get('.connector-origin').setValue('https://service.example')
  await wrapper.get('.connector-label').setValue('Local account')
  await wrapper.get('.connector-username').setValue('operator')
  await wrapper.get('.connector-password').setValue('private-password')
}

describe('Core-owned connector settings', () => {
  it('offers Gmail without sending or granting and clears both mailboxes after submission', async () => {
    const settings = connectorSettings()
    Object.assign(settings.connectors[0]!, { authentication: 'smtp', allowed_schemes: ['smtp+starttls', 'smtps'], path_prefix: '/send' })
    client.inspect.mockResolvedValueOnce(settings)
    const wrapper = await render()
    await wrapper.get('.connector-gmail').trigger('click')
    expect((wrapper.get('.connector-origin').element as HTMLInputElement).value).toBe('smtp+starttls://smtp.gmail.com:587')
    expect(client.save).not.toHaveBeenCalled()
    await wrapper.get('.connector-username').setValue('sender@example.test')
    await wrapper.get('.connector-password').setValue('dummy-test-only')
    expect(wrapper.get('.connector-save').attributes('disabled')).toBeDefined()
    await wrapper.get('.connector-recipient').setValue('ops@example.test')
    let captured
    client.save.mockImplementationOnce(async (_id, request) => {
      captured = request.credential
      return { request_id: request.request_id, status: 'unknown' as const }
    })
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(captured).toEqual({ username: 'sender@example.test', password: 'dummy-test-only', recipient: 'ops@example.test' })
    expect(JSON.stringify(sessionStorage)).not.toMatch(/dummy-test-only|example\.test/)
    expect(wrapper.emitted('reviewStart')).toBeUndefined()
  })
  it.each(['ready','prepared','lost','still missing','changed'] as const)(
    'opens the review only after explicit, confirmed preparation: %s', async scenario => {
      const saved = connectorSettings()
      Object.assign(saved, { installation_id: 7, review_ui_preparation_required: scenario !== 'ready' })
      Object.assign(saved.connectors[0]!, { state: 'configured', destination_origin: 'https://service.example' })
      client.inspect.mockResolvedValueOnce(saved).mockResolvedValue({
        ...saved, review_ui_preparation_required: scenario === 'still missing',
        snapshot: scenario === 'changed' ? 'c'.repeat(64) : saved.snapshot,
      })
      if (scenario === 'lost') client.prepareUi.mockRejectedValueOnce(new Error('lost'))
      else client.prepareUi.mockResolvedValue(undefined)
      const wrapper = await render()
      expect(client.prepareUi).not.toHaveBeenCalled()
      expect(wrapper.emitted('reviewStart')).toBeUndefined()
      expect(wrapper.get('.connector-review-start').text()).toBe(scenario === 'ready'
        ? 'Review access and startup' : 'Prepare interface and review access')
      await wrapper.get('.connector-review-start').trigger('click'); await flushPromises()
      expect(client.prepareUi).toHaveBeenCalledTimes(scenario === 'ready' ? 0 : 1)
      if (scenario === 'ready' || scenario === 'prepared') expect(wrapper.emitted('reviewStart')).toEqual([[saved.module_id]])
      else {
        expect(wrapper.emitted('reviewStart')).toBeUndefined()
        expect(wrapper.find('.connector-save').exists()).toBe(false)
        expect(wrapper.get('[role="alert"]').text()).toContain('Refresh to check')
      }
      expect(client.save).not.toHaveBeenCalled()
    })
  it('opens the named connector with an editable suggestion, without saving or granting', async () => {
    const data = connectorSettings()
    client.inspect.mockResolvedValue({ ...data, connectors: [...data.connectors,
      { ...data.connectors[0], connector_id: 'quotes', suggested_origin: 'https://prices.example' }] })
    const wrapper = mount(Dialog, { props: { packageSha: settingsSha, name: 'Quotes', initialConnector: 'quotes' } })
    wrappers.push(wrapper); await flushPromises()
    expect((wrapper.get('.connector-origin').element as HTMLInputElement).value).toBe('https://prices.example')
    expect(wrapper.text()).toContain('Check it before saving')
    await wrapper.get('.connector-origin').setValue('https://chosen.example')
    await wrapper.findAll('button').find(b => b.text() === 'Back to access review')!.trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(1)
    expect(client.save).not.toHaveBeenCalled()
  })
  it('cancel and initial reads do not create credentials, configure or contact the service', async () => {
    const wrapper = await render(); await draft(wrapper)
    await wrapper.findAll('button').find(b => b.text() === 'Close')!.trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(1)
    expect(client.inspect).toHaveBeenCalledOnce()
    expect(client.save).not.toHaveBeenCalled()
    expect(sessionStorage.length).toBe(0)
  })
  it('keeps drafts during Core locale changes and falls back to English', async () => {
    const wrapper = await render(); await draft(wrapper)
    testLanguage().value = 'bg-BG'; await nextTick()
    expect(wrapper.get('h2').text()).toBe('Настройки на приложението')
    expect((wrapper.get('.connector-password').element as HTMLInputElement).value).toBe('private-password')
    expect((wrapper.get('.connector-origin').element as HTMLInputElement).value).toBe('https://service.example')
    testLanguage().value = 'de'; await nextTick()
    expect(wrapper.get('h2').text()).toBe('Application settings')
    expect(client.inspect).toHaveBeenCalledOnce(); expect(client.save).not.toHaveBeenCalled()
  })
  it('saves once with a stable request identity and persists no credentials', async () => {
    client.save.mockImplementation(async (_id, body) => {
      expect(JSON.parse(sessionStorage.getItem(`3mm.connector-settings.pending:${settingsSha}`)!)).toEqual({ request_id: body.request_id, rejected: null })
      expect(JSON.stringify(sessionStorage)).not.toContain('private-password')
      expect(body.credential).toEqual({ username: 'operator', password: 'private-password' })
      return { request_id: body.request_id, status: 'applied', state: connectorSettings().connectors[0] }
    })
    const wrapper = await render(); await draft(wrapper)
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(client.save).toHaveBeenCalledOnce()
    expect(wrapper.emitted('changed')).toHaveLength(1)
    expect(sessionStorage.length).toBe(0)
    expect(wrapper.get('.connector-saved').text()).toContain('not a connection test')
    expect((wrapper.get('.connector-password').element as HTMLInputElement).value).toBe('')
  })
  it('recovers a lost reply on reopen by outcome only and never repeats Save', async () => {
    client.save.mockRejectedValue(new ConnectorSettingsError('unconfirmed'))
    const first = await render(); await draft(first)
    await first.get('form').trigger('submit'); await flushPromises()
    const requestId = client.save.mock.calls[0][1].request_id
    expect(first.find('.connector-pending').exists()).toBe(true)
    first.unmount()
    const second = await render()
    expect(second.find('.connector-pending').text()).toContain(requestId)
    expect(client.inspect).toHaveBeenCalledOnce()
    expect(client.save).toHaveBeenCalledOnce()
    client.outcome.mockResolvedValue({ request_id: requestId, status: 'applied', state: connectorSettings().connectors[0] })
    await second.findAll('button').find(b => b.text() === 'Check result')!.trigger('click'); await flushPromises()
    expect(second.find('.connector-pending').exists()).toBe(false)
    expect(client.save).toHaveBeenCalledOnce()
    expect(sessionStorage.length).toBe(0)
  })
  it('keeps an applied receipt when the following settings read fails; Refresh only reads', async () => {
    const wrapper = await render()
    await draft(wrapper)
    client.inspect.mockRejectedValueOnce(new ConnectorSettingsError('unavailable'))
    client.save.mockImplementation(async (_id, body) => ({
      request_id: body.request_id, status: 'applied', state: connectorSettings().connectors[0],
    }))
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(wrapper.get('.connector-saved').text()).toContain('Saved')
    expect(wrapper.get('[role="alert"]').text()).toContain('refresh')
    expect(wrapper.find('form').exists()).toBe(false) // stale settings cannot be resubmitted
    expect(wrapper.find('.connector-pending').exists()).toBe(false)
    expect(wrapper.emitted('changed')).toHaveLength(1)
    expect(client.outcome).not.toHaveBeenCalled()
    client.inspect.mockRejectedValueOnce(new ConnectorSettingsError('unavailable'))
    await wrapper.findAll('button').find(b => b.text() === 'Refresh')!.trigger('click'); await flushPromises()
    expect(wrapper.get('.connector-saved').text()).toContain('Saved')
    expect(wrapper.find('form').exists()).toBe(false)
    await wrapper.findAll('button').find(b => b.text() === 'Refresh')!.trigger('click'); await flushPromises()
    expect(wrapper.find('form').exists()).toBe(true)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(client.inspect).toHaveBeenCalledTimes(4)
    expect(client.save).toHaveBeenCalledOnce()
  })
  it('keeps a verified result and fences new saves if the browser cannot remove its receipt', async () => {
    client.save.mockImplementation(async (_id, body) => ({
      request_id: body.request_id, status: 'applied', state: connectorSettings().connectors[0],
    }))
    const wrapper = await render(); await draft(wrapper)
    const storage = vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => { throw new Error('storage unavailable') })
    try {
      await wrapper.get('form').trigger('submit'); await flushPromises()
      expect(wrapper.get('.connector-saved').text()).toContain('Saved')
      expect(wrapper.get('[role="alert"]').text()).toContain('New saves are disabled')
      expect(wrapper.find('.connector-pending').exists()).toBe(false)
      await draft(wrapper); await wrapper.get('form').trigger('submit'); await flushPromises()
      expect(client.save).toHaveBeenCalledOnce()
      expect(client.outcome).not.toHaveBeenCalled()
    } finally { storage.mockRestore() }
    wrapper.unmount()
    const requestId = client.save.mock.calls[0][1].request_id
    client.outcome.mockResolvedValue({ request_id: requestId, status: 'applied', state: connectorSettings().connectors[0] })
    const reopened = await render()
    expect(client.outcome).toHaveBeenCalledExactlyOnceWith(requestId)
    expect(reopened.get('.connector-saved').text()).toContain('Saved')
    expect(client.save).toHaveBeenCalledOnce()
    expect(sessionStorage.length).toBe(0)
  })
  it('checks an existing receipt after conflict before allowing any new action', async () => {
    client.save.mockRejectedValue(new ConnectorSettingsError('conflict'))
    client.outcome.mockImplementation(async request_id => ({ request_id, status: 'applied', state: connectorSettings().connectors[0] }))
    const wrapper = await render(); await draft(wrapper)
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(client.outcome).toHaveBeenCalledExactlyOnceWith(client.save.mock.calls[0][1].request_id)
    expect(wrapper.find('.connector-saved').exists()).toBe(true)
    expect(client.save).toHaveBeenCalledOnce()
  })
  it('retains a bare conflict as unknown and resolves a definite rejection only after outcome lookup', async () => {
    client.save.mockRejectedValue(new ConnectorSettingsError('conflict'))
    const first = await render(); await draft(first)
    await first.get('form').trigger('submit'); await flushPromises()
    expect(first.find('.connector-pending').exists()).toBe(true)
    first.unmount(); sessionStorage.clear()
    client.save.mockRejectedValue(new ConnectorSettingsError('conflict', true))
    client.outcome.mockRejectedValueOnce(new ConnectorSettingsError('unavailable'))
    const second = await render(); await draft(second)
    await second.get('form').trigger('submit'); await flushPromises()
    expect(second.find('.connector-pending').exists()).toBe(true)
    second.unmount()
    const third = await render()
    expect(third.find('.connector-pending').exists()).toBe(false)
    expect(third.get('[role="alert"]').text()).toContain('settings changed')
    expect(client.save).toHaveBeenCalledTimes(2)
  })
  it('requires confirmation of rotation/revocation and shows affected connectors', async () => {
    const settings = connectorSettings()
    settings.connectors[0].credential = { secret_ref: 'secret_' + 'd'.repeat(32), label: 'API login', version: 1, revoked: false }
    settings.connectors[0].affected_connector_ids = ['business_api', 'shared_api']
    client.inspect.mockResolvedValue(settings)
    const wrapper = await render()
    await wrapper.get('.connector-revoke').trigger('click')
    expect(wrapper.text()).toContain('business_api, shared_api')
    expect(wrapper.get('.connector-apply-credential').attributes('disabled')).toBeDefined()
    expect(client.save).not.toHaveBeenCalled()
    client.save.mockImplementation(async (_id, body) => ({ request_id: body.request_id, status: 'applied', state: settings.connectors[0] }))
    await wrapper.get('.connector-confirm').setValue(true)
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(client.save.mock.calls[0][1]).toMatchObject({ action: 'revoke', confirm_credential_change: true, secret_ref: settings.connectors[0].credential!.secret_ref })
    expect(client.save.mock.calls[0][1]).not.toHaveProperty('destination_origin')
  })
  it('refuses credential creation without encryption and does not send on failed pending storage', async () => {
    const settings = connectorSettings(); settings.encryption_available = false
    client.inspect.mockResolvedValue(settings)
    const wrapper = await render(); await draft(wrapper)
    expect(wrapper.get('.connector-save').attributes('disabled')).toBeDefined()
    expect(client.save).not.toHaveBeenCalled()
    settings.encryption_available = true; client.inspect.mockResolvedValue(settings)
    await wrapper.findAll('button').find(b => b.text() === 'Refresh')!.trigger('click'); await flushPromises(); await draft(wrapper)
    const storage = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('storage unavailable') })
    try { await wrapper.get('form').trigger('submit'); await flushPromises(); expect(client.save).not.toHaveBeenCalled() }
    finally { storage.mockRestore() }
  })
})
