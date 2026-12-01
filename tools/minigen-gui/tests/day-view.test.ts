import { describe, expect, it } from 'vitest'
import type { DaySnapshot } from '../src/shared/types'
import {
  agentRows,
  daySummary,
  intervalLabel,
  notesOf,
  serviceLabel,
  silentRows,
  sourceRows,
  sourceTone,
  taskRows,
  tasksLabel,
  unservedRows,
  unwatchedRows,
  windowLabel,
  windowText,
  WINDOW_CHOICES
} from '../src/renderer/src/tabs/day-view'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Вкладка «Сутки» в окне «МиниГена» (промт КАРМАНА #432).
 *
 * Проверяем то, что владелец увидит: вкладка **есть** в окне, сводка говорит
 * «Работали: 2 из 3 · молчали: 1», по каждому агенту видно интервал, задания
 * и обслуживание, а «молчали» и «не обслуживались» — с причиной у каждой
 * строки.
 *
 * ⚠️ Главное правило промта: **где источник молчит — «нет данных» с
 * причиной, а не пустота**. Это и проверяется отдельно.
 */

const HOUR = 3600 * 1000
const BASE = Date.UTC(2026, 11, 1, 4, 0, 0)

function snapshot(over: Partial<DaySnapshot> = {}): DaySnapshot {
  return {
    window: { fromMs: BASE - 24 * HOUR, toMs: BASE, hours: 24 },
    agents: [
      {
        slug: 'trener',
        title: 'Интер (тренер)',
        section: 'trener',
        worked: true,
        fromMs: BASE - 6 * HOUR,
        toMs: BASE - HOUR,
        sessions: 3,
        live: true,
        tasks: [
          {
            promptId: 424,
            project: 'trener',
            title: 'Обслуживание проекта trener: безопасный рефакторинг',
            lane: 1,
            fromMs: BASE - 6 * HOUR,
            toMs: BASE - 3 * HOUR,
            source: 'промт КАРМАНА #424'
          },
          {
            promptId: 205,
            project: 'trener',
            title: '',
            lane: 1,
            fromMs: BASE - 2 * HOUR,
            toMs: BASE - HOUR,
            source: 'заголовок сессии'
          }
        ],
        served: {
          login: true,
          network: true,
          watcher: true,
          notes: [
            'вход: лечащий смотрел за областью — Интер (тренер): лечить нечего (журнал, 01.12 06:44)',
            'сеть: сетевой сторож обслуживал путь на машине (83 событий за окно) — область в это время работала',
            'сторож: последний вердикт по области — «управляющий» (состояние сторожа)'
          ]
        },
        source: 'база рантайма области',
        reason: ''
      },
      {
        slug: 'matrica4',
        title: 'Матрица 4',
        section: 'Matrica4',
        worked: false,
        fromMs: 0,
        toMs: 0,
        sessions: 0,
        live: false,
        tasks: [],
        served: {
          login: false,
          network: false,
          watcher: false,
          notes: [
            'вход: лечащий за областью не заходил — нет данных',
            'сеть: сетевой сторож обслуживал путь на машине (83 событий за окно), но область не работала',
            'сторож: последнего вердикта по области нет'
          ]
        },
        source: 'база рантайма области',
        reason: 'область не запускалась (базы рантайма нет)'
      }
    ],
    silent: [
      {
        slug: 'matrica4',
        title: 'Матрица 4',
        section: 'Matrica4',
        reason: 'область не запускалась (базы рантайма нет)',
        source: 'базы рантайма областей'
      }
    ],
    unserved: [
      {
        section: 'Matrica4',
        title: 'Система мозга проекта: конституция, линза и совет экспертов',
        reason: 'за окно не работал (промт #197 не взят)',
        source: 'базы рантайма областей + канал промтов КАРМАНА'
      },
      {
        section: 'Valentinki',
        title: 'taskbarfocus 1.7.1',
        reason: 'промт #421 не взят (и ещё 113 невзятых)',
        source: 'канал промтов КАРМАНА'
      }
    ],
    unwatched: [
      {
        section: 'brain_matrica',
        title: 'Диктамки из мессенджера',
        reason: 'не под надзором (ни смены, ни круга флота) — промт #299 не взят',
        source: 'канал промтов КАРМАНА; надзор: реестр круга и состояния каруселей смены'
      }
    ],
    notes: ['ящик отчётов демонов: ящик отчётов обрезан: сохранилось только с 30.11 23:44'],
    takenAtMs: BASE,
    sources: [
      { id: 'journal', label: 'журнал демонов', ok: true, why: '' },
      {
        id: 'reports',
        label: 'ящик отчётов демонов',
        ok: false,
        why: 'ящик отчётов обрезан: сохранилось только с 30.11 23:44'
      },
      { id: 'karman', label: 'канал промтов КАРМАНА', ok: false, why: 'канал промтов не прочитан' }
    ],
    ...over
  }
}

describe('вкладка «Сутки» есть в окне', () => {
  it('зарегистрирована с подписью «Сутки»', () => {
    const tab = TABS.find((item) => item.id === 'day')
    expect(tab, 'вкладка «Сутки» должна быть в списке вкладок').toBeTruthy()
    expect(tab?.label).toBe('Сутки')
  })

  it('идёт после «Вопросов» — порядок прежних вкладок не ломается', () => {
    const ids = TABS.map((item) => item.id)
    expect(ids.indexOf('day')).toBe(ids.indexOf('questions') + 1)
    // ⚠️ Прежний порядок «Агенты → На проверку → Вопросы» остаётся целым:
    // новая вкладка — добавление, а не перестановка. Отдельной вкладки
    // «Флот» больше нет (промт #477) — «Агенты» и «Флот» это один экран.
    expect(ids).not.toContain('fleet')
    expect(ids.indexOf('review')).toBe(ids.indexOf('agents') + 1)
    expect(ids.indexOf('questions')).toBe(ids.indexOf('review') + 1)
  })
})

describe('сводка за окно', () => {
  it('считает работавших и молчавших', () => {
    const text = daySummary(snapshot())
    expect(text).toContain('Работали: 1 из 2')
    expect(text).toContain('молчали: 1')
    expect(text).toContain('не обслужены проекты: 2')
  })

  it('пустой снимок — «сводку ещё не собрали», а не нули', () => {
    expect(daySummary(null)).toBe('сводку ещё не собрали')
  })

  it('показывает окно словами', () => {
    expect(windowText(snapshot())).toContain('сутки')
    expect(windowLabel(24)).toBe('сутки')
    expect(windowLabel(999)).toBe('сутки')
    expect(WINDOW_CHOICES.map((item) => item.hours)).toContain(24)
  })
})

describe('строка агента', () => {
  it('различает работавшего и молчавшего', () => {
    const rows = agentRows(snapshot())
    expect(rows).toHaveLength(2)
    expect(rows[0].worked).toBe(true)
    expect(rows[0].tone).toBe('ok')
    expect(rows[1].worked).toBe(false)
    expect(rows[1].tone).toBe('warn')
    expect(rows[1].reason).toContain('не запускалась')
  })

  it('показывает интервал работы', () => {
    const rows = agentRows(snapshot())
    expect(rows[0].interval).not.toBe('—')
    expect(rows[0].interval).toContain('→')
    expect(rows[1].interval).toBe('—')
  })

  it('показывает номера заданий и их названия', () => {
    const rows = agentRows(snapshot())
    expect(rows[0].tasks).toBe('#205, #424')
    expect(rows[0].taskTitles).toEqual([
      'Обслуживание проекта trener: безопасный рефакторинг'
    ])
  })

  it('показывает обслуживание — вход, сеть, сторож', () => {
    const rows = agentRows(snapshot())
    expect(rows[0].login).toBe('обслуживался')
    expect(rows[0].network).toBe('обслуживался')
    expect(rows[0].watcher).toBe('обслуживался')
  })
})

describe('честность данных', () => {
  it('«нет данных» — не «не обслуживался»', () => {
    const rows = agentRows(snapshot())
    expect(rows[1].login).toBe('нет данных')
  })

  it('пустой интервал — «—», а не выдуманное время', () => {
    expect(intervalLabel(0, 0)).toBe('—')
    expect(intervalLabel(123, 0)).toBe('—')
  })

  it('пустые источники не роняют вкладку', () => {
    expect(sourceRows(null)).toEqual([])
    expect(notesOf(null)).toEqual([])
    expect(agentRows(null)).toEqual([])
    expect(silentRows(null)).toEqual([])
    expect(unservedRows(null)).toEqual([])
    expect(unwatchedRows(null)).toEqual([])
    expect(taskRows(null)).toEqual([])
  })

  it('источник без данных виден отдельно от источника, который прочитан', () => {
    const sources = sourceRows(snapshot())
    expect(sources.find((item) => item.id === 'journal')?.ok).toBe(true)
    expect(sourceTone(sources.find((item) => item.id === 'journal')!)).toBe('ok')
    const broken = sources.find((item) => item.id === 'karman')!
    expect(broken.ok).toBe(false)
    expect(broken.why).toContain('не прочитан')
    expect(sourceTone(broken)).toBe('warn')
  })

  it('служебная надпись обслуживания — из заметок моста', () => {
    const agent = snapshot().agents[1]
    expect(serviceLabel(agent, 'login')).toBe('нет данных')
  })
})

describe('списки «молчали» и «не обслуживались»', () => {
  it('у «молчали» у каждой строки есть причина', () => {
    const rows = silentRows(snapshot())
    expect(rows).toHaveLength(1)
    expect(rows[0].reason).toContain('не запускалась')
    expect(rows[0].source).toBeTruthy()
  })

  it('у «не обслуживались» у каждой строки есть причина', () => {
    const rows = unservedRows(snapshot())
    expect(rows).toHaveLength(2)
    expect(rows[0].reason).toContain('за окно не работал')
    expect(rows[1].reason).toContain('промт #421 не взят')
    for (const row of rows) {
      expect(row.reason.length, 'причина должна быть непустой').toBeGreaterThan(0)
      expect(row.source.length, 'источник должен быть виден').toBeGreaterThan(0)
    }
  })
})

/**
 * Промт КАРМАНА #444: молчание сторожа без причины.
 *
 * Дыра была: у флотной области строка про сторож просто отсутствовала, а
 * колонка показывала «не обслуживался» — как будто сторож проглядел область
 * по-настоящему. На деле сторож сессий в флотных областях **не действует по
 * правилу** (запрет второй водителя, D-249): нитками круга ведёт Управляющий
 * флотом.
 */
describe('молчание сторожа названо (промт #444)', () => {
  const fleetAgent = {
    slug: 'karman',
    title: 'КАРМАН',
    section: 'KARMAN',
    worked: true,
    fromMs: BASE - 6 * HOUR,
    toMs: BASE - HOUR,
    sessions: 1,
    live: false,
    tasks: [],
    served: {
      login: true,
      network: true,
      watcher: false,
      watcherRule: true,
      notes: [
        'вход: лечащий смотрел за областью — КАРМАН: лечить нечего (журнал, 01.12 06:44)',
        'сеть: сетевой сторож обслуживал путь на машине (83 событий за окно) — область в это время работала',
        'сторож: в флотной области не действует — нитками круга ведёт Управляющий флотом (запрет второй водителя, D-249)'
      ]
    },
    source: 'база рантайма области',
    reason: ''
  }

  it('у флотной области колонка «сторож» говорит, что он не действует по правилу', () => {
    const label = serviceLabel(fleetAgent, 'watcher')
    expect(label).toContain('по правилу')
    expect(label).toContain('круг')
    expect(label).toContain('D-249')
    expect(label).not.toBe('не обслуживался')
    expect(label).not.toBe('нет данных')
  })

  it('причина молчания сторожа названа словами и со ссылкой на решение', () => {
    const note = fleetAgent.served.notes.find((item) => item.startsWith('сторож:'))
    expect(note, 'строка про сторож должна быть').toBeTruthy()
    expect(note).toContain('не действует')
    expect(note).toContain('Управляющий флотом')
    expect(note).toContain('D-249')
  })

  it('у прочей области причина прежняя — «обслуживался» по доказательству', () => {
    const rows = agentRows(snapshot())
    expect(rows[0].watcher).toBe('обслуживался')
    expect(rows[0].watcher).not.toBe('по правилу (ведёт круг)')
  })
})

/**
 * «Не следили» ≠ «не обслужили»: разделы, за которыми никто не следит, —
 * в отдельном списке (промт КАРМАНА #444).
 */
describe('список «не под надзором»', () => {
  it('разделы без надзора лежат в своём списке, а не в «не обслуживались»', () => {
    const unwatched = unwatchedRows(snapshot())
    expect(unwatched).toHaveLength(1)
    expect(unwatched[0].section).toBe('brain_matrica')
    expect(unwatched[0].reason).toContain('не под надзором')
    const unserved = unservedRows(snapshot())
    expect(
      unserved.some((row) => row.section === 'brain_matrica'),
      'раздел без надзора не должен быть в «не обслуживались»'
    ).toBe(false)
  })

  it('у каждой строки списка есть причина и источник', () => {
    for (const row of unwatchedRows(snapshot())) {
      expect(row.reason.length, 'причина должна быть непустой').toBeGreaterThan(0)
      expect(row.source.length, 'источник должен быть виден').toBeGreaterThan(0)
    }
  })

  it('сводка считает оба списка', () => {
    const text = daySummary(snapshot())
    expect(text).toContain('не обслужены проекты: 2')
    expect(text).toContain('не под надзором: 1')
  })
})

describe('задания', () => {
  it('собираются по всем агентам и показывают номер промта', () => {
    const rows = taskRows(snapshot())
    expect(rows).toHaveLength(2)
    expect(rows[0].promptId).toBe(424)
    expect(rows[0].project).toBe('trener')
    expect(rows[0].lane).toBe(1)
  })

  it('обрезанное рантаймом название — сказано прямо, а не выдумано', () => {
    const rows = taskRows(snapshot())
    expect(rows[1].name).toBe('название обрезано рантаймом')
  })

  it('номера заданий строкой — без пустых', () => {
    expect(tasksLabel([])).toBe('—')
    expect(tasksLabel(undefined)).toBe('—')
    expect(tasksLabel([{ promptId: 0 } as never])).toBe('—')
  })
})
