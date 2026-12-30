import { useI18n } from '@/utils/i18n'
import english from '@/locales/en.json'

export function useConnectorSettingsLabels() {
  const { t } = useI18n()
  return (key: keyof typeof english.connectorSettings) => t(`connectorSettings.${key}`, english.connectorSettings[key])
}
