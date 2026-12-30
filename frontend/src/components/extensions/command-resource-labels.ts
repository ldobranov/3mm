import { useI18n } from '@/utils/i18n'
import english from '@/locales/en.json'

export function useCommandResourceLabels() {
  const { t } = useI18n()
  return (key: keyof typeof english.commandResources) => t(`commandResources.${key}`, english.commandResources[key])
}
