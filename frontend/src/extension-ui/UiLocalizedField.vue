<script setup lang="ts">
import { computed } from 'vue'
import UiField from './UiField.vue'
import type { LocalizedText } from './localized-text'

const props = withDefaults(defineProps<{
  id: string; label: string; modelValue: LocalizedText; languages: readonly string[]
  maxlength?: number; disabled?: boolean; readonly?: boolean; required?: boolean
}>(), { maxlength: 160, required: true })
const emit = defineEmits<{ 'update:modelValue': [value: LocalizedText] }>()
const languages = computed(() => [...new Set(['en', ...props.languages.filter(
  code => /^[a-z]{2,3}(?:-[A-Z]{2})?$/.test(code))])])

function update(code: string, input: string | boolean) {
  if (props.disabled || props.readonly || typeof input !== 'string') return
  const { en, translations } = props.modelValue
  if (code === 'en') emit('update:modelValue', { en: input, translations })
  else {
    // A disabled language is hidden, never deleted from the draft.
    const next = { ...translations }
    if (input) next[code] = input
    else delete next[code]
    emit('update:modelValue', { en, translations: next })
  }
}
</script>
<template>
  <div class="ui-localized-field" role="group" :aria-label="label">
    <UiField v-for="code in languages" :key="code" :id="id + '-' + code"
      :label="label + ' (' + code.toUpperCase() + ')'" :maxlength="maxlength"
      :required="required && code === 'en'" :disabled="disabled" :readonly="readonly"
      :model-value="code === 'en' ? modelValue.en : modelValue.translations?.[code] ?? ''"
      @update:model-value="update(code, $event)" />
  </div>
</template>
<style scoped>
.ui-localized-field { display: grid; gap: .75rem; min-width: 0; grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr)); }
</style>
