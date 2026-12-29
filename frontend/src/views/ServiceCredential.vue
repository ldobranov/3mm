<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { getCompiledUiCatalog } from '@/utils/compiled-ui'
import { getBackendUrl } from '@/utils/runtime-config'
import { credentialOrigin, prepareCredential } from '@/utils/service-credential'
import { useI18n } from '@/utils/i18n'

const route = useRoute(), { t } = useI18n()
const state = ref('checking'), back = ref('/extensions'), input = ref<HTMLInputElement>()
const service = ref(''), version = ref(''), application = ref('')
let offer: Awaited<ReturnType<typeof prepareCredential>> | undefined
const clear = () => { if (input.value) input.value.value = '' }
function leave() {
  clear()
  offer = undefined
  state.value = 'unavailable'
}
window.addEventListener('pagehide', leave)
onBeforeUnmount(() => window.removeEventListener('pagehide', leave))

watch(() => route.fullPath, async (_, __, cleanup) => {
  const controller = new AbortController()
  cleanup(() => { controller.abort(); leave() })
  const q = route.query
  state.value = 'checking'
  back.value = '/extensions'
  service.value = version.value = application.value = ''
  try {
    const pkg = (await getCompiledUiCatalog()).find(p => p.module_id === q.module
      && p.source_sha256 === q.source && p.built_ui_sha256 === q.build)
    const entry = pkg?.entrypoints.find(e => e.entrypoint_id === q.entry && e.kind === 'route'
      && e.application_audience === 'administrator')
    if (controller.signal.aborted) return
    if (!pkg || !entry?.route || typeof q.service !== 'string' || !/^[a-z][a-z0-9-]{0,47}$/.test(q.service)) throw Error()
    const target = new URL(entry.route, location.origin)
    if (target.origin !== location.origin || !target.pathname.startsWith('/') || target.pathname.startsWith('//')) throw Error()
    back.value = target.pathname
    application.value = pkg.name
    service.value = q.service
    const base = await getBackendUrl()
    if (controller.signal.aborted) return
    if (!window.isSecureContext || !credentialOrigin(new URL(location.href), base)) {
      state.value = 'insecure'
      return
    }
    const prepared = await prepareCredential(pkg, entry, service.value, controller.signal)
    if (controller.signal.aborted) return
    version.value = prepared.version
    offer = prepared
    state.value = 'ready'
  } catch { if (!controller.signal.aborted) state.value = 'unavailable' }
}, { immediate: true, flush: 'sync' })

async function save() {
  if (!input.value || state.value !== 'ready' || !offer) return
  const current = offer
  const bytes = new TextEncoder().encode(input.value.value)
  clear()
  state.value = 'saving'
  try {
    await current.stage(bytes)
    if (current === offer) state.value = 'staged'
  } catch {
    if (current === offer) state.value = 'unconfirmed'
  } finally { bytes.fill(0) }
}
</script>

<template>
  <main class="view ui-v2 ui-stack credential">
    <h1>{{ t('managedServices.setupToken') }}</h1>
    <p v-if="service"><strong>{{ application }}</strong> · <code>{{ service }}</code> {{ version }}</p>
    <form v-if="state === 'ready'" class="ui-stack" autocomplete="off" @submit.prevent="save">
      <p>{{ t('managedServices.tokenHelp') }}</p>
      <label for="service-token">{{ t('managedServices.tokenLabel') }}</label>
      <input id="service-token" ref="input" type="password" class="ui-input" autocomplete="off"
        spellcheck="false" autocapitalize="off" required pattern="[!-~]{1,318}" :title="t('managedServices.tokenFormat')" />
      <button type="submit" class="ui-button ui-button--primary">{{ t('managedServices.stageToken') }}</button>
    </form>
    <p v-else role="status">{{ t('managedServices.credential.' + state) }}</p>
    <a class="ui-button" :href="back">{{ t('managedServices.returnToApp') }}</a>
  </main>
</template>

<style scoped>
.credential { max-width: 35rem; margin: 8vh auto; padding: 1.5rem; overflow-wrap: anywhere; }
.credential input { width: 100%; min-width: 0; box-sizing: border-box; }
</style>
