import { describe, expect, it } from 'vitest'
import type { FleetSnapshot } from '../src/shared/types'
import {
  circleRows,
  fleetSummary,
  fleetTone,
  notesOf,
  processLabel,
  promptsLabel,
  sessionRows,
  sinceLabel,
  stateTone,
  turnLabel,
  workerRows
} from '../src/renderer/src/tabs/fleet-view'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Вкладка «Флот» в окне «МиниГена» (заказ владельца от 30.11: «где мне
 * смотреть сколько и какие агенты запущены и работают? гдето бы в
 * интерфейсе каком то, например в МиниГене показывать»).
 *
 * Проверяем то, что владелец увидит: вкладка **есть** в окне, сводка
 * говорит «Живых агентов: 7 из 6», строки круга и живых сессий собираются
 * как надо, а пустой снимок не роняет окно.
 */

function snapshot(over: Partial<FleetSnapshot> = {}): FleetSnapshot {
  return {
    cap: 6,
    live: 7,
    free: 0,
    sessions: [
      {
        area: 'trener',
        title: 'Допилить отчёт',
        session_id: 'mvs_1',
        status: 'accepted',
        since: 1796041504,
        kind: 'conversation'
      }
    ],
    circle: [
      {
        section: 'trener',
        area: 'trener',
        priority: 1,
        repo: 'Valstan/trener',
        base_branch: 'origin/main',
        auto_merge: false,
        state: 'работает',
        worker_pid: 87860,
        prompts: [205],
        prompts_titles: ['Система мозга проекта'],
        session_verdict: 'управляющий',
        note: '№1 по приоритету владельца'
      },
      {
        section: 'GONBA',
        area: 'gonba',
        priority: 0,
        repo: 'Valstan/Gonba',
        base_branch: 'origin/main',
        auto_merge: false,
        state: 'воркер жив, сессия закрыта',
        worker_pid: 0
      }
    ],
    workers: [{ section: 'trener', pid: 87860, alive: true, since: 1796041504 }],
    manager: { pid: 101116, alive: true },
    watcher: { pid: 109748, alive: false },
    notes: ['Живых сессий 7 при потолке 6 — мест нет'],
    turn: 'trener',
    ...over
  }
}

describe('данные флота', () => {
  it('отдельной вкладки «Флот» больше нет — экран один (промт #477)', () => {
    const ids = TABS.map((item) => item.id)
    const labels = TABS.map((item) => item.label)
    // ⚠️ Заказ владельца 01.12: «Агенты» и «Флот» — **одна** вкладка.
    expect(ids).toContain('agents')
    expect(labels).toContain('Агенты')
    expect(ids).not.toContain('fleet')
    expect(labels).not.toContain('Флот')
    // Данные флота переехали в объединённый экран — функция не снята.
    expect(ids.indexOf('review')).toBe(ids.indexOf('agents') + 1)
  })

  it('сводка говорит, сколько агентов живо и сколько мест свободно', () => {
    const text = fleetSummary(snapshot())
    expect(text).toContain('Живых агентов: 7 из 6')
    expect(text).toContain('свободно мест: 0')
  })

  it('тон сводки: места кончились — тревога, есть запас — норма', () => {
    expect(fleetTone(snapshot())).toBe('bad')
    expect(fleetTone(snapshot({ live: 6 }))).toBe('warn')
    expect(fleetTone(snapshot({ live: 2 }))).toBe('ok')
    expect(fleetTone(null)).toBe('bad')
  })

  it('круг: строка проекта со состоянием, приоритетом и воркером', () => {
    const rows = circleRows(snapshot())
    expect(rows).toHaveLength(2)
    expect(rows[0].section).toBe('trener')
    expect(rows[0].state).toBe('работает')
    expect(rows[0].tone).toBe('ok')
    expect(rows[0].priority).toBe(1)
    expect(rows[0].repo).toBe('Valstan/trener')
    expect(rows[0].branch).toBe('origin/main')
    expect(rows[0].worker).toBe('pid 87860')
    expect(rows[0].note).toContain('приоритету')
    // Проект без воркера — «—», а не «pid 0».
    expect(rows[1].worker).toBe('—')
    expect(rows[1].priority).toBe(0)
  })

  it('состояния проекта переводятся в тон', () => {
    expect(stateTone('работает')).toBe('ok')
    expect(stateTone('ждёт')).toBe('warn')
    // ⚠️ Воркер жив, а живой сессии нет — «работает» тут больше не пишется
    // (живой случай 30.11: так было враньё).
    expect(stateTone('воркер жив, сессия закрыта')).toBe('warn')
    expect(stateTone('готов')).toBe('muted')
    expect(stateTone('место забронировано')).toBe('info')
    expect(stateTone('начинает')).toBe('info')
    expect(stateTone('воркер упал')).toBe('bad')
  })

  it('живые сессии: область, задача, id и состояние', () => {
    const rows = sessionRows(snapshot())
    expect(rows).toHaveLength(1)
    expect(rows[0].area).toBe('trener')
    expect(rows[0].title).toBe('Допилить отчёт')
    expect(rows[0].sessionId).toBe('mvs_1')
    expect(rows[0].status).toBe('accepted')
  })

  it('воркеры: раздел, pid и жив ли процесс', () => {
    const rows = workerRows(snapshot())
    expect(rows).toHaveLength(1)
    expect(rows[0].section).toBe('trener')
    expect(rows[0].pid).toBe(87860)
    expect(rows[0].alive).toBe(true)
  })

  it('управляющий и смотритель: живы ли', () => {
    expect(processLabel(snapshot().manager)).toContain('жив')
    expect(processLabel(snapshot().watcher)).toContain('не работает')
    expect(processLabel(null)).toBe('не работает')
  })

  it('текущий ход круга и пояснения моста', () => {
    expect(turnLabel(snapshot())).toBe('Текущий ход: trener')
    expect(turnLabel(snapshot({ turn: '' }))).toBe('Текущего хода нет')
    expect(notesOf(snapshot())).toEqual(['Живых сессий 7 при потолке 6 — мест нет'])
  })

  it('время: «N мин назад», а пустое время — «—»', () => {
    const now = 1796041504 * 1000
    expect(sinceLabel(1796041504, now)).toBe('только что')
    expect(sinceLabel(1796041504 - 300, now)).toBe('5 мин назад')
    expect(sinceLabel(1796041504 - 7200, now)).toBe('2 ч назад')
    expect(sinceLabel(1796041504 - 86400 * 3, now)).toBe('3 дн назад')
    expect(sinceLabel(0, now)).toBe('—')
  })

  it('номера промтов: «#205, #206»', () => {
    expect(promptsLabel([205, 206])).toBe('#205, #206')
    expect(promptsLabel([])).toBe('—')
    expect(promptsLabel(undefined)).toBe('—')
  })

  it('колонка «Промты»: номера живых промтов и их заголовки', () => {
    const rows = circleRows(snapshot())
    expect(rows[0].prompts).toBe('#205')
    expect(rows[0].promptTitles).toEqual(['Система мозга проекта'])
    // Проект без промтов — «—», а не пустая строка.
    expect(rows[1].prompts).toBe('—')
    expect(rows[1].promptTitles).toEqual([])
  })

  it('колонка «Сессия»: вердикт сторожа по последней сессии', () => {
    const rows = circleRows(snapshot())
    expect(rows[0].session).toBe('управляющий')
    // Вердикта нет — «—»: классификация чужая, выдумывать её нельзя.
    expect(rows[1].session).toBe('—')
  })

  it('сводка: «готово к мержу» — только если очередь уже посчитана', () => {
    expect(fleetSummary(snapshot())).not.toContain('готово к мержу')
    expect(fleetSummary(snapshot({ ready_to_merge: 2 }))).toContain(
      'готово к мержу: 2'
    )
  })

  it('пустой снимок не падает: пустые таблицы и честные слова', () => {
    expect(fleetSummary(null)).toBe('флот не спросили')
    expect(circleRows(null)).toEqual([])
    expect(sessionRows(null)).toEqual([])
    expect(workerRows(null)).toEqual([])
    expect(notesOf(null)).toEqual([])
    expect(circleRows(snapshot({ circle: [] }))).toEqual([])
  })
})
