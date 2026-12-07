import axios from 'axios'
import { getToken } from '@/utils/auth'
import { getBackendUrl } from '@/utils/runtime-config'
import { readConsentResult, type ApplicationConsentPreview } from './application-consent'

// Operator-confirmed sequence: one approval, then at most one activation. No
// retry interceptors, persisted approval, credentials in URLs or toggle replay.
export async function approveAndStart(preview: ApplicationConsentPreview, choice: {
  request_id: string; scopes: string[]; user_permissions: string[]; enable_public_form?: boolean
}, stillOpen: () => boolean, onApproved: () => void) {
  const base = await getBackendUrl(), token = getToken()
  const options = { headers: { Authorization: 'Bearer ' + token }, timeout: 30000 }
  const current = async () => {
    if (!stillOpen() || !token || await getBackendUrl() !== base || getToken() !== token) throw new Error('Context changed')
  }
  await current()
  const root = base + '/api/v1/application-extensions/'
  const approval = await axios.post(root + encodeURIComponent(preview.module_id) + '/authority/consent/allow', {
    ...choice, preview_id: preview.preview_id, expected_revision: preview.revision,
    fingerprint: preview.fingerprint, accept_native_code: true,
  }, options)
  const receipt = readConsentResult(approval.data, preview)
  onApproved()
  await current()
  const started = await axios.post(root + 'packages/' + preview.artifact_sha256 + '/activate',
    { consent_revision: receipt.grant_record_revision }, { ...options, timeout: 150000 })
  if (started.data?.module_id !== preview.module_id || started.data.status !== 'active' ||
      started.data.enabled !== true || !started.data.active_version) throw new Error('Start not confirmed')
  await current()
  const { data } = await axios.get(root + encodeURIComponent(preview.module_id) + '/authority', options)
  await current()
  return data?.installation_id === preview.installation_id && data.artifact_sha256 === preview.artifact_sha256 &&
    data.grant_revision === receipt.grant_revision && data.installation_status === 'active' &&
    data.installation_enabled === true && data.grant_effective === true
}
