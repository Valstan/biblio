import { describe, expect, it } from 'vitest'
import type { MachineSnapshot } from '../src/shared/types'
import {
  agentRows,
  agentsSummary,
  areaRows,
  loadSummary,
  loadTone,
  sarafanAgents,
  sarafanRows,
  topRows
} from '../src/renderer/src/tabs/machine-view'

/**
 * Правда о машине в окне «МиниГена» (заказ владельца 30.11: «в МиниГене
 * бардак… где искать правду непонятно… нагрузку на комп бы где-то показывать,
 * кто чем грузит комп… сарафан можно показать насколько грузит… реально крутятся
 * и работают там у него агенты или так просто на бумажке написано что есть»).
 *
 * Проверяем то, что окно не врёт: неизвестные данные помечены как неизвестные,
 * мёртвый юнит виден мёртвым, а отсутствие агента Сарафана — это отсутствие
 * агента, а не «всё хорошо».
 */

function machine(over: Partial<MachineSnapshot> = {}): MachineSnapshot {
  return {
    load: {
      cpu_percent: 40,
      ram_total_mb: 16384,
      ram_free_mb: 8192,
      top: [],
      by_area: [],
      known: true,
      ...(over.load ?? {})
    },
    sarafan: { units: [], agents: [], ...(over.sarafan ?? {}) },
    agents: over.agents ?? [],
    circle_areas: over.circle_areas ?? {}
  }
}

describe('нагрузка машины', () => {
  it('сводит процессор и память', () => {
    expect(loadSummary(machine())).toBe('CPU 40 % · свободно 8.0 ГБ из 16.0 ГБ')
  })

  it('без данных говорит «неизвестно», а не показывает нули', () => {
    const empty = machine({ load: { ...machine().load, known: false, cpu_percent: 0, ram_total_mb: 0, ram_free_mb: 0 } })
    expect(loadSummary(empty)).toBe('нагрузка неизвестна')
    expect(loadTone(empty)).toBe('muted')
  })

  it('впритык — тревога, упирается в своп — предупреждение', () => {
    const hot = machine({ load: { ...machine().load, cpu_percent: 92 } })
    expect(loadTone(hot)).toBe('bad')
    const low = machine({ load: { ...machine().load, ram_free_mb: 800 } })
    expect(loadTone(low)).toBe('bad')
    const mid = machine({ load: { ...machine().load, cpu_percent: 65 } })
    expect(loadTone(mid)).toBe('warn')
    expect(loadTone(machine())).toBe('ok')
  })

  it('показывает, кто грузит, и кто сколько занимает', () => {
    const snap = machine({
      load: {
        ...machine().load,
        top: [{ name: 'python.exe', pid: 103060, cpu: 77, ram_mb: 67, cmd: 'celery worker' }],
        by_area: [{ area: 'p-sarafan', procs: 14, ram_mb: 466, cpu: 77 }]
      }
    })
    expect(topRows(snap)[0]).toEqual({
      name: 'python.exe',
      pid: 103060,
      cpu: 77,
      ramMb: 67,
      cmd: 'celery worker'
    })
    expect(areaRows(snap)[0].area).toBe('p-sarafan')
    expect(areaRows(snap)[0].ramMb).toBe(466)
  })
})

describe('стек Сарафана', () => {
  it('показывает все юниты и их состояние', () => {
    const snap = machine({
      sarafan: {
        units: [
          { name: 'веб (8000)', alive: true, pid: 89416, cpu: 0, ram_mb: 14, detail: 'слушает 8000' },
          { name: 'celery beat', alive: false, pid: 0, cpu: 0, ram_mb: 0, detail: 'процесса нет' }
        ],
        agents: []
      }
    })
    const rows = sarafanRows(snap)
    expect(rows).toHaveLength(2)
    expect(rows[0].alive).toBe(true)
    expect(rows[1].alive).toBe(false)
    expect(rows[1].pid).toBe(0)
  })

  it('агента Сарафана нет — значит «нет», а не «всё хорошо»', () => {
    const snap = machine({
      sarafan: { units: [], agents: [] },
      agents: [
        { area: 'trener', owner: 'круг флота: trener', title: 'промт #205', status: 'started', circle: true }
      ]
    })
    expect(sarafanAgents(snap)).toHaveLength(0)
    expect(agentsSummary(snap)).toBe('живых агентов: 1 (из круга — 1, остальные карусели и программы — 0)')
  })
})

describe('живые агенты машины', () => {
  it('различает круг и другие карусели', () => {
    const snap = machine({
      agents: [
        { area: 'trener', owner: 'круг флота: trener', title: 'промт #205', status: 'started', circle: true },
        { area: 'sarafan', owner: 'смена Сарафана', title: 'промт #289', status: 'started', circle: false }
      ]
    })
    expect(agentRows(snap)).toHaveLength(2)
    expect(agentRows(snap)[0].circle).toBe(true)
    expect(agentRows(snap)[1].owner).toBe('смена Сарафана')
    expect(agentsSummary(snap)).toBe('живых агентов: 2 (из круга — 1, остальные карусели и программы — 1)')
  })

  it('пусто — значит живых нет', () => {
    expect(agentsSummary(machine())).toBe('живых агентов на машине нет')
  })
})
