import { describe, expect, it } from 'vitest'
import type { ReviewQueue } from '../src/shared/types'
import {
  MERGE_CONFIRM_LABEL,
  checksLabel,
  ciTone,
  createdLabel,
  mergeableLabel,
  mergeBusy,
  mergeButton,
  mergeConfirm,
  mergeConfirmText,
  mergeIdle,
  mergeResult,
  promptLabel,
  reviewNotes,
  reviewRows,
  reviewSummary,
  reviewTone
} from '../src/renderer/src/tabs/review-view'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Вкладка «На проверку» в окне «МиниГена» (заказ владельца от 30.11:
 * очередь готовых PR круга).
 *
 * Проверяем то, что владелец увидит: вкладка **есть** в окне и идёт после
 * «Флота», сводка говорит «готово к мержу: N», зелёный PR готов, красный и
 * PR без проверок — нет, а пустая очередь не роняет окно.
 */

function queue(over: Partial<ReviewQueue> = {}): ReviewQueue {
  return {
    items: [
      {
        project: 'KARMAN',
        repo: 'Valstan/karman',
        name: 'karman',
        number: 380,
        title: 'feat(secrets): копируемый шаг паспортного входа',
        mergeable: 'MERGEABLE',
        created_at: '2026-11-19T12:07:16Z',
        head: 'feature/vault-passport-step',
        ci: [{ name: 'gates', status: 'успешно' }],
        ci_state: 'зелёный',
        has_prompt: true,
        prompt_id: 205,
        ready_to_merge: true
      },
      {
        project: 'trener',
        repo: 'Valstan/trener',
        name: 'trener',
        number: 12,
        title: 'fix: приёмка без grep -q',
        mergeable: 'MERGEABLE',
        created_at: '2026-11-07T16:06:16Z',
        head: 'fix/accept',
        ci: [{ name: 'build', status: 'провалено' }],
        ci_state: 'красный',
        has_prompt: false,
        prompt_id: 0,
        ready_to_merge: false
      },
      {
        project: 'memory',
        repo: 'Valstan/memory',
        name: 'memory',
        number: 4,
        title: 'Ядро Памяти',
        mergeable: 'MERGEABLE',
        created_at: '2026-11-28T19:15:32Z',
        head: 'feat/core',
        ci: [],
        ci_state: 'нет проверок',
        has_prompt: false,
        prompt_id: 0,
        ready_to_merge: false
      }
    ],
    unreadable: [],
    total: 3,
    ready: 1,
    notes: [],
    ...over
  }
}

describe('вкладка «На проверку»', () => {
  it('вкладка есть в окне и идёт после «Флота»', () => {
    const ids = TABS.map((item) => item.id)
    expect(ids).toContain('review')
    expect(TABS.map((item) => item.label)).toContain('На проверку')
    expect(ids.indexOf('review')).toBe(ids.indexOf('fleet') + 1)
  })

  it('сводка: сколько готово к мержу и сколько открытых PR', () => {
    const text = reviewSummary(queue())
    expect(text).toContain('готово к мержу: 1')
    expect(text).toContain('всего открытых PR: 3')
  })

  it('тон сводки: есть готовые — норма, пусто — тихо', () => {
    expect(reviewTone(queue())).toBe('ok')
    expect(reviewTone(queue({ ready: 0 }))).toBe('muted')
    expect(reviewTone(null)).toBe('bad')
  })

  it('строки очереди: проект, PR, тема, CI, промт и готовность', () => {
    const rows = reviewRows(queue())
    expect(rows).toHaveLength(3)
    expect(rows[0].project).toBe('KARMAN')
    expect(rows[0].pr).toBe('#380')
    expect(rows[0].title).toContain('паспортного входа')
    expect(rows[0].ci).toBe('зелёный')
    expect(rows[0].ciTone).toBe('ok')
    expect(rows[0].checks).toBe('gates')
    expect(rows[0].prompt).toBe('#205')
    expect(rows[0].ready).toBe('да')
    expect(rows[0].created).toBe('19.11.2026')
  })

  it('красный PR и PR без проверок не готовы к мержу', () => {
    const rows = reviewRows(queue())
    expect(rows[1].ci).toBe('красный')
    expect(rows[1].ciTone).toBe('bad')
    expect(rows[1].ready).toBe('нет')
    expect(rows[1].readyTone).toBe('muted')
    expect(rows[2].ci).toBe('нет проверок')
    expect(rows[2].ciTone).toBe('muted')
    expect(rows[2].ready).toBe('нет')
    expect(rows[2].checks).toBe('—')
    expect(rows[2].prompt).toBe('—')
  })

  it('тона состояний проверок', () => {
    expect(ciTone('зелёный')).toBe('ok')
    expect(ciTone('красный')).toBe('bad')
    expect(ciTone('ждёт')).toBe('warn')
    expect(ciTone('нет проверок')).toBe('muted')
  })

  it('подписи: промт, дата, мержабельность, проверки', () => {
    expect(promptLabel(205)).toBe('#205')
    expect(promptLabel(0)).toBe('—')
    expect(promptLabel(205, false)).toBe('—')
    expect(createdLabel('2026-11-07T16:06:16Z')).toBe('07.11.2026')
    expect(createdLabel('')).toBe('—')
    expect(mergeableLabel('MERGEABLE')).toBe('сливается')
    expect(mergeableLabel('CONFLICTING')).toBe('конфликт')
    expect(mergeableLabel('')).toBe('—')
    expect(checksLabel([{ name: 'a' }, { name: 'b' }])).toBe('a, b')
    expect(checksLabel([])).toBe('—')
    expect(checksLabel(undefined)).toBe('—')
  })

  it('непрочитанный проект виден словами, а не молча', () => {
    const notes = reviewNotes(
      queue({
        unreadable: [
          { project: 'memory', repo: 'Valstan/memory', reason: 'сеть недоступна' }
        ]
      })
    )
    expect(notes.some((note) => note.includes('memory'))).toBe(true)
    expect(notes.some((note) => note.includes('сеть недоступна'))).toBe(true)
  })

  it('пустая очередь не падает: пустые таблицы и честные слова', () => {
    expect(reviewSummary(null)).toBe('очередь не спросили')
    expect(reviewRows(null)).toEqual([])
    expect(reviewNotes(null)).toEqual([])
    const empty = queue({ items: [], total: 0, ready: 0 })
    expect(reviewRows(empty)).toEqual([])
    expect(reviewSummary(empty)).toContain('готово к мержу: 0')
  })
})

/**
 * Кнопка «Слить» (заказ владельца 30.11: решение о мерже остаётся за
 * владельцем — но кнопка в панели теперь есть).
 *
 * Проверяем: кнопка активна только у PR с зелёным CI, у остальных — честная
 * причина; подтверждение в два шага; после мержа — «Слито» со ссылкой на PR,
 * а при отказе — причина словами.
 */
describe('кнопка «Слить» в очереди', () => {
  it('кнопка активна только у PR с зелёным CI', () => {
    const items = queue().items
    const green = mergeButton(items[0])
    expect(green.label).toBe('Слить')
    expect(green.enabled).toBe(true)
    expect(green.hint).toBe('')

    const red = mergeButton(items[1])
    expect(red.enabled).toBe(false)
    expect(red.hint).toContain('красные')

    const without = mergeButton(items[2])
    expect(without.enabled).toBe(false)
    expect(without.hint).toContain('нет проверок')
  })

  it('подтверждение в два шага говорит, что именно сливается', () => {
    const text = mergeConfirmText(queue().items[0])
    expect(text).toContain('#380')
    expect(text).toContain('Valstan/karman')
    expect(text).toContain('squash')
    expect(MERGE_CONFIRM_LABEL).toBe('Точно?')
  })

  it('состояния кнопки: ждёт, сливает, слито, отказ', () => {
    expect(mergeIdle().status).toBe('idle')
    expect(mergeConfirm(queue().items[0]).status).toBe('confirm')
    expect(mergeBusy().status).toBe('busy')

    const done = mergeResult({
      ok: true,
      merged: true,
      pr: { repo: 'Valstan/karman', number: 380, url: 'https://github.com/Valstan/karman/pull/380' }
    })
    expect(done.status).toBe('done')
    expect(done.text).toBe('Слито')
    expect(done.url).toBe('https://github.com/Valstan/karman/pull/380')

    const failed = mergeResult({ ok: false, merged: false, error: 'проверки CI не зелёные' })
    expect(failed.status).toBe('failed')
    expect(failed.text).toContain('Не слилось')
    expect(failed.text).toContain('проверки CI не зелёные')
    expect(failed.url).toBe('')
  })

  it('отказ без причины всё равно говорит словами', () => {
    const failed = mergeResult(null)
    expect(failed.status).toBe('failed')
    expect(failed.text).toContain('причина неизвестна')
  })
})

