/**
 * Логика блоков «нагрузка», «Сарафан» и «живые агенты машины» — чистая, без
 * React и без сети.
 *
 * Заказ владельца (30.11): «в МиниГене бардак… где искать правду непонятно…
 * нагрузку на комп бы где-то показывать, кто чем грузит комп, какие агенты
 * грузят и на сколько… сарафан можно показать насколько грузит… реально крутятся
 * и работают там у него агенты или так просто на бумажке написано что есть».
 *
 * ⚠️ Никаких выдуманных данных: чего нет — «—», а не догадка. Данных о
 * нагрузке может не быть вовсе (сбор не прошёл) — тогда это «неизвестно».
 */
import type {
  MachineAgent,
  MachineAreaLoad,
  MachineProcess,
  MachineSnapshot,
  MachineUnit
} from '@shared/types'
import type { Tone } from './fleet-view'

/** Значок «нет данных». */
const DASH = '—'

/** Строка процесса для таблицы «кто грузит». */
export interface ProcessRow {
  name: string
  pid: number
  cpu: number
  ramMb: number
  cmd: string
}

/** Строка области для таблицы «кто сколько занимает». */
export interface AreaRow {
  area: string
  procs: number
  ramMb: number
  cpu: number
}

/** Строка юнита стека Сарафана. */
export interface UnitRow {
  name: string
  alive: boolean
  pid: number
  cpu: number
  ramMb: number
  detail: string
}

/** Строка живого агента машины. */
export interface AgentRow {
  area: string
  owner: string
  title: string
  status: string
  circle: boolean
}

/**
 * Сводка нагрузки: «CPU 59 % · свободно 2.0 ГБ из 15.8 ГБ».
 *
 * ⚠️ Если сбор не прошёл — «нагрузка неизвестна»: молчаливые нули выглядели бы
 * как «машина не грузится».
 */
export function loadSummary(snapshot: MachineSnapshot | null): string {
  const load = snapshot?.load
  if (!load || load.known === false) return 'нагрузка неизвестна'
  const cpu = load.cpu_percent ?? 0
  const free = (load.ram_free_mb ?? 0) / 1024
  const total = (load.ram_total_mb ?? 0) / 1024
  if (!total) return `CPU ${cpu} %`
  return `CPU ${cpu} % · свободно ${free.toFixed(1)} ГБ из ${total.toFixed(1)} ГБ`
}

/**
 * Тон нагрузки: комп впритык — тревога, подобрался к краю — предупреждение.
 *
 * ⚠️ Пороги — по замеру владельца (D-266): на шести агентах машина уходит в
 * своп, то есть при 1,5 ГБ свободной памяти и загрузке выше 85 % дальше
 * запускать нельзя.
 */
export function loadTone(snapshot: MachineSnapshot | null): Tone {
  const load = snapshot?.load
  if (!load || load.known === false) return 'muted'
  const cpu = load.cpu_percent ?? 0
  const free = load.ram_free_mb ?? 0
  if (cpu >= 85 || free < 1000) return 'bad'
  if (cpu >= 60 || free < 2000) return 'warn'
  return 'ok'
}

/** Кто грузит: процессы по убыванию нагрузки. */
export function topRows(snapshot: MachineSnapshot | null): ProcessRow[] {
  const top = snapshot?.load?.top ?? []
  return top.map((item: MachineProcess) => ({
    name: item.name || DASH,
    pid: item.pid ?? 0,
    cpu: item.cpu ?? 0,
    ramMb: item.ram_mb ?? 0,
    cmd: item.cmd || ''
  }))
}

/** Кто сколько занимает: области (десктопы агентов). */
export function areaRows(snapshot: MachineSnapshot | null): AreaRow[] {
  const areas = snapshot?.load?.by_area ?? []
  return areas.map((item: MachineAreaLoad) => ({
    area: item.area || DASH,
    procs: item.procs ?? 0,
    ramMb: item.ram_mb ?? 0,
    cpu: item.cpu ?? 0
  }))
}

/** Стек Сарафана: юнит жив или мёртв. */
export function sarafanRows(snapshot: MachineSnapshot | null): UnitRow[] {
  const units = snapshot?.sarafan?.units ?? []
  return units.map((item: MachineUnit) => ({
    name: item.name || DASH,
    alive: item.alive === true,
    pid: item.pid ?? 0,
    cpu: item.cpu ?? 0,
    ramMb: item.ram_mb ?? 0,
    detail: item.detail || ''
  }))
}

/**
 * Агенты Сарафана — прямо сейчас.
 *
 * ⚠️ Пусто — значит «агента нет», а не «всё хорошо»: у Сарафана агент живёт
 * только пока есть свободное место на машине.
 */
export function sarafanAgents(snapshot: MachineSnapshot | null): AgentRow[] {
  return agentRows(snapshot).filter((row) => row.area === 'sarafan')
}

/** Все живые агенты машины: кто это и что он делает. */
export function agentRows(snapshot: MachineSnapshot | null): AgentRow[] {
  const agents = snapshot?.agents ?? []
  return agents.map((item: MachineAgent) => ({
    area: item.area || DASH,
    owner: item.owner || DASH,
    title: item.title || DASH,
    status: item.status || DASH,
    circle: item.circle === true
  }))
}

/** Сводка по живым агентам: «6 живых: круг — 2, смены — 3, прочие — 1». */
export function agentsSummary(snapshot: MachineSnapshot | null): string {
  const rows = agentRows(snapshot)
  if (!rows.length) return 'живых агентов на машине нет'
  const circle = rows.filter((row) => row.circle).length
  return `живых агентов: ${rows.length} (из круга — ${circle}, остальные карусели и программы — ${rows.length - circle})`
}
