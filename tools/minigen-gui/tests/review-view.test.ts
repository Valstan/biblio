import { describe, expect, it } from 'vitest'
import type { ReviewQueue } from '../src/shared/types'
import {
  MERGE_CONFIRM_LABEL,
  checksLabel,
  ciTone,
  conflictLabel,
  createdLabel,
  mergeBusy,
  mergeButton,
  mergeConfirm,
  mergeConfirmText,
  mergeIdle,
  mergeResult,
  mergeStateLabel,
  mergeTone,
  mergedRows,
  promptLabel,
  queueFreshness,
  reviewNotes,
  reviewRows,
  reviewSummary,
  reviewTone,
  stateLabel
} from '../src/renderer/src/tabs/review-view'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Вкладка «На проверку» в окне «МиниГена» (заказ владельца от 30.11:
 * очередь готовых PR круга).
 *
 * Проверяем то, что владелец увидит: вкладка **есть** в окне и идёт после
 * «Флота», сводка говорит «готово к мержу: N», зелёный PR готов, красный и
 * PR без проверок — нет, а пустая очередь не роняет окно.
 *
 * ⚠️ **Правда, а не «почти правда»** (промт КАРМАНА #392): конфликтный PR с
 * зелёным CI готовым **не** является, слитый PR виден как «слито», а
 * «сливается» не пишется нигде (это значило «можно слить»).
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
        state: 'OPEN',
        state_label: 'открыт',
        mergeable: 'MERGEABLE',
        merge_state: 'можно слить',
        base: 'main',
        created_at: '2026-11-19T12:07:16Z',
        head: 'feature/vault-passport-step',
        ci: [{ name: 'gates', status: 'успешно' }],
        ci_state: 'зелёный',
        has_prompt: true,
        prompt_id: 205,
        ready_to_merge: true,
        ready_reason: ''
      },
      {
        project: 'trener',
        repo: 'Valstan/trener',
        name: 'trener',
        number: 12,
        title: 'fix: приёмка без grep -q',
        state: 'OPEN',
        state_label: 'открыт',
        mergeable: 'MERGEABLE',
        merge_state: 'можно слить',
        base: 'main',
        created_at: '2026-11-07T16:06:16Z',
        head: 'fix/accept',
        ci: [{ name: 'build', status: 'провалено' }],
        ci_state: 'красный',
        has_prompt: false,
        prompt_id: 0,
        ready_to_merge: false,
        ready_reason: 'проверки CI красные — сначала почините'
      },
      {
        project: 'memory',
        repo: 'Valstan/memory',
        name: 'memory',
        number: 4,
        title: 'Ядро Памяти',
        state: 'OPEN',
        state_label: 'открыт',
        mergeable: 'MERGEABLE',
        merge_state: 'можно слить',
        base: 'main',
        created_at: '2026-11-28T19:15:32Z',
        head: 'feat/core',
        ci: [],
        ci_state: 'нет проверок',
        has_prompt: false,
        prompt_id: 0,
        ready_to_merge: false,
        ready_reason: 'у PR нет проверок CI'
      },
      {
        // ⚠️ Конфликтный PR с **зелёным** CI — ровно тот случай, который
        // панель называла «готовым к мержу» (промт КАРМАНА #392).
        project: 'KARMAN',
        repo: 'Valstan/karman',
        name: 'karman',
        number: 415,
        title: 'chore(session): handoff — архив промта #298',
        state: 'OPEN',
        state_label: 'открыт',
        mergeable: 'CONFLICTING',
        merge_state: 'конфликт',
        merge_reason: 'конфликт с `main` — ветка выросла не от свежей `main`',
        conflict_files: ['docs/SESSION_HANDOFF.md'],
        base: 'main',
        created_at: '2026-11-30T16:31:51Z',
        head: 'chore/session-close-2026-11-30-298b',
        ci: [{ name: 'gates', status: 'успешно' }],
        ci_state: 'зелёный',
        has_prompt: true,
        prompt_id: 298,
        ready_to_merge: false,
        ready_reason: 'конфликт с `main` — ветка выросла не от свежей `main`'
      }
    ],
    merged: [
      {
        project: 'GONBA',
        repo: 'Valstan/Gonba',
        name: 'Gonba',
        number: 345,
        title: 'chore(session): закрытие сессии 30.11',
        state: 'MERGED',
        state_label: 'слито',
        merged_at: '2026-11-30T19:01:05Z',
        head: 'chore/session-close',
        url: 'https://github.com/Valstan/Gonba/pull/345'
      }
    ],
    unreadable: [],
    total: 4,
    ready: 1,
    notes: [],
    at: 1796060000,
    age: 12,
    refreshing: false,
    ...over
  }
}

describe('вкладка «На проверку»', () => {
  it('вкладка есть в окне и идёт после «Агентов»', () => {
    const ids = TABS.map((item) => item.id)
    expect(ids).toContain('review')
    expect(TABS.map((item) => item.label)).toContain('На проверку')
    // ⚠️ Отдельной вкладки «Флот» больше нет (промт КАРМАНА #477): «Агенты»
    // и «Флот» — один экран, поэтому «На проверку» идёт сразу за ним.
    expect(ids).not.toContain('fleet')
    expect(ids.indexOf('review')).toBe(ids.indexOf('agents') + 1)
  })

  it('сводка: сколько готово к мержу и сколько открытых PR', () => {
    const text = reviewSummary(queue())
    expect(text).toContain('готово к мержу: 1')
    expect(text).toContain('всего открытых PR: 4')
  })

  it('тон сводки: есть готовые — норма, пусто — тихо', () => {
    expect(reviewTone(queue())).toBe('ok')
    expect(reviewTone(queue({ ready: 0 }))).toBe('muted')
    expect(reviewTone(null)).toBe('bad')
  })

  it('строки очереди: проект, PR, тема, CI, промт и готовность', () => {
    const rows = reviewRows(queue())
    expect(rows).toHaveLength(4)
    expect(rows[0].project).toBe('KARMAN')
    expect(rows[0].pr).toBe('#380')
    expect(rows[0].title).toContain('паспортного входа')
    expect(rows[0].ci).toBe('зелёный')
    expect(rows[0].ciTone).toBe('ok')
    expect(rows[0].checks).toBe('gates')
    expect(rows[0].prompt).toBe('#205')
    expect(rows[0].ready).toBe('да')
    expect(rows[0].created).toBe('19.11.2026')
    expect(rows[0].state).toBe('открыт')
    expect(rows[0].merge).toBe('можно слить')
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

  it('подписи: промт, дата, проверки', () => {
    expect(promptLabel(205)).toBe('#205')
    expect(promptLabel(0)).toBe('—')
    expect(promptLabel(205, false)).toBe('—')
    expect(createdLabel('2026-11-07T16:06:16Z')).toBe('07.11.2026')
    expect(createdLabel('')).toBe('—')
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
 * Правда вместо «почти правды» (промт КАРМАНА #392): конфликтный PR с
 * зелёным CI не готов, причина называется словами, слитый PR виден как
 * «слито», а слово «сливается» не пишется нигде.
 */
describe('правда очереди (промт КАРМАНА #392)', () => {
  it('конфликтный PR с зелёным CI не готов к мержу', () => {
    const rows = reviewRows(queue())
    const conflict = rows[3]
    expect(conflict.ci).toBe('зелёный')
    expect(conflict.ready).toBe('нет')
    expect(conflict.readyTone).toBe('muted')
    expect(conflict.merge).toBe('конфликт')
    expect(conflict.mergeTone).toBe('bad')
    expect(conflict.conflict).toBe('конфликт с main: docs/SESSION_HANDOFF.md')
  })

  it('причина конфликта — словами, без сырой строки GitHub', () => {
    const rows = reviewRows(queue())
    expect(rows[3].mergeReason).toContain('конфликт')
    expect(rows[3].mergeReason).toContain('main')
    expect(rows[3].mergeReason).not.toContain('merge commit cannot be cleanly created')
  })

  it('состояние PR: открыт / слито / закрыт', () => {
    expect(stateLabel({ state: 'OPEN' })).toBe('открыт')
    expect(stateLabel({ state: 'MERGED' })).toBe('слито')
    expect(stateLabel({ state: 'CLOSED' })).toBe('закрыт')
    expect(stateLabel({})).toBe('—')
    expect(stateLabel({ state: 'MERGED', state_label: 'слито' })).toBe('слито')
  })

  it('состояние слияния: «можно слить», а не «сливается»', () => {
    expect(mergeStateLabel({ merge_state: 'можно слить' })).toBe('можно слить')
    expect(mergeStateLabel({ mergeable: 'MERGEABLE' })).toBe('можно слить')
    expect(mergeStateLabel({ mergeable: 'CONFLICTING' })).toBe('конфликт')
    expect(mergeStateLabel({})).toBe('—')
    expect(mergeStateLabel({ merge_state: 'можно слить' })).not.toBe('сливается')
    expect(mergeTone('можно слить')).toBe('ok')
    expect(mergeTone('конфликт')).toBe('bad')
    expect(mergeTone('заблокировано')).toBe('bad')
    expect(mergeTone('отстаёт')).toBe('warn')
  })

  it('конфликт с файлами — одной строкой', () => {
    const items = queue().items
    expect(conflictLabel(items[3])).toBe('конфликт с main: docs/SESSION_HANDOFF.md')
    expect(conflictLabel(items[0])).toBe('')
    expect(conflictLabel(undefined)).toBe('')
    const withoutFiles = { ...items[3], conflict_files: [] }
    expect(conflictLabel(withoutFiles)).toBe('конфликт с main')
  })

  it('слитый PR виден как «слито» и ушёл из очереди', () => {
    const merged = mergedRows(queue())
    expect(merged).toHaveLength(1)
    expect(merged[0].number).toBe(345)
    expect(merged[0].state_label).toBe('слито')
    expect(merged[0].merged_at).toBe('2026-11-30T19:01:05Z')
    expect(mergedRows(null)).toEqual([])
    expect(mergedRows(queue({ merged: [] }))).toEqual([])
  })

  it('свежесть данных видна: сколько секунд снимку', () => {
    expect(queueFreshness(queue())).toContain('12 с назад')
    expect(queueFreshness(queue({ refreshing: true }))).toContain('обновляется')
    expect(queueFreshness(queue({ age: 180 }))).toContain('мин назад')
    expect(queueFreshness(null)).toBe('')
  })
})

/**
 * Кнопка «Слить» (заказ владельца 30.11: решение о мерже остаётся за
 * владельцем — но кнопка в панели теперь есть).
 *
 * Проверяем: кнопка активна только у действительно готового PR, у остальных
 * — честная причина; подтверждение в два шага; после мержа — «Слито» со
 * ссылкой на PR, а при отказе — причина словами.
 */
describe('кнопка «Слить» в очереди', () => {
  it('кнопка активна только у PR, который действительно готов', () => {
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

  it('у конфликтного PR кнопка неактивна, а рядом — причина', () => {
    const conflict = queue().items[3]
    const button = mergeButton(conflict)
    expect(button.enabled).toBe(false)
    expect(button.hint).toContain('конфликт')
    expect(button.hint).toContain('main')
  })

  it('подтверждение в два шага говорит, что именно сливается', () => {
    const text = mergeConfirmText(queue().items[0])
    expect(text).toContain('#380')
    expect(text).toContain('Valstan/karman')
    expect(text).toContain('squash')
    expect(MERGE_CONFIRM_LABEL).toBe('Точно?')
  })

  it('подтверждение отвечает на вопрос «слить — это всё-таки смержить?»', () => {
    // ⚠️ Заказ владельца (01.12, промт КАРМАНА #511): «я не понимаю, что
    // такое «слить» — это всё-таки смержить или что». Значит текст обязан
    // сказать: **влить PR в `main` репозитория X**, и что будет после.
    const text = mergeConfirmText(queue().items[0])
    expect(text).toContain('вольётся в «main»')
    expect(text).toContain('Valstan/karman')
    expect(text).toContain('закроется')
    expect(text).toContain('решение владельца')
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

  it('исходный текст GitHub — деталью, а не причиной', () => {
    const failed = mergeResult({
      ok: false,
      merged: false,
      error: 'конфликт с `main` — перебазируй ветку на свежую `main`',
      detail: 'Pull request is not mergeable: the merge commit cannot be cleanly created'
    })
    expect(failed.text).toContain('конфликт')
    expect(failed.text).not.toContain('merge commit cannot be cleanly created')
    expect(failed.detail).toContain('merge commit cannot be cleanly created')
  })
})
