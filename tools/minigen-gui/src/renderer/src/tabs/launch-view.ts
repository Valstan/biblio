/**
 * Режим запуска агента (промт КАРМАНА #283, полоса 1).
 *
 * Заказ владельца (30.11, голосом): «один десктоп и много сессий — переключатель,
 * замер памяти, круговорот». Три способа запустить агента **уже есть** — их
 * свели в один переключатель:
 *
 * 1. **свой десктоп** — `mcode-project-start.ps1 -Project <слаг>`: свой рабочий
 *    каталог, свои сессии, свой ярлык; цена — целый экземпляр приложения;
 * 2. **вкладка внутри «МиниГена»** — чат с агентом в окне программы, без
 *    десктопа Минимакса (заказ владельца 28.11);
 * 3. **вовсе без окна** — `mcode exec` из командной строки.
 *
 * ⚠️ **Где живёт выбор** — на машине, а не в репозитории: режим области — в
 * машинном конфиге областей (`mcode-project-areas.json`), режим по умолчанию —
 * в настройках программы. На другом компьютере у владельца должны быть **свои**
 * локальные области (канон 27.11) ⇒ в публичный репозиторий едет только код и
 * правила.
 *
 * ⚠️ **Смена режима — операция с работающим агентом.** Порядок всегда один:
 * остановить прежнее → поднять новое → сохранить переписку и ожидание. Иначе
 * агент останется без входа (токен протухнет ⇒ «вендор ответил 401»).
 *
 * Вынесено в отдельный модуль, чтобы правила проверялись приёмкой, а не глазами.
 */

/** Значения режимов — **те же**, что знает ядро (`minigen_agent_chats.MODES`). */
export const LAUNCH_VALUES = ['desktop', 'tab', 'headless'] as const

export type LaunchMode = (typeof LAUNCH_VALUES)[number]

/** Режим по умолчанию, если область своего не объявила. */
export const LAUNCH_DEFAULT: LaunchMode = 'desktop'

/** Человеческие имена режимов — одни и те же в окне, в журнале и в отчёте. */
export const LAUNCH_LABELS: Record<LaunchMode, string> = {
  desktop: 'свой десктоп',
  tab: 'вкладка в «МиниГене»',
  headless: 'без окна'
}

/** Что значит режим — словами (подсказка в окне). */
export const LAUNCH_HINTS: Record<LaunchMode, string> = {
  desktop:
    'Свой десктоп MiniMax Code: своя рабочая папка, свои сессии, свой ярлык. ' +
    'Цена — целый экземпляр приложения на агента',
  tab:
    'Сессия-вкладка внутри окна «МиниГена»: чат с агентом здесь, десктоп ' +
    'Минимакса не нужен',
  headless:
    'Вовсе без окна: `mcode exec` из командной строки. Переписку ведёт «МиниГен»'
}

/** Пункт переключателя в окне. */
export interface LaunchOption {
  value: LaunchMode
  label: string
  hint: string
}

/** Ровно три пункта — в порядке владельца. */
export const LAUNCH_OPTIONS: readonly LaunchOption[] = LAUNCH_VALUES.map((value) => ({
  value,
  label: LAUNCH_LABELS[value],
  hint: LAUNCH_HINTS[value]
}))

/** Поле «по умолчанию» в переключателе (не режим, а отказ от выбора). */
export const LAUNCH_INHERIT = ''

/** Область с её режимом запуска (значения приходят из моста). */
export interface LaunchArea {
  /** Режим, объявленный областью (пусто — по умолчанию). */
  launch?: string
  /** Действующий режим (мост его уже посчитал). */
  launchEffective?: string
  /** Действующий режим словами. */
  launchTitle?: string
}

/** Значение режима — каноническое (пустое и «auto» ⇒ режим по умолчанию). */
export function normalizeLaunchMode(value: unknown): LaunchMode {
  const text = String(value ?? '').trim().toLowerCase()
  if (!text || text === 'auto' || text === 'default') return LAUNCH_DEFAULT
  return (LAUNCH_VALUES as readonly string[]).includes(text)
    ? (text as LaunchMode)
    : LAUNCH_DEFAULT
}

/** Имя режима словами. */
export function launchLabel(mode: unknown): string {
  return LAUNCH_LABELS[normalizeLaunchMode(mode)]
}

/** Подсказка режима (что он значит). */
export function launchHint(mode: unknown): string {
  return LAUNCH_HINTS[normalizeLaunchMode(mode)]
}

/**
 * Действующий режим области: её собственный, иначе общий.
 *
 * ⚠️ Режим области важнее общего: объявила — значит её.
 */
export function launchModeOfArea(area: LaunchArea | null | undefined,
                                 defaultMode?: unknown): LaunchMode {
  const own = String(area?.launch ?? '').trim().toLowerCase()
  if ((LAUNCH_VALUES as readonly string[]).includes(own)) return own as LaunchMode
  const effective = String(area?.launchEffective ?? '').trim().toLowerCase()
  if ((LAUNCH_VALUES as readonly string[]).includes(effective)) {
    return effective as LaunchMode
  }
  return normalizeLaunchMode(defaultMode)
}

/** Подпись режима области (с учётом её собственного выбора). */
export function launchLabelOfArea(area: LaunchArea | null | undefined,
                                 defaultMode?: unknown): string {
  const title = String(area?.launchTitle ?? '').trim()
  if (title) return title
  return launchLabel(launchModeOfArea(area, defaultMode))
}

/** Область объявила режим сама (а не получила общий). */
export function launchExplicit(area: LaunchArea | null | undefined): boolean {
  const own = String(area?.launch ?? '').trim().toLowerCase()
  return (LAUNCH_VALUES as readonly string[]).includes(own)
}

/**
 * Нужно ли останавливать прежнее при смене режима.
 *
 * ⚠️ Даже если режим **тот же**: смена режима — это перезапуск агента
 * (прежний десктоп закрыть, новый поднять). Но если режим не меняется и
 * агент уже работает в нём — трогать нечего.
 */
export function modeChangeNeedsStop(current: unknown, next: unknown): boolean {
  return normalizeLaunchMode(current) !== normalizeLaunchMode(next)
}

/**
 * Что сказать владельцу перед сменой режима.
 *
 * ⚠️ В подтверждении обязано быть сказано, что **прежний десктоп остановится**
 * и что переписка сохранится: иначе владелец не понимает, что происходит с
 * его агентом.
 */
export function launchConfirmText(title: string, current: unknown, next: unknown): string {
  const from = launchLabel(current)
  const to = launchLabel(next)
  const lines = [
    `Перевести «${title}» в режим «${to}»?`,
    '',
    `Сейчас: ${from}.`,
    'Прежнее будет остановлено, новое поднято.',
    'Переписка и ожидающее подтверждение сохранятся — агент продолжит с того же места.'
  ]
  if (normalizeLaunchMode(current) === 'desktop') {
    lines.push('Старый десктоп закроется: лишних процессов не останется.')
  }
  return lines.join('\n')
}

/** Ответ моста на смену режима. */
export interface LaunchSwitchResult {
  ok?: boolean
  error?: string
  mode?: string
  title?: string
  previous?: string
  previous_title?: string
}

/** Отказал ли мост (отказ обязан быть виден — иначе клик выглядит пустым). */
export function launchSwitchFailed(res: LaunchSwitchResult | null | undefined): boolean {
  return Boolean(String(res?.error ?? '').trim())
}

/** Что сказать в окне после смены режима. */
export function launchSwitchNote(res: LaunchSwitchResult | null | undefined): string {
  const error = String(res?.error ?? '').trim()
  if (error) return `режим не переключился: ${error}`
  const title = String(res?.title ?? '').trim()
  const previous = String(res?.previous_title ?? '').trim()
  if (title && previous) return `режим запуска: ${previous} → ${title}`
  if (title) return `режим запуска: ${title}`
  return 'режим запуска переключён'
}
