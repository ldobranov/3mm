import axios from 'axios'
import { applicationDiagnosticOperation, inheritBrowserFailure, recordBrowserFailure, serverTrace, type BrowserFailureDetail } from './diagnostic-client'
import { defineComponent, h, onBeforeUnmount, provide, reactive, watch, type Component } from 'vue'
import { credentialLink } from './service-credential'
import { i18n } from './i18n'
import { getBackendUrl } from './runtime-config'
import { getToken } from './auth'
import { getKioskTokenFor } from './kiosk-session'
import { KioskError } from './kiosk-api'
import type { CompiledUiEntrypoint, CompiledUiPackage } from './compiled-ui'
import { createApplicationSessions } from './application-session-host'
import {
  applicationHostKey, ApplicationHostError,
  type ApplicationHost, type ApplicationHostInfo, type ApplicationPayload,
  type ApplicationAdministrationRead, type ApplicationAdministrationAction,
  type ApplicationHostErrorCode,
} from '../extension-ui/application-v1'
import { createApplicationAdministration } from './application-administration-host'
import { createApplicationFiles } from './application-files-host'
import { createApplicationAccess } from './application-access-host'
import { readProposal, reviewHref } from './package-proposal'
import type { ApplicationPackageProposal } from '../extension-ui/application-v1'

const identifier = /^[a-z][a-z0-9_]{0,63}$/
const isObject = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
function rejectHost(code: ApplicationHostErrorCode, detail: BrowserFailureDetail): never {
  const error = new ApplicationHostError(code)
  recordBrowserFailure(error, detail.stage === 'session.socket' ? 'session.stream' : 'application.request', detail)
  throw error
}

function copyPayload(payload: ApplicationPayload): ApplicationPayload {
  let nodes = 0
  function copy(value: unknown, depth = 0): unknown {
    if (++nodes > 10_000 || depth > 32) throw new Error()
    if (value === null || typeof value === 'string' || typeof value === 'boolean') return value
    if (typeof value === 'number' && Number.isFinite(value)) return value
    if (Array.isArray(value)) return Array.from(value, item => copy(item, depth + 1))
    if (isObject(value) && [Object.prototype, null].includes(Object.getPrototypeOf(value))) {
      return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, copy(item, depth + 1)]))
    }
    throw new Error()
  }
  try {
    const result = copy(payload) as ApplicationPayload
    if (new TextEncoder().encode(JSON.stringify(result)).length > 512 * 1024) throw new Error()
    return result
  } catch { throw new ApplicationHostError('invalid_request') }
}

// Core-only factory: no URL, credential, transport or disposal method is public.
export function createApplicationHost(pkg: CompiledUiPackage, entrypoint: CompiledUiEntrypoint) {
  const binding = Object.freeze({ module: pkg.module_id, version: pkg.version, hash: pkg.source_sha256,
    build: pkg.built_ui_sha256,
    entrypoint: entrypoint.entrypoint_id, audience: entrypoint.application_audience })
  if (!/^[a-z0-9]+(?:[.-][a-z0-9]+)+$/.test(binding.module)
      || !/^[a-f0-9]{64}$/.test(binding.hash) || (binding.build !== undefined && !/^[a-f0-9]{64}$/.test(binding.build)) || !identifier.test(binding.entrypoint)
      || !['public', 'kiosk', 'operator', 'administrator'].includes(binding.audience || '')) {
    rejectHost('invalid_request', { stage: 'host.binding', cause: 'host_binding_invalid' })
  }
  const prefix = `/api/v1/application-extensions/${encodeURIComponent(binding.module)}`
  let disposed = false
  let backend: string | undefined
  const pending = new Set<AbortController>()
  const credentials = reactive(new Map<string, 'ready' | 'pending' | 'disabled'>())
  const setup = reactive({ domains: false, publisher: false })
  const live = () => { if (disposed) throw new ApplicationHostError('disposed') }
  const presentationSubscriptions = new Set<() => void>()
  const presentationInfo = () => {
    live()
    return Object.freeze({ locale: i18n.getCurrentLanguage(), availableLanguages: Object.freeze(i18n.getAvailableLanguages()) })
  }
  const presentation = Object.freeze({
    version: 1 as const,
    getInfo: presentationInfo,
    translate(key: string, english: string) {
      live()
      if (typeof english !== 'string' || !english.trim() || typeof key !== 'string' || !key || key.length > 2048) {
        throw new ApplicationHostError('invalid_request')
      }
      return i18n.applicationText(binding.module, key, english)
    },
    subscribe(listener: (info: ReturnType<typeof presentationInfo>) => void) {
      live()
      if (typeof listener !== 'function') throw new ApplicationHostError('invalid_request')
      const stop = watch([() => i18n.getCurrentLanguage(), () => i18n.getVersion()], () => listener(presentationInfo()))
      const unsubscribe = () => { stop(); presentationSubscriptions.delete(unsubscribe) }
      presentationSubscriptions.add(unsubscribe)
      return unsubscribe
    },
  })
  type RequestIdentity = { base: string; token: string }
  const responseTraces = new WeakMap<object, string>()
  async function request(path: string, data?: unknown, identity?: RequestIdentity): Promise<unknown> {
    live()
    const controller = new AbortController()
    pending.add(controller)
    try {
      const base = identity === undefined ? await getBackendUrl() : identity.base
      live()
      if (backend !== undefined && backend !== base) throw new ApplicationHostError('unavailable')
      backend = base
      // Deliberately do not use the general client's refresh/replay interceptors.
      const token = identity !== undefined ? identity.token : binding.audience === 'public' ? '' : binding.audience === 'kiosk'
        ? await getKioskTokenFor(binding.module) : getToken()
      if (binding.audience !== 'public' && (!token || ['null', 'undefined'].includes(token))) {
        throw new ApplicationHostError('access_denied')
      }
      const response = await axios.request({
        url: `${base}${prefix}${path}`, method: data === undefined ? 'GET' : 'POST', data,
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        timeout: 35_000, signal: controller.signal, withCredentials: false,
      })
      live()
      const trace = serverTrace({ response })
      if (trace && response.data !== null && typeof response.data === 'object') responseTraces.set(response.data, trace)
      return response.data
    } catch (error) {
      live()
      const operation = applicationDiagnosticOperation(path)
      recordBrowserFailure(error, operation, { stage: operation === 'session.targets' ? 'session.targets.request'
        : operation === 'session.ticket' ? 'session.ticket.request' : 'host.request' })
      const traceId = serverTrace(error)
      const wrap = (code: ApplicationHostErrorCode) => inheritBrowserFailure(error, new ApplicationHostError(code, traceId))
      if (error instanceof ApplicationHostError) throw error
      if (error instanceof KioskError) throw wrap(error.code === 'denied' ? 'access_denied' : 'unavailable')
      const status = axios.isAxiosError(error) ? error.response?.status : undefined
      if (status === 401 || status === 403) throw wrap('access_denied')
      const fileCode = axios.isAxiosError(error) ? error.response?.data?.detail?.code : undefined
      if (path.startsWith('/files/') && ['conflict','quota','expired','checksum','provider_unavailable','transform_failed','recovery_required'].includes(fileCode)) {
        throw wrap(fileCode as ApplicationHostErrorCode)
      }
      if (status === 404 && data === undefined) throw wrap('not_found')
      // A failed POST may have executed. Never infer rollback or replay it.
      throw wrap(data === undefined ? 'unavailable' : 'unconfirmed')
    } finally { pending.delete(controller) }
  }
  async function loadInfo(identity: RequestIdentity): Promise<ApplicationHostInfo> {
    const value = await request(`/ui-host/${encodeURIComponent(binding.entrypoint)}?artifact_sha256=${binding.hash}${binding.build === undefined ? '' : `&built_ui_sha256=${binding.build}`}`, undefined, identity)
    const trace = value !== null && typeof value === 'object' ? responseTraces.get(value) : undefined
    const detail = { trace_id: trace, response_observed: true, last_passed_stage: 'host.request' as const }
    if (!isObject(value) || value.host_version !== 1 || value.module_id !== binding.module
        || value.active_version !== binding.version || value.artifact_sha256 !== binding.hash
        || value.built_ui_sha256 !== binding.build
        || value.entrypoint_id !== binding.entrypoint || value.audience !== binding.audience) {
      rejectHost('unavailable', { ...detail, stage: 'host.response', cause: 'host_response_mismatch' })
    }
    if (!isObject(value.features) || value.features.operations !== true
        || value.features.resource_authority !== 'separate' || value.features.browser_isolation !== false) {
      rejectHost('unavailable', { ...detail, stage: 'host.features', cause: 'host_features_invalid', last_passed_stage: 'host.response' })
    }
    const ids = new Set<string>()
    const reads = value.features.administration_reads ?? []
    if (!Array.isArray(reads) || reads.length > 10 || new Set(reads).size !== reads.length
        || reads.some(read => !['devices.list', 'devices.detail', 'modules.list', 'capabilities.list', 'capabilities.state', 'commands.get', 'resources.inspect', 'host.inventory', 'host.security', 'host.provider'].includes(read))
        || (reads.length > 0 && binding.audience !== 'administrator')) rejectHost('unavailable', { ...detail, stage: 'host.features', cause: 'host_features_invalid', last_passed_stage: 'host.response' })
    const actions = value.features.administration_actions ?? []
    if (!Array.isArray(actions) || actions.length > 23 || new Set(actions).size !== actions.length
        || actions.some(action => !['modules.install', 'modules.disable', 'capabilities.invoke', 'host.install',
          'host.start', 'host.stop', 'host.restart', 'host.configure', 'host.tls_issue', 'host.tls_renew',
          'host.token_activate', 'host.token_revoke', 'host.tunnel_connect', 'host.tunnel_create',
          'host.dns_change', 'host.route_change', 'host.route_create', 'host.route_publish', 'host.destination_add',
          'host.destination_define', 'host.destination_policy', 'host.destination_retire', 'host.access_change'].includes(action))
        || (actions.length > 0 && binding.audience !== 'administrator')) rejectHost('unavailable', { ...detail, stage: 'host.features', cause: 'host_features_invalid', last_passed_stage: 'host.response' })
    if (!Array.isArray(value.operations) || value.operations.length > 256) {
      rejectHost('unavailable', { ...detail, stage: 'host.operations', cause: 'host_operations_invalid', last_passed_stage: 'host.features' })
    }
    const operations = value.operations.map((operation) => {
      if (!isObject(operation) || typeof operation.operation_id !== 'string'
          || !identifier.test(operation.operation_id)
          || ids.has(operation.operation_id)
          || !['query', 'command'].includes(String(operation.kind))
          || operation.idempotency !== (operation.kind === 'query' ? 'forbidden' : 'required')) {
        rejectHost('unavailable', { ...detail, stage: 'host.operations', cause: 'host_operations_invalid', last_passed_stage: 'host.features' })
      }
      ids.add(operation.operation_id)
      return Object.freeze({ operation_id: operation.operation_id, kind: operation.kind,
        idempotency: operation.idempotency })
    })
    // Reconstruct only public fields; unexpected server fields cannot leak tokens.
    const result = Object.freeze({ host_version: 1, module_id: binding.module, active_version: binding.version,
      artifact_sha256: binding.hash, entrypoint_id: binding.entrypoint, audience: binding.audience!,
      ...(binding.build === undefined ? {} : { built_ui_sha256: binding.build }),
      features: Object.freeze({ operations: true, resource_authority: 'separate', browser_isolation: false,
        presentation_version: 1,
        administration_reads: Object.freeze(reads) as readonly ApplicationAdministrationRead[],
        administration_actions: Object.freeze(actions) as readonly ApplicationAdministrationAction[] }),
      operations: Object.freeze(operations),
    }) as ApplicationHostInfo
    if (trace) responseTraces.set(result, trace)
    return result
  }
  let infoFlight: RequestIdentity & { promise: Promise<ApplicationHostInfo> } | undefined
  async function infoIdentity() {
    live()
    const base = await getBackendUrl()
    const token = binding.audience === 'public' ? '' : binding.audience === 'kiosk'
      ? await getKioskTokenFor(binding.module) : getToken()
    live()
    return { base, token }
  }
  async function getInfo(): Promise<ApplicationHostInfo> {
    const identity = await infoIdentity()
    if (infoFlight?.base === identity.base && infoFlight.token === identity.token) return infoFlight.promise
    const promise = loadInfo(identity).then(async result => {
      const current = await infoIdentity()
      const detail = { stage: 'host.identity' as const, cause: 'host_identity_changed' as const, last_passed_stage: 'host.operations' as const,
        trace_id: responseTraces.get(result), response_observed: true }
      if (identity.base !== current.base) rejectHost('unavailable', detail)
      if (identity.token !== current.token) rejectHost('access_denied', detail)
      setup.domains = binding.audience === 'administrator' && !!result.features.administration_reads?.includes('host.provider')
        && !!result.features.administration_actions?.some(a => a === 'host.route_create' || a === 'host.route_publish')
      setup.publisher = setup.domains && !!result.features.administration_actions?.includes('host.route_publish')
        && !!result.features.administration_actions?.includes('host.destination_retire')
      return result
    })
    const flight = { ...identity, promise }
    infoFlight = flight
    try { return await promise }
    finally { if (infoFlight === flight) infoFlight = undefined }
  }
  const ui = Object.freeze({ host_version: 1, entrypoint_id: binding.entrypoint, artifact_sha256: binding.hash,
    ...(binding.build === undefined ? {} : { built_ui_sha256: binding.build }) })
  const sessionHost = createApplicationSessions({ request, live, ui,
    traceId(value) { return value !== null && typeof value === 'object' ? responseTraces.get(value) : undefined }, socketUrl(path, trace) {
    live()
    const detail = { stage: 'session.socket' as const, last_passed_stage: 'session.ticket.response' as const, trace_id: trace, response_observed: true }
    if (!backend) rejectHost('access_denied', { ...detail, cause: 'socket_backend_unset' })
    if (!['operator', 'administrator'].includes(binding.audience || '')) rejectHost('access_denied', { ...detail, cause: 'socket_audience_denied' })
    let url: URL
    try { url = new URL(`${backend}${prefix}${path}`, location.href) } catch (error) {
      recordBrowserFailure(error, 'session.stream', { ...detail, cause: 'socket_url_invalid' }); throw error
    }
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) rejectHost('unavailable', { ...detail, cause: 'socket_url_invalid' })
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    return url.href
  } })
  const accessHost = createApplicationAccess({ request, live, copyPayload, moduleId:binding.module,
    artifact:binding.hash, build:binding.build, entrypoint:binding.entrypoint, audience:binding.audience! })
  const host: ApplicationHost = Object.freeze({
    packageReview: Object.freeze({ async link(input: ApplicationPackageProposal) {
      live()
      const p = readProposal(input as unknown as Record<string, unknown>)
      if (!p) throw new ApplicationHostError('invalid_request')
      if (!['operator', 'administrator'].includes(binding.audience || '')) return null
      const identity = await infoIdentity(), access = await accessHost.access.getInfo()
      if (!identity.token || !access.actor.platform_administrator || getToken() !== identity.token) return null
      const ctl = new AbortController(); pending.add(ctl)
      const timeout = setTimeout(() => ctl.abort(), 6000)
      try {
        const res = await fetch(identity.base + '/api/v1/modules/proposal-sources/' + p.source, {
          headers:{Authorization:'Bearer ' + identity.token}, credentials:'omit', cache:'no-store', redirect:'error', signal:ctl.signal,
        })
        if (!res.ok) return null
        const data = await res.json(), current = await infoIdentity()
        return data?.proposal_version === 1 && data.source === p.source && identity.base === current.base &&
          identity.token === current.token ? reviewHref(p) : null
      } catch { live(); return null }
      finally { clearTimeout(timeout); pending.delete(ctl) }
    } }),
    access: accessHost.access,
    delegations: accessHost.delegations,
    presentation,
    getInfo,
    sessions: sessionHost.sessions,
    administration: createApplicationAdministration({ request, getInfo, live, ui, copyPayload,
      credentialSlot(service, state) {
        if (disposed || binding.audience !== 'administrator') return
        if (!state) credentials.delete(service)
        else if (credentials.size < 32 || credentials.has(service)) credentials.set(service, state)
      },
    }),
    files: createApplicationFiles({ request, live, ui,
      async raw(path, content) {
        live()
        if (!['operator','administrator'].includes(binding.audience || '')) throw new ApplicationHostError('access_denied')
        const base = await getBackendUrl(), token = getToken()
        if (!token || backend !== undefined && backend !== base) throw new ApplicationHostError('access_denied')
        backend = base
        const controller = new AbortController(); pending.add(controller)
        const timeout = setTimeout(() => controller.abort(), 35_000)
        try {
          const response = await fetch(`${base}${prefix}${path}`, { method:content === undefined ? 'GET':'POST', body:content,
            headers:{Authorization:`Bearer ${token}`, ...(content === undefined ? {} : {'Content-Type':'application/octet-stream'})},
            credentials:'omit', redirect:'error', cache:'no-store', signal:controller.signal })
          live()
          if (!response.ok) throw new ApplicationHostError(response.status===401 || response.status===403 ? 'access_denied' : content === undefined ? 'unavailable':'unconfirmed')
          const length = response.headers.get('Content-Length')
          if (length && Number(length)>512*1024) throw new ApplicationHostError('unavailable')
          const reader = response.body?.getReader(), parts:Uint8Array[] = []; let size=0
          if (!reader) throw new ApplicationHostError('unavailable')
          for (;;) { const part=await reader.read(); if(part.done)break
            size+=part.value.length; if(size>512*1024){await reader.cancel();throw new ApplicationHostError('unavailable')} parts.push(part.value) }
          live()
          const bytes=new Uint8Array(size); let offset=0
          for (const part of parts){bytes.set(part,offset);offset+=part.length}
          return {bytes,headers:response.headers}
        } catch(error) {
          live(); if(error instanceof ApplicationHostError)throw error
          throw new ApplicationHostError(content === undefined ? 'unavailable':'unconfirmed')
        } finally {clearTimeout(timeout);pending.delete(controller)}
      },
      async sharePath(linkId) { live(); const base=await getBackendUrl()
        if (backend !== undefined && backend!==base)throw new ApplicationHostError('unavailable')
        return new URL(`${base}${prefix}/files/links/${linkId}/open`,location.href).href },
    }),
    async invoke(operationId: string, payload: ApplicationPayload, options?: { readonly idempotencyKey?: string }) {
      live()
      if (typeof operationId !== 'string' || !identifier.test(operationId)
          || !isObject(payload)) throw new ApplicationHostError('invalid_request')
      // Capture JSON now so caller mutation during preflight cannot change dispatch.
      const copy = copyPayload(payload)
      const key = options?.idempotencyKey
      const operation = (await getInfo()).operations.find(item => item.operation_id === operationId)
      if (!operation) throw new ApplicationHostError('access_denied')
      if (operation.idempotency === 'required'
          ? typeof key !== 'string' || key.length < 8 || key.length > 160
          : key !== undefined) throw new ApplicationHostError('invalid_request')
      const segment = binding.audience === 'administrator' ? '' : `/${binding.audience}`
      const value = await request(`${segment}/operations/${encodeURIComponent(operationId)}`, {
        payload: copy, ...(key === undefined ? {} : { idempotency_key: key }),
        ui_context: { host_version: 1, entrypoint_id: binding.entrypoint, artifact_sha256: binding.hash,
          ...(binding.build === undefined ? {} : { built_ui_sha256: binding.build }) },
      })
      if (!isObject(value)) throw new ApplicationHostError('unconfirmed')
      return value as ApplicationPayload
    },
  })
  return { host, credentials, setup, dispose() {
    disposed = true
    for (const unsubscribe of presentationSubscriptions) unsubscribe()
    sessionHost.dispose()
    for (const controller of pending) controller.abort()
    pending.clear()
  } }
}

export function withApplicationHost(pkg: CompiledUiPackage, entrypoint: CompiledUiEntrypoint, component: Component) {
  return defineComponent({
    name: 'ApplicationUiHost', inheritAttrs: false,
    setup(_props, { attrs, slots }) {
      const { host, credentials, setup, dispose } = createApplicationHost(pkg, entrypoint)
      provide(applicationHostKey, host)
      onBeforeUnmount(dispose)
      // Standard root prop and public host share the same Core source. Updating
      // the locale patches this instance; form drafts and errors are preserved.
      return () => {
        const app = h(component, { ...attrs, locale: host.presentation.getInfo().locale }, slots)
        if (entrypoint.application_audience !== 'administrator') return app
        // Keep the extension mounted, but never render a credential input in it.
        return [setup.publisher ? h('div', { class: 'ui-v2' }, h('a', {
          class: 'ui-button', href: '/extensions/publisher-setup?' + new URLSearchParams({
            module: pkg.module_id, entry: entrypoint.entrypoint_id, source: pkg.source_sha256, build: pkg.built_ui_sha256 ?? '',
          }),
        }, i18n.t('managedServices.publisher.title'))) : null,
        setup.domains ? h('div', { class: 'ui-v2' }, h('a', {
          class: 'ui-button ui-button--primary', href: '/extensions/domain-setup',
        }, i18n.t('managedServices.domain.title'))) : null,
        credentials.size ? h('aside', { class: 'ui-v2 ui-stack' },
          Array.from(credentials, ([service, state]) => h('p', { key: service }, [
            h('strong', service + ' · '),
            state === 'ready'
              ? h('a', { class: 'ui-button ui-button--primary', href: credentialLink(pkg, entrypoint, service) },
                i18n.t('managedServices.setupToken'))
              : i18n.t(state === 'pending' ? 'managedServices.pendingToken' : 'managedServices.disabledToken'),
          ]))) : null, app]
      }
    },
  })
}
