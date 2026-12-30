import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { defineComponent, h, nextTick, ref } from 'vue'
import { mount } from '@vue/test-utils'
import axios from 'axios'
import * as publicHost from '../extension-ui/application-v1'
import { createApplicationHost, withApplicationHost } from './application-host'
import { getBackendUrl } from './runtime-config'
import { getToken } from './auth'
import type { CompiledUiPackage, CompiledUiEntrypoint } from './compiled-ui'
import { i18n } from './i18n'
import { browserDiagnosticSnapshot, clearBrowserDiagnostics } from './diagnostic-client'

vi.mock('./runtime-config', () => ({ getBackendUrl: vi.fn(async () => 'https://api.test') }))
vi.mock('./kiosk-session', () => ({ getKioskTokenFor: vi.fn(async () => 'kiosk-secret') }))
vi.mock('./auth', () => ({ getToken: vi.fn(() => 'core-secret') }))
vi.mock('./language-api', () => ({ readLanguageCatalog: vi.fn(async () => ({ frontend: {}, extensions: {} })), saveCurrentUserLanguage: vi.fn() }))
const pkg: CompiledUiPackage = { module_id: 'org.example.neutral', version: '1.0.0', name: 'Neutral',
  source_sha256: 'a'.repeat(64), styles: [], entrypoints: [] }
const entry = (audience: publicHost.ApplicationAudience = 'operator'): CompiledUiEntrypoint => ({
  entrypoint_id: 'operations', kind: 'route', source: 'source/frontend/Operations.vue',
  label: { en: 'Operations' }, asset_url: '/asset.mjs', application_audience: audience,
})
function info(audience: publicHost.ApplicationAudience = 'operator') {
  return { host_version: 1, module_id: pkg.module_id, active_version: pkg.version,
    artifact_sha256: pkg.source_sha256, entrypoint_id: 'operations', audience,
    features: { operations: true, resource_authority: 'separate', browser_isolation: false },
    operations: [{ operation_id: 'read', kind: 'query', idempotency: 'forbidden' },
      { operation_id: 'write', kind: 'command', idempotency: 'required' }],
  }
}
let send: MockInstance<typeof axios.request>
beforeEach(async () => {
  clearBrowserDiagnostics()
  await i18n.setLanguage('en', false)
  vi.mocked(getBackendUrl).mockResolvedValue('https://api.test')
  vi.mocked(getToken).mockReturnValue('core-secret')
  send = vi.spyOn(axios, 'request').mockImplementation(async config => ({ data: config.method === 'GET' ? info() : { result: 'ok' } }))
})
afterEach(() => { vi.restoreAllMocks(); localStorage.clear() })

describe('public module-bound application host', () => {
  it('links an exact offer to Core only for a current admin; never fetches ZIPs or calls install', async () => {
    const proposal = {source:'pilot',offer_id:'job-42',module_id:'org.example.output',version:'1.0.0+local',sha256:'1'.repeat(64),size_bytes:15}
    let admin = false
    send.mockImplementation(async () => ({data:{access_version:1,entrypoint_id:'operations',audience:'operator',built_ui_sha256:null,
      actor:{kind:'user',user_id:1,subject_id:'usr_'+'2'.repeat(32),terminal_id:null,platform_administrator:admin},
      executor:{kind:'application',module_id:pkg.module_id,instance_id:'1'.repeat(24),artifact_sha256:pkg.source_sha256},
      permission_ids:[],allowed_operation_ids:[],delegated_operation_ids:[],service_authority:'separate',admission_required:true}}))
    const discovery = vi.spyOn(globalThis,'fetch').mockImplementation(async () => Response.json({proposal_version:1,source:'pilot'}))
    const bound = createApplicationHost(pkg,entry()), link = bound.host.packageReview!.link
    expect(await createApplicationHost(pkg,entry('public')).host.packageReview!.link(proposal)).toBeNull()
    expect(await link(proposal)).toBeNull()
    expect(discovery).not.toHaveBeenCalled()
    admin = true
    const href = await link(proposal)
    expect(href).toMatch(/^\/extensions\/package-review\?/)
    expect(new URL(href!,'https://core.test').searchParams.get('version')).toBe('1.0.0+local')
    expect(discovery.mock.calls.map(c=>c[0])).toEqual(['https://api.test/api/v1/modules/proposal-sources/pilot'])
    discovery.mockResolvedValue(new Response(null,{status:404}));expect(await link(proposal)).toBeNull()
    await expect(link({...proposal,source:'https://other.test'})).rejects.toMatchObject({code:'invalid_request'})
    bound.dispose();await expect(link(proposal)).rejects.toBeDefined()
  })
  it.each(['backend_unset', 'ticket_denied'])('retains the first %s boundary across the real HTTP/session wrappers, with no duplicate or retry', async fault => {
    if (fault === 'backend_unset') vi.mocked(getBackendUrl).mockResolvedValue('')
    const device = 'dev_' + 'a'.repeat(32), trace = 'invoke_' + 'b'.repeat(32)
    const selected = { bindingId: 'console', deviceId: device, providerId: 'org.example.provider',
      capabilityIds: ['example.console'], available: true, accessMode: 'write', controlActions: ['resize'], options: { cols: 80, rows: 24 } }
    send.mockImplementation(async config => {
      if (config.method === 'GET') return { data: { session_host_version: 1, targets: [selected] }, headers: { 'x-3mm-trace-id': 'invoke_' + 'c'.repeat(32) } }
      if (fault === 'ticket_denied') throw Object.assign(new Error('SECRET'), { isAxiosError: true,
        response: { status: 403, data: 'SECRET', headers: { 'x-3mm-trace-id': trace } } })
      return { data: { session_host_version: 1, request_id: 'open_1', session_id: 'ses_' + 'd'.repeat(32),
        ticket: 't'.repeat(43), expires_in_seconds: 15 }, headers: { 'x-3mm-trace-id': trace } }
    })
    const { host, dispose } = createApplicationHost({ ...pkg, built_ui_sha256: 'e'.repeat(64) }, entry())
    await expect(host.sessions!.open({ session_request_version: 1, request_id: 'open_1', device_id: device,
      provider_id: selected.providerId, capability_id: 'example.console', access_mode: 'write', options: selected.options }))
      .rejects.toMatchObject({ code: 'access_denied' })
    const rows = browserDiagnosticSnapshot().records
    expect(rows).toHaveLength(1)
    expect(rows[0]).toMatchObject({ trace_id: trace, execution: 'unknown', occurrences: 1,
      stage: fault === 'backend_unset' ? 'session.socket' : 'session.ticket.request',
      cause: fault === 'backend_unset' ? 'socket_backend_unset' : null })
    expect(JSON.stringify(rows)).not.toContain('SECRET')
    expect(send).toHaveBeenCalledTimes(2); dispose()
  })
  it('records missing injected host context without changing the public error or exporting private diagnostics', () => {
    let caught: unknown
    const wrapper = mount(defineComponent({ setup() {
      try { publicHost.useApplicationHost() } catch (error) { caught = error }
      return () => h('span')
    } }))
    expect(caught).toMatchObject({ code: 'unavailable' })
    expect(browserDiagnosticSnapshot().records[0]).toMatchObject({ stage: 'host.context', cause: 'host_context_missing', response_observed: false })
    expect(send).not.toHaveBeenCalled(); wrapper.unmount()
  })
  it.each([
    ['host_response_mismatch', 'host.response', { module_id: 'SECRET' }],
    ['host_features_invalid', 'host.features', { features: { operations: false, private: 'SECRET' } }],
    ['host_operations_invalid', 'host.operations', { operations: [{ operation_id: 'SECRET' }] }],
  ])('records %s after successful discovery, with its own Core reference and no payload', async (cause, stage, change) => {
    const trace = 'invoke_' + 'f'.repeat(32)
    send.mockResolvedValue({ data: { ...info(), ...change }, headers: { 'x-3mm-trace-id': trace } })
    await expect(createApplicationHost(pkg, entry()).host.getInfo()).rejects.toMatchObject({ code: 'unavailable' })
    expect(browserDiagnosticSnapshot().records).toHaveLength(1)
    expect(browserDiagnosticSnapshot().records[0]).toMatchObject({ cause, stage, trace_id: trace, response_observed: true, execution: 'unknown' })
    expect(JSON.stringify(browserDiagnosticSnapshot())).not.toContain('SECRET')
    expect(send).toHaveBeenCalledTimes(1)
  })
  it('exports no HTTP client, stores, router, credentials or host factory', () => {
    expect(Object.keys(publicHost).sort()).toEqual(['APPLICATION_HOST_VERSION', 'ApplicationHostError', 'applicationHostKey', 'useApplicationHost'])
    expect(Object.keys(createApplicationHost(pkg, entry()).host)).toEqual(['packageReview','access', 'delegations', 'presentation', 'getInfo', 'sessions', 'administration', 'files', 'invoke'])
  })
  it.each(['public', 'kiosk', 'operator', 'administrator'] as const)('uses only %s credentials and audience path', async audience => {
    send.mockImplementation(async config => ({ data: config.method === 'GET' ? info(audience) : { result: 'ok' } }))
    const { host } = createApplicationHost(pkg, entry(audience))
    expect(await host.invoke('read', {})).toEqual({ result: 'ok' })
    const segment = audience === 'administrator' ? '' : `/${audience}`
    expect(send.mock.calls[1][0].url).toBe(`https://api.test/api/v1/application-extensions/${pkg.module_id}${segment}/operations/read`)
    for (const [request] of send.mock.calls) {
      expect(request.headers).toEqual(audience === 'public' ? {} : { Authorization: `Bearer ${audience === 'kiosk' ? 'kiosk-secret' : 'core-secret'}` })
      expect(request.withCredentials).toBe(false)
    }
    expect(send.mock.calls[1][0].data).toMatchObject({ payload: {}, ui_context: {
      host_version: 1, entrypoint_id: 'operations', artifact_sha256: pkg.source_sha256,
    } })
  })
  it('does not leak unexpected server fields and freezes access snapshots', async () => {
    send.mockResolvedValue({ data: { ...info(), token: 'server-secret', configuration: { private: true } } })
    const result = await createApplicationHost(pkg, entry()).host.getInfo()
    expect(JSON.stringify(result)).not.toMatch(/server-secret|configuration/)
    expect(Object.isFrozen(result)).toBe(true)
    expect(Object.isFrozen(result.operations[0])).toBe(true)
  })
  it.each(['module_id', 'artifact_sha256', 'active_version', 'entrypoint_id', 'audience', 'host_version'])('rejects foreign or stale %s', async key => {
    send.mockResolvedValue({ data: { ...info(), [key]: 'foreign' } })
    await expect(createApplicationHost(pkg, entry()).host.invoke('read', {})).rejects.toMatchObject({ code: 'unavailable' })
    expect(send).toHaveBeenCalledTimes(1)
  })
  it.each(['../admin', '/user', 'org.other:read', 'READ'])('rejects operation path injection %s before transport', async id => {
    await expect(createApplicationHost(pkg, entry()).host.invoke(id, {})).rejects.toMatchObject({ code: 'invalid_request' })
    expect(send).not.toHaveBeenCalled()
  })
  it.each([undefined, NaN, Infinity, new Date(), () => 'not-json'])('rejects lossy/non-JSON payload values before transport (%s)', async value => {
    const payload = { value } as unknown as publicHost.ApplicationPayload
    await expect(createApplicationHost(pkg, entry()).host.invoke('read', payload)).rejects.toMatchObject({ code: 'invalid_request' })
    expect(send).not.toHaveBeenCalled()
  })
  it('bounds cyclic and oversized payloads before transport', async () => {
    const payload: publicHost.ApplicationPayload = {}
    payload.loop = payload
    const { host } = createApplicationHost(pkg, entry())
    await expect(host.invoke('read', payload)).rejects.toMatchObject({ code: 'invalid_request' })
    await expect(host.invoke('read', { text: 'я'.repeat(300_000) })).rejects.toMatchObject({ code: 'invalid_request' })
    expect(send).not.toHaveBeenCalled()
  })
  it('requires explicit keys for commands and forbids them for queries', async () => {
    const { host } = createApplicationHost(pkg, entry())
    await expect(host.invoke('write', {})).rejects.toMatchObject({ code: 'invalid_request' })
    await expect(host.invoke('read', {}, { idempotencyKey: 'command-key' })).rejects.toMatchObject({ code: 'invalid_request' })
    await host.invoke('write', {}, { idempotencyKey: 'command-key' })
    expect(send.mock.calls.filter(([c]) => c.method === 'POST')).toHaveLength(1)
    expect(send.mock.lastCall?.[0].data).toMatchObject({ idempotency_key: 'command-key' })
  })
  it.each([401, 403, 409, undefined])('never retries/refreshes/promotes a failed POST (%s)', async status => {
    send.mockImplementation(async config => {
      if (config.method === 'POST') throw Object.assign(new Error('secret backend body'), { isAxiosError: true, response: status ? { status } : undefined })
      return { data: info() }
    })
    await expect(createApplicationHost(pkg, entry()).host.invoke('write', {}, { idempotencyKey: 'request-1' }))
      .rejects.toMatchObject({ code: status === 401 || status === 403 ? 'access_denied' : 'unconfirmed' })
    expect(send).toHaveBeenCalledTimes(2)
  })
  it('preserves only a validated Core trace on a denied request without replaying or exposing its body', async () => {
    const trace = 'invoke_' + 'a'.repeat(32)
    send.mockImplementation(async config => {
      if (config.method === 'POST') throw Object.assign(new Error('private response'), {
        isAxiosError: true, response: { status: 403, headers: { 'x-3mm-trace-id': trace },
          data: { detail: 'private body' } },
      })
      return { data: info() }
    })
    const { host } = createApplicationHost(pkg, entry())
    const error = await host.invoke('write', {}, { idempotencyKey: 'trace-test' }).catch(value => value)
    expect(error).toMatchObject({ code: 'access_denied', requestId: trace })
    expect(String(error)).not.toMatch(/private/)
    expect(send).toHaveBeenCalledTimes(2)
  })
  it('refreshes access on every call and does not use a previous allowed snapshot', async () => {
    const { host } = createApplicationHost(pkg, entry())
    await host.getInfo()
    send.mockResolvedValue({ data: { ...info(), operations: [] } })
    await expect(host.invoke('read', {})).rejects.toMatchObject({ code: 'access_denied' })
    expect(send.mock.calls.every(([c]) => c.method === 'GET')).toBe(true)
  })
  it('shares only concurrent discovery while dispatching each operation once', async () => {
    let resolve!: (value: { data: ReturnType<typeof info> }) => void
    send.mockImplementation(config => config.method === 'GET'
      ? new Promise(done => { resolve = done }) : Promise.resolve({ data: { result: 'ok' } }))
    const { host } = createApplicationHost(pkg, entry())
    const first = host.invoke('read', {}), second = host.invoke('read', {})
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(1))
    resolve({ data: info() })
    expect(await Promise.all([first, second])).toEqual([{ result: 'ok' }, { result: 'ok' }])
    expect(send.mock.calls.filter(([c]) => c.method === 'POST')).toHaveLength(2)
    send.mockResolvedValue({ data: { ...info(), operations: [] } })
    await expect(host.invoke('read', {})).rejects.toMatchObject({ code: 'access_denied' })
    expect(send).toHaveBeenCalledTimes(4)
  })
  it('shares a failed discovery but permits a fresh explicit read afterward', async () => {
    let reject!: (error: Error) => void
    send.mockImplementation(() => new Promise((_done, fail) => { reject = fail }))
    const { host } = createApplicationHost(pkg, entry())
    const results = Promise.allSettled([host.invoke('read', {}), host.invoke('read', {})])
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(1))
    reject(Object.assign(new Error('denied'), { isAxiosError: true, response: { status: 403 } }))
    expect((await results).map(result => result.status)).toEqual(['rejected', 'rejected'])
    expect(send.mock.calls.every(([c]) => c.method === 'GET')).toBe(true)
    send.mockResolvedValue({ data: info() })
    await host.getInfo()
    expect(send).toHaveBeenCalledTimes(2)
  })
  it('does not share discovery across an actor change or return the old actor snapshot', async () => {
    const replies: ((value: { data: ReturnType<typeof info> }) => void)[] = []
    send.mockImplementation(() => new Promise(done => { replies.push(done) }))
    const { host } = createApplicationHost(pkg, entry())
    const oldActor = host.getInfo()
    const denied = expect(oldActor).rejects.toMatchObject({ code: 'access_denied' })
    await vi.waitFor(() => expect(replies).toHaveLength(1))
    vi.mocked(getToken).mockReturnValue('new-actor')
    const newActor = host.getInfo()
    await vi.waitFor(() => expect(replies).toHaveLength(2))
    replies[0]({ data: info() }); replies[1]({ data: info() })
    await denied
    expect((await newActor).module_id).toBe(pkg.module_id)
    expect(send.mock.calls.map(([c]) => c.headers)).toEqual([
      { Authorization: 'Bearer core-secret' }, { Authorization: 'Bearer new-actor' },
    ])
  })
  it('sends the exact discovery identity even if credentials change during preflight', async () => {
    vi.mocked(getToken).mockReturnValueOnce('core-secret').mockReturnValue('new-actor')
    const { host } = createApplicationHost(pkg, entry())
    await expect(host.getInfo()).rejects.toMatchObject({ code: 'access_denied' })
    expect(send).toHaveBeenCalledOnce()
    expect(send.mock.calls[0][0].headers).toEqual({ Authorization: 'Bearer core-secret' })
  })
  it('never switches Core origins between preflight and dispatch', async () => {
    const { host } = createApplicationHost(pkg, entry())
    send.mockImplementation(async () => { vi.mocked(getBackendUrl).mockResolvedValue('https://foreign.test'); return { data: info() } })
    await expect(host.invoke('read', {})).rejects.toMatchObject({ code: 'unavailable' })
    expect(send).toHaveBeenCalledTimes(1)
  })
  it('captures package and payload before asynchronous preflight', async () => {
    const mutable = structuredClone(pkg)
    const payload = { message: 'original' }
    const { host } = createApplicationHost(mutable, entry())
    const task = host.invoke('read', payload)
    payload.message = 'changed'
    mutable.module_id = 'org.other.app'
    await task
    expect(send.mock.lastCall?.[0].url).toContain(pkg.module_id)
    expect(send.mock.lastCall?.[0].data).toMatchObject({ payload: { message: 'original' } })
  })
  it('binds the reviewed build to preflight, public info and exactly one dispatch', async () => {
    const build = 'b'.repeat(64)
    const mutable = { ...pkg, built_ui_sha256: build }
    send.mockImplementation(async config => ({ data: config.method === 'GET'
      ? { ...info(), built_ui_sha256: build } : { result: 'ok' } }))
    const { host } = createApplicationHost(mutable, entry())
    mutable.built_ui_sha256 = 'c'.repeat(64)
    expect((await host.getInfo()).built_ui_sha256).toBe(build)
    await host.invoke('write', {}, { idempotencyKey: 'build-test-0001' })
    expect(send.mock.calls[0][0].url).toContain(`&built_ui_sha256=${build}`)
    expect(send.mock.lastCall?.[0].data).toMatchObject({ ui_context: { built_ui_sha256: build } })
    expect(send.mock.calls.filter(([config]) => config.method === 'POST')).toHaveLength(1)
  })
  it.each([undefined, 'c'.repeat(64)])('refuses a missing or changed build without dispatch (%s)', async build => {
    send.mockResolvedValue({ data: { ...info(), built_ui_sha256: build } })
    await expect(createApplicationHost({ ...pkg, built_ui_sha256: 'b'.repeat(64) }, entry())
      .host.invoke('read', {})).rejects.toMatchObject({ code: 'unavailable' })
    expect(send).toHaveBeenCalledOnce()
    expect(send.mock.calls[0][0].method).toBe('GET')
  })
  it('rejects malformed build identity before any transport', () => {
    expect(() => createApplicationHost({ ...pkg, built_ui_sha256: '../artifact' }, entry()))
      .toThrow(publicHost.ApplicationHostError)
    expect(send).not.toHaveBeenCalled()
  })
  it('unmount aborts pending transport and a retained host cannot dispatch', async () => {
    let captured!: publicHost.ApplicationHost
    const child = defineComponent({ setup() { captured = publicHost.useApplicationHost(); return () => h('p', 'Application') } })
    const wrapper = mount(withApplicationHost(pkg, entry(), child))
    send.mockImplementation(config => new Promise((_resolve, reject) => {
      config.signal?.addEventListener?.('abort', () => reject(new Error('aborted')))
    }))
    const task = captured.getInfo()
    await vi.waitFor(() => expect(send).toHaveBeenCalledOnce())
    wrapper.unmount()
    await expect(task).rejects.toMatchObject({ code: 'disposed' })
    await expect(captured.invoke('read', {})).rejects.toMatchObject({ code: 'disposed' })
    expect(send).toHaveBeenCalledOnce()
  })
  it('provides the initial Core locale before mount and patches it without losing a form or error', async () => {
    await i18n.setLanguage('bg-BG', false)
    let mounted = 0
    let captured!: publicHost.ApplicationHost
    const updates = vi.fn()
    const child = defineComponent({ props: { locale: String }, setup(props) {
      mounted++
      captured = publicHost.useApplicationHost()
      expect(captured.presentation.getInfo()).toEqual({ locale: 'bg-BG', availableLanguages: ['en'] })
      captured.presentation.subscribe(updates)
      const draft = ref(''), error = ref('invalid')
      return () => h('form', [h('input', { value: draft.value, onInput: (e: Event) => { draft.value = (e.target as HTMLInputElement).value } }),
        h('p', error.value), h('span', props.locale)])
    } })
    const wrapper = mount(withApplicationHost(pkg, entry(), child), { attrs: { locale: 'foreign' } })
    await wrapper.find('input').setValue('unsaved draft')
    await i18n.setLanguage('de', false)
    await nextTick()
    expect(wrapper.find('span').text()).toBe('de')
    expect(wrapper.find('input').element.value).toBe('unsaved draft')
    expect(wrapper.find('p').text()).toBe('invalid')
    expect(mounted).toBe(1)
    expect(updates).toHaveBeenCalledExactlyOnceWith({ locale: 'de', availableLanguages: ['en'] })
    expect(Object.isFrozen(updates.mock.calls[0][0])).toBe(true)
    wrapper.unmount()
    await i18n.setLanguage('bg', false)
    expect(updates).toHaveBeenCalledOnce()
    expect(() => captured.presentation.getInfo()).toThrowError(expect.objectContaining({ code: 'disposed' }))
    expect(() => captured.presentation.subscribe(updates)).toThrowError(expect.objectContaining({ code: 'disposed' }))
  })
  it('stops an individual locale subscription and advertises presentation without exposing a setter', async () => {
    const { host, dispose } = createApplicationHost(pkg, entry())
    const listener = vi.fn(), stop = host.presentation.subscribe(listener)
    stop(); stop()
    await i18n.setLanguage('bg', false)
    expect(listener).not.toHaveBeenCalled()
    expect(host.presentation.getInfo().locale).toBe('bg')
    expect((await host.getInfo()).features.presentation_version).toBe(1)
    expect(Object.keys(host.presentation)).toEqual(['version', 'getInfo', 'translate', 'subscribe'])
    dispose()
  })
})
