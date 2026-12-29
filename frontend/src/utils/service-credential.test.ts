// @vitest-environment node
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { webcrypto } from 'node:crypto'
import { credentialLink, credentialOrigin, prepareCredential } from './service-credential'
import { getToken } from './auth'

vi.mock('./runtime-config', () => ({ getBackendUrl: async () => 'http://127.0.0.1:8887' }))
vi.mock('./auth', () => ({ getToken: vi.fn(() => 'session') }))
const pkg = { module_id: 'org.example.sample', name: 'Sample', version: '1.0', source_sha256: 'a'.repeat(64),
  built_ui_sha256: 'b'.repeat(64), styles: [], entrypoints: [] }
const entry = { entrypoint_id: 'main', kind: 'route' as const, label: { en: 'Sample' }, source: 'ui.vue',
  asset_url: '/ui', application_audience: 'administrator' as const }
const page = new URL('http://127.0.0.1:8080')
const signal = new AbortController().signal
beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  vi.stubGlobal('window', { isSecureContext: true, self: globalThis, top: globalThis })
  vi.stubGlobal('location', page)
  vi.mocked(getToken).mockReturnValue('session')
})
afterEach(() => vi.unstubAllGlobals())

it('only allows HTTPS on the same origin or the two loopback ports', () => {
  expect(credentialOrigin(page, 'http://127.0.0.1:8887')).toBe('http://127.0.0.1:8887')
  expect(credentialOrigin(page, 'http://127.0.0.1:8888')).toBeNull()
  expect(credentialOrigin(new URL('http://host.local'), '')).toBeNull()
  expect(credentialOrigin(new URL('https://admin.test'), '')).toBe('https://admin.test')
  expect(credentialOrigin(new URL('https://admin.test'), 'https://other.test')).toBeNull()
  expect(credentialLink(pkg, entry, 'sample')).toContain('service=sample')
})

it('encrypts once for the exact challenge and never retries a lost reply', async () => {
  const keys = await webcrypto.subtle.generateKey({ name: 'RSA-OAEP', modulusLength: 3072,
    publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['encrypt', 'decrypt'])
  const public_key = Buffer.from(await webcrypto.subtle.exportKey('spki', keys.publicKey)).toString('hex')
  const challenge = 'c'.repeat(64)
  const send = vi.fn(async (url: string, init: RequestInit) => {
    const { request_id } = JSON.parse(String(init.body))
    if (url.endsWith('/stage')) throw Error('reply lost')
    return Response.json({ request_id, public_key, challenge, version: '2.0', expires_at: 2000000000 })
  })
  vi.stubGlobal('fetch', send)
  const form = await prepareCredential(pkg, entry, 'sample', signal)
  const bytes = new TextEncoder().encode('test-only-token')
  await expect(form.stage(bytes)).rejects.toThrow()
  expect(bytes.every(n => n === 0)).toBe(true)
  await expect(form.stage(new TextEncoder().encode('test-again'))).rejects.toThrow()
  expect(send).toHaveBeenCalledTimes(2)
  expect(JSON.stringify(send.mock.calls)).not.toContain('test-only-token')
  const [url, init] = send.mock.calls[1]
  expect(url).toBe('http://127.0.0.1:8887/api/v1/application-extensions/org.example.sample/ui-host/main/host/credential/stage')
  expect(init).toMatchObject({ redirect: 'error', cache: 'no-store', credentials: 'omit' })
  const { wrapped } = JSON.parse(String(init.body))
  const raw = await webcrypto.subtle.decrypt({ name: 'RSA-OAEP', label: Buffer.from(challenge) },
    keys.privateKey, Buffer.from(wrapped, 'hex'))
  expect(Buffer.from(raw).toString()).toBe('test-only-token')
  const other = await prepareCredential(pkg, entry, 'sample', signal)
  vi.mocked(getToken).mockReturnValue('different')
  await expect(other.stage(new TextEncoder().encode('fake-token'))).rejects.toThrow()
  expect(send).toHaveBeenCalledTimes(3)
})
