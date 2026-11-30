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
 * ⚠️ **Мерж и выкладка — решение владельца.** Кнопка «Слить» в строке PR
 * есть, но нажимает её **человек**: автоматического мержа нет и не будет.
 * Кнопка активна только у PR круга с зелёным CI; у остальных она неактивна,
 * а рядом — причина почему. Кнопки «закрыть» нет: закрывать PR программа
 * не умеет и не учится.
 */

import type { ReviewItem, ReviewMergeResult, ReviewQueue } from '@shared/types'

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
  /** можно ли слить по словам GitHub */
  mergeable: string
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
 * ⚠️ Дата приходит из GitHub строкой ISO (время — UTC), поэтому разбираем
 * первые десять символов: подробности до минуты владельцу тут не нужны.
 */
export function createdLabel(createdAt: string): string {
  const value = (createdAt || '').trim()
  if (value.length < 10) return DASH
  const parts = value.slice(0, 10).split('-')
  if (parts.length !== 3) return DASH
  return `${parts[2]}.${parts[1]}.${parts[0]}`
}

/** Мержится ли PR по словам GitHub: «сливается» / «конфликт» / «—». */
export function mergeableLabel(mergeable: string): string {
  switch ((mergeable || '').trim().toUpperCase()) {
    case 'MERGEABLE':
      return 'сливается'
    case 'CONFLICTING':
      return 'конфликт'
    default:
      return DASH
  }
}

/** Имена проверок: «build, panel» (нет — «—»). */
export function checksLabel(ci: { name: string }[] | undefined): string {
  if (!ci || ci.length === 0) return DASH
  return ci.map((item) => item.name).join(', ')
}

/** Строка очереди из PR моста. */
export function reviewRow(item: ReviewItem): ReviewRow {
  const ready = item.ready_to_merge === true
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
    mergeable: mergeableLabel(item.mergeable)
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
  /** зелёный CI и есть хоть одна проверка */
  ready_to_merge: boolean
  /** репозиторий */
  repo: string
  /** номер PR */
  number: number
}

/**
 * Почему PR нельзя слить (по состоянию проверок).
 *
 * ⚠️ Честная причина, а не «нельзя»: владелец должен видеть, что мешает.
 */
export function mergeBlockedReason(item: MergeTarget | undefined): string {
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
 * ⚠️ Активна только у PR круга с **зелёным CI**: у остальных — причина
 * рядом с кнопкой. Репозиторий из круга проверяет мост: он и откажет с
 * причиной, если репозиторий чужой.
 */
export function mergeButton(item: MergeTarget | undefined): MergeButton {
  if (item?.ready_to_merge === true) {
    return { label: MERGE_LABEL, enabled: true, hint: '' }
  }
  return { label: MERGE_LABEL, enabled: false, hint: mergeBlockedReason(item) }
}

/** Подтверждение мержа (шаг 2): что именно сливаем. */
export function mergeConfirmText(item: MergeTarget | undefined): string {
  const repo = (item?.repo || '').trim() || '—'
  const number = item?.number ?? 0
  return `Слить PR #${number} (${repo})? Мерж — squash, ветку сносит человек руками.`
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
 * понять, что именно мешает.
 */
export function mergeResult(result: ReviewMergeResult | null): MergeState {
  if (result?.merged) {
    return { status: 'done', text: MERGE_OK_TEXT, url: result.pr?.url ?? '' }
  }
  const reason = (result?.error || '').trim() || 'причина неизвестна'
  return { status: 'failed', text: `${MERGE_FAIL_PREFIX} ${reason}`, url: '' }
}
