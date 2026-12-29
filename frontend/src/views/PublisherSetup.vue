<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { useI18n } from '@/utils/i18n'
import { getBackendUrl } from '@/utils/runtime-config'
import { getToken } from '@/utils/auth'

const { t } = useI18n()
const msg = (key: string) => t('managedServices.publisher.' + key)
const params = new URLSearchParams(location.search)
const app = params.get('module') ?? ''
const entry = params.get('entry') ?? ''
const hostname = ref('')
const lines = ref('')
const busy = ref(false)
const status = ref('initial')
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())
type Endpoint = { kind: 'local'; port: number } | { kind: 'lan'; ip: string; port: number }
type Draft = { hostname: string; endpoints: Endpoint[]; request_id: string }
const review = ref<{ draft: Draft; plan: string; expires: number }>()
function draft(): Draft {
  const endpoints: Endpoint[] = lines.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean).map(s => {
    const m = /^(?:(\d{1,3}(?:\.\d{1,3}){3}):)?([1-9]\d{0,4})$/.exec(s)
    if (!m) throw Error()
    const port = Number(m[2])
    return m[1] ? { kind: 'lan', ip: m[1], port } : { kind: 'local', port }
  })
  const request_id = Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2, '0')).join('')
  return { hostname: hostname.value.trim().toLowerCase(), endpoints, request_id }
}

async function submit(approve: boolean) {
  if (busy.value || controller.signal.aborted) return
  busy.value = true
  try {
    const current = review.value
    if (approve && (!current || current.expires * 1000 <= Date.now())) throw Error()
    const data = current?.draft ?? draft()
    const token = getToken()
    const base = await getBackendUrl()
    if (!token || window.top !== window.self || !/^[a-z0-9][a-z0-9.-]{1,159}$/.test(app)
        || !/^[a-zA-Z0-9_-]+$/.test(entry) || token !== getToken()) throw Error()
    const url = base + '/api/v1/application-extensions/' + app + '/ui-host/' + entry
      + '/host/publisher-setup/' + (approve ? 'approve' : 'preview')
    const response = await fetch(url, {
      method: 'POST', credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer',
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(35000)]),
      headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...data, service: 'device-routes', artifact_sha256: params.get('source'),
        built_ui_sha256: params.get('build'), ...(approve ? { confirmed: true, plan_id: current?.plan } : {}) }),
    })
    if (!response.ok) throw Error()
    const result = await response.json()
    if (getToken() !== token || result.request_id !== data.request_id) throw Error()
    if (approve) {
      if (result.status !== 'ready') throw Error()
      review.value = undefined
      status.value = 'ready'
    } else {
      if (!/^[0-9a-f]{64}$/.test(result.plan_id) || !Number.isSafeInteger(result.expires_at)) throw Error()
      review.value = { draft: data, plan: result.plan_id, expires: result.expires_at }
      status.value = 'review'
    }
  } catch {
    review.value = undefined
    status.value = approve ? 'unconfirmed' : 'failed'
  } finally { busy.value = false }
}
</script>

<template>
  <main class="ui-v2 ui-stack publisher">
    <h1>{{ msg('title') }}</h1>
    <strong>{{ app }} → device-routes</strong>
    <p>{{ msg('scope') }}</p>
    <p role="status">{{ msg(status) }}</p>
    <section v-if="review" class="ui-stack">
      <strong>{{ review.draft.hostname }}</strong>
      <ul><li v-for="e in review.draft.endpoints" :key="JSON.stringify(e)">{{ e.kind === 'lan' ? e.ip : '127.0.0.1' }}:{{ e.port }}</li></ul>
      <button class="ui-button ui-button--primary" :disabled="busy" @click="submit(true)">{{ msg('approve') }}</button>
      <button class="ui-button" :disabled="busy" @click="review = undefined; status = 'initial'">{{ msg('edit') }}</button>
    </section>
    <form v-else-if="status !== 'ready'" class="ui-stack" @submit.prevent="submit(false)">
      <label>{{ msg('hostname') }}<input v-model="hostname" class="ui-input" maxlength="253" placeholder="app.example.org" required /></label>
      <label>{{ msg('targets') }}<textarea v-model="lines" class="ui-input" rows="4" maxlength="512" :placeholder="'9100\n192.168.10.12:9101'" /></label>
      <button class="ui-button ui-button--primary" :disabled="busy">{{ msg('preview') }}</button>
    </form>
    <a class="ui-button" href="/extensions">{{ msg('back') }}</a>
  </main>
</template>

<style scoped>
.publisher { max-width: 42rem; margin: 4vh auto; padding: 1.5rem; overflow-wrap: anywhere; }
label { display: grid; gap: .45rem; }
</style>
