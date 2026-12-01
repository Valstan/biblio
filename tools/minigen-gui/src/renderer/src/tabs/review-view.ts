/**
 * Логика вкладки «На проверку» — чистая, без React и без сети.
 *
 * Здесь то, что показывает окно: сводка по очереди, строки PR и подписи.
 * Всё это проверяется тестом (`tests/review-view.test.ts`) — правило
 * владельца: приёмка правилом, а не «на глаз».
 *
 * ⚠️ Никаких выдуманных данных: чего нет — показываем «—», а не догадку.
 * Пустая очередь — пустая таблица и честное «очередь пуста», а не ошибка.
 *
 * ⚠️ **Правда важнее «почти правды»** (промт КАРМАНА #392). Раньше подпись
 * «сливается» стояла за `mergeable = MERGEABLE` — то есть за «можно слить» —
 * и владелец читал её как «PR сливается». Слитый PR при этом просто исчезал
 * из очереди, а конфликтный с зелёным CI выглядел «готовым к мержу».
 * Теперь у PR три **разные** вещи, и их нельзя путать:
 *
 * - **состояние** — «открыт» / «слито» / «закрыт»;
 * - **состояние слияния** — «можно слить» / «конфликт» / «заблокировано» / …;
 * - **готовность** — зелёный CI **по выводу проверок** и слиянию ничто не
 *   мешает.
 *
 * ⚠️ **Мерж и выкладка — решение владельца.** Кнопка «Слить» в строке PR
 * есть, но нажимает её **человек**: автоматического мержа нет и не будет.
 * Кнопка активна только у PR круга, который действительно готов; у остальных
 * она неактивна, а рядом — причина почему. Кнопки «закрыть» нет: закрывать PR
 * программа не умеет и не учится.
 */

import type { ReviewItem, ReviewMerged, ReviewMergeResult, ReviewQueue } from '@shared/types'

/** Тон подписи: цвет чипа в окне. */
export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'muted'

/** Значок «нет данных» — тот же, что в остальном окне. */
const DASH = '—'

/** Строка PR для таблицы. */
export interface ReviewRow {
  /** раздел КАРМАНА (проект круга) */
  project: string
  /** репозиторий */
  repo: string
  /** номер PR */
  number: number
  /** номер PR со знаком («#146») */
  pr: string
  /** тема PR */
  title: string
  /** состояние проверок словами («зелёный») */
  ci: string
  /** тон состояния проверок */
  ciTone: Tone
  /** проверки по именам («build, panel» или «—») */
  checks: string
  /** пометка промта КАРМАНА («#205» или «—») */
  prompt: string
  /** готов ли к мержу («да» / «нет») */
  ready: string
  /** тон готовности */
  readyTone: Tone
  /** когда создан («07.11.2026») */
  created: string
  /** состояние PR словами («открыт» / «слито») */
  state: string
  /** тон состояния PR */
  stateTone: Tone
  /** состояние слияния словами («можно слить» / «конфликт») */
  merge: string
  /** тон состояния слияния */
  mergeTone: Tone
  /** причина словами (пусто — мешающих причин нет) */
  mergeReason: string
  /** конфликт с файлами («конфликт с main: docs/SESSION_HANDOFF.md») */
  conflict: string
}

/** Тон состояния проверок: «зелёный» — норма, «красный» — тревога. */
export function ciTone(state: string): Tone {
  switch ((state || '').trim()) {
    case 'зелёный':
      return 'ok'
    case 'красный':
      return 'bad'
    case 'ждёт':
      return 'warn'
    default:
      return 'muted'
  }
}

/** Пометка промта КАРМАНА: «#205» (нет — «—»). */
export function promptLabel(promptId: number, hasPrompt = true): string {
  if (!hasPrompt || !promptId) return DASH
  return `#${promptId}`
}

/**
 * Когда создан PR — словами: «07.11.2026».
 *
 * ⚠️ Дата приходит от GitHub строкой ISO (время — UTC), поэтому разбираем
 * первые десять символов: подробности до минуты владельцу тут не нужны.
 */
export function createdLabel(createdAt: string): string {
  const value = (createdAt || '').trim()
  if (value.length < 10) return DASH
  const parts = value.slice(0, 10).split('-')
  if (parts.length !== 3) return DASH
  return `${parts[2]}.${parts[1]}.${parts[0]}`
}

/**
 * Состояние PR словами: «открыт» / «слито» / «закрыт».
 *
 * ⚠️ Раньше состояния «слито» у панели не было вовсе ⇒ слитый PR выглядел
 * так же, как открытый (промт КАРМАНА #392).
 */
export function stateLabel(item: { state?: string; state_label?: string } | undefined): string {
  const ready = (item?.state_label || '').trim()
  if (ready) return ready
  switch ((item?.state || '').trim().toUpperCase()) {
    case 'MERGED':
      return 'слито'
    case 'CLOSED':
      return 'закрыт'
    case 'OPEN':
      return 'открыт'
    default:
      return DASH
  }
}

/** Тон состояния PR: «слито» — норма, «закрыт» — тихо. */
export function stateTone(label: string): Tone {
  switch ((label || '').trim()) {
    case 'открыт':
      return 'info'
    case 'слито':
      return 'ok'
    default:
      return 'muted'
  }
}

/**
 * Состояние слияния словами: «можно слить» / «конфликт» / «заблокировано».
 *
 * ⚠️ **Никогда не пишем «сливается»**: это значило бы «PR сейчас сливается»,
 * а на деле — «слить можно». Слияние и «можно слить» — разные вещи.
 */
export function mergeStateLabel(item: { merge_state?: string; mergeable?: string } | undefined): string {
  const state = (item?.merge_state || '').trim()
  if (state) return state
  switch ((item?.mergeable || '').trim().toUpperCase()) {
    case 'MERGEABLE':
      return 'можно слить'
    case 'CONFLICTING':
      return 'конфликт'
    default:
      return DASH
  }
}

/** Тон состояния слияния: «можно слить» — норма, «конфликт» — тревога. */
export function mergeTone(label: string): Tone {
  switch ((label || '').trim()) {
    case 'можно слить':
      return 'ok'
    case 'конфликт':
    case 'заблокировано':
      return 'bad'
    case 'отстаёт':
    case 'неизвестно':
    case 'нестабильно':
      return 'warn'
    default:
      return 'muted'
  }
}

/**
 * Конфликт — словами и, если мост смог посчитать, списком файлов:
 * «конфликт с main: docs/SESSION_HANDOFF.md».
 *
 * ⚠️ Сырая строка GitHub («the merge commit cannot be cleanly created»)
 * владельцу ничего не говорит — он не знает, что делать. Файлы — когда
 * технически доступно (считает мост через `git merge-tree`).
 */
export function conflictLabel(item: ReviewItem | undefined): string {
  if (!item) return ''
  if (mergeStateLabel(item) !== 'конфликт') return ''
  const base = (item.base || '').trim() || 'main'
  const files = (item.conflict_files || []).filter((file) => !!file)
  if (!files.length) return `конфликт с ${base}`
  return `конфликт с ${base}: ${files.join(', ')}`
}

/** Имена проверок: «build, panel» (нет — «—»). */
export function checksLabel(ci: { name: string }[] | undefined): string {
  if (!ci || ci.length === 0) return DASH
  return ci.map((item) => item.name).join(', ')
}

/** Строка очереди из PR моста. */
export function reviewRow(item: ReviewItem): ReviewRow {
  const ready = item.ready_to_merge === true
  const state = stateLabel(item)
  const merge = mergeStateLabel(item)
  return {
    project: item.project || DASH,
    repo: item.repo || DASH,
    number: item.number ?? 0,
    pr: item.number ? `#${item.number}` : DASH,
    title: item.title || DASH,
    ci: item.ci_state || DASH,
    ciTone: ciTone(item.ci_state),
    checks: checksLabel(item.ci),
    prompt: promptLabel(item.prompt_id, item.has_prompt),
    ready: ready ? 'да' : 'нет',
    readyTone: ready ? 'ok' : 'muted',
    created: createdLabel(item.created_at),
    state,
    stateTone: stateTone(state),
    merge,
    mergeTone: mergeTone(merge),
    mergeReason: (item.merge_reason || '').trim(),
    conflict: conflictLabel(item)
  }
}

/** Строки очереди (готовые к мержу — сверху: их так и сортирует мост). */
export function reviewRows(queue: ReviewQueue | null): ReviewRow[] {
  if (!queue) return []
  return (queue.items ?? []).map(reviewRow)
}

/**
 * Сводка очереди: «готово к мержу: 2 · всего открытых PR: 5».
 *
 * ⚠️ Пустой ответ моста — честные слова, а не нули из воздуха.
 */
export function reviewSummary(queue: ReviewQueue | null): string {
  if (!queue) return 'очередь не спросили'
  const ready = queue.ready ?? 0
  const total = queue.total ?? (queue.items ?? []).length
  return `готово к мержу: ${ready} · всего открытых PR: ${total}`
}

/** Тон сводки: есть готовые — норма, пусто —muted. */
export function reviewTone(queue: ReviewQueue | null): Tone {
  if (!queue) return 'bad'
  return (queue.ready ?? 0) > 0 ? 'ok' : 'muted'
}

/** Пояснения моста: что не прочитан и чем кончилось. */
export function reviewNotes(queue: ReviewQueue | null): string[] {
  if (!queue) return []
  const out = (queue.notes ?? []).filter((note) => !!note)
  for (const record of queue.unreadable ?? []) {
    const text = `${record.project}: репозиторий не прочитан (${record.reason})`
    if (!out.includes(text)) out.push(text)
  }
  return out
}

/**
 * Свежесть снимка очереди — словами: «обновлено 12 с назад».
 *
 * ⚠️ Панель — единственное место, где владелец видит очередь мёржей: он
 * должен видеть и **свежесть** этих данных (промт КАРМАНА #392).
 */
export function queueFreshness(queue: ReviewQueue | null): string {
  if (!queue) return ''
  const age = queue.age ?? 0
  if (queue.refreshing) return 'обновляется…'
  if (!queue.at) return ''
  if (age < 60) return `обновлено ${age} с назад`
  const minutes = Math.round(age / 60)
  return `обновлено ${minutes} мин назад`
}

/** Слитые PR — строки блока «Слито». */
export function mergedRows(queue: ReviewQueue | null): ReviewMerged[] {
  if (!queue) return []
  return (queue.merged ?? []).filter((item) => !!item)
}

/* ─────────────────────────────────────────────── слияние PR (кнопка владельца) */

/** Тексты кнопки мержа — их видит владелец. */
export const MERGE_LABEL = 'Слить'
export const MERGE_CONFIRM_LABEL = 'Точно?'
export const MERGE_OK_TEXT = 'Слито'
export const MERGE_FAIL_PREFIX = 'Не слилось:'

/** Кнопка «Слить» в строке PR. */
export interface MergeButton {
  /** надпись на кнопке */
  label: string
  /** можно ли нажать */
  enabled: boolean
  /** почему нельзя (пусто — можно) */
  hint: string
}

/**
 * Данные PR, нужные кнопке «Слить».
 *
 * ⚠️ Имена полей — как у моста (`ReviewItem`): так логика кнопки работает и
 * со строкой очереди, и с элементом моста.
 */
export interface MergeTarget {
  /** состояние проверок словами («зелёный») */
  ci_state: string
  /** зелёный CI по выводу проверок и слиянию ничего не мешает */
  ready_to_merge: boolean
  /** причина, почему не готов (пусто — готов) */
  ready_reason?: string
  /** состояние слияния словами */
  merge_state?: string
  /** репозиторий */
  repo: string
  /** номер PR */
  number: number
  /** ветка, в которую вольётся PR («main») */
  base?: string
}

/**
 * Почему PR нельзя слить — словами.
 *
 * ⚠️ Сначала — причина от моста (`ready_reason`): она знает про конфликт,
 * блокировку правилами и отставание ветки. Ответ про проверки CI — запасной
 * вариант, когда моста не слышно.
 */
export function mergeBlockedReason(item: MergeTarget | undefined): string {
  const reason = (item?.ready_reason || '').trim()
  if (reason) return reason
  switch ((item?.ci_state || '').trim()) {
    case 'красный':
      return 'проверки CI красные — сначала почините'
    case 'нет проверок':
      return 'у PR нет проверок CI'
    case 'ждёт':
      return 'проверки CI ещё идут'
    default:
      return 'CI не зелёный — мёржить нельзя'
  }
}

/**
 * Кнопка «Слить» для строки PR.
 *
 * ⚠️ Активна только у PR круга, который **действительно готов**: зелёный CI
 * по выводу проверок **и** состояние слияния без препятствий. Конфликтный PR
 * с зелёным CI кнопку не получает (промт КАРМАНА #392). Репозиторий из круга
 * проверяет мост: он и откажет с причиной, если репозиторий чужой.
 */
export function mergeButton(item: MergeTarget | undefined): MergeButton {
  if (item?.ready_to_merge === true) {
    return { label: MERGE_LABEL, enabled: true, hint: '' }
  }
  return { label: MERGE_LABEL, enabled: false, hint: mergeBlockedReason(item) }
}

/**
 * Подтверждение мержа (шаг 2): что **именно** сливаем и что будет после.
 *
 * ⚠️ Заказ владельца (01.12, промт КАРМАНА #511): «я не понимаю, что такое
 * „слить“ — это всё-таки смержить или что». Поэтому текст говорит прямо:
 * **влить PR в ветку `main` репозитория X**, после этого PR закроется, ветка
 * останется на GitHub, и мерж — решение владельца.
 */
export function mergeConfirmText(item: MergeTarget | undefined): string {
  const repo = (item?.repo || '').trim() || '—'
  const number = item?.number ?? 0
  const base = (item?.base || '').trim() || 'main'
  return (
    `Слить PR #${number} (${repo})?\n\n` +
    `Что будет: PR #${number} вольётся в «${base}» репозитория ${repo} ` +
    'одним коммитом (squash). После этого PR закроется, а его ветка останется ' +
    'на GitHub — снести её должен человек.\n\n' +
    'Мерж и выкладка — решение владельца.'
  )
}

/** Ключ строки PR в карте состояний мержа. */
export function mergeKey(item: MergeTarget | undefined): string {
  return `${(item?.repo || '').trim()}:${item?.number ?? 0}`
}

/** Состояние кнопки мержа. */
export type MergeStatus = 'idle' | 'confirm' | 'busy' | 'done' | 'failed'

/** Что показывать рядом с кнопкой мержа. */
export interface MergeState {
  status: MergeStatus
  /** текст словами (причина отказа или итог) */
  text: string
  /** ссылка на PR (после мержа) */
  url: string
  /** исходный текст GitHub (для незнакомых отказов) */
  detail?: string
}

/** Мерж ещё не начат. */
export function mergeIdle(): MergeState {
  return { status: 'idle', text: '', url: '' }
}

/** Мерж ждёт подтверждения (шаг 2). */
export function mergeConfirm(item: ReviewItem): MergeState {
  return { status: 'confirm', text: mergeConfirmText(item), url: '' }
}

/** Мерж идёт. */
export function mergeBusy(): MergeState {
  return { status: 'busy', text: 'сливаю…', url: '' }
}

/**
 * Итог мержа: «Слито» со ссылкой на PR или причина отказа.
 *
 * ⚠️ Отказ — это причина словами, а не «не получилось»: владелец должен
 * понять, что именно мешает. Исходная строка GitHub (если мост её вернул)
 * показывается рядом мелким шрифтом — как деталь, а не как причина.
 */
export function mergeResult(result: ReviewMergeResult | null): MergeState {
  if (result?.merged) {
    return { status: 'done', text: MERGE_OK_TEXT, url: result.pr?.url ?? '' }
  }
  const reason = (result?.error || '').trim() || 'причина неизвестна'
  const detail = (result?.detail || '').trim()
  return { status: 'failed', text: `${MERGE_FAIL_PREFIX} ${reason}`, url: '', detail }
}
