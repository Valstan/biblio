import { describe, expect, it } from 'vitest'
import type { Area } from '../src/shared/types'
import {
  areaActions,
  chatActions,
  fitActions,
  type AgentAction
} from '../src/renderer/src/tabs/agent-actions'
import type { MergedRow } from '../src/renderer/src/tabs/agents-view'

/**
 * Вкладка «Агенты» — вид строк и кнопок (заказ владельца 29.11).
 *
 * Владелец: «переработкой отображение агентов во вкладке "Агенты", смотрится
 * нехорошо сейчас, надо сделать их компактными строками, и чтобы кнопки
 * управления агентами в одну строку отображались, а если не помещаются то
 * сворачиваются в кнопки без надписей а надписи появляются над ними при
 * наведении на кнопки мышкой».
 *
 * Проверяем то, что можно проверить без окна: **правило** показа (надписи
 * влезают ⇒ надписи; не влезают ⇒ значки; не влезают и значки ⇒ ряд
 * прокручивается, но остаётся одной строкой) и **состав** кнопок строки.
 */

function liveArea(over: Partial<Area> = {}): Area {
  return {
    slug: 'ideas',
    title: 'Идеи',
    folder: 'D:/valstan/REPO/ideas',
    karman: 'IDEAS',
    autoheal: true,
    dir: 'C:/areas/p-ideas',
    running: true,
    exists: true,
    account: { state: 'живой', email: 'a@b.c' },
    sessions: [],
    ...over
  } as Area
}

function row(over: Partial<MergedRow> = {}): MergedRow {
  return {
    area: 'ideas',
    agent: null,
    live: liveArea(),
    title: 'Идеи',
    role: '—',
    repo: '—',
    skills: [],
    requests: 0,
    missing: [],
    areaMissing: false,
    ...over
  }
}

const keys = (actions: AgentAction[]): string[] => actions.map((action) => action.key)

describe('правило показа кнопок (заказ владельца 29.11)', () => {
  it('надписи помещаются — показываем надписи', () => {
    const result = fitActions({ available: 500, labels: 420, icons: 120 })
    expect(result.mode).toBe('labels')
    expect(result.overflow).toBe(false)
  })

  it('надписи не помещаются — сворачиваем в значки, подпись приходит по наведению', () => {
    const result = fitActions({ available: 200, labels: 420, icons: 120 })
    expect(result.mode).toBe('icons')
    expect(result.overflow).toBe(false)
  })

  it('не помещаются даже значки — ряд прокручивается, но строка одна', () => {
    const result = fitActions({ available: 60, labels: 420, icons: 120 })
    expect(result.mode).toBe('icons')
    expect(result.overflow).toBe(true)
  })

  it('места нет вовсе — значки (иначе надписи вылезут за ячейку)', () => {
    const result = fitActions({ available: 0, labels: 420, icons: 120 })
    expect(result.mode).toBe('icons')
  })
})

describe('кнопки строки агента', () => {
  it('у живой области — запуск, стоп, перезапуск, вход, папка, удаление', () => {
    const actions = areaActions(row())
    expect(keys(actions)).toEqual(['start', 'stop', 'restart', 'relogin', 'folder', 'delete'])
  })

  it('нет рабочей папки — кнопки «Папка» нет', () => {
    const actions = areaActions(row({ live: liveArea({ folder: '' }) }))
    expect(keys(actions)).not.toContain('folder')
  })

  it('агент из реестра — ещё и «Восстановить»', () => {
    const actions = areaActions(
      row({
        agent: {
          slug: 'ideas',
          title: 'Идеи',
          role: 'зачитки',
          repo: 'Valstan/ideas',
          area: 'ideas',
          skills: [],
          requests: 0,
          missing: []
        }
      })
    )
    expect(keys(actions)).toContain('restore')
  })

  it('области нет — кнопка «Завести область» вместо управления областью', () => {
    const actions = areaActions(row({ live: null }))
    expect(keys(actions)).toEqual(['make-area'])
  })

  it('удаление — опасное действие (другая краска)', () => {
    const actions = areaActions(row())
    const remove = actions.find((action) => action.key === 'delete')
    expect(remove?.danger).toBe(true)
  })

  it('у каждой кнопки есть надпись, значок и подсказка — правило одно', () => {
    const actions = [...areaActions(row()), ...chatActions()]
    for (const action of actions) {
      expect(action.label.length, action.key).toBeGreaterThan(0)
      expect(action.glyph.length, action.key).toBeGreaterThan(0)
      expect(action.hint.length, action.key).toBeGreaterThan(0)
    }
  })

  it('подсказка объясняет действие, а не повторяет надпись', () => {
    const actions = areaActions(row())
    const start = actions.find((action) => action.key === 'start')
    expect(start?.hint).not.toBe(start?.label)
  })
})

describe('кнопки агента, запущенного внутри «МиниГена»', () => {
  it('круговорот сессий в одном окне: открыть, завершить, перезапустить, архивировать', () => {
    // ⚠️ Промт КАРМАНА #283: владельцу нужен **перезапуск** (агент, остановленный
    // и открытый заново, продолжает с того же места) и **архивация** сессии.
    // ⚠️ Заказ владельца 04.12: отдельных вкладок под сессии больше нет ⇒
    // кнопки «закрыть вкладку» (она прятала чат, а агент продолжал работать и
    // жечь очки) **нет** — вместо неё «Завершить сессию», которая реально
    // останавливает агента.
    expect(keys(chatActions())).toEqual([
      'open-chat',
      'restart-agent',
      'stop-agent',
      'archive-agent'
    ])
  })

  it('«завершить сессию» говорит, что агент остановится и очки перестанут жечь', () => {
    const stop = chatActions().find((action) => action.key === 'stop-agent')
    expect(stop?.label).toBe('Завершить сессию')
    expect(stop?.hint).toContain('очки')
    expect(stop?.hint).toContain('переписка')
  })

  it('перезапуск и архивация объясняют, что переписка не теряется', () => {
    const restart = chatActions().find((action) => action.key === 'restart-agent')
    const archive = chatActions().find((action) => action.key === 'archive-agent')
    expect(restart?.hint).toContain('с того же места')
    expect(archive?.hint).toContain('переписка')
  })

  // ⚠️ Промт КАРМАНА #472: чужой агент (круг флота, `agent:fleet-*`) — не наш:
  // программа им не управляет (свой реестр чужие записи не переписывает, и
  // снимать чужую запись — значит стереть видимость чужой работы).
  it('чужой агент круга: только чат — управляет им круг', () => {
    expect(keys(chatActions(true))).toEqual(['open-chat'])
  })
})
