/**
 * Логика вкладки «Сутки» — чистая, без React и без сети.
 *
 * Вкладка отвечает владельцу на вопросы про промт КАРМАНА #432: «кто работал
 * за прошедшие сутки, а кто молчал» и «какие проекты не обслуживались».
 *
 * Здесь то, что показывает окно: сводка, строки агентов, строки заданий,
 * списки «молчали» и «не обслуживались», окно сбора. Всё это проверяется
 * тестом (`tests/day-view.test.ts`) — правило владельца: приёмка правилом, а
 * не «на глаз».
 *
 * ⚠️ Никаких выдуманных данных: чего нет — показываем «—» или «нет данных»,
 * а не догадку. Пустой снимок — пустые таблицы и честное «сводку ещё не
 * собрали», а не ошибка.
 */

import type {
  DayAgent,
  DaySnapshot,
  DaySource,
  DayTask,
  DayUnwatched
} from '@shared/types'
import { formatDateTime } from '../time'

/** Тон подписи: цвет чипа в окне. */
export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'muted'

/** Значок «нет данных» — тот же, что в остальном окне. */
const DASH = '—'

/** Окна, которые вкладка предлагает переключать (те же, что у моста). */
export const WINDOW_CHOICES: { hours: number; label: string }[] = [
  { hours: 6, label: '6 часов' },
  { hours: 12, label: '12 часов' },
  { hours: 24, label: 'сутки' },
  { hours: 48, label: 'двое суток' },
  { hours: 72, label: 'трое суток' },
  { hours: 168, label: 'неделя' }
]

/**
 * Название окна словами.
 *
 * ⚠️ Неизвестная ширина — «сутки»: мост всё равно приводит окно к белому
 * списку, и вкладка не должна показывать то, чего на самом деле нет.
 */
export function windowLabel(hours: number | undefined): string {
  const found = WINDOW_CHOICES.find((item) => item.hours === hours)
  if (found) return found.label
  return 'сутки'
}

/** Строка агента (области) для таблицы. */
export interface DayAgentRow {
  slug: string
  title: string
  section: string
  /** работал ли за окно */
  worked: boolean
  tone: Tone
  /** интервал работы словами («30.11 05:10 → 01.12 06:25») */
  interval: string
  /** с какого времени (мс) */
  fromMs: number
  /** по какое время (мс) */
  toMs: number
  /** сколько сессий за окно */
  sessions: number
  /** живая сессия сейчас */
  live: boolean
  /** номера заданий («#262, #264») */
  tasks: string
  /** короткие названия заданий (подсказка под номерами) */
  taskTitles: string[]
  /** вход: «лечился» / «не заходил» / «нет данных» */
  login: string
  /** сеть */
  network: string
  /** сторож */
  watcher: string
  /** чем подтверждено — словами, со ссылкой на источник */
  notes: string[]
  /** откуда строка */
  source: string
  /** почему молчал (если молчал) */
  reason: string
}

/** Строка задания для таблицы. */
export interface DayTaskRow {
  slug: string
  title: string
  promptId: number
  project: string
  /** короткое название — из заголовка сессии или из КАРМАНА */
  name: string
  lane: number
  fromMs: number
  toMs: number
  source: string
}

/** Строка «молчал». */
export interface DaySilentRow {
  slug: string
  title: string
  section: string
  reason: string
  source: string
}

/** Строка «не обслуживался». */
export interface DayUnservedRow {
  section: string
  title: string
  reason: string
  source: string
}

/** Строка «не под надзором» (раздел, за которым никто не следит). */
export interface DayUnwatchedRow {
  section: string
  title: string
  reason: string
  source: string
}

/**
 * Подпись списка «не под надзором» — словами.
 *
 * ⚠️ Владелец должен понять, что это **не** брак обслуживания: за такими
 * разделами никто не стоит, и задания там ждут его (промт КАРМАНА #444).
 */
export const UNWATCHED_CAPTION =
  'В этих разделах Мозг не следит — там лежат невзятые задания, которые ждут владельца.'

/**
 * Сводка за окно: «Работали: 5 из 22 · молчали: 17».
 *
 * ⚠️ Пустой снимок — «сводку ещё не собрали», а не нули: молчание вместо
 * факта — это враньё (живой случай 30.11: отчёт выглядел здоровым, а пять
 * полос стояли сутки).
 */
export function daySummary(snapshot: DaySnapshot | null): string {
  if (!snapshot) return 'сводку ещё не собрали'
  const agents = snapshot.agents ?? []
  const worked = agents.filter((agent) => agent.worked).length
  const silent = (snapshot.silent ?? []).length
  let text = `Работали: ${worked} из ${agents.length} · молчали: ${silent}`
  const unserved = (snapshot.unserved ?? []).length
  if (unserved) text += ` · не обслужены проекты: ${unserved}`
  const unwatched = (snapshot.unwatched ?? []).length
  if (unwatched) text += ` · не под надзором: ${unwatched}`
  return text
}

/** Окно сбора словами: «30.11 07:00 → 01.12 07:00 (сутки)». */
export function windowText(snapshot: DaySnapshot | null): string {
  if (!snapshot) return ''
  const from = formatDateTime(snapshot.window?.fromMs)
  const to = formatDateTime(snapshot.window?.toMs)
  if (!from || !to) return ''
  return `${from} → ${to} (${windowLabel(snapshot.window?.hours)})`
}

/**
 * Интервал работы словами.
 *
 * ⚠️ Нет интервала — «—»: не работал — это не «работал с 00:00».
 */
export function intervalLabel(fromMs: number, toMs: number): string {
  if (!fromMs || !toMs) return DASH
  const from = formatDateTime(fromMs)
  const to = formatDateTime(toMs)
  if (!from || !to) return DASH
  return `${from} → ${to}`
}

/** Номера заданий строкой: «#262, #264» (нет — «—»). */
export function tasksLabel(tasks: DayTask[] | undefined): string {
  const ids = (tasks ?? [])
    .map((task) => task.promptId)
    .filter((id) => id > 0)
  if (!ids.length) return DASH
  const unique = Array.from(new Set(ids)).sort((a, b) => a - b)
  return unique.map((id) => `#${id}`).join(', ')
}

/** Названия заданий — коротко, для подсказки под номерами. */
export function taskTitles(tasks: DayTask[] | undefined): string[] {
  const out: string[] = []
  for (const task of tasks ?? []) {
    const name = (task.title ?? '').trim()
    if (!name) continue
    if (!out.includes(name)) out.push(name)
  }
  return out
}

/**
 * Тон обслуживания.
 *
 * ⚠️ «нет данных» — **не** «не обслуживался»: молчание источника и
 * отсутствие обслуживания — разные вещи, и путать их нельзя (иначе вкладка
 * сама станет тем враньём, которое призвана показать).
 */
export function serviceTone(done: boolean, known: boolean): Tone {
  if (!known) return 'muted'
  return done ? 'ok' : 'warn'
}

/** Строка агента для таблицы. */
export function agentRows(snapshot: DaySnapshot | null): DayAgentRow[] {
  return (snapshot?.agents ?? []).map((agent) => ({
    slug: agent.slug,
    title: agent.title || agent.slug,
    section: agent.section || DASH,
    worked: !!agent.worked,
    tone: agent.worked ? 'ok' : 'warn',
    interval: intervalLabel(agent.fromMs, agent.toMs),
    fromMs: agent.fromMs,
    toMs: agent.toMs,
    sessions: agent.sessions ?? 0,
    live: !!agent.live,
    tasks: tasksLabel(agent.tasks),
    taskTitles: taskTitles(agent.tasks),
    login: serviceLabel(agent, 'login'),
    network: serviceLabel(agent, 'network'),
    watcher: serviceLabel(agent, 'watcher'),
    notes: agent.served?.notes ?? [],
    source: agent.source || DASH,
    reason: agent.reason || ''
  }))
}

/**
 * Обслуживание — словами.
 *
 * ⚠️ Подтверждение берётся из заметок моста: если в них есть «нет данных»,
 * то и в колонке должно быть «нет данных», а не «не обслуживался».
 */
export function serviceLabel(agent: DayAgent, kind: 'login' | 'network' | 'watcher'): string {
  const notes = agent.served?.notes ?? []
  const word = kind === 'login' ? 'вход' : kind === 'network' ? 'сеть' : 'сторож'
  const mine = notes.filter((note) => note.trim().startsWith(`${word}:`))
  const joined = mine.join(' · ').trim()
  // ⚠️ Сторож в флотной области **не действует по правилу** — это не «не
  // обслуживался» и не «не видел»: нитками круга ведёт Управляющий флотом
  // (запрет второй водителя, D-249). Владелец должен видеть это словами,
  // а не пустотой (промт КАРМАНА #444).
  //
  // ⚠️ Флаг берём у моста (`watcherRule`), а не угадываем по словам заметки:
  // правило одно, и оно **из ядра**.
  if (kind === 'watcher' && agent.served?.watcherRule) {
    return 'по правилу (ведёт круг, D-249)'
  }
  if (!joined) {
    return agent.served ? (agent.served[kind] ? 'обслуживался' : 'не обслуживался') : 'нет данных'
  }
  if (joined.includes('нет данных') || joined.includes('ничего не делал')) {
    return 'нет данных'
  }
  return agent.served?.[kind] ? 'обслуживался' : 'не обслуживался'
}

/** Строки заданий — по всем агентам сразу. */
export function taskRows(snapshot: DaySnapshot | null): DayTaskRow[] {
  const out: DayTaskRow[] = []
  for (const agent of snapshot?.agents ?? []) {
    for (const task of agent.tasks ?? []) {
      out.push({
        slug: agent.slug,
        title: agent.title || agent.slug,
        promptId: task.promptId,
        project: task.project || agent.section || DASH,
        name: task.title || 'название обрезано рантаймом',
        lane: task.lane ?? 0,
        fromMs: task.fromMs,
        toMs: task.toMs,
        source: task.source || DASH
      })
    }
  }
  return out
}

/** Список «молчали». */
export function silentRows(snapshot: DaySnapshot | null): DaySilentRow[] {
  return (snapshot?.silent ?? []).map((item) => ({
    slug: item.slug,
    title: item.title || item.slug,
    section: item.section || DASH,
    reason: item.reason || 'нет сессий за окно',
    source: item.source || DASH
  }))
}

/** Список «не обслуживались». */
export function unservedRows(snapshot: DaySnapshot | null): DayUnservedRow[] {
  return (snapshot?.unserved ?? []).map((item) => ({
    section: item.section,
    title: item.title || item.section,
    reason: item.reason || 'нет данных',
    source: item.source || DASH
  }))
}

/**
 * Список «не под надзором» — разделы, за которыми **никто не следит**.
 *
 * ⚠️ Это **отдельный** список (промт КАРМАНА #444): там лежат невзятые
 * задания, которые ждут владельца. В списке «не обслуживались» такие
 * разделы выглядели бы браком обслуживания.
 */
export function unwatchedRows(snapshot: DaySnapshot | null): DayUnwatchedRow[] {
  return (snapshot?.unwatched ?? []).map((item: DayUnwatched) => ({
    section: item.section,
    title: item.title || item.section,
    reason: item.reason || 'нет данных',
    source: item.source || DASH
  }))
}

/**
 * Источники сводки — откуда взята каждая часть.
 *
 * ⚠️ Источник без данных — **видно**: иначе «молчание» источника выглядит
 * как «там ничего не было».
 */
export function sourceRows(snapshot: DaySnapshot | null): DaySource[] {
  return snapshot?.sources ?? []
}

/** Тон источника: прочитан — норма, не прочитан — смотрим. */
export function sourceTone(source: DaySource): Tone {
  return source.ok ? 'ok' : 'warn'
}

/** Заметки моста — словами о том, чего он не увидел. */
export function notesOf(snapshot: DaySnapshot | null): string[] {
  return snapshot?.notes ?? []
}
