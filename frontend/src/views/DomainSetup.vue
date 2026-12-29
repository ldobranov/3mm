<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from '@/utils/i18n'
import { credentialOrigin } from '@/utils/service-credential'
import { getBackendUrl } from '@/utils/runtime-config'
import { getToken } from '@/utils/auth'

const { t } = useI18n()
const msg = (key: string) => t('managedServices.domain.' + key)
const secret = ref<HTMLInputElement>()
const zone = ref(''), hostname = ref(''), busy = ref(false)
const info = ref<{ status: string; plan?: string; hostname?: string; zone?: string; domains?: string[];
  new_connector?: boolean; deadline?: number }>({ status: 'loading' })
const controller = new AbortController()
let timer: number | undefined
const clear = () => { if (secret.value) secret.value.value = '' }
function leave() {
  clear()
  controller.abort()
  window.clearTimeout(timer)
}
async function run(step: 'status' | 'preview' | 'apply' | 'confirm') {
  if (busy.value || controller.signal.aborted) return
  busy.value = true
  window.clearTimeout(timer)
  try {
    const base = credentialOrigin(new URL(location.href), await getBackendUrl())
    const session = getToken()
    if (!base || !session || !window.isSecureContext || window.self !== window.top) {
      info.value = { status: 'insecure' }
      return
    }
    const body = step === 'preview' ? { zone: zone.value, hostname: hostname.value, token: secret.value?.value }
      : step === 'status' ? {} : { approved: true, plan: info.value.plan }
    clear()
    const res = await fetch(base + '/api/v1/application-extensions/admin/domain-setup/' + step, {
      method: 'POST', credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer',
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(25000)]),
      headers: { Authorization: 'Bearer ' + session, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (!res.ok || session !== getToken()) throw Error()
    info.value = await res.json()
    if (['checking', 'ready', 'preview'].includes(info.value.status)) {
      timer = window.setTimeout(() => run('status'), 3500)
    }
  } catch { info.value = { status: 'unknown' } }
  finally { clear(); busy.value = false }
}
onMounted(() => { window.addEventListener('pagehide', leave); void run('status') })
onBeforeUnmount(() => { window.removeEventListener('pagehide', leave); leave() })
</script>

<template>
  <main class="view ui-v2 ui-stack domain">
    <h1>{{ msg('title') }}</h1>
    <p>{{ msg('intro') }}</p>
    <p v-if="info.domains?.length">{{ msg('available') }}: {{ info.domains.join(', ') }}</p>
    <p role="status">{{ msg(info.status) }}</p>
    <form v-if="['idle','applied','expired','restored','refused'].includes(info.status)" class="ui-stack"
          autocomplete="off" @submit.prevent="run('preview')">
      <label>{{ msg('zone') }}<input v-model.trim="zone" class="ui-input" placeholder="example.com" maxlength="253" required /></label>
      <label>{{ msg('address') }}<input v-model.trim="hostname" class="ui-input" placeholder="app.example.com" maxlength="253" required /></label>
      <label>{{ msg('token') }}<input ref="secret" type="password" class="ui-input" required minlength="20" maxlength="250"
        autocomplete="off" spellcheck="false" autocapitalize="off" /></label>
      <small>{{ msg('permissions') }}</small>
      <button class="ui-button ui-button--primary" :disabled="busy">{{ msg('check') }}</button>
    </form>
    <section v-if="info.plan" class="ui-stack">
      <strong>{{ info.zone }} → {{ info.hostname }}</strong>
      <p>{{ msg(info.new_connector ? 'newTunnel' : 'existingTunnel') }}</p>
      <p>{{ msg('deadline') }}: {{ new Date((info.deadline ?? 0) * 1000).toLocaleTimeString() }}</p>
      <button v-if="info.status === 'preview'" class="ui-button ui-button--primary" :disabled="busy" @click="run('apply')">{{ msg('apply') }}</button>
      <button v-if="info.status === 'ready'" class="ui-button ui-button--primary" :disabled="busy" @click="run('confirm')">{{ msg('keep') }}</button>
    </section>
    <button class="ui-button" :disabled="busy" @click="run('status')">{{ msg('refresh') }}</button>
    <a class="ui-button" href="/extensions">{{ t('menu.extensions') }}</a>
  </main>
</template>
<style scoped>
.domain { max-width: 42rem; margin: 4vh auto; padding: 1.5rem; overflow-wrap: anywhere; }
label { display: grid; gap: .45rem; }
</style>
