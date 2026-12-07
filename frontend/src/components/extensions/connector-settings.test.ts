import { afterEach, expect, it, vi } from 'vitest'
import axios from 'axios'
import { getToken } from '@/utils/auth'
import { createConnectorSettingsClient, readConnectorSettings } from './connector-settings'
import { connectorSettings, settingsSha } from './connector-settings.fixtures'
vi.mock('@/utils/runtime-config', () => ({ getBackendUrl: async () => 'https://core.example' }))
vi.mock('@/utils/auth', () => ({ getToken: vi.fn(() => 'core-login') }))
afterEach(() => { vi.restoreAllMocks(); vi.mocked(getToken).mockReturnValue('core-login') })

it('projects only redacted credential metadata, rejecting foreign artifacts', () => {
  const value = { ...connectorSettings(), password: 'must-not-return', ciphertext: 'must-not-return' }
  expect(JSON.stringify(readConnectorSettings(value, settingsSha))).not.toContain('must-not-return')
  expect(() => readConnectorSettings(value, 'c'.repeat(64))).toThrow('unavailable')
})
it('accepts the mail profile without leaking account fields or mixing it with HTTP', () => {
  const base = connectorSettings()
  const mail = { ...base.connectors[0], authentication: 'smtp', path_prefix: '/send',
    allowed_schemes: ['smtp+starttls', 'smtps'], recipient: 'hidden@example.test' }
  const parse = (overrides = {}) => readConnectorSettings({ ...base, connectors: [{ ...mail, ...overrides }] }, settingsSha)
  expect(parse().connectors[0]?.authentication).toBe('smtp')
  expect(JSON.stringify(parse())).not.toContain('hidden@example.test')
  expect(() => parse({ allowed_schemes: ['http', 'smtps'] })).toThrow('unavailable')
  expect(() => parse({ authentication: 'basic' })).toThrow('unavailable')
  expect(() => parse({ path_prefix: '/' })).toThrow('unavailable')
})
it('prepares only the pinned package and rejects a success reply for different bytes without replay', async () => {
  const send = vi.spyOn(axios, 'request').mockResolvedValue({data:{sha256:'b'.repeat(64)}})
  await expect(createConnectorSettingsClient(settingsSha).prepareUi()).rejects.toThrow()
  expect(send).toHaveBeenCalledOnce()
  expect(send.mock.calls[0][0]).toMatchObject({ method:'POST', data:{},
    url:'https://core.example/api/v1/application-extensions/packages/'+settingsSha+'/prepare-ui' })
})
it('performs exactly one mutation with no refresh/replay and exposes only redacted errors', async () => {
  const send = vi.spyOn(axios, 'request').mockRejectedValue({ isAxiosError: true,
    config: { data: { credential: { password: 'private-password' } } }, response: { status: 500, data: 'private-password' } })
  await expect(createConnectorSettingsClient(settingsSha).save('business_api', {
    request_id: 'c'.repeat(32), expected_snapshot: 'b'.repeat(64), action: 'save',
  })).rejects.toMatchObject({ code: 'unconfirmed', message: 'unconfirmed' })
  expect(send).toHaveBeenCalledOnce()
  expect(send.mock.calls[0][0]).toMatchObject({ method: 'POST', headers: { Authorization: 'Bearer core-login' }, withCredentials: false })
})
it('treats a malformed success reply as unconfirmed rather than a rejected save', async () => {
  vi.spyOn(axios, 'request').mockResolvedValue({ data: { request_id: 'c'.repeat(32), status: 'unexpected' } })
  await expect(createConnectorSettingsClient(settingsSha).save('business_api', {
    request_id: 'c'.repeat(32), expected_snapshot: 'b'.repeat(64), action: 'save',
  })).rejects.toMatchObject({ code: 'unconfirmed', rejected: false })
})
it('distinguishes a missing login before dispatch from an unconfirmed mutation', async () => {
  vi.mocked(getToken).mockReturnValue('')
  const send = vi.spyOn(axios, 'request')
  await expect(createConnectorSettingsClient(settingsSha).save('business_api', {
    request_id: 'c'.repeat(32), expected_snapshot: 'b'.repeat(64), action: 'save',
  })).rejects.toMatchObject({ code: 'access_denied', rejected: true })
  expect(send).not.toHaveBeenCalled()
})
