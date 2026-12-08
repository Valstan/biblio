import { describe, expect, it } from 'vitest'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Вкладки окна — **ровно пять**, по критериям ядра.
 *
 * ⚠️ Это **страховка от разрастания**: вкладок было шестнадцать, и понять,
 * что в них нужно, было невозможно (заказ владельца 08.12.2026). Тест падает,
 * если вкладка добавлена без записи в отчёт о рефакторинге.
 */
describe('вкладки окна', () => {
  it('их ровно пять', () => {
    expect(TABS).toHaveLength(5)
  })

  it('они такие и с такими подписями', () => {
    expect(TABS.map((item) => item.id)).toEqual([
      'status',
      'daemons',
      'journal',
      'decisions',
      'settings'
    ])
    expect(TABS.map((item) => item.label)).toEqual([
      'Состояние',
      'Демоны',
      'Журнал',
      'Решения',
      'Настройки'
    ])
  })

  it('вырезанные экраны не вернулись', () => {
    const gone = ['agents', 'fleet', 'review', 'questions', 'day', 'tiktak',
      'stats', 'network', 'chat', 'genes', 'cuttings', 'prompts', 'baskets',
      'update']
    for (const item of TABS) {
      expect(gone).not.toContain(item.id)
    }
  })
})
