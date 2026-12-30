# Public Extension UI v1

Текуща разработка: [Building applications](APPLICATION_DEVELOPMENT.md).
Публичните imports в новата структура са `@platform/ui/v1` и
`@platform/application-ui/v1`; старите `@3mm/*` имена нямат forwarding aliases.
Използвайте host build, който действително публикува тези входове.

Статус: V7 основа с първа CAP09 част от 2026-10-26, доставена на Raspberry.
Собственикът потвърди успешните ръчни проби с `org.3mm.cap09-ui-check` 1.0.0:
общи полета/форми, таблица и UI състояния. Това затваря избрания ограничен
резултат; останалият CAP09 каталог и други browser/device профили са отделни.
Това е **browser presentation contract**, независим от Application SDK 1.3,
Device Protocol 1.0, `compiled_ui_version: 1` и Theme Design API 2.

Локално допълнение CAP09, 2026-10-29: подготвени са `UiEditorForm`,
`UiRecordPicker` и `UiCollectionEditor` с одобрена Reka UI 2.11.0. Собственикът
изпълни успешно чистите Node 22/pnpm проверки: 780 frontend теста, type-check,
build и по 13 tooling/Python UI теста. Core кандидатът е внедрен на Raspberry;
собственикът потвърди работата на примера, Unconfirmed/Conflict/Resolve, EN/BG,
светъл/тъмен и тесен изглед. Това е приемане на този ограничен редакторски срез,
не на целия CAP09 каталог или на мигрирани бизнес приложения. Точната snapshot
среда и deployment са в WORKING_STATE.

## Публичен вход

### Единен изглед със Settings (CAP09, 2026-10-27)

Settings preview използва същите публични `UiSurface`, `UiButton`, `UiField`,
`UiForm`, `UiTable`, `UiState` и `UiDialog`, които се доставят на приложенията.
Визуалните правила са в общия `ui-platform.css`, включен и в CSS closure на
публичния import-map entry. Компонентите не поддържат втори набор цветове,
отстояния или височини. `--ui-color-scheme` се проектира от ефективната палитра,
включително светъл preview в тъмен Core; не се определя от OS media query.

Полета с help/error текст не разтягат съседните контроли. Едноредовите полета
следват плътността на Core (36/44 px); под 600 px целта за докосване е поне 44 px.
Радиуси, шрифт, цвят на focus и състоянията идват от ефективните theme tokens.
Вложен `UiSurface` използва собствените си component variants, без стил от външен
preview да променя solid/outline или bordered/raised. Таблицата има собствена
scroll област и общи header/cell стилове. `UiField` подава `placeholder` и
`autofocus` на native контрола. Промяна на тема/палитра/варианти не remount-ва
формата и не прави submit/fetch/retry от името на приложението.

Hover цветовете на primary/secondary/danger се извеждат от съответната двойка
фон/текст, без да намаляват нейния контраст. Вторичният бутон не преминава към
фон на панел със запазен бял текст. Outline запазва accent/danger текста, когато
е четим върху surface/surface-alt; иначе използва четим неутрален текст.
Останалите Core бутони със старите aliases използват същите двойки и hover
изчисление. Disabled/loading бутоните не приемат hover цветовете; keyboard focus
остава отделен видим контур. Това е обща frontend поправка от 2026-10-28, без
промяна в Theme Design schema или public UI contract version.

Текущите UI пакети, които използват публичните компоненти, получават общата
поправка с Core frontend обновяването; не е необходимо да се променят техните
immutable ZIP файлове. Собствен layout/CSS на приложение остава негова отговорност.

### Текущ actor и делегирана операция (CAP02)

`await useApplicationHost().access.getInfo()` връща текущата самоличност за
конкретния route: user със стабилен `subject_id`, kiosk terminal или anonymous.
`permission_ids` са human application permissions, отделни от platform admin
и service resource consent. Това е наблюдение, не право за бъдещо изпълнение.
За business ownership използвайте `actor.subject_id`, а не роля или числов ID.

Route може изрично да декларира `delegated_operations`. Публичният browser API е
`host.delegations.create(operationId, payload, requestId, ttlSeconds?)`,
`.lookup(id)` и `.cancel(id)`. Browser не задава инициатор/изпълнител или audience;
Core издава една конкретна операция с кратък срок за worker на същото приложение.
Приложението предава получения ID на собствената си опашка през декларирана
операция. Worker изпълнява след връщането на handler-а; при изгубен отговор чете
резултата, без автоматично повторение. Няма generic HTTP client, bearer grant,
автоматично polling/refresh или превръщане на service account в business admin.

Точните payload/lifetime budgets, native SDK методи, откази и граници са в
[CAP02 договора](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#stable-actor-browser-access-and-finite-operation-delegation).
Това е локално разработеният API; внедряване и ръчна проба на Raspberry следват
само при отделно възложено обновяване.

### Начален и жив език на application route (2026-10-27)

Core подава ефективния си език преди mount като стандартен reactive root prop
`locale: string`. Приложение, което вече приема този prop, не изисква собствен
Core store или езиков selector. Промените patch-ват същия component instance;
не го remount-ват и не изтриват въведена форма, грешка или pending request.
Източникът е същият като на Core header-а, включително preview/fallback режима.

За вложени компоненти или приложения без root prop публичният вход е:

```typescript
import { onBeforeUnmount, ref } from 'vue'
import { useApplicationHost } from '@platform/application-ui/v1'

const { presentation } = useApplicationHost()
const locale = ref(presentation.getInfo().locale) // синхронно, без HTTP
const unsubscribe = presentation.subscribe(info => { locale.value = info.locale })
onBeforeUnmount(unsubscribe)
```

`presentation.version === 1`; `getInfo()` връща замразен обект
`{ locale: string, availableLanguages: readonly string[] }`.
`subscribe` известява за промени в езика, списъка и активния речник.
Началното състояние се чете с `getInfo()`.
Unsubscribe е идемпотентен; Core прекратява останалите subscriptions при unmount
и задържан host отказва четене/нов subscription с `disposed`. Няма setter,
localStorage, HTTP client, token, Core store или отделен theme source в този API.
`host.getInfo().features.presentation_version` също е `1`. Manifest v2, host v1,
UI contract v1 и native SDK 1.3 запазват независимите си version axes.

Темата продължава да идва от `UiSurface`, публичните `--ui-*` tokens и Core-owned
component variants. Приложението не избира втори theme и не следи OS dark mode.
Core има една вградена `3mm Default` тема със светла и тъмна палитра от
`packages/protocol/theme_design_defaults.json`; същата основа се използва при
fallback и recovery. Старите `light_*`/`dark_*` цветови настройки са извън
активната проекция и не се изтриват/импортират автоматично. В Settings има един
редактор за вградената или избраната пакетна тема, със същата сървърна проверка
на цветовете. Инсталираните пакети и техните отделни настройки се запазват.
Незапазеният draft се показва само в локалния компонентен преглед (включително
CAP09 редакторите), не в живия shell. Палитрата за редактиране не сменя личния
светъл/тъмен режим. Записът е изричен; непотвърден резултат блокира нов запис
до изрично четене на запазеното състояние. Възстановяването на начални стойности
първо променя само draft, а не инсталацията. Shell, навигация и общи контроли
вече не превключват между два начални изгледа според наличието на theme пакет.
В настройките на темата `menu_layout` разпределя до 16 съществуващи менюта по ID
между основната навигация (според sidebar/top), горна, странична и долна зона.
Няколко менюта могат да споделят зона; едно меню има само една позиция. Без
изрично разпределение се следва активното меню; празният списък скрива всички.
Всяка зона има отделен sticky флаг. Горе/вляво се задържат при превъртане, долу
се задържа при долния край; дългите зони имат ограничена височина и превъртане.
На мобилен екран горната/страничната навигация се събира в общ dialog; футърът
остава отделен. Публичните/auth страници подреждат страничните менюта горе,
без да получават application sidebar; kiosk/display страниците не показват
запазените менюта. Всяка зона използва същите route/audience/kiosk проверки,
локализирани надписи и същите действия за вход/изход/Command Palette. Изтрито
или недостъпно меню не се заменя с друго. При запис липсващ ID връща conflict.
Настройките се пазят в съществуващата ограничена theme customization JSON
стойност, отделно за всяка тема, без DB migration или промяна на съдържанието
на менюто. Редакторът показва позициите само в локална схема до изричен Save.
Header Customization редактира само езиковите текстове и общото лого, с
UiEditorForm/UiField, собствена чернова, отказ и локален преглед. Цветовете,
позициите и sticky остават в темата. Качването създава отделно изображение
през съществуващия settings asset endpoint; то не избира ново лого на сайта.
Отказът не изтрива качения asset. Сегашният settings API записва отделни
стойности, не атомарна група: непотвърден/частичен запис блокира следващ запис
до изричен прочит на запазените стойности, без автоматично повторение.
Menu Configuration използва UiEditorForm, UiField, UiCollectionEditor и UiDialog.
Връзките имат стабилни ключове само в черновата (не се записват в API),
поддържат дублиране и клавиатурно пренареждане. Отделните менюта и езици пазят
своите незаписани чернови при превключване. Премахването на връзка е локално
до Save/Discard; изтриването на цялото меню изисква отделен диалог.
Create/rename/delete/activate/save използват същите съществуващи menu endpoints;
непотвърден резултат блокира нова мутация до изрично четене. Не се добавят
нови права, DB schema или гаранция за concurrent-write/CAS в стария API.
Текущата инициализация на Core изчаква потребителските настройки преди route mount;
при недостъпни настройки остава използваемият вече инициализиран fallback.

### CAP22

**Интерфейс.** Приложението поддържа пълен английски речник (например
`locales/en.json`) и стабилни ключове. Използвайте
`presentation.translate('editor.name', english.editor.name)` при рендериране
или в `computed`. Английският текст е задължителен. Не съхранявайте еднократно
резултата при mount. Core не превежда автоматично буквални низове в шаблоните.

Към съществуващия `language-extension.json` в manifest v2 може да се добави
този фрагмент (примерен немски пакет):

```json
{
  "extensions": {
    "org.example.catalog": { "editor": { "name": "Name des Eintrags" } }
  }
}
```

Пълният идентификатор е един ключ, а под него има вложени обекти и текст.
Пакетът е само публични данни, без тайни, код или HTML за изпълнение.
Извеждайте резултата като текст. `frontend` и `backend` са речниците на Core.
Host избира идентификатора на приложението, а не извикващият код. При
активен регионален пакет първо се търси точният език, после активният базов
език и накрая EN. Стар пакет без `extensions` е валиден. При обновяване на
речник публикувайте нова версия и я включете от Extensions; не е нужен нов
пакет на приложение, което вече използва съответните ключове.

**Въведени данни.** Те са отделни от интерфейсните преводи. Пример за
компонент с `<script setup lang="ts">`:

```vue
<script setup lang="ts">
import { ref } from 'vue'
import { useApplicationHost } from '@platform/application-ui/v1'
import { UiLocalizedField, localizedText, type LocalizedText } from '@platform/ui/v1'
const { presentation } = useApplicationHost()
const name = ref<LocalizedText>({ en: '', translations: {} })
</script>
<template>
  <UiLocalizedField id="name" v-model="name"
    :label="presentation.translate('editor.name', 'Name')"
    :languages="presentation.getInfo().availableLanguages" />
  <p>{{ localizedText(name, presentation.getInfo().locale) }}</p>
</template>
```

EN е първи и задължителен по подразбиране. Другите полета са незадължителни.
Записвайте целия обект, включително временно скритите преводи. Приложението
валидира и пази данните; полето не записва, не изпраща и не променя права.
При смяна от Extensions другите раздели на същия адрес получават сигнал и
проверяват списъка отново. На друг компютър презаредете страницата.

### Connector настройване от Extensions (2026-10-27)

В `/extensions` има settings колелце за версии с декларирани connector-и. Core
показва собствен диалог за адрес, създаване/избор на данни за вход и потвърдената
им смяна/отмяна. Достъпът е за текущ Core администратор; приложението не трябва
да импортира private HTTP/token функции или да прави свой credential editor.

Записът е атомарен за configuration, нов credential и binding. Има snapshot/CAS
и запечатан резултат по request ID; при непотвърден отговор диалогът проверява
първоначалната заявка, без повторен Save. Нов валидиран пакет може да получи
настройки преди native consent: остава спрян и без права. Записът не стартира
код, SQL migration или външна HTTP заявка. След промяна е нужен нов преглед на
достъпа и активиране през съществуващия lifecycle.

Това е **Core-owned вход от Extensions**, реализиран локално без deployment.
Предложеният in-application `administration.connectors` facade и неговите route
allowlist declarations още не са публичен API и не се рекламират като feature.
Те не са нужни за този Core вход. Native SDK connector broker остава начинът за
изрична проба на връзката и business операции след настройването и одобрението.
Виж [пълния договор за настройване](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#core-owned-connector-settings-2026-10-27).

### Публични UI компоненти

Reviewed compiled UI source използва:

```vue
<script setup>
import { UiSurface, UiButton, UiDialog, UI_CONTRACT_VERSION } from '@platform/ui/v1'
</script>

<template>
  <UiSurface class="my-extension ui-stack">
    <section class="ui-section ui-stack">
      <h2>My extension</h2>
      <UiButton variant="primary" @click="handleExistingAction">Action</UiButton>
    </section>
  </UiSurface>
</template>
```

`handleExistingAction` е съществуващият handler на extension-а, не действие на UI
библиотеката. Реален самостоятелен пример: [UI Reference](../modules/ui-reference/README.md).

Core frontend build публикува versioned module и hashed chunks. Host import map
свързва `@platform/ui/v1` с точния hashed ESM asset от този build.
Не записвайте физическия URL/hash в extension source. Installer compiler оставя
`vue` и `@platform/ui/v1` external; browser зарежда същия host Vue runtime. Няма втори
Vue, Pinia, theme store, CSS framework, CDN или runtime dependency download.

Публичните exports са **само** `UI_CONTRACT_VERSION = 1`, `UiSurface`, `UiButton`,
`UiDialog`, `UiField`, `UiForm`, `UiTable`, `UiState`, `UiEditorForm`,
`UiRecordPicker`, `UiCollectionEditor`.
Новите exports са additive в текущия прототип; изискват Core build, който ги
публикува. Не са обещание, че стар UI-v1 host съдържа новите компоненти.
Вътрешни source paths, stores, router, theme loader, injection key,
HTTP clients и permission helpers **не са публичен API**. Не импортвайте
`@/components/...`, `@/stores/...`, `@platform/ui/v1/context` или package subpaths.
Compiler allowlist допуска точно `vue`, `@platform/ui/v1` и
`@platform/application-ui/v1`, не произволен `@platform/*` namespace.

Използвайте този договор върху Core build, който действително го публикува.
Старите releases без него не могат да заредят новите imports; няма автоматична
миграция или фалшив fallback към друг SDK. За локално end-to-end приемане се
използва **prebuilt frontend** и действителният install-time compiler, не само
директен import на Vue source в Vite dev server. Минималният manifest-v2 Core
version range не различава beta revisions; версията на UI entry е отделната граница.

## Компоненти

| Export | Поддържан интерфейс |
| --- | --- |
| `UiSurface` | Един `div` с default slot и forwarded attrs/classes. Включва `.ui-v2` и наследява актуалните host button/card варианти. |
| `UiButton` | `variant`: primary, secondary (default), danger, quiet; `type`: button (default), submit, reset; `disabled`, `loading`; default slot и forwarded native attrs/listeners. |
| `UiDialog` | `v-model:open`, задължителни `title` и `close-label`; default content и `#actions` slots; labelled native modal. |
| `UiField` | Задължителни `id`, `label`; `v-model` за draft; `type`: text/email/number/date/datetime-local/checkbox/textarea/select; `description`, `error`, `required`, `disabled`, `readonly`, `maxlength` (1024 default), `step`, `min`, `max`, select `options: {value,label,disabled?}[]`. |
| `UiForm` | `busy` изключва fieldset; default slot; `submit` event само при валидна native форма и без busy. Не извършва заявка. |
| `UiTable` | Задължителни `rows`, `columns: {key,label}[]`, `rowKey(row)`, `caption`, `emptyLabel`; `#cell="{row,column,value}"`; controlled `hasPrevious`/`hasNext`, `previous`/`next` events, `busy` и преводими `previousLabel`/`nextLabel`/`paginationLabel`. |
| `UiState` | Задължителни `kind`: loading/error/empty и `message`; default slot за изрично действие на приложението; role status/alert и loading `aria-busy`. |
| `UiEditorForm` | `title`, `description?`, `dirty`, `busy`, `disabled`, `valid`; `state`: idle/unconfirmed/conflict; `error?`. `save` само от валидна, променена и отключена форма; `cancel` е намерение за отхвърляне на draft. Default slot `{disabled}` и `#recovery` извън заключения fieldset. Преводими `saveLabel`, `cancelLabel`, `dirtyLabel`, `savedLabel`, `unconfirmedLabel`, `conflictLabel`. |
| `UiRecordPicker` | `id`, `label`, `options: {id,label,description?,disabled?}[]`, `v-model`: string/null или string[] с `multiple`; `v-model:search`. `filterMode`: local (default) или external; `selectedOptions` са labels за избрани записи извън текущата страница. `disabled`, `busy`, `description`, `error`, `placeholder`; преводими empty/loading/selected/remove/toggle/unavailable labels. |
| `UiCollectionEditor` | `v-model`: масив от draft записи, `title`, `itemKey(item): string`, `itemLabel(item): string`; default slot `{item,index,disabled}`; `add` и `update:modelValue` намерения. `disabled`, `minItems`, `maxItems`, преводими add/remove/moveUp/moveDown/empty/invalidKeys labels. |

`UiSurface` се поставя около route/widget/editor UI; не сменя shell, menu или
route authorization. Наследява live theme/preview варианти без повторно монтиране
на страницата. Без shell provider използва solid/bordered; цветовете и размерите
продължават да идват от host CSS variables. Не е самостоятелна външна библиотека
без Core styles. Legacy/built-in темите работят чрез съществуващия adapter.

`UiButton` при loading е disabled и има `aria-busy`. UI компонентът не изпраща
API заявки, не решава права и не заменя идемпотентност или backend validation.

`UiField` свързва label/help/error с контрола чрез точния ID, `aria-describedby`
и `aria-invalid`. Използвайте уникален ID при повече от един екземпляр.
Text/number/date/select/textarea връщат string draft, включително празен string;
checkbox връща boolean. Приложението извършва conversion и domain validation
преди invoke. Компонентът не превръща празно числово поле в нула.
`UiForm` използва native HTML validity; това е удобство за човека, не сървърна
проверка или предоставяне на права. Приложението притежава submit/pending ID,
непотвърдения резултат и решението кога може да се изпрати нова mutation.

`UiTable` не избира endpoint, cursor, page size или видими business полета.
Родителят подава разрешените редове, стабилни уникални ключове и следващата
страница. Render, смяна на език/тема и busy не предизвикват fetch или mutation.
Широка таблица има локална, именувана и focusable scroll област; не разширява
родителския layout. Приложението подава преводите и управлява loading/error
чрез `UiState`; текстът се escape-ва, без `v-html`.

CSS closure на публичните import-map ESM entries се включва в prebuilt host
HTML. Директният ESM import не минава през Vite dynamic-import CSS loader;
затова само наличен CSS файл в архива не доказва, че компонентите са стилизирани.
Четирите нови компонента са presentation код с текущите публични CSS tokens,
без нова библиотека, Core store, credentials или скрита HTTP операция.

Първи текущ потребител е optional `libraries/crud/frontend/CrudPage.vue`.
Той запазва собствения SDK invoke, permission/result/pending правила и вече
работи без `crypto.randomUUID` на HTTP LAN. Това не променя готовите immutable
Contacts пакети и не публикува нова версия на приложение. Upload, task monitor,
filters и бизнес editors остават извън тази първа CAP09 част.

### Общ редакторски профил (локално подготвен, 2026-10-29)

Редакторът, избраните записи и подреждането променят само draft на приложението.
Няма Core бизнес CRUD engine, schema migration, endpoint, token, автоматично
записване, retry или генериране на mutation ID. Приложението запазва server
validation, проверката на права/ревизия, single-flight busy, request ID и
разрешаването на непотвърден резултат. След `save` задайте busy синхронно преди
асинхронната операция. `cancel` не е отмяна/rollback на вече изпратена операция.
`unconfirmed` и `conflict` заключват формата и двата бутона, без да чистят draft;
само собственикът може да ги разреши чрез изрично read/reconcile в `#recovery`.
Промяна на props, locale или theme не извършва действие.

`UiRecordPicker` използва реален Reka combobox с единичен/множествен избор и
клавиатурна навигация. `search` е отделно от избраните IDs: въвеждането на текст
не избира/изчиства запис, а Enter в полето не записва обкръжаващата форма.
Идентификаторите на options трябва да са уникални непразни string стойности.
При external mode приложението зарежда разрешената страница и управлява busy,
cursor, debounce и отхвърляне на остарели отговори; компонентът няма loader.
`selectedOptions` пази само видими labels за вече избраните IDs, не дава право
да се избере нов запис извън текущите options. Изчезнал от страницата избор не
се изтрива автоматично. При отнет достъп приложението чисти недостъпните данни
и подава disabled; тези визуални контроли не са authority.

`UiCollectionEditor` изисква стабилни string ключове, не array index. Duplicate/
празни ключове блокират редакциите с видима грешка, без да поправят данните.
Move/remove емитват нов масив, без да мутират подадения; `add` и създаването на
нов стабилен ID са отговорност на приложението. Тези събития са за draft, не за
директна физическа/бизнес операция. Подайте slot disabled на вложени контроли.
Няма drag-and-drop-only действие: подреждането има именувани native бутони,
достъпни с клавиатура, и запазва фокуса/идентичността на редактирания елемент.

Reka UI 2.11.0 е вътрешна build зависимост на Core, не нов extension import.
Публичният compiler продължава да отказва `reka-ui`, private subpaths и Core
stores. Компонентите ползват общия host Vue runtime и public theme tokens;
popup-ът остава inline в същия UiSurface/диалог, без teleport в body или CDN.
Няма промяна в manifest/SDK/Core/езиковите версии. Source примерът в
`modules/ui-reference` показва избор на записи и подредени панели с общите
компоненти; съществуващи immutable ZIP файлове не се променят.

`UiDialog` трябва да остане **вътре в UiSurface**, без teleport извън него.
Има inert background, Tab/Shift+Tab containment, Escape/close request и връщане
на focus към launcher. Не извършва потвърждение/изтриване вместо extension-а.
Поставете `autofocus` върху безопасния Cancel control при опасни операции;
extension-ът остава собственик на pending/cancel policy и защитната фраза.

## CAP23.1

За локален системен опис с manifest v2 добавете в съответния маршрут в
`application-extension.json` полетата `"audience": "administrator"` и
`"administration_reads": ["host.inventory"]`. Не е операция на фоновата услуга.
Използвайте публичния UI host v1 в прегледания екран:

```ts
const host = useApplicationHost()
const snapshot = await host.administration.host.inventory()
// snapshot.services, snapshot.listeners, snapshot.incomplete_tables
```

Не подавайте аргументи. Проверявайте наличието на метода и декларацията в
`getInfo().features.administration_reads` при работа с различни версии на Core.
При отказ или недостъпност скрийте предишните резултати. Не ги заменяйте с
примерни данни, отбелязани като реални.

- `schema_version: 1`, `observed_at` (начало на прочита, UTC) и `revision`
  (SHA-256 на нормализираното съдържание без часа). Това не е удостоверение,
  заключване на порт или разрешение за промяна.
- `services[]`: `id` без суфикс .service, `state` (включително `not_found`
  или `unknown`), `startup` (режим на systemd или null), `package_version`
  (инсталиран Debian пакет или null, не непременно работещият бинарен файл).
  `ownership: "unknown"` — откриването не доказва собственост. Няма действия.
- `listeners[]`: `transport` (tcp/tcp6 за LISTEN, udp/udp6 за несвързани
  локални сокети), `port`, `scope` (loopback/any/interface). Не свързвайте порт
  с услуга по предположение. Не се проверява достижимост от интернет.
  `incomplete_tables` изброява липсващи, прекъснати или ограничени таблици.
  Дори пълен моментен опис не гарантира, че липсващ порт е свободен.

## CAP23.2 и CAP23.3

Само на прегледан маршрут с `audience: "administrator"`. Декларирайте отделно
нужните `administration_actions`: `host.install`, `host.start`, `host.stop`,
`host.restart`, `host.configure`. Описът не дава тези права и не е необходим.
Нужен е и [локален доставчик](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#managed-services)
с разрешение за точния module ID и действие. Няма достъп от фоновата услуга.

```ts
const api = useApplicationHost().administration.host
// Запазете идентификатора преди изпращане: 32 малки шестнадесетични символа.
const plan = await api.preview('sample', 'configure', requestId, 'green')
// Покажете service/version, state, previous → profile, config_sha256 и expires_at.
// Само при отделно действие на администратора, с оригиналния обект:
const result = await api.apply(plan)
// След загубен отговор проверете първоначалната заявка, без ново apply:
// await api.receipt('sample', 'configure', requestId)
```

Четвъртият параметър е задължителен само за `configure`. Останалите операции
приемат само услуга, действие и идентификатор. Не предавайте URL, команда,
път, съдържание на файл или тайна. Прегледът е валиден до 120 секунди
(`expires_at` в Unix секунди); нов преглед за същата услуга го заменя.
Не копирайте или сериализирайте плана за прилагане. При отказ в прозореца
за потвърждение методът връща `null` и не изпраща промяна.

`applied` е потвърдена локална операция, `restored` е отхвърлена промяна
с възстановена предишна конфигурация. При `unconfirmed`, прекъсване или
недостъпна разписка не повтаряйте командата; поискайте локална проверка.
Работещ процес не доказва работещ сайт, TLS или тунел.

## CAP23.4

Само за администраторски маршрут и предварително [подготвена локална услуга](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap234-local-device-tls-and-sealed-service-tokens).
Декларирайте `host.security` в `administration_reads` за статус. В
`administration_actions` включете само необходимите действия: `host.tls_issue`,
`host.tls_renew` (изисква и `host.restart`), `host.token_activate`,
`host.token_revoke`. Няма автоматично предоставяне на права.

```ts
const api = useApplicationHost().administration.host
const status = await api.security('sample', readId)
// Отделен идентификатор за промяната; първоначално издаване при спряна услуга.
const plan = await api.preview('sample', 'tls_issue', requestId)
// Покажете plan.dns_name и състоянието. Само след избор от администратора:
const result = await api.apply(plan)
```

Статусът съдържа `dns_name`, `issuer_sha256`, `certificate_sha256`,
`not_after` (Unix секунди; липсващи стойности са `null`), `token_pending`
и `token_active`. Това е локално състояние, не проверка за достъп през интернет.
`public_tls` остава `unknown`. При подновяване на работеща услуга има кратък
рестарт. За токени се управляват само локалните записи; администраторът
подготвя тайната извън приложението. Не събирайте пароли или токени в UI.
Важат същите правила за отказ, разписка и непотвърден резултат като по-горе.

## CAP23.5 и CAP23.6

За прегледан маршрут `administrator`: `host.provider` в `administration_reads`
за свежо наблюдение. Отделни `administration_actions`: `host.tunnel_connect`,
`host.tunnel_create`, `host.dns_change`, `host.route_change`, `host.access_change`,
или `host.configure` за локален профил. Всяко изисква [локално одобрена цел
и независима проверка](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap235-and-cap236-guarded-provider-operations).
Без тях показвайте „Не е настроено“ или „Неизвестно“, не примерен успех.

**[CAP25 — динамични маршрути](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap25-approved-route-discovery).**
Използвайте `useApplicationHost().administration.host.routes(readId)` за списъка,
а `host.routeStatus(row.service, freshId)` за избрания вход. Всяко четене ползва
нов идентификатор. Не поддържайте списък с имена в приложението. Показвайте
превод по `label_key` и `description_key`, а при липса — идентификаторите
на услугата, целта и профила. Празен списък и неуспешен прочит са различни
състояния. При липса на `host.route_change` показвайте само наблюдение.

Преди промяна изисквайте `ready`, `observer_ready`, същата цел и познат текущ
профил. Дайте избор от останалите `row.profiles`. Извикайте
`host.preview(row.service, row.operation, changeId, selected.id)` и сверете
`target`, `previous` и `source_revision` с наблюдението. При разлика обновете
списъка и поискайте нов избор. Запазете отделните действия за прилагане и
потвърждение, срока за връщане и проверката по оригиналния номер.

### CAP26

[Създаване на маршрут](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap26-guarded-route-creation)
само от администратор с отделно `host.route_create` в `administration_actions`
и `host.provider` в `administration_reads`. Няма автоматично одобрение.

```ts
const host = useApplicationHost().administration.host
const templates = await host.routeTemplates(readId)
// Изричен избор на шаблон t, кратко име name и профил destination от t.profiles.
const plan = await host.preview(name, 'route_create', changeId, destination.id, t.service)
// Преди прилагане сверете plan.template, target, hostname, profile и source_revision.
// Очакваният адрес е name + '.' + t.suffix. При разлика отхвърлете плана.
// Само по действие на администратора: await host.apply(plan)
// Само след независима проверка при pending: await host.confirm(plan)
// Ако отговорът липсва: await host.receipt(name, 'route_create', changeId)
```

Показвайте отделно липсващ API, празен списък и отказ. Не приемайте
URL, IP, порт, команда или произволна конфигурация. Не създавайте DNS запис.
При отказ от запазване оставете Core да възстанови предишното състояние;
показвайте резултата от разписката. След `applied` обновете `host.routes`.
Новите записи включват `hostname`; при единствен профил няма избор за смяна.

### CAP27

[Публикуване със собствен домейн](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap27-delegated-domain-publishing):
изисква администратор, `host.provider` и отделно одобрено `host.route_publish`.
Покажете избор на вход, домейн от `publisher.domains`, точен адрес или един
поддомейн според `apex` и `subdomains`, и дестинация от `publisher.profiles`.
Вътрешното име не определя адреса. Не предлагайте стария тестов шаблон като заместител.

```ts
const host = useApplicationHost().administration.host
const publishers = await host.routePublishers(readId)
// След избор на publisher, destination, name и пълно DNS име hostname:
const plan = await host.preview(name, 'route_publish', changeId, destination.id, publisher.service, hostname)
// Сверете точния адрес, вход, цел, профил и ревизия. Само с изрично одобрение:
// await host.apply(plan)
// При pending и независима проверка до 90 s: await host.confirm(plan)
// При прекъсване: await host.receipt(name, 'route_publish', changeId)
```

При `applied` обновете `host.routes`. За смяна на дестинация използвайте
`host.route_change` без нов адрес. Разграничавайте празен каталог, отказ и
липса на поддръжка. DNS и сертификатът трябва вече да водят към одобрения вход.

### G3 — жизнен цикъл на дестинациите

За съществуващ публикуван маршрут с hostname само когато routes() предлага
профил `absent`: покажи отделно „Спри публикацията“ (404, адресът остава
запазен), не го избирай по подразбиране. Използвай обичайния route_change
с profile='absent', Preview → Apply → независима проверка → Confirm.
От absent може да се пусне отново с друг предложен профил. Не създавай
повторно маршрут. При неуспешна проверка не потвърждавай.

Отделно действие за administrator `host.destination_retire` с read
`host.provider`. Наличност само при делегация от издателя.
```ts
// host = useApplicationHost().administration.host
const {entries} = await host.destinationLifecycle(publisher, readId)
// entries: readonly {origin:string, destination:string, kind:'application'|'local'|'lan',
//                    state:'available'|'blocked'|'retired'}[]
const plan = await host.previewDestinationRetirement(publisher, destination, changeId)
// plan: {publisher, origin, destination, kind, state, request_id, plan_id, expires_at}
const status = await host.approveDestinationRetirement(plan) // 'retired' | null
```
По един нов 32-символен малък hex ID, оригинален план до 120 s. Само за
автоматични дестинации. available не доказва здраве или липса на маршрути.
blocked: проверете пакета или мрежовото право. При заетост първо сменете
или спрете всички свързани маршрути. Извеждането е окончателно, НЕ освобождава
име, източник или място. При slot=null е необходима нова подготовка от оператор.
Не подменяйте пакет автоматично. При неясен резултат прочетете статуса
отново без автоматично повторение. Без право не показвайте активни контроли.

### G2 — права за мрежови дестинации

Отделно действие `host.destination_policy` само за administrator с read
`host.provider`. Не е част от `host.destination_define`. Само издатели с
изрично делегирани точни HTTP цели; не се добавят произволни мрежи, URL или
адреси от приложението. Един преглед за една промяна. Основният SDK договор:

```ts
type Target = {kind: 'local'; port: number} | {kind: 'lan'; ip: string; port: number}
// host = useApplicationHost().administration.host
const {entries} = await host.destinationPolicy(publisher, readId)
// entries: readonly {source: Target; enabled: boolean; destination: string|null}[]
const plan = await host.previewDestinationPolicy(publisher, source, enabled, changeId)
// plan: {publisher, source, enabled, destination, request_id, plan_id, expires_at}
const status = await host.approveDestinationPolicy(plan) // 'applied' | null
```

ID: нови 32 малки шестнадесетични символа; предай оригиналния план до 120 s.
Покажи точната цел, новата стойност и името на свързаната дестинация, ако има.
Спирането блокира и съществуващ достъп; включването може да възстанови
достъп през вече публикуван маршрут. При промяна на избора отхвърли плана.
При неясен резултат прочети отново, без автоматично повторение.
При липса на право или делегирани цели не показвай активен контрол.
При управляван режим `destinationOptions` добавя `lan_targets` (списък
от разрешени точни LAN цели, включително празен); не комбинирай адреси
и портове. Не променяй маршрути при настройка на достъпа.

### CAP30 — нова дестинация

Изисква CAP29 и отделно одобрено `host.destination_define`. При липса на
поддръжка, право или свободно място запазете обичайния списък от CAP29.

```ts
const host = useApplicationHost().administration.host
const options = await host.destinationOptions(publisher.service, readId)
// Избор на точно един ред от applications: {kind:'application', module, package, path}
// или {kind:'local', port} от local_ports, или {kind:'lan', ip, port} от lan_ports.
if (options.slot !== null) {
  const plan = await host.previewNewDestination(publisher.service, options.slot, source, name, changeId)
  // Покажете plan.source и името. Само след отделно действие преди изтичането:
  await host.approveDestination(plan)
}
```

Не въвеждайте URL. Мрежовите цели са само за публично съдържание на HTTP
GET /, без препращане на сесии. Промяна на избора отменя прегледа. Имената
и местата са постоянни. Обновете списъците след одобрение; не публикувайте
автоматично. [Граници на политиката](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap30-self-service-http-destinations).

### CAP29 — добавяне на дестинация

Само за `administrator`, с декларирано `host.provider` и отделно одобрено
`host.destination_add`. Изберете издател от CAP27. Всеки нов преглед използва
нов request ID (32 малки шестнадесетични символа). Входът е име, не URL.

```ts
const host = useApplicationHost().administration.host
const rows = await host.destinationOrigins(publisher.service, readId)
// { origin, kind: 'application' | 'local' | 'lan', destination: string | null }
// Избор само от редове с destination === null. Покажете източник, тип и име.
const plan = await host.previewDestination(publisher.service, row.origin, name, changeId)
// След отделно действие преди plan.expires_at (Unix секунди), без копиране на plan:
const result = await host.approveDestination(plan) // 'added' или null при отказ
```

Името е уникално в издателя, 1–48 малки латински букви, цифри и тирета,
започва с буква, без крайно тире, префикс `xn--` или `absent`.
Планът важи до 120 s. При отказ или изтичане направете нов преглед. При
прекъсване проверете списъка отново. Разграничавайте липсваща поддръжка,
липсващо право, празен списък и вече регистрирани цели. След добавяне
обновете списъка, `routePublishers` и `routes`. Регистрацията **не публикува**.
За нов адрес следва отделен CAP27; за съществуващ — `route_change`.

### CAP23.5 — пример за съществуващ доставчик

```ts
const api = useApplicationHost().administration.host
const snapshot = await api.provider('sample', readId) // target, profile, ready, revision
const plan = await api.preview('sample', 'tunnel_connect', requestId, 'connected')
// Покажете target, previous → profile, source_revision, config_sha256 и предупреждението.
// При отделен избор на администратора:
const result = await api.apply(plan)
if (result?.status === 'pending') {
  // Покажете срока result.deadline (Unix секунди) и поискайте проверка на достъпа.
  // Едва след НОВО изрично действие на администратора: await api.confirm(plan)
}
// При прекъсване: await api.receipt('sample', 'tunnel_connect', requestId)
```

Не потвърждавайте автоматично. `pending` не означава окончателен успех.
Пазете оригиналния обект само в паметта; след презареждане проверявайте
разписката, без да повтаряте операцията. Отказът от второто потвърждение не
удължава 90-секундния срок. При `restored` е проверено връщането, при
`unconfirmed` е нужна локална проверка. Статусът на услугата или доставчика
не доказва достъпност от интернет. Не изпращайте адреси, ключове или токени.

## CAP01 resource observations in an administrator route

Локално допълнение от 2026-10-27, без deployment. Administrator route може
изрично да декларира `administration_reads: ["resources.inspect"]` и да използва:

```ts
const view = await useApplicationHost().administration.resources.inspect([
  'storage:private_files_read', 'storage:private_files_transform',
])
```

Това е общият [resource report](APPLICATION_COMMANDS.md#installation-resource-observations-cap01-third-slice)
само за собствената активна инсталация, с максимум 16 различни scopes.
Host изпраща текущите source/build hashes; няма URL, чужда инсталация, secret
или instance ID, избирани от приложението. Core проверява текущия administrator,
login, точния reviewed UI artifact и изрично декларирания read преди наблюдението
и отново след него. Отнемане на човешки или service достъп не връща старите
provider данни. Browser host проверява формата, съответствието на scopes/artifact
и отхвърля неочаквани полета; няма автоматично повторение.

Service grant и човешкият UI достъп са отделни. Read-ът не предоставя grant,
не изпълнява операция и не потвърждава човешко право за бъдеща mutation.
`unknown`, `unavailable`, `required` и `not_evaluated` трябва да се показват
отделно. Operator/kiosk resource discovery не е част от този admin профил.
Няма нов екран или запис в менюто; extension-ът избира presentation-а.

В resource rows `required` е boolean: `false` означава авторски декларирана
optional external зависимост. Това не означава предоставен достъп или работещ
provider. Празен optional device selector не се изпраща като невалиден празен
device ID; required selectors и авторската schema остават задължителни.

## Native classes v1

Вътре в `UiSurface` използвайте същите Core-owned primitives:

- `.ui-stack`, `.ui-row`: grid stack и wrapping action row;
- `.ui-section`: semantic surface, border/radius и host card variant;
- `.ui-field`: label wrapper; първият `span` е label;
- `.ui-control`: native input/select/textarea; `.ui-check`: label + checkbox;
- `.ui-help`, `.ui-error`, `.ui-muted`: помощ, грешка и вторичен текст;
- `.ui-badge`, `.ui-badge--success`, `.ui-badge--warning`: текстови статуси;
- `.ui-table-wrap`, `.ui-table`: локално scrollable semantic table.

Controls запазват native model/events. Формата предоставя labels, validation,
`aria-invalid`, `aria-describedby`, required и error/status text. Статусът не
трябва да разчита само на цвят. Mobile controls са минимум 44 px, focus е видим,
а reduced-motion се управлява от host styles.

Не копирайте CSS реализациите на `.ui-*`; Core ги притежава. Extension stylesheet
е scoped и namespace-нат за собственото layout съдържание. Например responsive
columns с `minmax(0, 1fr)` и gap чрез tokens. Не override-вайте `html`, `body`,
`.ui-shell`, Core menu/dialog selectors или theme variables глобално.

## Read-only CSS tokens v1

| Роля | Tokens |
| --- | --- |
| Surfaces | `--ui-canvas`, `--ui-content`, `--ui-surface`, `--ui-surface-alt`, `--ui-border` |
| Text | `--ui-text`, `--ui-text-secondary`, `--ui-text-muted` |
| Actions | `--ui-accent`, `--ui-accent-text`, `--ui-secondary`, `--ui-secondary-text`, `--ui-danger`, `--ui-danger-text` |
| States | `--ui-success`, `--ui-warning`, `--ui-focus` |
| Type/scale | `--ui-font`, `--ui-font-size`, `--ui-line-height`, `--ui-space`, `--ui-radius-sm`, `--ui-radius-md`, `--ui-radius-lg`, `--ui-control-height` |

Host притежава стойностите, font/assets, light/dark, cleanup и preview precedence.
Extension-ът ги **чете** чрез CSS, не записва нов global theme, не извлича друга
конфигурация и не създава собствен registry. Layout/shell/internal aliases извън
този списък не са v1 extension API. Не hardcode-вайте име/ID на текущата тема.

## Съвместимост и trust boundary

Съществуващите Vue-only compiled пакети, artifact paths, catalog/route guards и
package hashes не се променят или прекомпилират от V7. Legacy CSS продължава да
работи, но hardcoded цветовете не стават автоматично theme-aware. UI migration
се прави поотделно в съответния extension, без промяна на business handlers.

Новите exports и backward-compatible разширения остават под v1. Премахване или
несъвместима промяна на описания интерфейс изисква нов публичен UI major, който
не подменя мълчаливо imports на старите пакети. Нов UI version не означава нов
Application SDK или Device Protocol version.

Compiled UI е **reviewed executable application code**, не security sandbox.
Import allowlist и този supported styling contract не могат да направят
произволен JavaScript/CSS безопасен. Theme ZIP остава отделният декларативен
договор без executable CSS/JS. UI primitive не предоставя/отменя permissions;
реалните операции продължават през съществуващата Core/backend граница.

## Проверки и следващ gate

CAP11 добавя `useApplicationHost().files` в `@platform/application-ui/v1`: bounded
raw upload chunks, resume/status/finalize, metadata, проверено streaming download,
временни връзки и optional image jobs. Browser route трябва изрично да декларира
човешките файлови права; това не предоставя service authority. UI/presentation
major не се променя. [Договор и reference consumer](APPLICATION_FILES.md).

V7 reference ZIP минава през истинския validator/compiler и се зарежда с
действителния hashed public module през съществуващия frontend compiled loader.
Двете themes и legacy adapter използват един и същ compiled artifact.
[Отчет](THEME_PLATFORM_V2_V7_REPORT.md). Live installed-package/upgrade/recovery
приемането е V8; не се подразбира от локални unit/browser проверки.
