import { describe, expect, it } from 'vitest'
import { readFileSync } from 'fs'
import { join } from 'path'
import {
  LAUNCH_HINTS,
  LAUNCH_LABELS,
  LAUNCH_OPTIONS,
  LAUNCH_VALUES,
  launchConfirmText,
  launchExplicit,
  launchHint,
  launchLabel,
  launchLabelOfArea,
  launchModeOfArea,
  launchSwitchFailed,
  launchSwitchNote,
  modeChangeNeedsStop,
  normalizeLaunchMode
} from '../src/renderer/src/tabs/launch-view'

/**
 * Переключатель режима запуска агента (промт КАРМАНА #283, полоса 1).
 *
 * Заказ владельца (30.11, голосом): «один десктоп и много сессий — переключатель,
 * замер памяти, круговорот». Проверяем:
 *
 * 1. **ровно три режима** — свой десктоп / вкладка в «МиниГене» / без окна;
 * 2. **режим области важнее общего**;
 * 3. **смена режима — один порядок**: прежнее останавливается, новое поднимается,
 *    а переписка сохраняется (это сказано владельцу в подтверждении);
 * 4. **словарь один**: окно и ядро говорят об одном и том же.
 */

const bridge = readFileSync(
  join(__dirname, '../bridge/minigen_agent_chats.py'),
  'utf8'
)

describe('переключатель режима запуска агента (#283)', () => {
  it('ровно три режима — и слова те же, что в ядре', () => {
    expect([...LAUNCH_VALUES]).toEqual(['desktop', 'tab', 'headless'])
    expect(LAUNCH_OPTIONS.map((item) => item.value)).toEqual([...LAUNCH_VALUES])
    // ⚠️ Словарь — один: окно читает его из того же места, что и ядро.
    for (const value of LAUNCH_VALUES) {
      expect(bridge).toContain(`"${value}"`)
    }
  })

  it('у каждого режима есть подпись и объяснение', () => {
    for (const value of LAUNCH_VALUES) {
      expect(LAUNCH_LABELS[value].length).toBeGreaterThan(0)
      expect(LAUNCH_HINTS[value].length).toBeGreaterThan(0)
      expect(launchHint(value)).toBe(LAUNCH_HINTS[value])
    }
  })

  it('пустое и «auto» — режим по умолчанию, а не выдуманный', () => {
    expect(normalizeLaunchMode('')).toBe('desktop')
    expect(normalizeLaunchMode('auto')).toBe('desktop')
    expect(normalizeLaunchMode('телепат')).toBe('desktop')
    expect(normalizeLaunchMode('tab')).toBe('tab')
  })

  it('режим области важнее общего', () => {
    const area = { launch: 'headless', launchEffective: 'headless' }
    expect(launchModeOfArea(area, 'desktop')).toBe('headless')
    // области своего режима нет ⇒ действует общий
    expect(launchModeOfArea({ launch: '' }, 'tab')).toBe('tab')
    expect(launchExplicit({ launch: 'tab' })).toBe(true)
    expect(launchExplicit({ launch: '' })).toBe(false)
  })

  it('подпись режима — та же, что у ядра', () => {
    expect(launchLabel('tab')).toBe('вкладка в «МиниГене»')
    expect(launchLabelOfArea({ launchTitle: 'без окна' })).toBe('без окна')
  })

  it('смена режима — это всегда перезапуск', () => {
    expect(modeChangeNeedsStop('desktop', 'tab')).toBe(true)
    expect(modeChangeNeedsStop('tab', 'desktop')).toBe(true)
    expect(modeChangeNeedsStop('tab', 'tab')).toBe(false)
  })

  it('подтверждение говорит: прежнее остановят, переписка сохранится', () => {
    const text = launchConfirmText('Идеи', 'desktop', 'tab')
    expect(text).toContain('Идеи')
    expect(text).toContain('свой десктоп')
    expect(text).toContain('вкладка в «МиниГене»')
    expect(text.toLowerCase()).toContain('переписка')
    expect(text).toContain('остановлено')
  })

  it('отказ моста виден, а не прячется', () => {
    expect(launchSwitchFailed({ error: 'нет такой области' })).toBe(true)
    expect(launchSwitchFailed({ ok: true })).toBe(false)
    expect(launchSwitchNote({ error: 'нет такой области' })).toContain('нет такой области')
    expect(launchSwitchNote({ title: 'без окна', previous_title: 'свой десктоп' }))
      .toContain('свой десктоп')
  })
})
