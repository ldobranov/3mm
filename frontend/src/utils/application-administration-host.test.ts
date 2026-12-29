import { afterEach, beforeEach, expect, it, vi, type MockInstance } from 'vitest'
import axios from 'axios'
import { createApplicationHost } from './application-host'
import { getBackendUrl } from './runtime-config'

vi.mock('./runtime-config', () => ({ getBackendUrl: vi.fn(async () => 'https://core.test') }))
vi.mock('./auth', () => ({ getToken: () => 'private-core-token' }))
const hash = 'a'.repeat(64), build = 'b'.repeat(64), id = 'dev_' + 'c'.repeat(32)
const pkg = { module_id: 'org.example.inventory', version: '1.0.0', name: 'Inventory',
  source_sha256: hash, built_ui_sha256: build, styles: [], entrypoints: [] }
const entry = { entrypoint_id: 'overview', kind: 'route' as const, source: 'source/Devices.vue',
  label: { en: 'Devices' }, asset_url: '/devices.mjs', application_audience: 'administrator' as const }
const information = () => ({ host_version: 1, module_id: pkg.module_id, active_version: pkg.version,
  artifact_sha256: hash, built_ui_sha256: build, entrypoint_id: entry.entrypoint_id, audience: 'administrator',
  features: { operations: true, resource_authority: 'separate', browser_isolation: false,
    administration_reads: ['devices.list', 'devices.detail'] }, operations: [] })
const item = () => ({ device_id: id, display_name: 'Node', role: 'node', protocol_version: '1.0',
  approved_at: '2026-10-25T00:00:00Z', revoked_at: null, last_seen_at: null, online: false, latest_inventory: null })
let send: MockInstance<typeof axios.request>
beforeEach(() => {
  vi.mocked(getBackendUrl).mockResolvedValue('https://core.test')
  send = vi.spyOn(axios, 'request').mockImplementation(async config => ({ data: config.url?.includes('/devices?')
    ? { items: [item()], total: 1 } : config.url?.includes(`/devices/${id}?`)
      ? { ...item(), modules: [] } : information() }))
})
afterEach(() => vi.restoreAllMocks())

const managedInfo = () => ({ ...information(), features: { ...information().features,
  administration_actions: ['host.configure'] } })
const request = 'd'.repeat(32)
const offer = () => ({ service: 'example', operation: 'configure', request_id: request, version: '1.0',
  state: 'active', previous: 'old', profile: 'new', config_sha256: hash, plan_id: build,
  revision: hash, expires_at: Math.floor(Date.now() / 1000) + 60 })
it('checks the exact service action and never applies a cancelled or substituted plan', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  send.mockResolvedValueOnce({ data: managedInfo() })
  await expect(api.preview('example', 'restart', request)).rejects.toMatchObject({ code: 'access_denied' })
  await expect(api.preview('../x', 'configure', request, 'new')).rejects.toMatchObject({ code: 'invalid_request' })
  send.mockResolvedValueOnce({ data: managedInfo() }).mockResolvedValueOnce({ data: { ...offer(), private: 'secret' } })
  const plan = await api.preview('example', 'configure', request, 'new')
  expect(plan).not.toHaveProperty('private')
  await expect(api.apply({ ...plan })).rejects.toMatchObject({ code: 'invalid_request' })
  expect(await api.apply(plan)).toBeNull()
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('old → new'))
  await expect(api.apply(plan)).rejects.toMatchObject({ code: 'invalid_request' })
  expect(send).toHaveBeenCalledTimes(3)
})
it('submits once and reads a receipt after a lost response', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  send.mockResolvedValueOnce({ data: managedInfo() }).mockResolvedValueOnce({ data: offer() })
  const plan = await api.preview('example', 'configure', request, 'new')
  send.mockResolvedValueOnce({ data: managedInfo() }).mockRejectedValueOnce(new Error('offline'))
  await expect(api.apply(plan)).rejects.toMatchObject({ code: 'unconfirmed' })
  const result = { request_id: request, status: 'restored' }
  send.mockResolvedValueOnce({ data: managedInfo() }).mockResolvedValueOnce({ data: result })
  expect(await api.receipt('example', 'configure', request)).toEqual(result)
  expect(send.mock.calls.filter(([c]) => c.url?.endsWith('/apply'))).toHaveLength(1)
  expect(send.mock.calls[3][0].data).toMatchObject({ confirmed: true, request_id: request, plan_id: build })
})

it('keeps credential setup in the Core shell, never on the extension API', async () => {
  const { host, credentials } = createApplicationHost(pkg, entry)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.security'], administration_actions: ['host.token_activate'] } }
  const response = { request_id: request, dns_name: null, public_tls: 'unknown', issuer_sha256: null,
    certificate_sha256: null, not_after: null, token_active: false }
  for (const [web_staging, token_pending, expected] of [
    [false, false, 'disabled'], [true, false, 'ready'], [true, true, 'pending'],
  ] as const) {
    send.mockResolvedValueOnce({ data: info }).mockResolvedValueOnce({ data: { ...response, web_staging, token_pending } })
    const status = await host.administration.host.security('sample', request)
    expect(credentials.get('sample')).toBe(expected)
    expect(status).not.toHaveProperty('web_staging')
  }
  expect(host.administration.host).not.toHaveProperty('stage')
  await expect(host.administration.host.security('sample', request)).rejects.toMatchObject({ code: 'access_denied' })
  expect(credentials.size).toBe(0)
})

it('separates security reads, excludes secrets and confirms the local name before renewal', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.security'], administration_actions: ['host.tls_renew', 'host.restart'] } }
  await expect(api.security('example', request)).rejects.toMatchObject({ code: 'access_denied' })
  send.mockResolvedValueOnce({ data: info }).mockResolvedValueOnce({ data: { request_id: request,
    dns_name: 'unit.test', public_tls: 'unknown', issuer_sha256: hash, certificate_sha256: build, not_after: 1800000000,
    token_active: false, token_pending: true, token: 'secret' } })
  const status = await api.security('example', request)
  expect(status.token_pending).toBe(true)
  expect(status).not.toHaveProperty('token')
  for (const dns_name of ['outside.org', 'unit.test']) {
    send.mockResolvedValueOnce({ data: info }).mockResolvedValueOnce({ data: { ...offer(), operation: 'tls_renew', dns_name } })
    const plan = api.preview('example', 'tls_renew', request)
    if (dns_name === 'outside.org') await expect(plan).rejects.toMatchObject({ code: 'unavailable' })
    else expect(await api.apply(await plan)).toBeNull()
  }
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('unit.test'))
  expect(send.mock.calls.some(([c]) => c.url?.endsWith('/apply'))).toBe(false)
})

it('discovers approved routes without granting changes or accepting stale or duplicate entries', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  await expect(api.routes(request)).rejects.toMatchObject({ code: 'access_denied' })
  await expect(api.routeStatus('../example', request)).rejects.toMatchObject({ code: 'invalid_request' })
  const info = { ...information(), features: { ...information().features, administration_reads: ['host.provider'] } }
  const reply = (data: object) => send.mockResolvedValueOnce({ data: info })
    .mockResolvedValueOnce({ data: { request_id: request, ...data } })
  const route = { service: 'third', target: 'custom', operation: 'route_change', label_key: 'custom.title',
    description_key: null, profiles: ['one', 'two', 'three'].map(id => ({ id, label_key: null })) }
  reply({ routes: [{ ...route, private: 'secret' }] })
  const rows = await api.routes(request)
  expect(rows).toEqual([route])
  expect(Object.isFrozen(rows[0]?.profiles)).toBe(true)
  expect(send.mock.lastCall?.[0].url).toMatch(/host\/routes$/)
  const status = { target: 'custom', profile: 'two', ready: true, observer_ready: false, revision: hash }
  reply({ ...status, token: 'secret' })
  expect(await api.routeStatus('third', request)).toEqual(status)
  send.mockResolvedValueOnce({ data: info })
  await expect(api.preview('third', 'route_change', request, 'one')).rejects.toMatchObject({ code: 'access_denied' })
  for (const bad of [{ routes: [route, route] }, { routes: [route], request_id: hash },
    { routes: [{ ...route, profiles: [...route.profiles, route.profiles[0]] }] },
    { routes: [{ ...route, label_key: 'https://invalid' }] }]) {
    reply(bad)
    await expect(api.routes(request)).rejects.toMatchObject({ code: 'unavailable' })
  }
})

it('registers only a frozen, confirmed destination plan, separately from publication', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValue(true)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.provider'], administration_actions: ['host.destination_add'] } }
  const reply = (data: object) => send.mockResolvedValueOnce({ data: info })
    .mockResolvedValueOnce({ data: { request_id: request, ...data } })
  const row = { origin: 'room', kind: 'lan', destination: null }
  reply({ origins: [{ ...row, private_ip: 'private' }] })
  expect(await api.destinationOrigins('pool', request)).toEqual([row])
  const preview = () => api.previewDestination('pool', 'room', 'display', request)
  const data = { ...row, destination: 'display', plan_id: 'a'.repeat(64), expires_at: Math.floor(Date.now()/1000) + 60 }
  reply(data)
  const first = await preview()
  expect(Object.isFrozen(first)).toBe(true)
  await expect(api.approveDestination({ ...first })).rejects.toMatchObject({ code: 'invalid_request' })
  expect(await api.approveDestination(first)).toBeNull()
  await expect(api.approveDestination(first)).rejects.toMatchObject({ code: 'invalid_request' })
  reply(data)
  const plan = await preview()
  reply({ ...row, destination: 'display', status: 'added' })
  expect(await api.approveDestination(plan)).toBe('added')
  expect(send.mock.lastCall?.[0].url).toMatch(/host\/destinations\/approve$/)
  expect(confirm).toHaveBeenCalledTimes(2)
  confirm.mockRestore()
})

it('requires a current retirement grant and exact one-use plan even for blocked entries', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValue(true)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.provider'], administration_actions: ['host.destination_policy'] } }
  send.mockResolvedValueOnce({ data: structuredClone(info) })
  await expect(api.destinationLifecycle('pool', request)).rejects.toMatchObject({ code: 'access_denied' })
  info.features.administration_actions = ['host.destination_retire']
  const reply = (data: object) => send.mockResolvedValueOnce({ data: info })
    .mockResolvedValueOnce({ data: { request_id: request, ...data } })
  const row = { origin: 'auto-1', kind: 'local', destination: 'clock', state: 'blocked' }
  reply({ entries: [row] })
  expect((await api.destinationLifecycle('pool', request)).entries).toEqual([row])
  const data = { ...row, plan_id: 'a'.repeat(64), expires_at: Math.floor(Date.now()/1000) + 60 }
  const preview = () => api.previewDestinationRetirement('pool', 'clock', request)
  reply({ ...data, destination: 'other' })
  await expect(preview()).rejects.toThrow()
  reply(data)
  const first = await preview()
  await expect(api.approveDestinationRetirement({ ...first })).rejects.toMatchObject({ code: 'invalid_request' })
  expect(await api.approveDestinationRetirement(first)).toBeNull()
  await expect(api.approveDestinationRetirement(first)).rejects.toMatchObject({ code: 'invalid_request' })
  reply(data)
  const plan = await preview()
  reply({ ...row, state: 'retired', status: 'retired' })
  expect(await api.approveDestinationRetirement(plan)).toBe('retired')
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('clock (auto-1, local)'))
  expect(send.mock.lastCall?.[0].data).toMatchObject({ operation: 'destination_retire', destination: 'clock', confirmed: true })
  confirm.mockRestore()
})

it('keeps network access separate, exact, single-use and cancellable', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValue(true)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.provider'], administration_actions: ['host.destination_define', 'host.destination_add'] } }
  send.mockResolvedValueOnce({ data: structuredClone(info) })
  await expect(api.destinationPolicy('pool', request)).rejects.toMatchObject({ code: 'access_denied' })
  info.features.administration_actions = ['host.destination_policy']
  const reply = (data: object) => send.mockResolvedValueOnce({ data: info })
    .mockResolvedValueOnce({ data: { request_id: request, ...data } })
  const source = { kind: 'lan' as const, ip: '192.168.10.2', port: 80 }
  const row = { source, enabled: false, destination: 'display' }
  reply({ entries: [row] })
  expect((await api.destinationPolicy('pool', request)).entries).toEqual([row])
  const offer = { ...row, plan_id: 'a'.repeat(64), expires_at: Math.floor(Date.now()/1000) + 60 }
  const preview = () => api.previewDestinationPolicy('pool', source, false, request)
  reply({ ...offer, source: { ...source, ip: '192.168.10.3' } })
  await expect(preview()).rejects.toThrow()
  reply(offer)
  const first = await preview()
  await expect(api.approveDestinationPolicy({ ...first })).rejects.toMatchObject({ code: 'invalid_request' })
  expect(await api.approveDestinationPolicy(first)).toBeNull()
  await expect(api.approveDestinationPolicy(first)).rejects.toMatchObject({ code: 'invalid_request' })
  reply(offer)
  const plan = await preview()
  expect(Object.isFrozen(plan.source)).toBe(true)
  reply({ ...row, status: 'applied' })
  expect(await api.approveDestinationPolicy(plan)).toBe('applied')
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('192.168.10.2:80'))
  expect(send.mock.lastCall?.[0].data).toMatchObject({ operation: 'destination_policy', source, confirmed: true, enabled: false })
  confirm.mockRestore()
})

it('confirms the exact frozen automatic source and rejects registration-only authority', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.provider'], administration_actions: ['host.destination_add'] } }
  send.mockResolvedValueOnce({ data: structuredClone(info) })
  await expect(api.destinationOptions('pool', request)).rejects.toMatchObject({ code: 'access_denied' })
  info.features.administration_actions.push('host.destination_define')
  const reply = (data: object) => send.mockResolvedValueOnce({ data: info })
    .mockResolvedValueOnce({ data: { request_id: request, ...data } })
  const app = { kind: 'application', module: 'demo.store', path: '/store', package: 3 }
  reply({ applications: [app], slot: 'auto-1', lan_ports: [80], local_ports: [9100],
    lan_targets: [{ kind: 'lan', ip: '192.168.10.2', port: 80 }] })
  const options = await api.destinationOptions('pool', request)
  expect(options.applications).toEqual([app])
  const source = { kind: 'lan' as const, ip: '192.168.10.2', port: 80 }
  const row = { origin: 'auto-1', destination: 'display', kind: 'lan' }
  expect(options.lan_targets).toEqual([source])
  reply({ ...row, plan_id: 'a'.repeat(64), expires_at: Math.floor(Date.now()/1000) + 60 })
  const plan = await api.previewNewDestination('pool', options.slot!, source, 'display', request)
  source.ip = '192.168.10.9'
  expect(Object.isFrozen(plan.source)).toBe(true)
  reply({ ...row, status: 'added' })
  expect(await api.approveDestination(plan)).toBe('added')
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('192.168.10.2:80'))
  expect(send.mock.lastCall?.[0].data).toMatchObject({ operation: 'destination_define', source: { ip: '192.168.10.2' } })
  confirm.mockRestore()
})

it('binds publication to the chosen domain, destination and publisher across both decisions', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.provider'], administration_actions: ['host.route_publish'] } }
  const reply = (data: object) => send.mockResolvedValueOnce({ data: info })
    .mockResolvedValueOnce({ data: { request_id: request, ...data } })
  const row = { operation: 'route_publish', service: 'pool', target: 'edge', label_key: null, description_key: null,
    domains: [{ domain: 'example.org', apex: true, subdomains: false }], profiles: [{ id: 'new', label_key: null }] }
  reply({ routes: [row] })
  const publishers = await api.routePublishers(request)
  expect(publishers).toEqual([row])
  expect(Object.isFrozen(publishers[0].domains[0])).toBe(true)
  expect(send.mock.lastCall?.[0].url).toMatch(/host\/route-publishers$/)
  reply({ routes: [{ ...row, domains: [{ ...row.domains[0], domain: '*.example.org' }] }] })
  await expect(api.routePublishers(request)).rejects.toMatchObject({ code: 'unavailable' })
  const preview = (name?: string) => api.preview('shop', 'route_publish', request, 'new', 'pool', name)
  for (const bad of [undefined, 'http://example.org', '127.0.0.1', 'A.example.org', 'xn--x.example.org']) {
    await expect(preview(bad)).rejects.toMatchObject({ code: 'invalid_request' })
  }
  send.mockResolvedValueOnce({ data: { ...info, features: { ...info.features, administration_actions: ['host.route_create'] } } })
  await expect(preview('example.org')).rejects.toMatchObject({ code: 'access_denied' })
  const planData = { ...offer(), operation: 'route_publish', service: 'shop', template: 'pool',
    hostname: 'example.org', target: 'edge', source_revision: hash }
  reply({ ...planData, hostname: 'other.example.org' })
  await expect(preview('example.org')).rejects.toMatchObject({ code: 'unavailable' })
  reply(planData)
  const plan = await preview('example.org')
  reply({ status: 'pending', deadline: 1800000000 })
  await api.apply(plan)
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('example.org'))
  const fields = { template: 'pool', hostname: 'example.org', profile: 'new', confirmed: true, plan_id: build }
  expect(send.mock.lastCall?.[0].data).toMatchObject(fields)
  reply({ status: 'applied' })
  await api.confirm(plan)
  expect(send.mock.lastCall?.[0].data).toMatchObject(fields)
  const { domains, ...rest } = row
  reply({ routes: [{ ...rest, operation: 'route_change', service: 'shop', hostname: 'example.org' }] })
  expect((await api.routes(request))[0].hostname).toBe(domains[0].domain)
})

it('creates only reviewed route names and requires two human decisions on the original plan', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.provider'], administration_actions: ['host.route_create'] } }
  const reply = (data: object) => send.mockResolvedValueOnce({ data: info })
    .mockResolvedValueOnce({ data: { request_id: request, ...data } })
  const template = { operation: 'route_create', service: 'pool', suffix: 'apps.example.test', target: 'edge',
    label_key: null, description_key: null, profiles: [{ id: 'new', label_key: null }] }
  reply({ routes: [template] })
  expect(await api.routeTemplates(request)).toEqual([template])
  expect(send.mock.lastCall?.[0].url).toMatch(/host\/route-templates$/)
  reply({ routes: [{ ...template, suffix: 'bad.test/path' }] })
  await expect(api.routeTemplates(request)).rejects.toMatchObject({ code: 'unavailable' })
  const preview = (name = 'demo') => api.preview(name, 'route_create', request, 'new', 'pool')
  await expect(preview('other.test')).rejects.toMatchObject({ code: 'invalid_request' })
  await expect(api.preview('demo', 'route_create', request, 'new')).rejects.toMatchObject({ code: 'invalid_request' })
  send.mockResolvedValueOnce({ data: { ...info, features: { ...info.features, administration_actions: ['host.route_change'] } } })
  await expect(preview()).rejects.toMatchObject({ code: 'access_denied' })
  const offerData = { ...offer(), operation: 'route_create', service: 'demo', hostname: 'demo.apps.example.test',
    target: 'edge', source_revision: hash, template: 'pool' }
  reply({ ...offerData, hostname: 'other.apps.example.test' })
  await expect(preview()).rejects.toMatchObject({ code: 'unavailable' })
  reply(offerData)
  const cancelled = await preview()
  confirm.mockReturnValueOnce(false)
  expect(await api.apply(cancelled)).toBeNull()
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining(offerData.hostname))
  expect(send.mock.calls.some(([c]) => c.url?.endsWith('/apply'))).toBe(false)
  reply(offerData)
  const plan = await preview()
  reply({ status: 'pending', deadline: 1800000000 })
  expect((await api.apply(plan))?.status).toBe('pending')
  expect(send.mock.lastCall?.[0].data).toMatchObject({ template: 'pool', confirmed: true, profile: 'new' })
  await expect(api.confirm({ ...plan })).rejects.toMatchObject({ code: 'invalid_request' })
  reply({ status: 'applied' })
  expect((await api.confirm(plan))?.status).toBe('applied')
  expect(confirm).toHaveBeenCalledTimes(3)
})

it('requires separate confirmation on the original pending plan and independent provider action rights', async () => {
  const api = createApplicationHost(pkg, entry).host.administration.host
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  const info = { ...information(), features: { ...information().features,
    administration_reads: ['host.provider'], administration_actions: ['host.tunnel_connect'] } }
  const observation = { request_id: request, target: 'sample', profile: 'old', ready: false, revision: hash }
  const planData = { ...offer(), operation: 'tunnel_connect', target: 'sample', source_revision: hash }
  send.mockResolvedValueOnce({ data: info }).mockResolvedValueOnce({ data: { ...observation, token: 'private' } })
  expect(await api.provider('example', request)).not.toHaveProperty('token')
  send.mockResolvedValueOnce({ data: info })
  await expect(api.preview('example', 'dns_change', request, 'new')).rejects.toMatchObject({ code: 'access_denied' })
  send.mockResolvedValueOnce({ data: info }).mockResolvedValueOnce({ data: planData })
  const plan = await api.preview('example', 'tunnel_connect', request, 'new')
  await expect(api.confirm(plan)).rejects.toMatchObject({ code: 'invalid_request' })
  const result = { request_id: request, status: 'pending', deadline: 1800000000 }
  send.mockResolvedValueOnce({ data: info }).mockResolvedValueOnce({ data: result })
  expect(await api.apply(plan)).toEqual(result)
  await expect(api.confirm({ ...plan })).rejects.toMatchObject({ code: 'invalid_request' })
  confirm.mockReturnValueOnce(false)
  expect(await api.confirm(plan)).toBeNull()
  send.mockResolvedValueOnce({ data: info }).mockResolvedValueOnce({ data: { request_id: request, status: 'applied' } })
  expect((await api.confirm(plan))?.status).toBe('applied')
  expect(send.mock.lastCall?.[0].url).toMatch(/services\/confirm$/)
  await expect(api.confirm(plan)).rejects.toMatchObject({ code: 'invalid_request' })
})

const inventoryInfo = () => ({ ...information(), features: { ...information().features,
  administration_reads: ['host.inventory'] } })
const snapshot = () => ({ schema_version: 1, revision: hash, observed_at: '2026-12-08T06:00:00+00:00',
  services: [{ id: 'local-service', state: 'active', startup: 'enabled', package_version: '1:2.4-1', ownership: 'unknown' }],
  listeners: [{ transport: 'tcp', port: 8080, scope: 'loopback' }], incomplete_tables: ['udp6'] })

it('projects only the host inventory metadata and binds the exact administrator build', async () => {
  const { host } = createApplicationHost(pkg, entry)
  await expect(host.administration.host.inventory()).rejects.toMatchObject({ code: 'access_denied' })
  expect(send).toHaveBeenCalledTimes(1)
  const data = snapshot()
  send.mockResolvedValueOnce({ data: inventoryInfo() }).mockResolvedValueOnce({ data: {
    ...data, pid: 56, services: [{ ...data.services[0], args: 'private' }],
    listeners: [{ ...data.listeners[0], address: 'private' }] } })
  expect(await host.administration.host.inventory()).toEqual(data)
  expect(send.mock.calls[2][0]).toMatchObject({ method: 'POST', url: expect.stringMatching(/overview\/host\/inventory$/),
    data: { artifact_sha256: hash, built_ui_sha256: build } })
})

it('treats a busy host as unavailable, without retry or a pending mutation', async () => {
  const { host } = createApplicationHost(pkg, entry)
  send.mockResolvedValueOnce({ data: inventoryInfo() }).mockRejectedValueOnce({ isAxiosError: true, response: { status: 503 } })
  await expect(host.administration.host.inventory()).rejects.toMatchObject({ code: 'unavailable' })
  expect(send).toHaveBeenCalledTimes(2)
})

it.each([{ revision: 'bad' }, { listeners: [{ transport: 'tcp', port: 65536, scope: 'any' }] },
  { incomplete_tables: ['unsupported'] }, { services: [{ ...snapshot().services[0], ownership: 'managed' }] }])(
  'fails closed on malformed host data %s', async fault => {
    const { host } = createApplicationHost(pkg, entry)
    send.mockResolvedValueOnce({ data: inventoryInfo() }).mockResolvedValueOnce({ data: { ...snapshot(), ...fault } })
    await expect(host.administration.host.inventory()).rejects.toMatchObject({ code: 'unavailable' })
  })

it('uses only bound read routes, pagination and Core-owned credentials', async () => {
  const { host } = createApplicationHost(pkg, entry)
  expect(await host.administration.devices.list({ limit: 10, offset: 20 })).toEqual({ items: [item()], total: 1 })
  expect(await host.administration.devices.detail(id)).toEqual({ ...item(), modules: [] })
  expect(send).toHaveBeenCalledTimes(4)
  for (const [config] of send.mock.calls) {
    expect(config.method).toBe('GET')
    expect(config.url).toContain(`artifact_sha256=${hash}&built_ui_sha256=${build}`)
    expect(config.headers).toEqual({ Authorization: 'Bearer private-core-token' })
  }
  expect(send.mock.calls[1][0].url).toContain('offset=20&limit=10')
  expect(JSON.stringify(host)).not.toContain('private-core-token')
})
it.each([{ limit: 101 }, { offset: -1 }, { limit: NaN }, { offset: 1.1 }])('rejects invalid paging %s before transport', async options => {
  await expect(createApplicationHost(pkg, entry).host.administration.devices.list(options)).rejects.toMatchObject({ code: 'invalid_request' })
  expect(send).not.toHaveBeenCalled()
})
it.each(['../user', '', 'dev_test'])('refuses identity injection %s', async value => {
  await expect(createApplicationHost(pkg, entry).host.administration.devices.detail(value)).rejects.toMatchObject({ code: 'invalid_request' })
  expect(send).not.toHaveBeenCalled()
})
it('does not reuse an earlier allowed declaration', async () => {
  const { host } = createApplicationHost(pkg, entry)
  await host.getInfo()
  send.mockResolvedValue({ data: { ...information(), features: { ...information().features, administration_reads: [] } } })
  await expect(host.administration.devices.list()).rejects.toMatchObject({ code: 'access_denied' })
  expect(send.mock.calls.every(([c]) => !c.url?.includes('/devices?'))).toBe(true)
})
it('rejects reads without a reviewed build, and hosts outside the administrator audience', async () => {
  await expect(createApplicationHost({ ...pkg, built_ui_sha256: undefined }, entry).host.administration.devices.list()).rejects.toMatchObject({ code: 'access_denied' })
  expect(send).not.toHaveBeenCalled()
  send.mockResolvedValue({ data: { ...information(), audience: 'operator' } })
  await expect(createApplicationHost(pkg, { ...entry, application_audience: 'operator' }).host.getInfo()).rejects.toMatchObject({ code: 'unavailable' })
})
it.each([401, 403, 404, 409, undefined])('does not retry a failed read or expose the server body (%s)', async status => {
  send.mockImplementation(async config => {
    if (config.url?.includes('/devices?')) throw Object.assign(new Error('private data'), { isAxiosError: true, response: { status } })
    return { data: information() }
  })
  await expect(createApplicationHost(pkg, entry).host.administration.devices.list()).rejects.toMatchObject({
    code: status === 401 || status === 403 ? 'access_denied' : status === 404 ? 'not_found' : 'unavailable',
  })
  expect(send).toHaveBeenCalledTimes(2)
})
it('rejects a detail for another device and strips unexpected projection fields', async () => {
  send.mockImplementation(async config => ({ data: config.url?.includes('/devices/')
    ? { ...item(), device_id: 'dev_' + 'd'.repeat(32), modules: [], token: 'server-secret' } : information() }))
  await expect(createApplicationHost(pkg, entry).host.administration.devices.detail(id)).rejects.toMatchObject({ code: 'unavailable' })
  send.mockImplementation(async config => ({ data: config.url?.includes('/devices?')
    ? { items: [{ ...item(), token: 'server-secret' }], total: 1, credentials: 'server-secret' } : information() }))
  expect(JSON.stringify(await createApplicationHost(pkg, entry).host.administration.devices.list())).not.toContain('server-secret')
})
it('does not switch origins or keep a disposed read interface alive', async () => {
  const { host, dispose } = createApplicationHost(pkg, entry)
  send.mockImplementation(async () => { vi.mocked(getBackendUrl).mockResolvedValue('https://other.test'); return { data: information() } })
  await expect(host.administration.devices.list()).rejects.toMatchObject({ code: 'unavailable' })
  expect(send).toHaveBeenCalledTimes(1)
  dispose()
  await expect(host.administration.devices.detail(id)).rejects.toMatchObject({ code: 'disposed' })
})

const accepted = (requestId = 'd'.repeat(32)) => ({ request_id: requestId, command_id: 'cmd_' + 'e'.repeat(32), device_id: id, status: 'queued' })
const managementInfo = () => ({ ...information(), features: { ...information().features,
  administration_reads: ['devices.list', 'devices.detail', 'modules.list', 'capabilities.list', 'capabilities.state', 'commands.get'],
  administration_actions: ['modules.install', 'modules.disable', 'capabilities.invoke'] } })
it('binds a single module install to this UI, device, package and durable request identity', async () => {
  send.mockImplementation(async config => ({ data: config.method === 'POST' ? accepted() : managementInfo() }))
  const host = createApplicationHost(pkg, entry).host
  expect(await host.administration.modules.install(id, 'f'.repeat(64), 'd'.repeat(32))).toEqual(accepted())
  expect(send).toHaveBeenCalledTimes(2)
  expect(send.mock.lastCall?.[0].url).toBe(`https://core.test/api/v1/application-extensions/${pkg.module_id}/ui-host/overview/modules/install`)
  expect(send.mock.lastCall?.[0].data).toEqual({ device_id: id, package_sha256: 'f'.repeat(64), request_id: 'd'.repeat(32), artifact_sha256: hash, built_ui_sha256: build })
})
it.each([401, 403, 409, undefined])('never retries an uncertain administrator action (%s)', async status => {
  send.mockImplementation(async config => {
    if (config.method === 'POST') throw Object.assign(new Error('private response'), { isAxiosError: true, response: { status } })
    return { data: managementInfo() }
  })
  await expect(createApplicationHost(pkg, entry).host.administration.modules.install(id, 'f'.repeat(64), 'd'.repeat(32)))
    .rejects.toMatchObject({ code: status === 401 || status === 403 ? 'access_denied' : 'unconfirmed' })
  expect(send.mock.calls.filter(([c]) => c.method === 'POST')).toHaveLength(1)
})
it('does not allow actions from a read-only route or guess a successful malformed reply', async () => {
  send.mockResolvedValue({ data: information() })
  const host = createApplicationHost(pkg, entry).host
  await expect(host.administration.modules.disable(id, 'org.example.sensor', 'd'.repeat(32))).rejects.toMatchObject({ code: 'access_denied' })
  expect(send).toHaveBeenCalledTimes(1)
  send.mockImplementation(async config => ({ data: config.method === 'POST' ? { command_id: 'foreign' } : managementInfo() }))
  await expect(host.administration.modules.disable(id, 'org.example.sensor', 'd'.repeat(32))).rejects.toMatchObject({ code: 'unconfirmed' })
  expect(send.mock.calls.filter(([c]) => c.method === 'POST')).toHaveLength(1)
})
it('captures capability arguments before asynchronous preflight and checks status using GET only', async () => {
  send.mockImplementation(async config => ({ data: config.method === 'POST' ? accepted() : config.url?.includes('/commands/')
    ? { ...accepted(), command_type: 'capability.invoke', created_at: 'now', expires_at: 'later', result: null, error: null } : managementInfo() }))
  const host = createApplicationHost(pkg, entry).host
  const invocation = { capability_id: 'org.example.output', provider_type: 'agent_module', provider_id: 'org.example.provider',
    declaration_digest: 'a'.repeat(64), contract_version: '1.0', action: 'set', arguments: { channel: 'one', value: true } }
  const task = host.administration.capabilities.invoke(id, invocation, 'd'.repeat(32))
  invocation.arguments.value = false
  await task
  expect(send.mock.lastCall?.[0].data).toMatchObject({ arguments: { value: true } })
  expect((await host.administration.commands.get('d'.repeat(32))).status).toBe('queued')
  expect(send.mock.lastCall?.[0].method).toBe('GET')
})
