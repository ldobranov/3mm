// Private Core transport for explicitly declared administrator reads.
import { resourceDiscovery, resourceScope } from './application-resources-host'
import { i18n } from './i18n'
import type { HostOrigin, HostDestinationPlan, HostDestinationSource, HostNetworkTarget, HostPolicyEntry,
  HostPolicyPlan, HostLifecycleEntry, HostRetirementPlan } from '../extension-ui/application-v1'
import type { HostProvider, HostRoute, HostRouteTemplate, HostRoutePublisher, HostRouteStatus, HostSecurity, HostOperation, HostPlan, HostReceipt } from '../extension-ui/application-v1'
import { ApplicationHostError, type ApplicationAdministration, type ApplicationAdministrationRead, type ApplicationHostInventory,
  type ApplicationPayload, type ApplicationAdministrationAction, type ApplicationCapabilityInvocation, type ApplicationCommandReceipt, type ApplicationCommand, type ApplicationCapability, type ApplicationCapabilityState, type ApplicationModulePackage, type ApplicationDevice, type ApplicationDeviceDetail, type ApplicationHostInfo,
} from '../extension-ui/application-v1'

const object = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v)
const nullableText = (v: unknown) => v === null || typeof v === 'string'
const DEVICE = /^dev_[a-f0-9]{32}$/
function invalid(): never { throw new ApplicationHostError('unavailable') }
function inventory(v: unknown): ApplicationHostInventory {
  const transports = ['tcp', 'tcp6', 'udp', 'udp6']
  const states = ['active', 'inactive', 'activating', 'deactivating', 'reloading', 'failed', 'not_found', 'unknown']
  const modes = ['enabled', 'disabled', 'static', 'masked', 'enabled-runtime', 'masked-runtime']
  if (!object(v) || v.schema_version !== 1 || typeof v.observed_at !== 'string'
      || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(v.observed_at)
      || !Number.isFinite(Date.parse(v.observed_at)) || typeof v.revision !== 'string' || !/^[a-f0-9]{64}$/.test(v.revision)
      || !Array.isArray(v.services) || !v.services.length || v.services.length > 16
      || !Array.isArray(v.listeners) || v.listeners.length > 256
      || !Array.isArray(v.incomplete_tables) || v.incomplete_tables.length > 4
      || !v.incomplete_tables.every(t => transports.includes(t))) invalid()
  const ids = new Set<string>()
  const services = v.services.map(item => {
    if (!object(item) || typeof item.id !== 'string' || !/^[a-z0-9][a-z0-9_.-]{0,62}$/.test(item.id)
        || ids.has(item.id) || typeof item.state !== 'string' || !states.includes(item.state)
        || (item.startup !== null && (typeof item.startup !== 'string' || !modes.includes(item.startup)))
        || (item.package_version !== null && (typeof item.package_version !== 'string'
          || !/^[0-9][a-zA-Z0-9+.:~_-]{0,95}$/.test(item.package_version)))
        || item.ownership !== 'unknown') invalid()
    ids.add(item.id)
    return { id: item.id, state: item.state, startup: item.startup, package_version: item.package_version,
      ownership: item.ownership } as ApplicationHostInventory['services'][number]
  })
  const listeners = v.listeners.map(item => {
    if (!object(item) || typeof item.transport !== 'string' || !transports.includes(item.transport)
        || typeof item.port !== 'number' || !Number.isInteger(item.port) || item.port < 1 || item.port > 65535
        || typeof item.scope !== 'string' || !['any', 'interface', 'loopback'].includes(item.scope)) invalid()
    return { transport: item.transport, port: item.port, scope: item.scope } as ApplicationHostInventory['listeners'][number]
  })
  return { schema_version: 1, revision: v.revision, observed_at: v.observed_at,
    services, listeners, incomplete_tables: [...v.incomplete_tables] }
}
function device(v: unknown): ApplicationDevice {
  if (!object(v) || typeof v.device_id !== 'string' || !DEVICE.test(v.device_id)
      || !nullableText(v.display_name) || typeof v.role !== 'string' || typeof v.protocol_version !== 'string'
      || typeof v.approved_at !== 'string' || !nullableText(v.revoked_at) || !nullableText(v.last_seen_at)
      || typeof v.online !== 'boolean' || (v.latest_inventory !== null
        && (!object(v.latest_inventory) || v.latest_inventory.schema_version !== 2))) invalid()
  // Only the documented projection crosses into the application, not extra server metadata.
  return { device_id: v.device_id, display_name: v.display_name, role: v.role,
    protocol_version: v.protocol_version, approved_at: v.approved_at, revoked_at: v.revoked_at,
    online: v.online, last_seen_at: v.last_seen_at,
    latest_inventory: structuredClone(v.latest_inventory) } as ApplicationDevice
}
export function createApplicationAdministration(context: {
  credentialSlot?(service: string, state: 'ready' | 'pending' | 'disabled' | null): void
  request(path: string, body?: unknown): Promise<unknown>; copyPayload(payload: ApplicationPayload): ApplicationPayload; getInfo(): Promise<ApplicationHostInfo>; live(): void
  ui: { entrypoint_id: string; artifact_sha256: string; built_ui_sha256?: string }
}): ApplicationAdministration {
  const root = `/ui-host/${encodeURIComponent(context.ui.entrypoint_id)}`
  const prefix = `${root}/devices`
  const identity = new URLSearchParams({ artifact_sha256: context.ui.artifact_sha256,
    built_ui_sha256: context.ui.built_ui_sha256 ?? '' })
  async function read(capability: ApplicationAdministrationRead, path: string, params = new URLSearchParams()) {
    context.live()
    if (!context.ui.built_ui_sha256) throw new ApplicationHostError('access_denied')
    const info = await context.getInfo()
    if (info.audience !== 'administrator' || !info.features.administration_reads?.includes(capability)) {
      throw new ApplicationHostError('access_denied')
    }
    return context.request(`${prefix}${path}?${identity}&${params}`)
  }
  const requestId = (id: string) => { if (typeof id !== 'string' || !/^[a-f0-9]{32}$/.test(id)) throw new ApplicationHostError('invalid_request') }
  const deviceId = (id: string) => { if (typeof id !== 'string' || !DEVICE.test(id)) throw new ApplicationHostError('invalid_request') }
  const capabilityId = (id: string) => { if (typeof id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$/.test(id)) throw new ApplicationHostError('invalid_request') }
  async function allowed(name: ApplicationAdministrationRead | ApplicationAdministrationAction, write = false) {
    context.live()
    if (!context.ui.built_ui_sha256) throw new ApplicationHostError('access_denied')
    const info = await context.getInfo()
    const features: readonly string[] = (write ? info.features.administration_actions : info.features.administration_reads) ?? []
    if (info.audience !== 'administrator' || !features.includes(name)) throw new ApplicationHostError('access_denied')
    return info
  }
  async function get(name: ApplicationAdministrationRead, path: string) {
    await allowed(name)
    return context.request(`${root}${path}?${identity}`)
  }
  function receipt(value: unknown, expected: string): ApplicationCommandReceipt {
    if (!object(value) || value.request_id !== expected || typeof value.command_id !== 'string'
        || !/^cmd_[a-f0-9]{32}$/.test(value.command_id) || typeof value.device_id !== 'string'
        || !DEVICE.test(value.device_id) || typeof value.status !== 'string') invalid()
    return { request_id: expected, command_id: value.command_id, device_id: value.device_id, status: value.status }
  }
  async function send(name: ApplicationAdministrationAction, path: string, id: string, target: string, payload: ApplicationPayload) {
    requestId(id); deviceId(target)
    const copy = context.copyPayload(payload)
    await allowed(name, true)
    const value = await context.request(`${root}${path}`, { ...copy, artifact_sha256: context.ui.artifact_sha256,
      built_ui_sha256: context.ui.built_ui_sha256, request_id: id, device_id: target })
    try {
      const result = receipt(value, id)
      if (result.device_id !== target) throw new Error()
      return result
    } catch { throw new ApplicationHostError('unconfirmed') }
  }
  const destinations = new WeakSet<HostDestinationPlan>()
  const policies = new WeakSet<HostPolicyPlan>()
  const retirements = new WeakSet<HostRetirementPlan>()
  const issued = new WeakSet<HostPlan>()
  const pending = new WeakSet<HostPlan>()
  const external = ['tunnel_connect', 'tunnel_create', 'dns_change', 'route_change', 'route_create', 'route_publish', 'access_change']
  const routeLabel = (v: string) => /^(?!xn--)[a-z](?:[a-z0-9-]{0,46}[a-z0-9])?$/.test(v)
  const dns = (v: unknown): v is string => typeof v === 'string' && v.length <= 253
    && /^(?:(?!xn--)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(v)
  const suffix = (v: unknown): v is string => dns(v) && v.length <= 190
  const routeHost = (name: string, v: unknown): v is string => dns(v) && routeLabel(name)
    && v.startsWith(name + '.') && suffix(v.slice(name.length + 1))
  const profiled = (op: string) => op === 'configure' || external.includes(op)
  const serviceName = (v: unknown): v is string => typeof v === 'string' && /^[a-z][a-z0-9-]{0,47}$/.test(v)
  const digest = (v: unknown): v is string => typeof v === 'string' && /^[a-f0-9]{64}$/.test(v)
  const localName = (v: unknown): v is string => typeof v === 'string'
    && /^(?!xn--)[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?\.(?:local|localhost|test|home\.arpa)$/.test(v)
  const secure = ['tls_issue', 'tls_renew', 'token_activate', 'token_revoke']
  async function serviceRequest(stage: 'preview' | 'apply' | 'receipt' | 'security' | 'provider' | 'confirm', service: string,
    operation: HostOperation | 'security' | 'provider', id: string, extra: ApplicationPayload = {}) {
    requestId(id)
    if (!serviceName(service) || typeof operation !== 'string'
        || (stage === 'security' || stage === 'provider' ? operation !== stage
          : !['install', 'start', 'stop', 'restart', 'configure', ...secure, ...external].includes(operation))) {
      throw new ApplicationHostError('invalid_request')
    }
    const info = await allowed(`host.${operation}`, operation !== 'security' && operation !== 'provider')
    const result = await context.request(`${root}/host/services/${stage}`, {
      artifact_sha256: context.ui.artifact_sha256, built_ui_sha256: context.ui.built_ui_sha256,
      service, operation, request_id: id, ...extra,
    }).catch(error => {
      if (stage !== 'apply' && stage !== 'confirm' && error instanceof ApplicationHostError && error.code === 'unconfirmed') invalid()
      throw error
    })
    context.live()
    return { result, info }
  }
  async function routeQuery(id: string, service: string | null, path: 'routes' | 'route-templates' | 'route-publishers' = 'routes') {
    requestId(id)
    await allowed('host.provider')
    const result = await context.request(`${root}/host/${path}`, {
      artifact_sha256: context.ui.artifact_sha256, built_ui_sha256: context.ui.built_ui_sha256,
      request_id: id, service,
    })
    context.live()
    if (!object(result) || result.request_id !== id) invalid()
    return result
  }
  function label(key: unknown): string | null {
    if (key === null || (typeof key === 'string' && /^[a-z][a-zA-Z0-9_.-]{0,95}$/.test(key))) return key
    invalid()
  }
  function catalog(rows: unknown, templates: true): readonly HostRouteTemplate[]
  function catalog(rows: unknown, templates: false): readonly HostRoute[]
  function catalog(rows: unknown, templates: 'publish'): readonly HostRoutePublisher[]
  function catalog(rows: unknown, templates: boolean | 'publish'): readonly (HostRoute | HostRouteTemplate | HostRoutePublisher)[] {
    if (!Array.isArray(rows) || rows.length > 64) invalid()
    const services = new Set<string>()
    return Object.freeze(rows.map((row: unknown): HostRoute | HostRouteTemplate | HostRoutePublisher => {
      if (!object(row) || !serviceName(row.service) || services.has(row.service) || !serviceName(row.target)
          || !Array.isArray(row.profiles) || row.profiles.length < (templates || row.hostname !== undefined ? 1 : 2)
          || row.profiles.length > 32) invalid()
      services.add(row.service)
      const ids = new Set<string>()
      const profiles = row.profiles.map((p: unknown) => {
        if (!object(p) || !serviceName(p.id) || ids.has(p.id)) invalid()
        ids.add(p.id)
        return Object.freeze({ id: p.id, label_key: label(p.label_key) })
      })
      const common = { service: row.service, target: row.target, label_key: label(row.label_key),
        description_key: label(row.description_key), profiles: Object.freeze(profiles) }
      if (templates === 'publish') {
        if (row.operation !== 'route_publish' || !Array.isArray(row.domains) || !row.domains.length
            || row.domains.length > 16 || row.profiles.length > 31) invalid()
        const seen = new Set<string>()
        const domains = row.domains.map((d: unknown) => {
          if (!object(d) || !dns(d.domain) || seen.has(d.domain) || typeof d.apex !== 'boolean'
              || typeof d.subdomains !== 'boolean' || !(d.apex || d.subdomains)) invalid()
          seen.add(d.domain)
          return Object.freeze({ domain: d.domain, apex: d.apex, subdomains: d.subdomains })
        })
        return Object.freeze({ ...common, operation: row.operation, domains: Object.freeze(domains) })
      }
      if (templates) {
        if (row.operation !== 'route_create' || !suffix(row.suffix)) invalid()
        return Object.freeze({ ...common, operation: row.operation, suffix: row.suffix })
      }
      if (row.operation !== 'route_change' || (row.hostname !== undefined && !dns(row.hostname))) invalid()
      return Object.freeze({ ...common, operation: row.operation, ...(row.hostname ? { hostname: row.hostname } : {}) })
    }))
  }
  function originRow(v: unknown): HostOrigin {
    if (!object(v) || !serviceName(v.origin) || (v.kind !== 'application' && v.kind !== 'local' && v.kind !== 'lan')
        || (v.destination !== null && (!serviceName(v.destination) || !routeLabel(v.destination) || v.destination === 'absent'))) invalid()
    return Object.freeze({ origin: v.origin, kind: v.kind, destination: v.destination })
  }
  function port(value: unknown): number {
    if (typeof value !== 'number' || !Number.isInteger(value) || value < 1 || value > 65535) invalid()
    return value
  }
  function sourceRow(raw: unknown): HostDestinationSource {
    if (!object(raw)) invalid()
    const v = { ...raw }
    if (v.kind === 'application' && typeof v.module === 'string' && /^[a-z0-9][a-z0-9.-]{1,159}$/.test(v.module)
        && typeof v.package === 'number' && Number.isSafeInteger(v.package) && v.package > 0
        && typeof v.path === 'string' && /^\/[a-zA-Z0-9_/-]{0,179}$/.test(v.path))
      return Object.freeze({ kind: v.kind, module: v.module, package: v.package, path: v.path })
    if (v.kind === 'local') return Object.freeze({ kind: v.kind, port: port(v.port) })
    if (v.kind === 'lan' && typeof v.ip === 'string' && /^(?:\d{1,3}\.){3}\d{1,3}$/.test(v.ip))
      return Object.freeze({ kind: v.kind, ip: v.ip, port: port(v.port) })
    return invalid()
  }
  function lifecycleEntry(raw: unknown): HostLifecycleEntry {
    const row = originRow(raw)
    if (!object(raw) || !row.destination ||
        (raw.state !== 'available' && raw.state !== 'blocked' && raw.state !== 'retired')) invalid()
    return Object.freeze({ ...row, destination: row.destination, state: raw.state })
  }
  function networkTarget(raw: unknown): HostNetworkTarget {
    const target = sourceRow(raw)
    if (target.kind === 'application') invalid()
    return target
  }
  function policyEntry(raw: unknown): HostPolicyEntry {
    if (!object(raw) || typeof raw.enabled !== 'boolean'
        || (raw.destination !== null && (!serviceName(raw.destination) || !routeLabel(raw.destination) || raw.destination === 'absent'))) invalid()
    return Object.freeze({ source: networkTarget(raw.source), enabled: raw.enabled, destination: raw.destination })
  }
  async function destinationRequest(step: 'list' | 'options' | 'preview' | 'approve', publisher: string, id: string, extra: ApplicationPayload = {}) {
    requestId(id)
    if (!serviceName(publisher)) throw new ApplicationHostError('invalid_request')
    const policy = extra.operation === 'destination_policy'
    const retire = extra.operation === 'destination_retire'
    const define = !policy && !retire && (step === 'options' || !!extra.source)
    const info = await allowed(retire ? 'host.destination_retire' : policy ? 'host.destination_policy'
      : define ? 'host.destination_define' : 'host.destination_add', true)
    if (define && !info.features.administration_actions?.includes('host.destination_add')) throw new ApplicationHostError('access_denied')
    if (!info.features.administration_reads?.includes('host.provider')) throw new ApplicationHostError('access_denied')
    const v = await context.request(`${root}/host/destinations/${step}`, {
      artifact_sha256: context.ui.artifact_sha256, built_ui_sha256: context.ui.built_ui_sha256,
      service: publisher, request_id: id, ...(define ? { operation: 'destination_define' } : {}), ...extra,
    })
    context.live()
    if (!object(v) || v.request_id !== id) invalid()
    return v
  }
  async function previewDestination(publisher: string, origin: string, destination: string, id: string, source?: HostDestinationSource) {
    if (!serviceName(origin) || !serviceName(destination) || !routeLabel(destination) || destination === 'absent')
      throw new ApplicationHostError('invalid_request')
    const v = await destinationRequest('preview', publisher, id, { origin, destination, ...(source ? { source } : {}) })
    const row = originRow(v)
    if (row.origin !== origin || row.destination !== destination || !digest(v.plan_id) || (source && row.kind !== source.kind)
        || typeof v.expires_at !== 'number' || !Number.isSafeInteger(v.expires_at) || v.expires_at * 1000 <= Date.now()) invalid()
    const plan = Object.freeze({ publisher, origin, destination, kind: row.kind, request_id: id,
      plan_id: v.plan_id, expires_at: v.expires_at, ...(source ? { source } : {}) })
    destinations.add(plan)
    return plan
  }
  function providerStatus(v: unknown, id: string): HostProvider {
    if (!object(v) || v.request_id !== id || !serviceName(v.target) || !serviceName(v.profile)
        || typeof v.ready !== 'boolean' || !digest(v.revision)) invalid()
    return Object.freeze({ target: v.target, profile: v.profile, ready: v.ready, revision: v.revision })
  }
  function hostReceipt(result: unknown, id: string): HostReceipt {
    if (object(result) && result.request_id === id && result.status === 'pending'
        && typeof result.deadline === 'number' && Number.isSafeInteger(result.deadline) && result.deadline > 0) {
      return { request_id: id, status: 'pending', deadline: result.deadline }
    }
    if (!object(result) || result.request_id !== id || (result.status !== 'applied'
        && result.status !== 'restored' && result.status !== 'unconfirmed')) throw new ApplicationHostError('unconfirmed')
    return { request_id: id, status: result.status }
  }
  return Object.freeze({
    host: Object.freeze({
      async provider(service: string, id: string): Promise<HostProvider> {
        const { result: v } = await serviceRequest('provider', service, 'provider', id)
        return providerStatus(v, id)
      },
      async routes(id: string): Promise<readonly HostRoute[]> {
        return catalog((await routeQuery(id, null)).routes, false)
      },
      async routeTemplates(id: string): Promise<readonly HostRouteTemplate[]> {
        return catalog((await routeQuery(id, null, 'route-templates')).routes, true)
      },
      async routePublishers(id: string): Promise<readonly HostRoutePublisher[]> {
        return catalog((await routeQuery(id, null, 'route-publishers')).routes, 'publish')
      },
      async destinationOrigins(publisher: string, id: string) {
        const { origins } = await destinationRequest('list', publisher, id)
        if (!Array.isArray(origins) || origins.length > 30) invalid()
        const rows = origins.map(originRow)
        if (new Set(rows.map(r => r.origin)).size !== rows.length) invalid()
        return Object.freeze(rows)
      },
      async destinationLifecycle(publisher: string, id: string) {
        const { entries } = await destinationRequest('options', publisher, id, { operation: 'destination_retire' })
        if (!Array.isArray(entries) || entries.length > 30) invalid()
        const rows = entries.map(lifecycleEntry)
        if (new Set(rows.map(r => r.origin)).size !== rows.length ||
            new Set(rows.map(r => r.destination)).size !== rows.length) invalid()
        return Object.freeze({ entries: Object.freeze(rows) })
      },
      async previewDestinationRetirement(publisher: string, destination: string, id: string) {
        if (!serviceName(destination) || !routeLabel(destination) || destination === 'absent') invalid()
        const v = await destinationRequest('preview', publisher, id, { operation: 'destination_retire', destination })
        const row = lifecycleEntry(v)
        if (row.destination !== destination || row.state === 'retired' || !digest(v.plan_id) ||
            typeof v.expires_at !== 'number' || !Number.isSafeInteger(v.expires_at) || v.expires_at * 1000 <= Date.now()) invalid()
        const plan = Object.freeze({ ...row, publisher, request_id: id, plan_id: v.plan_id, expires_at: v.expires_at })
        retirements.add(plan)
        return plan
      },
      async approveDestinationRetirement(plan: HostRetirementPlan): Promise<'retired' | null> {
        if (!retirements.delete(plan) || Date.now() >= plan.expires_at * 1000) throw new ApplicationHostError('invalid_request')
        const { publisher, destination, origin, kind, request_id, plan_id } = plan
        if (!window.confirm(`${i18n.t('managedServices.destination_retire')}\n${publisher}: ${destination} (${origin}, ${kind})`)) return null
        const v = await destinationRequest('approve', publisher, request_id, {
          operation: 'destination_retire', destination, plan_id, confirmed: true,
        })
        if (v.status !== 'retired' || v.state !== 'retired' || v.destination !== destination ||
            v.origin !== origin || v.kind !== kind) throw new ApplicationHostError('unconfirmed')
        return 'retired'
      },
      async destinationPolicy(publisher: string, id: string) {
        const { entries } = await destinationRequest('options', publisher, id, { operation: 'destination_policy' })
        if (!Array.isArray(entries) || entries.length > 32) invalid()
        const rows = entries.map(policyEntry)
        if (new Set(rows.map(r => JSON.stringify(r.source))).size !== rows.length) invalid()
        return Object.freeze({ entries: Object.freeze(rows) })
      },
      async previewDestinationPolicy(publisher: string, target: HostNetworkTarget, enabled: boolean, id: string) {
        const source = networkTarget(target)
        if (typeof enabled !== 'boolean') invalid()
        const v = await destinationRequest('preview', publisher, id, { operation: 'destination_policy', source, enabled })
        const row = policyEntry(v)
        if (JSON.stringify(row.source) !== JSON.stringify(source) || row.enabled !== enabled || !digest(v.plan_id)
            || typeof v.expires_at !== 'number' || !Number.isSafeInteger(v.expires_at) || v.expires_at * 1000 <= Date.now()) invalid()
        const plan = Object.freeze({ ...row, publisher, request_id: id, plan_id: v.plan_id, expires_at: v.expires_at })
        policies.add(plan)
        return plan
      },
      async approveDestinationPolicy(plan: HostPolicyPlan): Promise<'applied' | null> {
        if (!policies.delete(plan) || Date.now() >= plan.expires_at * 1000) throw new ApplicationHostError('invalid_request')
        const { publisher, source, enabled, destination, request_id, plan_id } = plan
        const target = `${source.kind === 'local' ? '127.0.0.1' : source.ip}:${source.port}`
        const title = i18n.t(enabled ? 'managedServices.destination_allow' : 'managedServices.destination_block')
        if (!window.confirm(`${title}\n${publisher}: ${target}${destination ? ' → ' + destination : ''}`)) return null
        const v = await destinationRequest('approve', publisher, request_id, {
          operation: 'destination_policy', source, enabled, plan_id, confirmed: true,
        })
        if (v.status !== 'applied' || v.enabled !== enabled || v.destination !== destination
            || JSON.stringify(networkTarget(v.source)) !== JSON.stringify(source)) throw new ApplicationHostError('unconfirmed')
        return 'applied'
      },
      async destinationOptions(publisher: string, id: string) {
        const { slot, applications, local_ports, lan_ports, lan_targets } = await destinationRequest('options', publisher, id)
        if (lan_targets !== undefined && (!Array.isArray(lan_targets) || lan_targets.length > 32)) invalid()
        if ((slot !== null && !serviceName(slot)) || !Array.isArray(applications) || applications.length > 128
            || !Array.isArray(local_ports) || !Array.isArray(lan_ports) || local_ports.length > 32 || lan_ports.length > 32) invalid()
        const targets = lan_targets === undefined ? {} : { lan_targets: Object.freeze(lan_targets.map(raw => {
          const item = networkTarget(raw)
          if (item.kind !== 'lan') invalid()
          return item
        })) }
        return Object.freeze({ slot, ...targets, applications: Object.freeze(applications.map(raw => {
          const item = sourceRow(raw)
          if (item.kind !== 'application') invalid()
          return item
        })), local_ports: Object.freeze(local_ports.map(port)), lan_ports: Object.freeze(lan_ports.map(port)) })
      },
      async previewNewDestination(publisher: string, slot: string, source: HostDestinationSource, destination: string, id: string) {
        return previewDestination(publisher, slot, destination, id, sourceRow(source))
      },
      async previewDestination(publisher: string, origin: string, destination: string, id: string) {
        return previewDestination(publisher, origin, destination, id)
      },
      async approveDestination(plan: HostDestinationPlan): Promise<'added' | null> {
        if (!destinations.delete(plan) || Date.now() >= plan.expires_at * 1000) throw new ApplicationHostError('invalid_request')
        const { publisher, origin, destination, request_id, plan_id, kind, source } = plan
        const target = !source ? origin : source.kind === 'application' ? `${source.module} #${source.package} ${source.path}`
          : `http://${source.kind === 'local' ? '127.0.0.1' : source.ip}:${source.port}/`
        if (!window.confirm(`${i18n.t('managedServices.destination_add')}\n${publisher}: ${destination} → ${target} (${kind})`)) return null
        const v = await destinationRequest('approve', publisher, request_id, { origin, destination, plan_id, confirmed: true, ...(source ? { source } : {}) })
        if (v.status !== 'added' || v.kind !== kind || v.origin !== origin || v.destination !== destination)
          throw new ApplicationHostError('unconfirmed')
        return 'added'
      },
      async routeStatus(service: string, id: string): Promise<HostRouteStatus> {
        if (!serviceName(service)) throw new ApplicationHostError('invalid_request')
        const v = await routeQuery(id, service)
        if (typeof v.observer_ready !== 'boolean') invalid()
        return Object.freeze({ ...providerStatus(v, id), observer_ready: v.observer_ready })
      },
      async security(service: string, id: string): Promise<HostSecurity> {
        if (serviceName(service)) context.credentialSlot?.(service, null)
        const { result: v, info } = await serviceRequest('security', service, 'security', id)
        if (!object(v) || v.request_id !== id || v.public_tls !== 'unknown'
            || (v.dns_name !== null && !localName(v.dns_name))
            || (v.issuer_sha256 !== null && !digest(v.issuer_sha256))
            || (v.certificate_sha256 !== null && !digest(v.certificate_sha256))
            || (v.not_after === null) !== (v.certificate_sha256 === null)
            || (v.not_after !== null && (typeof v.not_after !== 'number' || !Number.isSafeInteger(v.not_after)
              || v.not_after <= 0 || !v.issuer_sha256 || !v.dns_name))
            || typeof v.token_active !== 'boolean' || typeof v.token_pending !== 'boolean') invalid()
        if (info.features.administration_actions?.includes('host.token_activate') && typeof v.web_staging === 'boolean') {
          context.credentialSlot?.(service, !v.web_staging ? 'disabled' : v.token_pending ? 'pending' : 'ready')
        }
        return Object.freeze({ dns_name: v.dns_name, public_tls: 'unknown', issuer_sha256: v.issuer_sha256,
          certificate_sha256: v.certificate_sha256, not_after: v.not_after,
          token_active: v.token_active, token_pending: v.token_pending })
      },
      async preview(service: string, operation: HostOperation, id: string, profile?: string, template?: string, hostname?: string): Promise<HostPlan> {
        if (profiled(operation) ? !serviceName(profile) : profile !== undefined) throw new ApplicationHostError('invalid_request')
        if (operation === 'route_publish' ? !dns(hostname) : hostname !== undefined) throw new ApplicationHostError('invalid_request')
        if (operation === 'route_create' || operation === 'route_publish' ? !serviceName(template) || !serviceName(service) || !routeLabel(service)
          : template !== undefined) throw new ApplicationHostError('invalid_request')
        const { result: v } = await serviceRequest('preview', service, operation, id, {
          profile: profile ?? null, ...(template ? { template } : {}), ...(hostname ? { hostname } : {}) })
        if (!object(v) || v.service !== service || v.operation !== operation || v.request_id !== id
            || !digest(v.plan_id) || !digest(v.config_sha256) || !digest(v.revision)
            || typeof v.version !== 'string' || !/^[0-9][a-zA-Z0-9.+:~-]{0,63}$/.test(v.version)
            || (v.state !== 'active' && v.state !== 'inactive')
            || typeof v.expires_at !== 'number' || !Number.isSafeInteger(v.expires_at)
            || !serviceName(v.profile) || (profile !== undefined && profile !== v.profile)
            || (v.previous !== null && !serviceName(v.previous))) invalid()
        const security = secure.includes(operation)
        if (security && !(localName(v.dns_name) || (v.dns_name === null && operation.startsWith('token_')))) invalid()
        const guarded = v.target !== undefined || external.includes(operation)
        if (guarded && (!profiled(operation) || !serviceName(v.target) || !digest(v.source_revision))) invalid()
        if (template || v.hostname !== undefined || v.template !== undefined) {
          if (!['route_change', 'route_create', 'route_publish'].includes(operation) || !dns(v.hostname)
              || (operation === 'route_create' && !routeHost(service, v.hostname))
              || (operation === 'route_publish' && v.hostname !== hostname)
              || !serviceName(v.template) || (template && template !== v.template)) invalid()
        }
        const plan: HostPlan = Object.freeze({
          ...(typeof v.hostname === 'string' && typeof v.template === 'string' ? { hostname: v.hostname, template: v.template } : {}),
          ...(guarded && serviceName(v.target) && digest(v.source_revision)
            ? { target: v.target, source_revision: v.source_revision } : {}),
          ...(security ? { dns_name: localName(v.dns_name) ? v.dns_name : null } : {}), service, operation, request_id: id, state: v.state, version: v.version,
          previous: v.previous, profile: v.profile, revision: v.revision, config_sha256: v.config_sha256,
          plan_id: v.plan_id, expires_at: v.expires_at })
        issued.add(plan)
        return plan
      },
      async apply(plan: HostPlan) {
        context.live()
        if (!issued.delete(plan) || Date.now() >= plan.expires_at * 1000) throw new ApplicationHostError('invalid_request')
        const { operation, service, version, previous, profile, request_id: id } = plan
        const title = i18n.t('managedServices.confirm')
        const action = i18n.t('managedServices.' + operation)
        const detail = secure.includes(operation)
          ? [plan.dns_name, operation === 'tls_renew' && plan.state === 'active' && i18n.t('managedServices.restart')]
              .filter(Boolean).join('\n')
          : `${previous ?? '—'} → ${profile}\nSHA-256: ${plan.config_sha256}`
        const subject = plan.hostname ? `${plan.hostname} [${plan.template} / ${service}]` : service
        if (!window.confirm(`${title}\n${action}: ${subject} (${version})\n${plan.target ? `${plan.target}: ${i18n.t('managedServices.temporary')}\n` : ''}${detail}`)) return null
        const reply = await serviceRequest('apply', service, operation, id, {
          profile: profiled(operation) ? profile : null, plan_id: plan.plan_id, confirmed: true,
          ...(operation === 'route_create' && plan.template ? { template: plan.template } : {}),
          ...(operation === 'route_publish' ? { template: plan.template!, hostname: plan.hostname! } : {}),
        })
        const result = hostReceipt(reply.result, id)
        if (plan.target && result.status === 'pending') pending.add(plan)
        return result
      },
      async confirm(plan: HostPlan) {
        context.live()
        if (!pending.has(plan)) throw new ApplicationHostError('invalid_request')
        if (!window.confirm(`${i18n.t('managedServices.keep')}\n${plan.hostname ?? plan.service}: ${plan.target} → ${plan.profile}`)) return null
        pending.delete(plan)
        const reply = await serviceRequest('confirm', plan.service, plan.operation, plan.request_id, {
          profile: plan.profile, plan_id: plan.plan_id, confirmed: true,
          ...(plan.operation === 'route_create' && plan.template ? { template: plan.template } : {}),
          ...(plan.operation === 'route_publish' ? { template: plan.template!, hostname: plan.hostname! } : {}),
        })
        return hostReceipt(reply.result, plan.request_id)
      },
      async receipt(service: string, operation: HostOperation, id: string) {
        return hostReceipt((await serviceRequest('receipt', service, operation, id)).result, id)
      },
      async inventory(...args: never[]) {
        if (args.length) throw new ApplicationHostError('invalid_request')
        await allowed('host.inventory')
        const value = await context.request(`${root}/host/inventory`, {
          artifact_sha256: context.ui.artifact_sha256, built_ui_sha256: context.ui.built_ui_sha256 })
          .catch(error => {
            // This POST carries a strict read binding only; there is no mutation to reconcile.
            if (error instanceof ApplicationHostError && error.code === 'unconfirmed') invalid()
            throw error
          })
        context.live()
        return inventory(value)
      },
    }),
    resources: Object.freeze({
      async inspect(scopes: readonly string[]) {
        if (!Array.isArray(scopes) || !scopes.length || scopes.length > 16
            || new Set(scopes).size !== scopes.length || !scopes.every(resourceScope)) throw new ApplicationHostError('invalid_request')
        const selection = [...scopes]
        await allowed('resources.inspect')
        const value = await context.request(`${root}/resources/inspect`, {scopes:selection,
          artifact_sha256:context.ui.artifact_sha256, built_ui_sha256:context.ui.built_ui_sha256})
        context.live()
        return resourceDiscovery(value, selection, context.ui.artifact_sha256)
      },
    }),
    modules: Object.freeze({
      async list(): Promise<readonly ApplicationModulePackage[]> {
        const value = await get('modules.list', '/module-packages')
        if (!Array.isArray(value) || value.length > 100) invalid()
        return value.map(item => {
          if (!object(item) || typeof item.module_id !== 'string' || typeof item.version !== 'string'
              || typeof item.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(item.sha256) || typeof item.name !== 'string') invalid()
          return { module_id: item.module_id, version: item.version, sha256: item.sha256, name: item.name }
        })
      },
      install(target: string, sha: string, id: string) {
        if (typeof sha !== 'string' || !/^[a-f0-9]{64}$/.test(sha)) return Promise.reject(new ApplicationHostError('invalid_request'))
        return send('modules.install', '/modules/install', id, target, { package_sha256: sha })
      },
      disable(target: string, module: string, id: string) {
        if (typeof module !== 'string' || !/^[a-z0-9]+(?:[.-][a-z0-9]+)+$/.test(module)) return Promise.reject(new ApplicationHostError('invalid_request'))
        return send('modules.disable', '/modules/disable', id, target, { module_id: module })
      },
    }),
    capabilities: Object.freeze({
      async list(target: string): Promise<readonly ApplicationCapability[]> {
        deviceId(target)
        const value = await get('capabilities.list', `/devices/${target}/capabilities`)
        if (!Array.isArray(value) || value.length > 256) invalid()
        return value.map(item => {
          if (!object(item) || typeof item.capability_id !== 'string' || !nullableText(item.provider_type)
              || !nullableText(item.provider_id) || !nullableText(item.provider_version)
              || typeof item.registered !== 'boolean' || ![true, false, null].includes(item.available as boolean | null)
              || !nullableText(item.unavailable_reason) || !nullableText(item.declaration_digest)
              || !nullableText(item.contract_version) || !(item.contract === null || object(item.contract))) invalid()
          return { capability_id: item.capability_id, provider_type: item.provider_type, provider_id: item.provider_id,
            provider_version: item.provider_version, registered: item.registered, available: item.available,
            unavailable_reason: item.unavailable_reason, declaration_digest: item.declaration_digest,
            contract_version: item.contract_version, contract: structuredClone(item.contract) } as ApplicationCapability
        })
      },
      async state(target: string, capability: string): Promise<ApplicationCapabilityState> {
        deviceId(target); capabilityId(capability)
        const value = await get('capabilities.state', `/devices/${target}/capability-state/${encodeURIComponent(capability)}`)
        if (!object(value) || value.device_id !== target || value.capability_id !== capability || !object(value.values)
            || typeof value.observed_at !== 'string' || typeof value.received_at !== 'string') invalid()
        return { device_id: target, capability_id: capability, values: structuredClone(value.values),
          observed_at: value.observed_at, received_at: value.received_at } as ApplicationCapabilityState
      },
      invoke(target: string, input: ApplicationCapabilityInvocation, id: string) {
        capabilityId(input.capability_id)
        const payload = context.copyPayload(input as unknown as ApplicationPayload)
        return send('capabilities.invoke', '/capabilities/invoke', id, target, payload)
      },
    }),
    commands: Object.freeze({ async get(id: string): Promise<ApplicationCommand> {
      requestId(id)
      const value = await get('commands.get', `/commands/${id}`)
      const item = receipt(value, id)
      if (!object(value) || !(value.result === null || object(value.result)) || !nullableText(value.error)
          || typeof value.command_type !== 'string' || typeof value.created_at !== 'string' || typeof value.expires_at !== 'string') invalid()
      return { ...item, result: structuredClone(value.result), error: value.error, command_type: value.command_type,
        created_at: value.created_at, expires_at: value.expires_at } as ApplicationCommand
    } }),
    devices: Object.freeze({
    async list(options: { readonly offset?: number; readonly limit?: number } = {}) {
      const offset = options.offset ?? 0, limit = options.limit ?? 50
      if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(limit) || limit < 1 || limit > 100) {
        throw new ApplicationHostError('invalid_request')
      }
      const value = await read('devices.list', '', new URLSearchParams({ offset: String(offset), limit: String(limit) }))
      if (!object(value) || !Array.isArray(value.items) || value.items.length > limit
          || !Number.isSafeInteger(value.total) || (value.total as number) < value.items.length) invalid()
      return { items: value.items.map(device), total: value.total as number }
    },
    async detail(deviceId: string): Promise<ApplicationDeviceDetail> {
      if (typeof deviceId !== 'string' || !DEVICE.test(deviceId)) throw new ApplicationHostError('invalid_request')
      const value = await read('devices.detail', `/${encodeURIComponent(deviceId)}`)
      const item = device(value)
      if (item.device_id !== deviceId || !object(value) || !Array.isArray(value.modules)) invalid()
      const modules = value.modules.map(m => {
        if (!object(m) || typeof m.module_id !== 'string' || !nullableText(m.installed_version)
            || typeof m.desired_version !== 'string' || typeof m.status !== 'string'
            || typeof m.enabled !== 'boolean' || !nullableText(m.error)) invalid()
        return { module_id: m.module_id, installed_version: m.installed_version, desired_version: m.desired_version,
          status: m.status, enabled: m.enabled, error: m.error }
      })
      return { ...item, modules } as ApplicationDeviceDetail
    },
  }) })
}
