/**
 * Логика вкладки «ТИК-ТАК» — чистая, без React и без сети.
 *
 * ТИК-ТАК — круглосуточный планировщик работы агентов (решение владельца
 * D-274): у каждой цели свой интервал («5m»/«10m»/«1h»/«1d»), свой промт и
 * свои правила (тихие часы, лимит вызовов в час, джиттер).
 *
 * Здесь то, что показывает окно: строки целей, состояние службы (жив или
 * молчит), последний пульс, решение адаптации («частота снижена: мало
 * памяти») и журнал последних тиков. Всё это проверяется тестом
 * (`tests/tiktak-view.test.ts`) — приёмка правилом, а не «на глаз».
 *
 * ⚠️ Никаких выдуманных данных: чего нет — показываем «—» или «нет данных»,
 * а не догадку. Пустой снимок — пустые таблицы и честное «состояние ещё не
 * прочитано», а не ошибка.
 */

import type {
  TickExperienceNote,
  TickJournalEntry,
  TickPlan,
  TickService,
  TickSettings,
  TickStatus,
  TickTarget
} from '@shared/types'

/** Тон подписи: цвет чипа в окне. */
export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'muted'

/** Значок «нет данных» — тот же, что в остальном окне. */
const DASH = '—'

/**
 * Строка цели для таблицы.
 *
 * ⚠️ Промт показываем **как есть**: правка промта — главное, ради чего
 * управляющему нужен доступ к планировщику (заказ владельца).
 */
export interface TickTargetRow {
  name: string
  area: string
  /** интервал словами («10m», «1h») */
  interval: string
  enabled: boolean
  tone: Tone
  /** промт цели */
  message: string
  /** тихие часы (пусто — их нет) */
  quietHours: string
  /** лимит вызовов в час (0 — неизвестно) */
  maxPerHour: number
}

/** Строка журнала тиков. */
export interface TickJournalRow {
  key: string
  /** когда (словами, как в базе) */
  at: string
  target: string
  area: string
  /** что произошло — словами */
  action: string
  tone: Tone
  /** почему (словами) */
  why: string
  sent: boolean
  /** причина снижения частоты (если была) */
  planWhy: string
}

/** Строка накопленного опыта. */
export interface TickExperienceRow {
  key: string
  at: string
  text: string
  target: string
  outcome: string
  tone: Tone
}

/**
 * Строки целей — по данным `tick.get`.
 *
 * ⚠️ Пустой снимок — пустые строки, а не «одна цель с пустым именем».
 */
export function targetRows(settings: TickSettings | null): TickTargetRow[] {
  return (settings?.targets ?? []).map((target: TickTarget) => ({
    name: target.name || DASH,
    area: target.area || DASH,
    interval: target.intervalLabel || target.interval || DASH,
    enabled: !!target.enabled,
    tone: target.enabled ? 'ok' : 'muted',
    message: target.message || '',
    quietHours: target.quietHours || '',
    maxPerHour: Number(target.maxPerHour ?? 0)
  }))
}

/** Сколько целей включено — для сводки в окне. */
export function enabledCount(settings: TickSettings | null): number {
  return (settings?.targets ?? []).filter((target) => !!target.enabled).length
}

/**
 * Состояние службы — словами.
 *
 * ⚠️ Молчание — это **не** «всё хорошо»: планировщик молчит, когда он не
 * идёт, и об этом надо сказать прямо.
 */
export function serviceLabel(service: TickService | null | undefined): string {
  if (!service) return 'состояние ещё не прочитано'
  const state = (service.state || '').trim()
  if (!state) return 'состояние ещё не прочитано'
  return state
}

/** Тон состояния службы: жив — норма, молчит — смотрим. */
export function serviceTone(service: TickService | null | undefined): Tone {
  if (!service) return 'muted'
  if (service.alive) return 'ok'
  if ((service.state || '').trim() === 'не работал') return 'muted'
  return 'warn'
}

/**
 * Пульс — словами: «пульс: 01.12 21:40 (12 с назад)».
 *
 * ⚠️ Пульса нет — «пульса нет», а не «молчит»: разные вещи (планировщик
 * ещё не работал — или работал и замолчал).
 */
export function pulseLabel(service: TickService | null | undefined): string {
  if (!service) return DASH
  const at = (service.at || '').trim()
  if (!at) return 'пульса нет'
  const age = Number(service.ageSeconds ?? 0)
  return `пульс: ${at} (${age} с назад)`
}

/**
 * Решение адаптации — словами.
 *
 * ⚠️ Пусто — «обычный режим», а не молчание: владелец должен видеть, что
 * планировщик ни на что не подстроился.
 */
export function planLabel(plan: TickPlan | null | undefined): string {
  if (!plan) return 'нет данных'
  const why = (plan.why || '').trim()
  if (why) return why
  const mode = (plan.mode || '').trim()
  if (!mode) return 'нет данных'
  return `режим: ${mode}`
}

/** Тон решения адаптации: снизили частоту — смотрим, обычный режим — норма. */
export function planTone(plan: TickPlan | null | undefined): Tone {
  if (!plan) return 'muted'
  if ((plan.why || '').trim()) return 'warn'
  return 'ok'
}

/** Что произошло в тике — словами. */
export function actionLabel(action: string | undefined): string {
  switch ((action || '').trim()) {
    case 'sent':
      return 'разбудил'
    case 'skipped':
      return 'пропустил'
    case 'error':
      return 'сбой'
    default:
      return DASH
  }
}

/** Тон действия: разбудил — норма, сбой — плохо, пропустил — смотрим. */
export function actionTone(action: string | undefined): Tone {
  switch ((action || '').trim()) {
    case 'sent':
      return 'ok'
    case 'error':
      return 'bad'
    case 'skipped':
      return 'warn'
    default:
      return 'muted'
  }
}

/** Строки журнала — новые сверху. */
export function journalRows(status: TickStatus | null): TickJournalRow[] {
  return (status?.journal ?? []).map((entry: TickJournalEntry) => ({
    key: entry.key,
    at: entry.at || DASH,
    target: entry.target || DASH,
    area: entry.area || '',
    action: actionLabel(entry.action),
    tone: actionTone(entry.action),
    why: entry.why || '',
    sent: !!entry.sent,
    planWhy: entry.planWhy || ''
  }))
}

/** Сколько тиков в журнале было удачных — для сводки. */
export function sentCount(status: TickStatus | null): number {
  return (status?.journal ?? []).filter((entry) => !!entry.sent).length
}

/** Строки накопленного опыта — новые сверху. */
export function experienceRows(status: TickStatus | null): TickExperienceRow[] {
  return (status?.experience ?? []).map((note: TickExperienceNote) => ({
    key: note.key,
    at: note.at || DASH,
    text: note.text || '',
    target: note.target || '',
    outcome: note.outcome || '',
    tone: outcomeTone(note.outcome)
  }))
}

/**
 * Тон заметки об опыте.
 *
 * ⚠️ «Не сработало» — это **не** провал: это знание. Значит, тон — «смотрим»,
 * а не «плохо».
 */
export function outcomeTone(outcome: string | undefined): Tone {
  const word = (outcome || '').trim().toLowerCase()
  if (!word) return 'muted'
  if (word.includes('не сработало') || word.includes('плохо')) return 'warn'
  if (word.includes('сработало')) return 'ok'
  return 'info'
}

/**
 * Сводка настроек — одной строкой.
 *
 * ⚠️ Выключенная служба говорится прямо: иначе владелец не поймёт, почему
 * никого не будят.
 */
export function settingsSummary(settings: TickSettings | null): string {
  if (!settings) return 'настройки ещё не прочитаны'
  const targets = settings.targets ?? []
  const on = enabledCount(settings)
  const service = settings.enabled ? 'служба включена' : 'служба выключена'
  return `${service} · целей: ${on} из ${targets.length} · адаптация: ${
    settings.adaptive ? 'включена' : 'выключена'
  }`
}

/**
 * Проверка промта цели — перед записью.
 *
 * ⚠️ Пустой промт — это «будим и молчим»: агент получит пустую команду.
 * Поэтому такое говорим прямо, а не молча пишем.
 */
export function promptProblem(message: string | undefined): string {
  const text = (message || '').trim()
  if (!text) return 'промт пуст — агент получит пустую команду'
  if (text.length > 4000) return 'промт слишком длинный (больше 4000 знаков)'
  return ''
}
