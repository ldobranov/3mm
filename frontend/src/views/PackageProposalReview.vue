<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import PackageInspection from '@/components/extensions/PackageInspection.vue'
import type { ApplicationPackageProposal } from '@/extension-ui/application-v1'
import { readProposal } from '@/utils/package-proposal'
import http from '@/utils/dynamic-http'
import { useI18n } from '@/utils/i18n'

const route = useRoute(), { t } = useI18n()
const selected = ref<ApplicationPackageProposal | null>(null), state = ref('loading')
watch(() => route.fullPath, async (_, __, cleanup) => {
  const abort = new AbortController(); cleanup(() => abort.abort())
  selected.value = null; state.value = 'loading'
  const p = readProposal(route.query, true)
  if (!p) { state.value = 'invalid'; return }
  try {
    const {data} = await http.get('/api/v1/modules/proposal-sources/' + p.source, {signal:abort.signal})
    if (abort.signal.aborted) return
    if (data?.proposal_version !== 1 || data.source !== p.source) throw Error()
    selected.value = p; state.value = 'ready'
  } catch { if (!abort.signal.aborted) state.value = 'invalid' }
}, {immediate:true, flush:'sync'})
</script>
<template>
  <main class="view ui-v2 ui-stack">
    <h1>{{ t('packageProposal.title', 'Review a proposed package') }}</h1>
    <RouterLink to="/extensions">{{ t('extensions.title','Extensions') }}</RouterLink>
    <p v-if="state === 'loading'" role="status">{{ t('packageProposal.loading','Checking the source…') }}</p>
    <p v-else-if="!selected" role="alert">{{ t('packageProposal.invalid','Invalid proposal or unavailable source. Nothing was installed.') }}</p>
    <template v-else>
      <p>{{ t('packageProposal.source','Configured source') }}: <strong>{{ selected.source }}</strong></p>
      <p>{{ selected.module_id }} · {{ selected.version }} · {{ selected.size_bytes }} B · SHA-256: <code>{{ selected.sha256 }}</code></p>
      <PackageInspection :file="null" :selection="selected" />
    </template>
  </main>
</template>
<style scoped>code { overflow-wrap: anywhere; }</style>
