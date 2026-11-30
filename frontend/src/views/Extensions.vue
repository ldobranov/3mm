<template>
  <div class="view extensions-view ui-v2"
    :data-card="settingsStore.uiDesign.components.card"
    :data-button="settingsStore.uiDesign.components.button">
    <div class="view-header">
      <h1 class="view-title">{{ t('extensions.title', 'Extensions') }}</h1>

    </div>

    <ApplicationReviewRecovery v-if="isAdmin" ref="reviewRecovery" />
    <ApplicationKioskDialog v-if="kioskTarget" :module-id="kioskTarget.id.replace('application:', '')" :name="kioskTarget.name"
      :active="kioskTarget.is_enabled && kioskTarget.status === 'active'" @close="kioskTarget = null" />
    <!-- Upload Section -->
    <div v-if="isAdmin" class="ui-section upload-section">
      <div class="card-content">
        <div class="section-heading">
          <span class="section-heading-icon" aria-hidden="true">
            <i class="bi bi-file-earmark-arrow-up"></i>
          </span>
          <h2>{{ t('extensions.uploadExtension', 'Upload Extension') }}</h2>
        </div>
        <form @submit.prevent="uploadExtension" class="upload-form">
          <label for="extension-file" class="upload-picker">
            <span class="upload-picker-icon" aria-hidden="true"><i class="bi bi-file-earmark-zip"></i></span>
            <span class="upload-picker-copy">
              <strong>{{ selectedFile?.name || t('extensions.extensionFile', 'Extension File (.zip)') }}</strong>
              <small>.zip</small>
            </span>
            <input
              id="extension-file"
              class="upload-file-input"
              type="file"
              accept=".zip"
              @change="handleFileSelect"
              required
            />
          </label>
          <UiButton type="submit" :disabled="!selectedFile || uploading" variant="primary" class="upload-btn" :loading="uploading">
            <i class="bi bi-upload" aria-hidden="true"></i>
            {{ uploading ? t('extensions.uploading', 'Uploading...') : t('extensions.uploadExtensionButton', 'Upload Extension') }}
          </UiButton>
        </form>
        <PackageInspection :file="selectedFile" :disabled="uploading" />
        <div v-if="uploadError" class="error-message" role="alert">{{ uploadError }}</div>
        <div v-if="uploadSuccess" class="success-message" role="status">{{ uploadSuccess }}</div>
      </div>
    </div>

    <!-- Extensions List -->
    <section class="extensions-list">
      <div class="extensions-list-content">
        <div class="extensions-list-heading">
          <div class="section-heading">
            <span class="section-heading-icon" aria-hidden="true">
              <i class="bi bi-boxes"></i>
            </span>
            <h2>{{ t('extensions.installedExtensions', 'Extensions') }}</h2>
          </div>
          <span v-if="!loading" class="ui-badge extension-count">{{ extensions.length }}</span>
        </div>
        <div v-if="operationError" class="error-message" role="alert">{{ operationError }}</div>
        <p v-if="catalogUnavailable" class="ui-help" role="status">{{ recoveryLabel('catalog') }}</p>
        <p v-if="operationSuccess" class="success-message" role="status">{{ operationSuccess }}</p>
        <div v-if="loading" class="ui-section loading" role="status">{{ t('extensions.loadingExtensions', 'Loading extensions...') }}</div>
        <div v-else-if="extensions.length === 0" class="ui-section no-extensions" role="status">
          {{ t('extensions.noExtensionsInstalled', 'No extensions installed yet.') }}
        </div>
        <div v-else class="extensions-grid">
          <div
            v-for="ext in extensions"
            :key="ext.id"
            class="ui-section extension-card"
          >
            <div class="extension-header">
              <h3>{{ ext.name }}</h3>
              <span class="ui-badge extension-version">{{ t('extensions.version', 'v') }} {{ ext.version }}</span>
            </div>
            <div class="extension-meta">
              <span v-if="ext.source !== 'theme'" class="ui-badge extension-type">{{ ext.type }}</span>
              <span class="ui-badge runtime-badge">{{ extensionSourceLabel(ext) }}</span>
              <span v-if="ext.author" class="extension-author">{{ t('extensions.by', 'by') }} {{ ext.author }}</span>
            </div>
            <p v-if="ext.description" class="extension-description">{{ ext.description }}</p>
            <div class="extension-status">
              <span :class="['ui-badge status-badge', ext.status]">
                {{ extensionStatusLabel(ext) }}
              </span>
              <span v-if="ext.is_selected" class="selected-theme">{{ t('themePackages.selected', 'Selected') }}</span>
              <label
                class="toggle-switch"
                :aria-label="`${ext.name}: ${extensionStatusLabel(ext)}`"
              >
                <input
                  type="checkbox"
                  :checked="ext.is_enabled"
                  :aria-label="`${ext.name}: ${extensionStatusLabel(ext)}`"
                  :disabled="ext.source === 'compiled' || !ext.can_manage || (!['theme', 'language'].includes(ext.source) && !ext.is_installed) || (ext.source === 'theme' && ext.status === 'unavailable' && !ext.is_enabled) || requiresApplicationRecovery(ext) || operationBusy === ext.id"
                  @change="toggleExtension(ext, $event)"
                />
                <span class="slider"></span>
              </label>
            </div>
            <p v-if="ext.source === 'theme'" class="theme-note">
              {{ ext.status === 'unavailable'
                ? t('themePackages.unavailableHelp', 'Package missing or invalid. Built-in settings are used if it was selected.')
                : t('themePackages.manageHelp', 'Enable this version, then choose it in Settings → Theme Customization. Enabling does not change the selected theme.') }}
            </p>
            <p v-if="requiresApplicationRecovery(ext)" class="ui-help application-recovery-note">
              {{ recoveryLabel('notice') }}
            </p>
            <div v-if="ext.source !== 'compiled'" class="extension-actions">
               <div v-if="ext.source === 'application'" class="version-controls">
                 <label :for="`version-${ext.id}`">{{ t('extensions.version', 'Version') }}</label>
                 <select class="ui-control" :id="`version-${ext.id}`" v-model="selectedVersions[ext.id]">
                   <option v-for="version in ext.available_versions" :key="version" :value="version">
                     {{ version }}
                   </option>
                 </select>
                 <UiButton
                   type="button"
                   class="version-btn"
                   :disabled="!canActivateVersion(ext)"
                   @click="activateVersion(ext)"
                 >
                   {{ activatingVersion === ext.id
                     ? versionLabel('working')
                     : needsPackagePreparation(ext)
                       ? versionLabel('prepare')
                     : ext.source === 'application' && !ext.is_installed
                       ? connectorSettingsSha(ext) ? connectorLabel('withoutSetup') : t('extensions.installApplication', 'Install and activate')
                       : t('extensions.activateVersion', 'Activate version') }}
                 </UiButton>
               </div>
               <p v-if="needsPackagePreparation(ext)" class="ui-help package-preparation-help">
                 {{ ext.is_enabled ? versionLabel('stopFirst') : versionLabel('reviewFirst') }}
               </p>
               <div class="extension-action-footer">
                 <span v-if="ext.source === 'application' && ext.is_installed" class="managed-note">
                   <i class="bi bi-database-check" aria-hidden="true"></i>
                   {{ t('extensions.runtimeDataPreserved', 'Data is preserved when disabled') }}
                 </span>
                 <div class="extension-action-buttons">
                   <a v-if="ext.open_path" class="ui-button ui-button--primary application-open" :href="ext.open_path">
                     {{ connectorLabel('openApp') }}
                   </a>
                   <UiButton v-if="isAdmin && ext.source === 'application' && ext.is_installed"
                     :disabled="operationBusy !== null" @click="limitsTarget = ext">
                     {{ t('applicationLimits.title', 'Resource limits') }}
                   </UiButton>
                   <UiButton v-if="isAdmin && ext.can_manage && requiresApplicationRecovery(ext)"
                     class="application-recovery-btn" :disabled="operationBusy !== null" @click="recoveryTarget = ext">
                     {{ recoveryLabel('action') }}
                   </UiButton>
                   <UiButton v-if="isAdmin && ext.source === 'application' && ext.is_installed && hasKiosk(ext)"
                     :disabled="operationBusy !== null" @click="kioskTarget = ext">{{ kioskLabel('terminals') }}</UiButton>
                   <UiButton v-if="isAdmin && ext.source === 'application' && ext.can_manage && connectorSettingsSha(ext)"
                     class="application-settings-btn" :disabled="operationBusy !== null || (ext.is_installed && connectorSettingsSha(ext) !== ext.package_sha256)"
                     :variant="ext.is_enabled ? 'secondary' : 'primary'"
                     @click="connectorSettingsTarget = { name: ext.name, packageSha: connectorSettingsSha(ext)! }">
                     <span aria-hidden="true">⚙</span> {{ ext.is_enabled ? connectorLabel('title') : connectorLabel('setup') }}
                   </UiButton>
                   <UiButton v-if="isAdmin && ext.source === 'application' && ext.is_installed && ext.can_manage"
                     class="authority-manage-btn" :disabled="operationBusy !== null"
                     @click="authorityTarget = { moduleId: ext.id.replace('application:', ''), name: ext.name, inspectFirst: true }">
                     <i class="bi bi-shield-check" aria-hidden="true"></i>{{ authorityLabel('manage') }}
                   </UiButton>
                   <UiButton v-if="isAdmin && ext.source === 'application' && ext.is_installed && ext.can_manage && applicationPackageSha(ext, ext.version)"
                     class="command-resources-btn" :disabled="operationBusy !== null"
                     @click="commandResourceTarget = { moduleId: ext.id.replace('application:', ''), name: ext.name, packageSha: applicationPackageSha(ext, ext.version)! }">
                     {{ commandResourceLabel('title') }}
                   </UiButton>
                   <UiButton
                     v-if="((ext.source === 'application' || ext.source === 'theme' || ext.source === 'language') && ext.can_manage)"
                     type="button"
                     @click="deleteExtension(ext)"
                     variant="danger" class="delete-btn"
                     :disabled="operationBusy === ext.id"
                   >
                     {{ ext.source === 'theme'
                       ? t('themePackages.delete', 'Delete')
                       : isUninstallAction(ext)
                       ? t('extensions.uninstall', 'Uninstall')
                       : ext.source === 'application'
                         ? t('extensions.deletePackage', 'Delete package')
                       : t('extensions.delete', 'Delete') }}
                   </UiButton>
                   <UiButton
                     v-if="ext.source === 'application' && !ext.is_installed && ext.can_manage"
                     type="button"
                     variant="danger" class="delete-btn"
                     :disabled="operationBusy === ext.id"
                     @click="eraseApplicationData(ext)"
                   >
                     {{ t('extensions.eraseData', 'Erase data') }}
                   </UiButton>
                 </div>
               </div>
             </div>
          </div>
        </div>
      </div>
    </section>

    <AgentModulesInventory v-if="isAdmin" ref="agentInventory" />

    <section v-if="isAdmin && (orphanedApplicationData.length || retainedDataError)" class="ui-section retained-data-section" aria-labelledby="retained-data-title">
      <h2 id="retained-data-title">{{ t('extensions.preservedApplicationData', 'Preserved application data') }}</h2>
      <p class="ui-help">{{ t('extensions.preservedApplicationDataHelp', 'These applications and their packages have been removed. You can still permanently erase their preserved data.') }}</p>
      <p v-if="retainedDataError" class="error-message" role="alert">{{ retainedDataError }}</p>
      <div v-for="item in orphanedApplicationData" :key="item.module_id" class="retained-data-row">
        <div><strong>{{ item.name || item.module_id }}</strong><small>{{ item.module_id }}</small></div>
        <UiButton variant="danger" :disabled="operationBusy !== null" @click="eraseRetainedApplicationData(item)">
          {{ t('extensions.eraseData', 'Erase data') }}
        </UiButton>
      </div>
    </section>

    <ApplicationLimitsDialog v-if="isAdmin && limitsTarget" :key="limitsTarget.id"
      :module-id="limitsTarget.id.slice('application:'.length)" :name="limitsTarget.name"
      @close="limitsTarget = null" />
    <ApplicationAuthorityDialog v-if="isAdmin && authorityTarget" :key="authorityTarget.moduleId"
      :module-id="authorityTarget.moduleId" :name="authorityTarget.name" :inspect-first="authorityTarget.inspectFirst"
      :start-reviewed-sha="authorityTarget.startReviewedSha"
      @close="authorityTarget = null" @changed="loadExtensions" @review-recovery-required="reviewRecovery?.refresh()"
      @configure-connection="openMissingConnection" />
    <ApplicationRecoveryDialog v-if="isAdmin && recoveryTarget" :key="recoveryTarget.id"
      :module-id="recoveryTarget.id.replace('application:', '')" :name="recoveryTarget.name"
      @close="recoveryTarget = null" @recovered="applicationRecovered" />

    <ApplicationCommandResourcesDialog v-if="isAdmin && commandResourceTarget" :key="commandResourceTarget.moduleId"
      :module-id="commandResourceTarget.moduleId" :name="commandResourceTarget.name" :package-sha="commandResourceTarget.packageSha"
      @close="commandResourceTarget = null" @changed="loadExtensions" />
    <ApplicationConnectorSettingsDialog v-if="isAdmin && connectorSettingsTarget" :key="connectorSettingsTarget.packageSha"
      :package-sha="connectorSettingsTarget.packageSha" :name="connectorSettingsTarget.name" :initial-connector="connectorSettingsTarget.connector"
      @close="closeConnectorSettings" @changed="loadExtensions" @review-start="reviewConnectorStartup" />

    <!-- Application installation configuration -->
    <UiDialog v-if="showConfigurationModal" :open="showConfigurationModal"
      :title="t('extensions.configureApplication', 'Configure application')" :close-label="label('close')"
      @update:open="!$event && cancelApplicationConfiguration()"
      @click="closeOnBackdrop($event, cancelApplicationConfiguration)">
      <div class="modal-body ui-stack">
        <p>{{ t('extensions.configureApplicationHelp', 'Choose the resources this application should use. The selection is preserved across updates; access still needs approval.') }}</p>
        <p v-if="configurationTarget?.missingDeviceKeys.length" class="ui-help">
          {{ currentLanguage.startsWith('bg') ? 'Запази устройството преди прегледа на правата. Приложението няма да стартира.' : 'Save the device selection before reviewing access. This does not start the application.' }}
        </p>
        <p v-else-if="configurationTarget && needsPackagePreparation(configurationTarget.extension, configurationTarget.sha256)" class="ui-help">
          {{ versionLabel('reviewFirst') }}
        </p>
        <p v-else-if="configurationNeedsPreparation" class="ui-help">
          {{ configurationRequiresStop ? versionLabel('stopFirst') : currentLanguage.startsWith('bg')
            ? 'Запази избраните ресурси преди новия преглед на достъпа. Приложението няма да стартира.'
            : 'Save the resource selection before a fresh access review. This does not start the application.' }}
        </p>
        <div v-for="(field, index) in configurationFields" :key="field.key" class="ui-field configuration-field">
          <label :for="`application-config-${field.key}`">{{ field.label }}</label>
          <select
            class="ui-control" :autofocus="index === 0"
            :id="`application-config-${field.key}`"
            v-model="configurationValues[field.key]"
            :required="field.required"
          >
            <option value="" :disabled="field.required">{{ field.kind === 'application_query' ? t('extensions.selectQueryProvider', 'Select an application and export') : field.required ? t('extensions.selectDevice', 'Select a device') : t('extensions.noDeviceSelected', 'None (optional)') }}</option>
            <option v-for="device in field.kind === 'device' ? configurationDevices : []" :key="device.device_id" :value="device.device_id">
              {{ device.display_name || device.device_id }} · {{ device.role }}
            </option>
            <option v-for="choice in field.choices || []" :key="`${choice.instance_id}/${choice.export_id}`" :value="`${choice.instance_id}/${choice.export_id}`">
              {{ choice.module_id }} · {{ choice.version }} · {{ choice.export_id }} · {{ choice.instance_id }}
            </option>
          </select>
          <small v-if="field.description" class="ui-help">{{ field.description }}</small>
          <small v-if="field.kind === 'application_query'" class="ui-help">{{ t('extensions.queryProviderHelp', 'Only matching local exports are listed. Selection grants no access; the provider and consumer each need approval. No automatic replacement.') }}</small>
          <small v-if="field.kind === 'application_query' && !field.choices?.length" class="error-message" role="status">{{ t('extensions.noQueryProviders', 'No matching application exports are available.') }}</small>
          <small v-if="field.choices_truncated" class="ui-help">{{ t('extensions.queryProvidersTruncated', 'The provider list reached its limit. No unlisted provider is selected automatically.') }}</small>
        </div>
        <div v-if="configurationDevices.length === 0 && configurationFields.some(field => field.kind === 'device')" :class="configurationFields.some(field => field.kind === 'device' && field.required) ? 'error-message' : 'ui-help'" role="status">
          {{ t('extensions.noDevicesAvailable', 'No active managed devices are available.') }}
        </div>
        <div v-if="configurationError" class="error-message" role="alert">{{ configurationError }}</div>
        <p v-if="configurationNeedsRefresh" class="ui-help">
          {{ currentLanguage.startsWith('bg') ? 'Затвори и отвори настройките отново, за да прочетеш текущото състояние. Подготовката няма да се повтори автоматично.' : 'Close and reopen configuration to read the current state. Preparation is not repeated automatically.' }}
        </p>
      </div>
      <template #actions>
        <UiButton :disabled="configurationSaving" @click="cancelApplicationConfiguration">
          {{ t('extensions.cancel', 'Cancel') }}
        </UiButton>
        <UiButton variant="primary" class="version-btn" :loading="configurationSaving" :disabled="!canSaveApplicationConfiguration" @click="confirmApplicationConfiguration">
          {{ configurationSaving
            ? versionLabel('working')
            : configurationTarget?.missingDeviceKeys.length
              ? (currentLanguage.startsWith('bg') ? 'Запази устройството' : 'Save device selection')
            : configurationTarget && needsPackagePreparation(configurationTarget.extension, configurationTarget.sha256)
              ? versionLabel('prepare')
            : configurationNeedsPreparation
              ? (currentLanguage.startsWith('bg') ? 'Запази избраните ресурси' : 'Save resource selection')
              : t('extensions.installApplication', 'Install and activate') }}
        </UiButton>
      </template>
    </UiDialog>

    <!-- Delete Extension Modal -->
    <UiDialog v-if="showDeleteModal" :open="showDeleteModal"
      :title="deleteAction === 'erase-data'
          ? t('extensions.eraseApplicationData', 'Erase application data')
          : extensionToDelete?.source === 'theme'
          ? t('themePackages.delete', 'Delete')
          : extensionToDelete && isUninstallAction(extensionToDelete)
          ? t('extensions.uninstallExtension', 'Uninstall Extension')
          : extensionToDelete?.source === 'application'
            ? t('extensions.deletePackage', 'Delete package')
          : t('extensions.deleteExtension', 'Delete Extension')" :close-label="label('close')"
      @update:open="!$event && closeDeleteDialog()"
      @click="closeOnBackdrop($event, closeDeleteDialog)">
      <div class="modal-body ui-stack">
        <p>{{ deleteAction === 'erase-data'
          ? t('extensions.eraseApplicationDataConfirm', 'Permanently erase all preserved data for this application? This cannot be undone, and reinstalling the package will start with an empty database.')
          : extensionToDelete?.source === 'theme'
          ? t('themePackages.confirmDelete', 'Delete this theme version? An active theme will return to built-in settings.')
          : extensionToDelete?.source === 'application' && extensionToDelete.is_installed
          ? t('extensions.uninstallApplicationConfirm', 'Uninstall this application extension? Its service, routes and access configuration will be removed. Its application data and uploaded package will be preserved.')
          : extensionToDelete?.source === 'application'
            ? t('extensions.deleteApplicationPackageConfirm', 'Delete this unused application package version? Preserved application data will not be deleted.')
          : t('extensions.deleteConfirm', 'Are you sure you want to delete this extension?') }}</p>
        <p v-if="deleteAction === 'remove' && extensionToDelete && requiresApplicationRecovery(extensionToDelete)" class="ui-help">
          {{ t('extensions.uninstallRecoveryConfirm', 'This application did not finish its last operation. Uninstall will stop and verify its runtime before removing it. Existing data and the uploaded package will be preserved. If runtime cleanup cannot be confirmed, removal will remain blocked.') }}
        </p>
        <p><strong>{{ extensionToDelete?.name }}<template v-if="deleteAction !== 'erase-data'"> v{{ deleteTargetVersion(extensionToDelete) }}</template></strong></p>
        <div v-if="operationError" class="error-message" role="alert">{{ operationError }}</div>


      </div>
      <template #actions>
        <UiButton @click="closeDeleteDialog" autofocus :disabled="operationBusy !== null">
          {{ t('extensions.cancel', 'Cancel') }}
        </UiButton>
        <UiButton @click="confirmDeleteExtension" variant="danger" :loading="operationBusy !== null">
          {{ deleteAction === 'erase-data'
            ? t('extensions.eraseData', 'Erase data')
            : extensionToDelete?.source === 'theme'
            ? t('themePackages.delete', 'Delete')
            : extensionToDelete && isUninstallAction(extensionToDelete)
            ? t('extensions.uninstall', 'Uninstall')
            : extensionToDelete?.source === 'application'
              ? t('extensions.deletePackage', 'Delete package')
            : t('extensions.delete', 'Delete') }}
        </UiButton>
      </template>
    </UiDialog>
  </div>
</template>

<script setup lang="ts">
import ApplicationRecoveryDialog from '@/components/extensions/ApplicationRecoveryDialog.vue';
import ApplicationLimitsDialog from '@/components/extensions/ApplicationLimitsDialog.vue';
import AgentModulesInventory from '@/components/AgentModulesInventory.vue';
import { interruptedLifecycleStatuses, useRecoveryLabels } from '@/components/extensions/recovery-labels';
import { ref, onMounted, watch, computed } from 'vue';
import http from '@/utils/dynamic-http';
import { useI18n, i18n } from '@/utils/i18n';
import { useSettingsStore } from '@/stores/settings';
import { useThemeStore } from '@/stores/theme';
import { useRouter } from 'vue-router';
import { getCompiledUiCatalog } from '@/utils/compiled-ui';
import { useUiLabels } from '@/utils/ui-labels';
import UiButton from '@/components/ui/UiButton.vue';
import UiDialog from '@/components/ui/UiDialog.vue';
import PackageInspection from '@/components/extensions/PackageInspection.vue';
import ApplicationAuthorityDialog from '@/components/extensions/ApplicationAuthorityDialog.vue';
import ApplicationReviewRecovery from '@/components/extensions/ApplicationReviewRecovery.vue';
import ApplicationCommandResourcesDialog from '@/components/extensions/ApplicationCommandResourcesDialog.vue';
import ApplicationKioskDialog from '@/components/extensions/ApplicationKioskDialog.vue';
import { useKioskLabels } from '@/utils/kiosk-labels';
import ApplicationConnectorSettingsDialog from '@/components/extensions/ApplicationConnectorSettingsDialog.vue';
import { useConnectorSettingsLabels } from '@/components/extensions/connector-settings-labels';
import { useCommandResourceLabels } from '@/components/extensions/command-resource-labels';
import { useAuthorityLabels } from '@/components/extensions/authority-labels';
import { authorityRequestId, readAuthorityStatus } from '@/components/extensions/authority-management';

const { t, currentLanguage } = useI18n();
const settingsStore = useSettingsStore();
const themeStore = useThemeStore();
const router = useRouter();
const label = useUiLabels();
const authorityLabel = useAuthorityLabels();
const limitsTarget = ref<Extension | null>(null);
const authorityTarget = ref<{ moduleId: string; name: string; inspectFirst?: boolean; startReviewedSha?: string } | null>(null);
const reviewRecovery = ref<InstanceType<typeof ApplicationReviewRecovery> | null>(null);
const commandResourceLabel = useCommandResourceLabels();
const commandResourceTarget = ref<{ moduleId: string; name: string; packageSha: string } | null>(null);
const connectorSettingsTarget = ref<{ name: string; packageSha: string; connector?: string; reviewModule?: string } | null>(null);
function openMissingConnection(id: string, sha: string) {
  const target = authorityTarget.value;
  if (!target || !isAdmin.value) return;
  connectorSettingsTarget.value = { name: target.name, packageSha: sha, connector: id, reviewModule: target.moduleId };
  authorityTarget.value = null;
}
function reviewConnectorStartup(moduleId: string) {
  const target = connectorSettingsTarget.value;
  if (!target || !isAdmin.value) return;
  connectorSettingsTarget.value = null;
  authorityTarget.value = { name: target.name, moduleId, startReviewedSha: target.packageSha };
}
function closeConnectorSettings() {
  const target = connectorSettingsTarget.value;
  connectorSettingsTarget.value = null;
  if (target?.reviewModule && isAdmin.value) authorityTarget.value = { moduleId: target.reviewModule, name: target.name };
}
const connectorLabel = useConnectorSettingsLabels();
const kioskLabel = useKioskLabels();
const kioskTarget = ref<Extension | null>(null);
const recoveryLabel = useRecoveryLabels();
const recoveryTarget = ref<Extension | null>(null);
const catalogUnavailable = ref(false);
const agentInventory = ref<InstanceType<typeof AgentModulesInventory> | null>(null);
const operationSuccess = ref('');
const hasKiosk = (ext: Extension) => Object.values(ext.kiosk_by_version || {}).includes(ext.package_sha256 || '');
const connectorSettingsSha = (extension: Extension): string | null =>
  extension.connector_settings_by_version?.[selectedVersions.value[extension.id] || extension.version] || null;


interface Extension {
  id: string;
  source: 'compiled' | 'application' | 'theme' | 'language';
  name: string;
  type: string;
  version: string;
  description?: string;
  author?: string;
  status: string;
  is_enabled: boolean;
  created_at: string;
  can_manage: boolean;
  available_versions: string[];
  package_sha256?: string | null;
  open_path?: string;
  recovery_preparation_required?: boolean;
  package_sha256_by_version?: Record<string, string>;
  is_installed: boolean;
  is_selected?: boolean;
  connector_settings_by_version?: Record<string, string>;
  kiosk_by_version?: Record<string, string>;
}

interface ThemeCatalogItem {
  module_id: string;
  version: string;
  sha256: string;
  name: { en: string; translations?: Record<string, string> };
  enabled: boolean;
  is_installed: boolean;
  is_selected: boolean;
  status: string;
}

interface ModulePackageCatalogItem {
  has_connector_settings?: boolean;
  has_kiosk_interface?: boolean;
  module_id: string;
  version: string;
  sha256: string;
  manifest: {
    name?: string;
    description?: string;
    entrypoints?: Record<string, string>;
  };
}

interface ApplicationInstallation {
  module_id: string;
  package_sha256: string | null;
  active_version: string | null;
  status: string;
  enabled: boolean;
  recovery_preparation_required?: boolean;
}

interface RetainedApplicationData {
  module_id: string;
  instance_id: string;
  name: string;
}

function verifiedRetainedItem(item: unknown): item is RetainedApplicationData {
  if (!item || typeof item !== 'object') return false;
  const row = item as Partial<RetainedApplicationData>;
  return typeof row.module_id === 'string' && row.module_id.length <= 160 &&
    /^[a-z0-9]+(?:[.-][a-z0-9]+)+$/.test(row.module_id) &&
    typeof row.instance_id === 'string' && /^[0-9a-f]{24}$/.test(row.instance_id) &&
    typeof row.name === 'string' && row.name.length > 0;
}

interface ApplicationConfigurationField {
  key: string;
  kind: 'device' | 'application_query';
  label: string;
  description?: string | null;
  required: boolean;
  value?: string | null;
  export_key?: string;
  export_value?: string | null;
  choices?: { instance_id: string; export_id: string; module_id: string; version: string; artifact_sha256: string }[];
  choices_truncated?: boolean;
}

interface ApplicationConfigurationDevice {
  device_id: string;
  display_name?: string | null;
  role: string;
}

const extensions = ref<Extension[]>([]);
const retainedApplicationData = ref<RetainedApplicationData[]>([]);
const retainedDataError = ref('');
const orphanedApplicationData = computed(() => retainedApplicationData.value.filter(item =>
  !extensions.value.some(extension => extension.id === `application:${item.module_id}`),
));
const loading = ref(false);
const uploading = ref(false);
const selectedFile = ref<File | null>(null);
const uploadError = ref('');
const uploadSuccess = ref('');
const showDeleteModal = ref(false);
const extensionToDelete = ref<Extension | null>(null);
const selectedVersions = ref<Record<string, string>>({});
const activatingVersion = ref<string | null>(null);
const operationBusy = ref<string | null>(null);
const operationError = ref('');
const deleteAction = ref<'remove' | 'erase-data'>('remove');
const showConfigurationModal = ref(false);
const configurationFields = ref<ApplicationConfigurationField[]>([]);
const configurationDevices = ref<ApplicationConfigurationDevice[]>([]);
const configurationValues = ref<Record<string, string>>({});
const configurationOriginalValues = ref<Record<string, string>>({});
const configurationTarget = ref<{ extension: Extension; sha256: string; missingDeviceKeys: string[]; prepareUi: boolean } | null>(null);
const configurationSaving = ref(false);
const configurationError = ref('');
const configurationNeedsRefresh = ref(false);

const configurationNeedsPreparation = computed(() => {
  const target = configurationTarget.value;
  return Boolean(target?.extension.is_installed && target.sha256 === target.extension.package_sha256
    && configurationFields.value.some(field =>
      configurationValues.value[field.key] !== configurationOriginalValues.value[field.key]));
});
const configurationRequiresStop = computed(() => configurationNeedsPreparation.value
  && (configurationTarget.value?.extension.is_enabled || configurationTarget.value?.extension.status !== 'disabled'));

const isAdmin = computed(() => (localStorage.getItem('role') || '') === 'admin');

const canSaveApplicationConfiguration = computed(() =>
  !configurationNeedsRefresh.value && !configurationRequiresStop.value && configurationFields.value.every(field =>
    field.kind === 'application_query'
      ? !!field.export_key && field.choices?.some(choice => `${choice.instance_id}/${choice.export_id}` === configurationValues.value[field.key]) === true
      : !field.required || Boolean(configurationValues.value[field.key]),
  ),
);

const authHeaders = () => {
  const token = localStorage.getItem('authToken') || '';
  return token ? { Authorization: `Bearer ${token}` } : {};
};

const extensionSourceLabel = (extension: Extension): string => {
  if (extension.source === 'compiled') return 'Compiled UI';
  if (extension.source === 'application') return 'Application';
  if (extension.source === 'language') return t('languagePackages.kind', 'Language');
  if (extension.source === 'theme') return t('themePackages.kind', 'Theme');
  return 'Application';
};

const requiresApplicationRecovery = (extension: Extension): boolean =>
  extension.source === 'application' && extension.is_installed
  && (interruptedLifecycleStatuses.has(extension.status) || extension.recovery_preparation_required === true);

const applicationRecovered = async () => {
  const target = recoveryTarget.value;
  recoveryTarget.value = null;
  if (!target) return;
  operationError.value = '';
  operationSuccess.value = recoveryLabel('stopped');
  window.dispatchEvent(new Event('menu-refresh'));
  if (!await loadExtensions()) return;
  const current = extensions.value.find(item => item.id === target.id);
  if (current?.status === 'disabled' && !current.is_enabled && current.package_sha256
      && !current.recovery_preparation_required) {
    authorityTarget.value = { moduleId: target.id.replace('application:', ''), name: current.name };
  }
};

const extensionStatusLabel = (extension: Extension): string =>
  requiresApplicationRecovery(extension)
    ? t('extensions.recoveryRequired', 'Recovery required')
    : t(`${extension.source === 'theme' ? 'themePackages' : 'extensions'}.${extension.status}`, extension.status);

const applicationPackageSha = (extension: Extension, version: string): string | null =>
  extension.package_sha256_by_version?.[version] || null;

const versionLabel = (key: 'prepare' | 'working' | 'stopFirst' | 'reviewFirst'): string => {
  const labels = currentLanguage.value.startsWith('bg') ? {
    prepare: 'Подготви версията', working: 'Обработване…',
    stopFirst: 'Изключи текущата версия, преди да подготвиш избрания пакет. Данните се запазват.',
    reviewFirst: 'Подготовката запазва данните и не стартира код. Прегледай и одобри достъпа на новия пакет преди активиране.',
  } : {
    prepare: 'Prepare version', working: 'Working…',
    stopFirst: 'Turn off the current version before preparing the selected package. Its data is preserved.',
    reviewFirst: 'Preparation preserves data and runs no code. Review and approve the new package’s access before activation.',
  };
  return labels[key];
};

const needsPackagePreparation = (extension: Extension, sha256 = applicationPackageSha(
  extension, selectedVersions.value[extension.id] || extension.version,
)): boolean => extension.source === 'application' && extension.is_installed
  && Boolean(sha256 && sha256 !== extension.package_sha256);

const applyApplicationPackage = async (extension: Extension, sha256: string, prepareUi: boolean,
  configuration?: Record<string, string>, prepareConfiguration = false): Promise<boolean> => {
  const build = async () => {
    if (prepareUi) await http.post(`/api/v1/application-extensions/packages/${sha256}/prepare-ui`, {}, { timeout: 330000 });
  };
  if (!needsPackagePreparation(extension, sha256) && !prepareConfiguration) {
    await build();
    if (configuration) await http.post(`/api/v1/application-extensions/packages/${sha256}/activate`, { configuration });
    else await http.post(`/api/v1/application-extensions/packages/${sha256}/activate`);
    await openApplicationAccessIfNeeded(extension);
    return true;
  }
  const moduleId = extension.id.replace('application:', '');
  const { data } = await http.get(`/api/v1/application-extensions/${encodeURIComponent(moduleId)}/authority`, { timeout: 12000 });
  const status = readAuthorityStatus(data);
  if (status.artifact_sha256 !== extension.package_sha256 || status.installation_enabled
    || status.installation_status !== 'disabled' || status.grant_state === 'unavailable') {
    throw new Error('Refresh the application’s current access and stopped state before preparing this selection.');
  }
  await build();
  await http.post(`/api/v1/application-extensions/packages/${sha256}/stage`, {
    request_id: authorityRequestId(), expected_artifact_sha256: status.artifact_sha256,
    expected_revision: status.grant_record_revision, configuration: configuration || {},
  }, { timeout: 12000 });
  await loadExtensions();
  const current = extensions.value.find(item => item.id === extension.id);
  if (!current || current.package_sha256 !== sha256 || current.is_enabled || current.status !== 'disabled') {
    throw new Error('The prepared package could not be confirmed. Refresh before continuing.');
  }
  authorityTarget.value = { moduleId, name: current.name };
  window.dispatchEvent(new Event('menu-refresh'));
  return false;
};

const openApplicationAccessIfNeeded = async (extension: Extension) => {
  if (!isAdmin.value) return;
  const moduleId = extension.id.replace('application:', '');
  try {
    const response = await http.get(
      `/api/v1/application-extensions/${encodeURIComponent(moduleId)}/authority`,
      { timeout: 12000 },
    );
    if (response.data?.access_saved === true || response.data?.grant_effective === true) return;
  } catch {
    // The access dialog can explain an unavailable preview and retry safely.
  }
  authorityTarget.value = { moduleId, name: extension.name };
};

const activateApplicationPackage = async (
  extension: Extension,
  sha256: string,
): Promise<boolean> => {
  const response = await http.get(
    `/api/v1/application-extensions/packages/${sha256}/configuration`,
  );
  const fields = Array.isArray(response.data?.fields)
    ? response.data.fields as ApplicationConfigurationField[]
    : [];
  const prepareUi = response.data?.ui_preparation_required === true;
  if (fields.length === 0) {
    return applyApplicationPackage(extension, sha256, prepareUi);
  }
  const missingDeviceKeys = Array.isArray(response.data?.missing_required_device_keys)
    ? fields.filter(field => field.kind === 'device' && field.required
      && response.data.missing_required_device_keys.includes(field.key)).map(field => field.key)
    : [];
  configurationFields.value = missingDeviceKeys.length
    ? fields.filter(field => missingDeviceKeys.includes(field.key)) : fields;
  configurationDevices.value = Array.isArray(response.data?.devices)
    ? response.data.devices as ApplicationConfigurationDevice[]
    : [];
  configurationValues.value = Object.fromEntries(
    fields.map(field => [field.key, field.kind === 'application_query'
      ? field.value && field.export_value ? `${field.value}/${field.export_value}` : '' : field.value || '']),
  );
  configurationOriginalValues.value = { ...configurationValues.value };
  configurationTarget.value = { extension, sha256, missingDeviceKeys, prepareUi };
  configurationError.value = '';
  configurationNeedsRefresh.value = false;
  showConfigurationModal.value = true;
  return false;
};

const cancelApplicationConfiguration = () => {
  if (configurationSaving.value) return;
  showConfigurationModal.value = false;
  configurationTarget.value = null;
  configurationFields.value = [];
  configurationDevices.value = [];
  configurationValues.value = {};
  configurationOriginalValues.value = {};
  configurationError.value = '';
  configurationNeedsRefresh.value = false;
};

const confirmApplicationConfiguration = async () => {
  if (!configurationTarget.value || !canSaveApplicationConfiguration.value) return;
  operationSuccess.value = '';
  configurationSaving.value = true;
  configurationError.value = '';
  const target = configurationTarget.value;
  operationBusy.value = target.extension.id;
  try {
    const configuration = Object.fromEntries(configurationFields.value
      .filter(field => field.required || configurationValues.value[field.key])
      .flatMap(field => {
        if (field.kind !== 'application_query') return [[field.key, configurationValues.value[field.key]!]];
        const choice = field.choices!.find(item => `${item.instance_id}/${item.export_id}` === configurationValues.value[field.key])!;
        return [[field.key, choice.instance_id], [field.export_key!, choice.export_id]];
      }))
    const completing = target.missingDeviceKeys.length > 0;
    if (completing) {
      await http.post(`/api/v1/application-extensions/packages/${target.sha256}/stage`, {
        request_id: authorityRequestId(), expected_artifact_sha256: target.sha256,
        complete_device_configuration: true, configuration,
      }, { timeout: 12000 });
    }
    const activated = !completing && await applyApplicationPackage(target.extension, target.sha256, target.prepareUi,
      configuration, configurationNeedsPreparation.value);
    configurationSaving.value = false;
    cancelApplicationConfiguration();
    await getCompiledUiCatalog(true);
    window.dispatchEvent(new Event('menu-refresh'));
    await loadExtensions();
    if (completing) {
      authorityTarget.value = { moduleId: target.extension.id.replace('application:', ''), name: target.extension.name };
    } else if (activated) await openApplicationAccessIfNeeded(target.extension);
  } catch (error) {
    configurationNeedsRefresh.value = true;
    configurationError.value = errorMessage(
      error,
      t('extensions.versionError', 'Could not activate the selected version.'),
    );
    await loadExtensions();
    const failed = extensions.value.find(extension => extension.id === target.extension.id);
    if (failed && requiresApplicationRecovery(failed)) {
      operationError.value = configurationError.value;
      configurationSaving.value = false;
      cancelApplicationConfiguration();
    }
  } finally {
    configurationSaving.value = false;
    operationBusy.value = null;
  }
};

const isUninstallAction = (extension: Extension): boolean =>
  extension.source === 'application' && extension.is_installed;

const deleteTargetVersion = (extension: Extension | null): string => {
  if (!extension) return '';
  if (extension.source === 'application' && !extension.is_installed) {
    return selectedVersions.value[extension.id] || extension.version;
  }
  return extension.version;
};

const canActivateVersion = (extension: Extension): boolean => {
  const version = selectedVersions.value[extension.id];
  if (!extension.can_manage || !version || operationBusy.value === extension.id
    || requiresApplicationRecovery(extension)) return false;
  if (extension.source === 'application') {
    if (needsPackagePreparation(extension) && extension.is_enabled) return false;
    return Boolean(applicationPackageSha(extension, version)) && (
      !extension.is_enabled || version !== extension.version
    );
  }
  return false;
};

const buildApplicationExtensions = (
  packages: ModulePackageCatalogItem[],
  installations: ApplicationInstallation[],
): Extension[] => {
  const installationByModule = new Map(
    installations.map(installation => [installation.module_id, installation]),
  );
  const packagesByModule = new Map<string, ModulePackageCatalogItem[]>();
  for (const pkg of packages) {
    if (pkg.manifest?.entrypoints?.core !== 'application-extension.json') continue;
    const versions = packagesByModule.get(pkg.module_id) || [];
    versions.push(pkg);
    packagesByModule.set(pkg.module_id, versions);
  }
  // Recovery depends on the installation row, not optional package/UI health.
  for (const installation of installations) {
    if (!packagesByModule.has(installation.module_id)) packagesByModule.set(installation.module_id, []);
  }

  return Array.from(packagesByModule.entries()).map(([moduleId, modulePackages]) => {
    const ordered = [...modulePackages].sort((left, right) =>
      left.version.localeCompare(right.version, undefined, { numeric: true }),
    );
    const installation = installationByModule.get(moduleId);
    const selectedPackage = ordered.find(pkg => pkg.sha256 === installation?.package_sha256)
      || ordered.find(pkg => pkg.version === installation?.active_version)
      || ordered[ordered.length - 1];
    const active = installation?.status === 'active' && installation.enabled;
    return {
      id: `application:${moduleId}`,
      source: 'application',
      name: selectedPackage?.manifest.name || moduleId,
      type: 'application',
      version: installation?.active_version || selectedPackage?.version || '—',
      description: selectedPackage?.manifest.description
        || t('extensions.applicationDescription', 'Core-hosted application extension'),
      status: installation?.status || 'staged',
      is_enabled: Boolean(active),
      created_at: '',
      can_manage: isAdmin.value,
      available_versions: ordered.map(pkg => pkg.version),
      package_sha256: installation?.package_sha256 || selectedPackage?.sha256 || null,
      recovery_preparation_required: installation?.recovery_preparation_required === true,
      package_sha256_by_version: Object.fromEntries(
        ordered.map(pkg => [pkg.version, pkg.sha256]),
      ),
      kiosk_by_version: Object.fromEntries(ordered.filter(pkg => pkg.has_kiosk_interface === true).map(pkg => [pkg.version, pkg.sha256])),
      connector_settings_by_version: Object.fromEntries(
        ordered.filter(pkg => pkg.has_connector_settings === true).map(pkg => [pkg.version, pkg.sha256]),
      ),
      // A failed first activation still owns a lifecycle row and runtime state.
      is_installed: Boolean(installation),
    };
  });
};

const loadExtensions = async () => {
  loading.value = true;
  catalogUnavailable.value = false;
  const unavailableCatalog = () => { catalogUnavailable.value = true; return { data: [] }; };
  try {
    const [compiledPackages, modulePackagesResponse, applicationInstallationsResponse, themesResponse, languagesResponse, retainedDataResponse] = await Promise.all([
      getCompiledUiCatalog(true).catch(() => { catalogUnavailable.value = true; return []; }),
      isAdmin.value ? http.get('/api/v1/modules/packages', { timeout: 12000 }).catch(unavailableCatalog) : Promise.resolve({ data: [] }),
      isAdmin.value ? http.get('/api/v1/application-extensions', { timeout: 12000 }) : Promise.resolve({ data: [] }),
      isAdmin.value ? http.get('/api/v1/modules/themes/catalog', { timeout: 12000 }).catch(unavailableCatalog) : Promise.resolve({ data: { items: [] } }),
      isAdmin.value ? http.get('/api/v1/modules/languages/catalog', { timeout: 12000 }).catch(unavailableCatalog) : Promise.resolve({ data: { items: [] } }),
      isAdmin.value
        ? http.get('/api/v1/application-extensions/retained-data', { timeout: 12000 }).then(response => ({ data: response.data, unavailable: false }))
          .catch(() => ({ data: [], unavailable: true }))
        : Promise.resolve({ data: [], unavailable: false }),
    ]);
    const modulePackages = Array.isArray(modulePackagesResponse.data)
      ? modulePackagesResponse.data as ModulePackageCatalogItem[]
      : [];
    const applicationInstallations = Array.isArray(applicationInstallationsResponse.data)
      ? applicationInstallationsResponse.data as ApplicationInstallation[]
      : [];
    const retained = retainedDataResponse.data;
    const readable = !retainedDataResponse.unavailable && typeof retained?.review_required === 'boolean' &&
      Array.isArray(retained.items);
    retainedApplicationData.value = readable ? retained.items.filter(verifiedRetainedItem) : [];
    retainedDataError.value = !isAdmin.value ? '' : !readable
      ? t('extensions.preservedApplicationDataUnavailable', 'Preserved application data could not be loaded. Refresh to try again.')
      : retained.review_required || retainedApplicationData.value.length !== retained.items.length
        ? t('extensions.preservedDataNeedsReview', 'Some preserved data could not be matched to an application. It has not been erased. Only verified records are shown.')
        : '';
    const applications = buildApplicationExtensions(modulePackages, applicationInstallations);
    // Use the current user's filtered catalog, not routes from an uploaded ZIP
    // or a previously selected version. Navigation visibility is independent.
    for (const app of applications) {
      if (!app.is_enabled || app.status !== 'active' || !app.package_sha256) continue;
      const pkg = compiledPackages.find(p => 'application:' + p.module_id === app.id &&
        p.source_sha256 === app.package_sha256 && p.version === app.version);
      const routes = pkg?.entrypoints.filter(e => e.kind === 'route' && e.route &&
        /^\/[a-z0-9][a-z0-9/_-]*$/.test(e.route));
      app.open_path = ['administrator', 'operator', 'public'].map(audience =>
        routes?.find(e => e.application_audience === audience)?.route).find(Boolean) ?? undefined;
    }
    const applicationModuleIds = new Set(applications.map(extension =>
      extension.id.replace('application:', ''),
    ));
    const compiled: Extension[] = compiledPackages
      .filter(pkg => !applicationModuleIds.has(pkg.module_id))
      .map(pkg => ({
      id: `compiled:${pkg.module_id}:${pkg.version}`,
      source: 'compiled',
      name: pkg.name,
      type: 'widget',
      version: pkg.version,
      description: t('extensions.compiledDescription', 'Install-time compiled UI extension'),
      status: 'active',
      is_enabled: true,
      created_at: '',
      can_manage: isAdmin.value,
      available_versions: [pkg.version],
      package_sha256: pkg.source_sha256,
      is_installed: true
    }));
    const themes: Extension[] = (themesResponse.data?.items || []).map((item: ThemeCatalogItem) => ({
      id: `theme:${item.sha256}`,
      source: 'theme',
      name: item.name.translations?.[currentLanguage.value] || item.name.en,
      type: 'theme',
      version: item.version,
      description: item.module_id,
      status: item.status,
      is_enabled: item.enabled,
      is_selected: item.is_selected,
      is_installed: item.is_installed,
      created_at: '',
      can_manage: isAdmin.value,
      available_versions: [item.version],
      package_sha256: item.sha256,
    }));
    const languages: Extension[] = (languagesResponse.data?.items || []).map((item: any) => ({
      id: `language:${item.sha256}`, source: 'language', name: item.name, type: 'language',
      version: item.version, description: item.code, status: item.status, is_enabled: item.enabled,
      is_installed: item.is_installed, created_at: '', can_manage: isAdmin.value,
      available_versions: [item.version], package_sha256: item.sha256,
    }));
    extensions.value = [...applications, ...compiled, ...themes, ...languages];
    selectedVersions.value = Object.fromEntries(
      extensions.value.map(extension => [extension.id, extension.version])
    );
    return true;
  } catch (error) {
    console.error('Failed to load extensions:', error);
    operationError.value = t('extensions.loadError', 'Extensions could not be loaded. Refresh before continuing.');
    return false;
  } finally {
    loading.value = false;
  }
};

const handleFileSelect = (event: Event) => {
  const target = event.target as HTMLInputElement;
  selectedFile.value = target.files?.[0] || null;
  uploadError.value = '';
  uploadSuccess.value = '';
};

const uploadExtension = async () => {
  if (!selectedFile.value) return;
  operationSuccess.value = '';

  uploading.value = true;
  uploadError.value = '';
  uploadSuccess.value = '';

  try {
    const moduleForm = new FormData();
    moduleForm.append('package', selectedFile.value);
    const moduleResponse = await http.post('/api/v1/modules/packages', moduleForm);
    const uploadedName = moduleResponse.data.module_id;
    await getCompiledUiCatalog(true);

    uploadSuccess.value = t(
      'extensions.uploadSuccess',
      'Extension "{name}" uploaded successfully!',
      { name: uploadedName },
    ).replace('{name}', uploadedName);
    selectedFile.value = null;
    // Reset file input
    const fileInput = document.getElementById('extension-file') as HTMLInputElement;
    if (fileInput) fileInput.value = '';

    // Reload extensions list
    await agentInventory.value?.refresh?.();
    await loadExtensions();
  } catch (error: any) {
    uploadError.value = error.response?.data?.detail || t('extensions.uploadError', 'Failed to upload extension');
  } finally {
    uploading.value = false;
  }
};

const toggleExtension = async (extension: Extension, event: Event) => {
  operationSuccess.value = '';
  const target = event.target as HTMLInputElement;
  const isEnabled = target.checked;
  operationBusy.value = extension.id;
  operationError.value = '';

  try {
    if (extension.source === 'compiled') {
      target.checked = true;
      return;
    } else if (extension.source === 'language') {
      await http.post(`/api/v1/modules/languages/packages/${extension.package_sha256}/${isEnabled ? 'enable' : 'disable'}`);
      await i18n.refreshLanguages();
      window.dispatchEvent(new Event('menu-refresh'));
      await loadExtensions();
      return;
    } else if (extension.source === 'theme') {
      await http.post(`/api/v1/modules/themes/packages/${extension.package_sha256}/${isEnabled ? 'enable' : 'disable'}`);
      await Promise.all([settingsStore.loadThemeAppearance(), loadExtensions()]);
      return;
    } else if (extension.source === 'application') {
      const moduleId = extension.id.replace('application:', '');
      if (isEnabled) {
        const version = selectedVersions.value[extension.id];
        const sha256 = applicationPackageSha(extension, version);
        if (!sha256) throw new Error('Application package version is unavailable');
        const activated = await activateApplicationPackage(extension, sha256);
        if (!activated) {
          target.checked = false;
          return;
        }
      } else {
        await http.post(
          `/api/v1/application-extensions/${encodeURIComponent(moduleId)}/disable`,
        );
      }
      await getCompiledUiCatalog(true);
      window.dispatchEvent(new Event('menu-refresh'));
      await loadExtensions();
      return;
    }

    // Update local state
    const ext = extensions.value.find(e => e.id === extension.id);
    if (ext) {
      ext.is_enabled = isEnabled;
      ext.status = isEnabled ? 'active' : 'inactive';

    }
  } catch (error) {
    console.error('Failed to toggle extension:', error);
    operationError.value = errorMessage(error, t('extensions.toggleError', 'Could not change the extension status.'));
    // Revert checkbox
    target.checked = !isEnabled;
    if (extension.source === 'application') await loadExtensions();
  } finally {
    operationBusy.value = null;
  }
};

const deleteExtension = (extension: Extension) => {
  extensionToDelete.value = extension;
  deleteAction.value = 'remove';
  showDeleteModal.value = true;
};

const eraseApplicationData = (extension: Extension) => {
  extensionToDelete.value = extension;
  deleteAction.value = 'erase-data';
  showDeleteModal.value = true;
};

const eraseRetainedApplicationData = (item: RetainedApplicationData) => {
  eraseApplicationData({
    id: `application:${item.module_id}`, source: 'application', name: item.name || item.module_id,
    type: 'application', version: '', status: 'uninstalled', is_enabled: false,
    created_at: '', can_manage: true, available_versions: [], is_installed: false,
  });
};

const activateVersion = async (extension: Extension) => {
  const version = selectedVersions.value[extension.id];
  if (!canActivateVersion(extension) || !version) return;
  operationSuccess.value = '';

  activatingVersion.value = extension.id;
  operationBusy.value = extension.id;
  operationError.value = '';
  try {
    if (extension.source === 'application') {
      const sha256 = applicationPackageSha(extension, version);
      if (!sha256) throw new Error('Application package version is unavailable');
      const activated = await activateApplicationPackage(extension, sha256);
      if (!activated) return;
      await getCompiledUiCatalog(true);
    }
    window.dispatchEvent(new Event('menu-refresh'));
    await loadExtensions();
  } catch (error) {
    console.error('Failed to activate extension version:', error);
    operationError.value = errorMessage(error, t('extensions.versionError', 'Could not activate the selected version.'));
    if (extension.source === 'application') await loadExtensions();
  } finally {
    activatingVersion.value = null;
    operationBusy.value = null;
  }
};

const errorMessage = (error: any, fallback: string): string => {
  const detail = error?.response?.data?.detail;
  if (detail?.code === 'review_key_recovery_required') {
    void reviewRecovery.value?.refresh();
    return recoveryLabel('keyRecoveryRequired');
  }
  return typeof detail === 'string' ? detail : error?.response?.data?.error || fallback;
};

const confirmDeleteExtension = async () => {
  if (!extensionToDelete.value) return;
  operationSuccess.value = '';
  operationBusy.value = extensionToDelete.value.id;
  operationError.value = '';

  try {
    if (deleteAction.value === 'erase-data') {
      const moduleId = extensionToDelete.value.id.replace('application:', '');
      await http.delete(
        `/api/v1/application-extensions/${encodeURIComponent(moduleId)}/data`,
      );
    } else if (extensionToDelete.value.source === 'language') {
      await http.delete(`/api/v1/modules/languages/packages/${extensionToDelete.value.package_sha256}`);
      await i18n.refreshLanguages();
      window.dispatchEvent(new Event('menu-refresh'));
    } else if (extensionToDelete.value.source === 'theme') {
      await http.delete(`/api/v1/modules/themes/packages/${extensionToDelete.value.package_sha256}`);
      await settingsStore.loadThemeAppearance();
    } else if (extensionToDelete.value.source === 'compiled') {
      const [, moduleId, version] = extensionToDelete.value.id.split(':');
      await http.delete(`/api/v1/modules/compiled-ui/packages/${encodeURIComponent(moduleId)}/${encodeURIComponent(version)}`);
      await getCompiledUiCatalog(true);
    } else if (extensionToDelete.value.source === 'application') {
      const moduleId = extensionToDelete.value.id.replace('application:', '');
      if (extensionToDelete.value.is_installed) {
        await http.delete(
          `/api/v1/application-extensions/${encodeURIComponent(moduleId)}`,
        );
      } else {
        const version = deleteTargetVersion(extensionToDelete.value);
        await http.delete(
          `/api/v1/modules/compiled-ui/packages/${encodeURIComponent(moduleId)}/${encodeURIComponent(version)}`,
        );
      }
      await getCompiledUiCatalog(true);
      window.dispatchEvent(new Event('menu-refresh'));
    }

    await loadExtensions();
    showDeleteModal.value = false;
    extensionToDelete.value = null;
    deleteAction.value = 'remove';
  } catch (error) {
    console.error('Failed to delete extension:', error);
    operationError.value = errorMessage(error, t('extensions.uninstallError', 'Could not remove the extension.'));
  } finally {
    operationBusy.value = null;
  }
};

const cancelDeleteExtension = () => {
  showDeleteModal.value = false;
  extensionToDelete.value = null;
  deleteAction.value = 'remove';
};

// Keep the in-flight target stable while an install/remove request is pending.
const closeDeleteDialog = () => {
  if (operationBusy.value === null) cancelDeleteExtension();
};
const closeOnBackdrop = (event: MouseEvent, close: () => void) => {
  const dialog = event.currentTarget as HTMLDialogElement;
  if (event.target !== dialog) return;
  const bounds = dialog.getBoundingClientRect();
  if (event.clientX < bounds.left || event.clientX > bounds.right ||
      event.clientY < bounds.top || event.clientY > bounds.bottom) close();
};

onMounted(async () => {
  await loadExtensions();

  // Load settings and apply CSS variables
  await settingsStore.loadSettings();
  settingsStore.updateCSSVariables();
});

// Watch for theme changes and update CSS variables
watch(() => themeStore.theme, async () => {
  await settingsStore.loadSettings();
  settingsStore.updateCSSVariables();
});

// Watch for language changes and reload extension translations
watch(currentLanguage, async () => {
  await loadExtensions();
});
</script>

<style scoped>
.extensions-view { background: transparent; }
.view-header { gap: calc(var(--ui-space) * 4); margin-bottom: calc(var(--ui-space) * 6); padding: 0; text-align: left; }
.view-title { margin: 0; min-width: 0; overflow-wrap: anywhere; }
.header-actions { display: flex; align-items: center; }
.upload-section { margin-bottom: calc(var(--ui-space) * 6); }
.section-heading, .extensions-list-heading { display: flex; align-items: center; gap: calc(var(--ui-space) * 3); min-width: 0; }
.section-heading-icon { color: var(--ui-accent); font-size: 1.25em; }
.upload-form { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: calc(var(--ui-space) * 3); margin-top: calc(var(--ui-space) * 4); }
.upload-picker {
  position: relative; display: flex; align-items: center; gap: calc(var(--ui-space) * 3);
  min-width: 0; padding: calc(var(--ui-space) * 3); cursor: pointer;
  border: 1px dashed var(--ui-border); border-radius: var(--ui-radius-sm); background: var(--ui-surface-alt);
}
.upload-picker:hover { border-color: var(--ui-accent); }
.upload-picker:focus-within { outline: 2px solid var(--ui-focus); outline-offset: 3px; }
.upload-picker-icon { flex-shrink: 0; color: var(--ui-text-secondary); font-size: 1.2em; }
.upload-picker-copy { display: grid; min-width: 0; }
.upload-picker-copy strong { font-weight: 550; overflow-wrap: anywhere; }
.upload-picker-copy small { font-size: .85em; color: var(--ui-text-muted); }
.upload-file-input { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; border: 0; }
.upload-btn { min-width: 0; }
.error-message, .success-message {
  margin-top: calc(var(--ui-space) * 3); padding: calc(var(--ui-space) * 3);
  border: 1px solid currentColor; border-radius: var(--ui-radius-sm); overflow-wrap: anywhere;
}
.error-message { color: var(--ui-danger); }
.success-message { color: var(--ui-success); }
.retained-data-section { margin-top: calc(var(--ui-space) * 5); }
.retained-data-row { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: calc(var(--ui-space) * 3); padding-top: calc(var(--ui-space) * 3); }
.retained-data-row > div { min-width: 0; overflow-wrap: anywhere; }
.retained-data-row small { display: block; color: var(--ui-text-secondary); }
.extensions-list-content { min-width: 0; }
.extensions-list-heading { justify-content: space-between; padding-bottom: calc(var(--ui-space) * 4); border-bottom: 1px solid var(--ui-border); }
.extensions-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 340px), 1fr)); gap: calc(var(--ui-space) * 5); margin-top: calc(var(--ui-space) * 4); }
.extension-card { display: flex; flex-direction: column; gap: calc(var(--ui-space) * 3); overflow-wrap: anywhere; }
.extension-header { display: flex; align-items: flex-start; justify-content: space-between; gap: calc(var(--ui-space) * 3); }
.extension-header h3 { font-size: 1.1em; line-height: 1.4; font-weight: 650; color: var(--ui-text); margin: 0; min-width: 0; }
.extension-version { flex-shrink: 0; max-width: 45%; overflow-wrap: anywhere; }
.extension-meta { display: flex; align-items: center; flex-wrap: wrap; gap: calc(var(--ui-space) * 2); }
.extension-author { font-size: .85em; color: var(--ui-text-muted); }
.extension-description { flex: 1; color: var(--ui-text-secondary); font-size: .95em; }
.extension-status { display: flex; align-items: center; flex-wrap: wrap; gap: calc(var(--ui-space) * 2); }
.status-badge { text-transform: capitalize; }
.status-badge::before { content: ''; width: .45em; height: .45em; flex-shrink: 0; border-radius: 50%; background: currentColor; }
.status-badge.active, .status-badge.enabled { color: var(--ui-success); }
.status-badge.error, .status-badge.unavailable { color: var(--ui-danger); }
.selected-theme, .theme-note, .managed-note { font-size: .85em; color: var(--ui-text-secondary); }
.theme-note { padding-top: calc(var(--ui-space) * 2); }
.toggle-switch { position: relative; display: inline-flex; flex: 0 0 44px; width: 44px; height: 44px; margin-left: auto; }
.toggle-switch input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; z-index: 1; }
.slider { position: absolute; inset: 10px 1px; border: 1px solid var(--ui-border); border-radius: 24px; background: var(--ui-surface-alt); pointer-events: none; }
.slider::before { position: absolute; content: ''; width: 16px; height: 16px; left: 3px; top: 3px; border-radius: 50%; background: var(--ui-text-secondary); }
.toggle-switch input:checked + .slider { background: var(--ui-accent); border-color: var(--ui-accent); }
.toggle-switch input:checked + .slider::before { transform: translateX(18px); background: var(--ui-accent-text); }
.toggle-switch input:focus-visible + .slider { outline: 2px solid var(--ui-focus); outline-offset: 3px; }
.toggle-switch input:disabled { cursor: not-allowed; }
.toggle-switch input:disabled + .slider { opacity: .5; }
.extension-actions { display: grid; gap: calc(var(--ui-space) * 3); margin-top: auto; padding-top: calc(var(--ui-space) * 4); border-top: 1px solid var(--ui-border); }
.version-controls { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.4fr); align-items: stretch; gap: calc(var(--ui-space) * 2); }
.version-controls label { grid-column: 1 / -1; color: var(--ui-text-muted); font-size: .85em; }
.version-controls > .ui-button { min-width: 0; overflow-wrap: anywhere; }
.extension-action-footer { display: grid; gap: calc(var(--ui-space) * 3); }
.managed-note { display: flex; align-items: flex-start; gap: calc(var(--ui-space) * 2); }
.extension-action-buttons { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: calc(var(--ui-space) * 2); }
.extension-action-buttons > .ui-button { min-width: 0; overflow-wrap: anywhere; }
.loading, .no-extensions { margin-top: calc(var(--ui-space) * 4); text-align: center; color: var(--ui-text-secondary); }
.configuration-field { min-width: 0; }
.configuration-field label { font-weight: 550; }
@media (max-width: 720px) {
  .view-header { align-items: stretch; flex-direction: column; }
  .header-actions { width: 100%; }
  .upload-form { grid-template-columns: minmax(0, 1fr); }
  .extensions-grid { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 480px) {
  .extension-action-buttons > .ui-button { flex: 1; }
}
</style>
