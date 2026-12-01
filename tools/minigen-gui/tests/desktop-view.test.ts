/**
 * Тесты панели «живого десктопа» (промт КАРМАНА #511).
 *
 * ⚠️ Проверяем слова и решения, которые владелец видит:
 * - что значит кнопка «Продолжай» и куда уходит команда;
 * - что делает смена аккаунта и что остаётся за владельцем;
 * - сколько памяти ест десктоп (ноль — «не измерили», а не «ноль»).
 */

import { describe, expect, it } from 'vitest'
import {
  SEND_HINT,
  SEND_LABEL,
  SEND_PLACEHOLDER,
  SWITCH_HINT,
  SWITCH_LABEL,
  memoryLabel,
  sendResultText,
  switchConfirmText,
  whereLabel
} from '../src/renderer/src/tabs/desktop-view'

describe('панель живого десктопа', () => {
  it('кнопка «Продолжай» называет канал честно', () => {
    expect(SEND_LABEL).toBe('Продолжай')
    expect(SEND_PLACEHOLDER.trim()).toBe('Продолжай:')
    // ⚠️ Канал — рантайм области, а не «окно десктопа»: прямого канала внутрь
    // чужого окна у приложения нет, и обещать его нельзя.
    expect(SEND_HINT).toContain('mcode exec')
    expect(SEND_HINT).not.toContain('окно десктопа')
  })

  it('смена аккаунта говорит, что делает программа и что остаётся за владельцем', () => {
    expect(SWITCH_LABEL).toBe('Сменить аккаунт')
    expect(SWITCH_HINT).toContain('пула КАРМАНА')
    expect(SWITCH_HINT).toContain('вход в браузере')
    const confirm = switchConfirmText('Мозг')
    expect(confirm).toContain('Мозг')
    expect(confirm).toContain('пула КАРМАНА')
  })

  it('подтверждение смены аккаунта говорит и про область без названия', () => {
    expect(switchConfirmText('')).toContain('—')
  })

  it('память: ноль — это «не измерили», а не «ноль памяти»', () => {
    expect(memoryLabel(0)).toBe('—')
    expect(memoryLabel(-5)).toBe('—')
    expect(memoryLabel(378)).toBe('378 МБ')
    expect(memoryLabel(2287)).toBe('2.2 ГБ')
  })

  it('место исполнения: пусто — «не знаем», а не выдумка', () => {
    expect(whereLabel('')).toBe('—')
    expect(whereLabel('D:\\repo\\manager')).toBe('D:\\repo\\manager')
  })

  it('отказ — это причина, а не «не получилось»', () => {
    expect(sendResultText(null)).toBe('')
    expect(sendResultText({ ok: true, delivered: true })).toBe('реплика принята сессией')
    expect(
      sendResultText({ ok: false, why: 'сессия уже закрыта — команда не отправлялась' })
    ).toContain('сессия уже закрыта')
    expect(sendResultText({ error: 'нет такой области' })).toContain('нет такой области')
  })
})
