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
  desktopScanNote,
  memoryLabel,
  sendResultText,
  switchConfirmText,
  switchResultText,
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

  it('⚠️ подтверждение обещает бесшовность, а не перезапуск окна', () => {
    // Живой случай 05.12: смена входа **бесшовна** (эпоха сохраняется, токен
    // подставляется на каждый запрос) — обещать перезапуск нельзя, это пугало
    // владельца зря.
    const confirm = switchConfirmText('Мозг')
    expect(confirm).toContain('перезапускать окно не нужно')
    expect(confirm).not.toContain('в следующей сессии')
  })

  it('ответ о смене аккаунта говорит, откуда взят аккаунт', () => {
    expect(switchResultText(null)).toBe('')
    const pool = switchResultText({
      ok: true,
      source: 'пул КАРМАНА',
      seamless: true,
      why: 'Карман отдал аккаунт'
    })
    expect(pool).toContain('пул КАРМАНА')
    expect(pool).toContain('перезапуск не нужен')
    const own = switchResultText({
      ok: true,
      source: 'своя ротация',
      seamless: true,
      why: 'аккаунт взят из p-kompik'
    })
    expect(own).toContain('своя ротация')
    expect(own).toContain('p-kompik')
    const failed = switchResultText({ ok: false, why: 'у Кармана нет адреса или токена' })
    expect(failed).toContain('не сменили')
    expect(failed).toContain('нет адреса или токена')
    expect(switchResultText({ error: 'нет такой области' })).toContain('нет такой области')
  })

  it('⚠️ неудача поиска десктопов показывается с причиной, а не «десктопов нет»', () => {
    // Живой случай 05.12: снимок процессов отвалился — и владелец увидел
    // «открытых десктопов нет», хотя окно было на экране.
    expect(desktopScanNote(null)).toBe('')
    expect(desktopScanNote({ ok: true })).toBe('')
    expect(desktopScanNote({ ok: false, why: 'PowerShell не ответил' })).toContain(
      'PowerShell не ответил'
    )
    expect(desktopScanNote({ ok: false, why: 'PowerShell не ответил', stale: true })).toContain(
      'прошлый'
    )
    expect(desktopScanNote({ ok: false, why: '', scanning: true })).toContain('Ищем')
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
