import { useI18n } from './i18n'
import english from '@/locales/en.json'

export function useKioskLabels() {
  const { t } = useI18n()
  return (key: keyof typeof english.kiosk) => t(`kiosk.${key}`, english.kiosk[key])
}
