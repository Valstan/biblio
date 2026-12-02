import { describe, expect, it } from 'vitest'
import type { BasketsSnapshot } from '../src/shared/types'
import {
  basketRows,
  basketSummary,
  basketTotals,
  entryLabel,
  isCriticalTitle
} from '../src/renderer/src/tabs/baskets-view'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Вкладка «Корзины» в окне «МиниГена» (заказ владельца 02.12.2026: «я ничего
 * этого не вижу и не в курне, что это работает» — после того, как критические
 * события клиентов «Матрицы РМЗ» пошли в корзину промтов раздела, а полосы
 * взяли их в работу).
 *
 * Проверяем то, что владелец увидит: вкладка **есть** в окне, по разделу видно
 * что в корзине лежит, критическое событие помечено, а пустой снимок не роняет
 * окно и не врёт «новых записей нет».
 */

function snapshot(over: Partial<BasketsSnapshot> = {}): BasketsSnapshot {
  return {
    ok: true,
    new_total: 2,
    sections_count: 2,
    sections: [
      {
        section: 'MatricaRMZ',
        error: '',
        new_count: 2,
        entries: [
          {
            id: 637,
            title: 'Критическое событие: Очередь отправки на сервер застряла',
            critical: true,
            new: true
          },
          { id: 512, title: 'Релиз без команды: версия уходит сама', critical: false }
        ]
      },
      { section: 'biblio', error: 'токена раздела biblio нет', new_count: 0, entries: [] }
    ],
    ...over
  }
}

describe('вкладка «Корзины»', () => {
  it('вкладка есть в окне', () => {
    expect(TABS.some((tab) => tab.id === 'baskets')).toBe(true)
  })

  it('по разделу видно, что в корзине лежит', () => {
    const rows = basketRows(snapshot())
    expect(rows.length).toBe(2)
    expect(rows[0].section).toBe('MatricaRMZ')
    expect(rows[0].entries[0]).toContain('#637')
    expect(rows[0].entries[0]).toContain('Критическое событие')
  })

  it('критическое событие помечено, обычная запись — нет', () => {
    const rows = basketRows(snapshot())
    expect(rows[0].critical).toBe(true)
    expect(isCriticalTitle('Критическое событие: Очередь')).toBe(true)
    expect(isCriticalTitle('Релиз без команды')).toBe(false)
  })

  it('непрочитанный раздел говорит причину, а не молчит', () => {
    const rows = basketRows(snapshot())
    expect(rows[1].error).toContain('токена раздела')
    expect(rows[1].entries.length).toBe(0)
  })

  it('сводка говорит, где новые записи', () => {
    expect(basketSummary(snapshot())).toContain('MatricaRMZ')
    expect(basketSummary(snapshot())).toContain('2 новых')
  })

  it('пустой снимок не выдумывает новых записей', () => {
    const empty = basketSummary(null)
    expect(empty).toBe('снимок не пришёл')
    const totals = basketTotals(null)
    expect(totals.sections).toBe(0)
    expect(totals.newCount).toBe(0)
  })

  it('счётчики считают разделы, записи и новые', () => {
    const totals = basketTotals(snapshot())
    expect(totals.sections).toBe(2)
    expect(totals.entries).toBe(2)
    expect(totals.newCount).toBe(2)
    expect(totals.critical).toBe(1)
  })

  it('запись без названия не теряет номер', () => {
    expect(entryLabel(42, '')).toBe('#42')
  })
})
