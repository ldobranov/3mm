import { beforeEach, describe, expect, it, vi } from 'vitest'
import { approveAndStart } from './reviewed-start'
import { consentPreview, consentResult } from './application-consent.fixtures'

const io = vi.hoisted(() => ({ post: vi.fn(), get: vi.fn(), token: vi.fn() }))
vi.mock('axios', () => ({ default: { post: io.post, get: io.get } }))
vi.mock('@/utils/auth', () => ({ getToken: io.token }))
vi.mock('@/utils/runtime-config', () => ({ getBackendUrl: async () => 'http://test.invalid' }))
const p = { ...consentPreview({ installation_id: 1, artifact_sha256: 'a'.repeat(64), scopes: ['connector:test'],
  installation_enabled: false, installation_status: 'disabled' }, { connectors: [], commands: [] }), consent_version: 1 as const }
const choice = { request_id: '1'.repeat(32), scopes: [], user_permissions: [] }
const saved = vi.fn()
beforeEach(() => { vi.resetAllMocks(); io.token.mockReturnValue('session') })

describe('reviewed connector startup', () => {
  it.each([[2,true,true],[2,false,false],[3,true,false]] as const)('confirms only the same effective grant (%s, %s)', async (revision, effective, expected) => {
    io.post.mockResolvedValueOnce({ data: consentResult(p) }).mockResolvedValueOnce({ data: {
      module_id: p.module_id, active_version: '1.0.0', status: 'active', enabled: true } })
    io.get.mockResolvedValue({ data: { installation_id: 1, artifact_sha256: p.artifact_sha256, installation_status: 'active',
      installation_enabled: true, grant_revision: revision, grant_effective: effective } })
    expect(await approveAndStart(p, choice, () => true, saved)).toBe(expected)
    expect(io.post.mock.calls[0]![1]).toMatchObject({ scopes: [], user_permissions: [] })
    expect(io.post.mock.calls[1]![1]).toEqual({ consent_revision: consentResult(p).grant_record_revision })
    expect(saved).toHaveBeenCalledOnce()
  })
  it.each(['denied','lost','wrong preview','replayed','session changed'])('does not activate on %s', async fault => {
    const result = consentResult(p)
    if (fault === 'session changed') io.token.mockReturnValueOnce('session').mockReturnValueOnce('session').mockReturnValue('another')
    if (fault === 'denied' || fault === 'lost') io.post.mockRejectedValueOnce(new Error(fault))
    else io.post.mockResolvedValueOnce({ data: fault === 'wrong preview' ? { ...result, preview_id: '0'.repeat(32) }
      : fault === 'replayed' ? { ...result, historical: true } : result })
    await expect(approveAndStart(p,choice,() => true,saved)).rejects.toThrow()
    expect(io.post).toHaveBeenCalledTimes(1)
  })
})
