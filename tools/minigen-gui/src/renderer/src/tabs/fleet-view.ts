/**
 * Логика вкладки «Флот» — чистая, без React и без сети.
 *
 * Здесь то, что показывает окно: сводка по местам, строки круга, строки
 * живых сессий и строки воркеров. Всё это проверяется тестом
 * (`tests/fleet-view.test.ts`) — правило владельца: приёмка правилом, а
 * не «на глаз».
 *
 * ⚠️ Никаких выдуманных данных: чего нет — показываем «—», а не догадку.
 * Пустой снимок — пустые таблицы и честное «флот не спросили», а не
 * ошибка.
 */

import type {
  FleetCircleItem,
  FleetProcess,
  FleetSession,
  FleetSnapshot,
  FleetWorker
} from '@shared/types'

/** Тон подписи: цвет чипа в окне. */
export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'muted'

/** Значок «нет данных» — тот же, что в остальном окне. */
const DASH = '—'

/** Строка проекта круга для таблицы. */
export interface CircleRow {
  section: string
  area: string
  priority: number
  /** состояние проекта (словами — как отдал мост) */
  state: string
  /** тон подписи состояния */
  tone: Tone
  repo: string
  branch: string
  /** воркер проекта («pid 87860» или «—») */
  worker: string
  /** живые промты раздела («#205, #206» или «—») */
  prompts: string
  /** заголовки живых промтов раздела (подсказка под номерами) */
  promptTitles: string[]
  /** вердикт сторожа по последней сессии области («готова» или «—») */
  session: string
  note: string
}

/** Строка живой сессии для таблицы. */
export interface SessionRow {
  area: string
  title: string
  sessionId: string
  status: string
  /** с какого времени (словами: «5 мин назад») */
  since: string
  kind: string
}

/** Строка воркера для таблицы. */
export interface WorkerRow {
  section: string
  pid: number
  alive: boolean
  /** с какого времени (словами: «5 мин назад») */
  since: string
}

/**
 * Сводка по местам: «Живых агентов: 7 из 6».
 *
 * ⚠️ Потолок — **общий на машину** (D-266, D-267): это не «сколько агентов
 * у МиниГена», а сколько мест занято на всей машине.
 *
 * ⚠️ «готово к мержу» добавляется **только если** мост уже посчитал
 * очередь PR: очередь — это восемь вызовов `gh`, а вкладка обновляется
 * каждые десять секунд. Нет числа — нет и строки (лучше не показать, чем
 * показать пустое).
 */
export function fleetSummary(snapshot: FleetSnapshot | null): string {
  if (!snapshot) return 'флот не спросили'
  const cap = snapshot.cap ?? 0
  const live = snapshot.live ?? 0
  const free = snapshot.free ?? 0
  let text = `Живых агентов: ${live} из ${cap} · свободно мест: ${free}`
  if (typeof snapshot.ready_to_merge === 'number') {
    text += ` · готово к мержу: ${snapshot.ready_to_merge}`
  }
  return text
}

/** Тон сводки: места кончились — предупреждение, перебор — тревога. */
export function fleetTone(snapshot: FleetSnapshot | null): Tone {
  if (!snapshot) return 'bad'
  const live = snapshot.live ?? 0
  const cap = snapshot.cap ?? 0
  if (live > cap) return 'bad'
  if (live === cap) return 'warn'
  return 'ok'
}

/** Текущий ход круга («Текущий ход: trener»). */
export function turnLabel(snapshot: FleetSnapshot | null): string {
  const turn = (snapshot?.turn ?? '').trim()
  return turn ? `Текущий ход: ${turn}` : 'Текущего хода нет'
}

/** Управляющий и смотритель: «жив (pid 101116)» / «не работает». */
export function processLabel(process: FleetProcess | null | undefined): string {
  if (!process || !process.pid) return 'не работает'
  return process.alive ? `жив (pid ${process.pid})` : `не работает (pid ${process.pid})`
}

/**
 * Тон состояния проекта круга.
 *
 * Значения приходят из моста словами и стабильны: «работает», «воркер жив,
 * сессия закрыта», «ждёт», «готов», «место забронировано», «начинает»,
 * «воркер упал».
 */
export function stateTone(state: string): Tone {
  switch ((state || '').trim()) {
    case 'работает':
      return 'ok'
    case 'воркер жив, сессия закрыта':
      // ⚠️ Воркер на месте, а работы нет — это «предупреждение», а не норма:
      // раньше здесь было «работает», и владелец видел неправду (30.11).
      return 'warn'
    case 'ждёт':
      return 'warn'
    case 'место забронировано':
    case 'начинает':
      return 'info'
    case 'воркер упал':
      return 'bad'
    default:
      return 'muted'
  }
}

/**
 * С какого времени — словами: «только что», «5 мин назад», «2 ч назад».
 *
 * ⚠️ Пустое время — «—», а не «только что»: не знать — значит не знать.
 */
export function sinceLabel(since: number, now: number = Date.now()): string {
  if (!since || !Number.isFinite(since) || since <= 0) return DASH
  const seconds = Math.floor(now / 1000 - since)
  if (seconds < 60) return 'только что'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} мин назад`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} ч назад`
  const days = Math.floor(hours / 24)
  return `${days} дн назад`
}

/** Номера промтов раздела — «#205, #206» (нет — «—»). */
export function promptsLabel(prompts: number[] | undefined): string {
  if (!prompts || prompts.length === 0) return DASH
  return prompts.map((id) => `#${id}`).join(', ')
}

/** Строки круга: проект, его состояние, приоритет и воркер. */
export function circleRows(snapshot: FleetSnapshot | null): CircleRow[] {
  if (!snapshot) return []
  return (snapshot.circle ?? []).map((item: FleetCircleItem) => ({
    section: item.section || DASH,
    area: item.area || DASH,
    priority: item.priority ?? 0,
    state: item.state || DASH,
    tone: stateTone(item.state),
    repo: item.repo || DASH,
    branch: item.base_branch || DASH,
    worker: item.worker_pid ? `pid ${item.worker_pid}` : DASH,
    prompts: promptsLabel(item.prompts),
    promptTitles: item.prompts_titles ?? [],
    session: item.session_verdict || DASH,
    note: item.note || ''
  }))
}

/** Строки живых сессий: область, задача, id, состояние и время. */
export function sessionRows(snapshot: FleetSnapshot | null): SessionRow[] {
  if (!snapshot) return []
  return (snapshot.sessions ?? []).map((item: FleetSession) => ({
    area: item.area || DASH,
    title: item.title || DASH,
    sessionId: item.session_id || DASH,
    status: item.status || DASH,
    since: sinceLabel(item.since),
    kind: item.kind || DASH
  }))
}

/** Строки воркеров: раздел, pid и жив ли процесс. */
export function workerRows(snapshot: FleetSnapshot | null): WorkerRow[] {
  if (!snapshot) return []
  return (snapshot.workers ?? []).map((item: FleetWorker) => ({
    section: item.section || DASH,
    pid: item.pid ?? 0,
    alive: item.alive === true,
    since: sinceLabel(item.since)
  }))
}

/** Пояснения моста: что не прочиталось или чего не хватает мест. */
export function notesOf(snapshot: FleetSnapshot | null): string[] {
  if (!snapshot) return []
  return (snapshot.notes ?? []).filter((note) => !!note)
}
