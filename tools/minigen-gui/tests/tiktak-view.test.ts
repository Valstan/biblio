import { describe, expect, it } from 'vitest'
import type { TickSettings, TickStatus } from '../src/shared/types'
import {
  actionLabel,
  actionTone,
  enabledCount,
  experienceRows,
  journalRows,
  outcomeTone,
  planLabel,
  planTone,
  promptProblem,
  pulseLabel,
  sentCount,
  serviceLabel,
  serviceTone,
  settingsSummary,
  targetRows
} from '../src/renderer/src/tabs/tiktak-view'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Вкладка «ТИК-ТАК» в окне «МиниГена» (решение D-274).
 *
 * Проверяем то, что владелец увидит: вкладка **есть** в окне, цели показаны с
 * интервалом и промтом, состояние службы говорит «жив» или «молчит», решение
 * адаптации видно словами («частота снижена: мало памяти»), а в журнале —
 * кого разбудили и почему кого-то нет.
 *
 * ⚠️ Главное правило вкладки: **где источник молчит — «нет данных» с
 * причиной, а не пустота**. Это и проверяется отдельно.
 */

function settings(over: Partial<TickSettings> = {}): TickSettings {
  return {
    enabled: true,
    adaptive: true,
    intervalSec: 30,
    targets: [
      {
        name: 'Матрица-РМЗ-1',
        area: 'matricarmz',
        interval: '30m',
        intervalSec: 1800,
        intervalLabel: '30m',
        enabled: true,
        message: 'Продолжай: закончи начатое и напечатай итоговую сводку.',
        quietHours: '02:00-06:00',
        maxPerHour: 3,
        jitterSec: 60
      },
      {
        name: 'Сарафан',
        area: 'sarafan',
        interval: '1h',
        intervalSec: 3600,
        intervalLabel: '1h',
        enabled: false,
        message: 'Продолжай: проверь состояние нитки.',
        quietHours: '',
        maxPerHour: 2,
        jitterSec: 120
      }
    ],
    thresholds: { cpuHigh: 85, ramLowMb: 2048, minFreePlaces: 1 },
    ...over
  }
}

function status(over: Partial<TickStatus> = {}): TickStatus {
  return {
    enabled: true,
    adaptive: true,
    service: {
      state: 'жив',
      alive: true,
      at: '01.12 21:40',
      ageSeconds: 12,
      pid: 4242,
      targets: ['Матрица-РМЗ-1']
    },
    plan: { mode: 'обычный', factor: 1, maxTargets: 0, why: '' },
    journal: [
      {
        key: '1-000',
        at: '2026-12-01T21:40:00.000Z',
        target: 'Матрица-РМЗ-1',
        area: 'matricarmz',
        action: 'sent',
        why: 'ход пошёл (pid 123)',
        sent: true,
        plan: 'обычный',
        planWhy: ''
      },
      {
        key: '1-001',
        at: '2026-12-01T21:39:00.000Z',
        target: 'Сарафан',
        area: 'sarafan',
        action: 'skipped',
        why: 'ход идёт — трогать нельзя',
        sent: false,
        plan: 'осторожный',
        planWhy: 'частота снижена: мало памяти'
      }
    ],
    experience: [
      {
        key: 'exp-1',
        at: '01.12 20:10',
        text: 'короткий промт «допиши и скажи итог» — отработал лучше длинного',
        target: 'Матрица-РМЗ-1',
        outcome: 'сработало'
      }
    ],
    ...over
  }
}

describe('вкладка «ТИК-ТАК» есть в окне', () => {
  it('зарегистрирована с подписью «ТИК-ТАК»', () => {
    const tab = TABS.find((item) => item.id === 'tiktak')
    expect(tab, 'вкладка «ТИК-ТАК» должна быть в списке вкладок').toBeTruthy()
    expect(tab?.label).toBe('ТИК-ТАК')
  })

  it('идёт после «Суток» — порядок прежних вкладок не ломается', () => {
    const ids = TABS.map((item) => item.id)
    expect(ids.indexOf('tiktak')).toBe(ids.indexOf('day') + 1)
    expect(ids.indexOf('day')).toBe(ids.indexOf('questions') + 1)
    expect(ids.indexOf('review')).toBe(ids.indexOf('agents') + 1)
    expect(ids.indexOf('questions')).toBe(ids.indexOf('review') + 1)
  })
})

describe('цели планировщика', () => {
  it('показывают имя, область, интервал и вкл/выкл', () => {
    const rows = targetRows(settings())
    expect(rows).toHaveLength(2)
    expect(rows[0].name).toBe('Матрица-РМЗ-1')
    expect(rows[0].area).toBe('matricarmz')
    expect(rows[0].interval).toBe('30m')
    expect(rows[0].enabled).toBe(true)
    expect(rows[0].tone).toBe('ok')
    expect(rows[1].enabled).toBe(false)
    expect(rows[1].tone).toBe('muted')
  })

  it('промт виден в строке — его и правит управляющий', () => {
    const rows = targetRows(settings())
    expect(rows[0].message).toContain('итоговую сводку')
  })

  it('считают включённые цели', () => {
    expect(enabledCount(settings())).toBe(1)
    expect(enabledCount(null)).toBe(0)
  })

  it('пустой снимок — пустые строки, а не одна фиктивная цель', () => {
    expect(targetRows(null)).toEqual([])
    expect(targetRows(settings({ targets: [] }))).toEqual([])
  })
})

describe('состояние службы', () => {
  it('жив — норма, молчит — смотрим', () => {
    expect(serviceLabel(status().service)).toBe('жив')
    expect(serviceTone(status().service)).toBe('ok')
    const silent = status({
      service: { state: 'молчит', alive: false, at: '01.12 20:00', ageSeconds: 900, pid: 1, targets: [] }
    })
    expect(serviceLabel(silent.service)).toBe('молчит')
    expect(serviceTone(silent.service)).toBe('warn')
  })

  it('«не работал» — отдельно от «молчит»', () => {
    const never = status({
      service: { state: 'не работал', alive: false, at: '', ageSeconds: 0, pid: 0, targets: [] }
    })
    expect(serviceTone(never.service)).toBe('muted')
  })

  it('состояние не прочитано — сказано прямо', () => {
    expect(serviceLabel(null)).toBe('состояние ещё не прочитано')
    expect(serviceTone(null)).toBe('muted')
  })

  it('пульс виден словами, а его отсутствие — тоже', () => {
    expect(pulseLabel(status().service)).toContain('пульс')
    expect(pulseLabel(status().service)).toContain('12 с назад')
    const never = status({
      service: { state: 'не работал', alive: false, at: '', ageSeconds: 0, pid: 0, targets: [] }
    })
    expect(pulseLabel(never.service)).toBe('пульса нет')
  })
})

describe('адаптация к нагрузке', () => {
  it('обычный режим говорится прямо, а не молчит', () => {
    expect(planLabel(status().plan)).toBe('режим: обычный')
    expect(planTone(status().plan)).toBe('ok')
  })

  it('снижение частоты видно словами — с причиной', () => {
    const plan = { mode: 'осторожный', factor: 3, maxTargets: 1, why: 'частота снижена: мало памяти' }
    expect(planLabel(plan)).toBe('частота снижена: мало памяти')
    expect(planLabel(plan)).toContain('мало памяти')
    expect(planTone(plan)).toBe('warn')
  })

  it('нет данных — «нет данных», а не пустота', () => {
    expect(planLabel(null)).toBe('нет данных')
    expect(planTone(null)).toBe('muted')
  })
})

describe('журнал тиков', () => {
  it('по каждой записи видно, что произошло и почему', () => {
    const rows = journalRows(status())
    expect(rows).toHaveLength(2)
    expect(rows[0].action).toBe('разбудил')
    expect(rows[0].tone).toBe('ok')
    expect(rows[1].action).toBe('пропустил')
    expect(rows[1].why).toContain('ход идёт')
    expect(rows[1].planWhy).toContain('мало памяти')
  })

  it('неизвестное действие — «—», а не выдуманное', () => {
    expect(actionLabel('sent')).toBe('разбудил')
    expect(actionLabel('skipped')).toBe('пропустил')
    expect(actionLabel('error')).toBe('сбой')
    expect(actionLabel('')).toBe('—')
    expect(actionTone('error')).toBe('bad')
    expect(actionTone('')).toBe('muted')
  })

  it('считает удачные тики', () => {
    expect(sentCount(status())).toBe(1)
    expect(sentCount(null)).toBe(0)
  })

  it('пустой журнал не роняет вкладку', () => {
    expect(journalRows(null)).toEqual([])
  })
})

describe('накопленный опыт', () => {
  it('заметки видны с итогом и целью', () => {
    const rows = experienceRows(status())
    expect(rows).toHaveLength(1)
    expect(rows[0].outcome).toBe('сработало')
    expect(rows[0].tone).toBe('ok')
    expect(rows[0].text).toContain('короткий промт')
  })

  it('«не сработало» — это знание, а не провал', () => {
    expect(outcomeTone('не сработало')).toBe('warn')
    expect(outcomeTone('сработало')).toBe('ok')
    expect(outcomeTone('')).toBe('muted')
  })

  it('пустой опыт не роняет вкладку', () => {
    expect(experienceRows(null)).toEqual([])
  })
})

describe('честность данных', () => {
  it('выключенная служба говорится прямо', () => {
    const text = settingsSummary(settings({ enabled: false }))
    expect(text).toContain('служба выключена')
    expect(text).toContain('целей: 1 из 2')
  })

  it('настройки не прочитаны — сказано прямо', () => {
    expect(settingsSummary(null)).toBe('настройки ещё не прочитаны')
  })

  it('пустой промт — проблема, а не молчание', () => {
    expect(promptProblem('')).toContain('промт пуст')
    expect(promptProblem('   ')).toContain('промт пуст')
    expect(promptProblem('Продолжай')).toBe('')
    expect(promptProblem('х'.repeat(4001))).toContain('слишком длинный')
  })
})
