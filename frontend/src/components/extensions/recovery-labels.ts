import { useI18n } from '@/utils/i18n'
import english from '@/locales/en.json'

export const interruptedLifecycleStatuses = new Set(['activating', 'disabling', 'uninstalling', 'recovering', 'recovery_required'])

export function useRecoveryLabels() {
  const { t } = useI18n()
  return (key: keyof typeof english.applicationRecovery) => t(`applicationRecovery.${key}`, english.applicationRecovery[key])
}
