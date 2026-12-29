import type { CompiledUiEntrypoint, CompiledUiPackage } from './compiled-ui'
import { getToken } from './auth'
import { getBackendUrl } from './runtime-config'

export function credentialLink(pkg: CompiledUiPackage, entry: CompiledUiEntrypoint, service: string) {
  return '/extensions/service-credential?' + new URLSearchParams({
    module: pkg.module_id, entry: entry.entrypoint_id, service,
    source: pkg.source_sha256, build: pkg.built_ui_sha256 ?? '',
  })
}

export function credentialOrigin(page: URL, backend: string) {
  // Reverse proxy over HTTPS, or the two loopback ports forwarded over SSH.
  const local = page.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(page.hostname)
  if (page.protocol !== 'https:' && !local) return null
  if (!backend || backend === page.origin) return page.origin
  return local && backend === 'http://' + page.hostname + ':8887' ? backend : null
}

const hex = (bytes: Uint8Array) => Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')

export async function prepareCredential(pkg: CompiledUiPackage, entry: CompiledUiEntrypoint,
  service: string, signal: AbortSignal) {
  const base = credentialOrigin(new URL(location.href), await getBackendUrl())
  const session = getToken()
  if (!base || !session || !window.isSecureContext || !crypto.subtle || window.self !== window.top
      || entry.application_audience !== 'administrator' || !/^[a-z][a-z0-9-]{0,47}$/.test(service)
      || !pkg.built_ui_sha256) throw Error()
  const path = base + '/api/v1/application-extensions/' + encodeURIComponent(pkg.module_id)
    + '/ui-host/' + encodeURIComponent(entry.entrypoint_id) + '/host/credential/'
  const request_id = hex(crypto.getRandomValues(new Uint8Array(16)))
  const binding = { request_id, service, artifact_sha256: pkg.source_sha256, built_ui_sha256: pkg.built_ui_sha256 }
  async function send(step: 'prepare' | 'stage', fields = {}) {
    if (signal.aborted || getToken() !== session || credentialOrigin(new URL(location.href), await getBackendUrl()) !== base) throw Error()
    const result = await fetch(path + step, {
      method: 'POST', credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer',
      signal: AbortSignal.any([signal, AbortSignal.timeout(35000)]),
      headers: { Authorization: 'Bearer ' + session, 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...binding, ...fields }),
    })
    if (!result.ok) throw Error()
    const data = await result.json()
    if (signal.aborted || getToken() !== session || data?.request_id !== request_id) throw Error()
    return data
  }
  const { challenge, public_key, expires_at, version } = await send('prepare')
  if (typeof challenge !== 'string' || !/^[a-f0-9]{64}$/.test(challenge) || !Number.isSafeInteger(expires_at)
      || typeof public_key !== 'string' || !/^[a-f0-9]{844}$/.test(public_key)
      || typeof version !== 'string' || !/^[0-9][a-zA-Z0-9.+:~-]{0,63}$/.test(version)) throw Error()
  const spki = Uint8Array.from(public_key.match(/../g)!, pair => parseInt(pair, 16))
  const key = await crypto.subtle.importKey('spki', spki, { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt'])
  let used = false
  return { version, async stage(bytes: Uint8Array<ArrayBuffer>) {
    try {
      if (used || signal.aborted || !bytes.length || bytes.length > 318 || bytes.some(c => c < 33 || c > 126)) throw Error()
      used = true
      const cipher = await crypto.subtle.encrypt({ name: 'RSA-OAEP', label: new TextEncoder().encode(challenge) }, key, bytes)
      bytes.fill(0)
      const result = await send('stage', { challenge, expires_at, wrapped: hex(new Uint8Array(cipher)), confirmed: true })
      if (result.status !== 'staged') throw Error()
    } finally { bytes.fill(0) }
  } }
}
