import type { ApplicationPackageProposal } from '../extension-ui/application-v1'

const patterns = {
  source: /^[a-z][a-z0-9_-]{0,47}$/, offer_id: /^[A-Za-z0-9_-]{1,96}$/,
  module_id: /^[a-z0-9]+(?:[.-][a-z0-9]+)+$/, sha256: /^[0-9a-f]{64}$/,
  version: /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/,
}

export function readProposal(input: Record<string, unknown>, fromQuery = false): ApplicationPackageProposal | null {
  if (!input || Object.keys(input).length !== 6 || !Object.prototype.hasOwnProperty.call(input, 'size_bytes')) return null
  for (const [key, pattern] of Object.entries(patterns)) {
    const v = input[key]
    if (!Object.prototype.hasOwnProperty.call(input, key) || typeof v !== 'string' || v.length > 128 || v.trim() !== v || !pattern.test(v)) return null
  }
  if ((input.version as string).length > 80) return null
  const value = input.size_bytes
  const size = fromQuery && typeof value === 'string' && /^[1-9]\d{0,7}$/.test(value) ? Number(value) : value
  if (typeof size !== 'number' || !Number.isSafeInteger(size) || size < 1 || size > 10*1024*1024) return null
  const {source, offer_id, module_id, version, sha256} = input as unknown as ApplicationPackageProposal
  return Object.freeze({source, offer_id, module_id, version, sha256, size_bytes: size})
}

export function reviewHref(p: ApplicationPackageProposal) {
  return '/extensions/package-review?' + new URLSearchParams({...p, size_bytes:String(p.size_bytes)})
}
