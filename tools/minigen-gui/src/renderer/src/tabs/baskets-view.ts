import type { BasketSection, BasketsSnapshot } from '@shared/types'

/**
 * Корзины разделов — вид для окна (чистые функции, чтобы проверялось тестом).
 *
 * Заказ владельца (02.12.2026): «я ничего этого не вижу и не в курне, что это
 * работает» — после того, как критические события клиентов «Матрицы РМЗ» пошли
 * в корзину промтов раздела, а полосы взяли их в работу. Значит: корзины
 * разделов машины должны быть видны **в окне**, а не только в чужом разделе
 * КАРМАНА.
 */

export const DASH = '—'

export interface BasketRow {
  /** раздел промтов («MatricaRMZ», «biblio», …) */
  section: string
  /** почему раздел не прочитан (пусто — прочитан) */
  error: string
  /** строки записей: «#637 Критическое событие: …» */
  entries: string[]
  /** сколько записей ещё не объявлено владельцу */
  newCount: number
  /** в разделе есть критическое событие — оно требует внимания */
  critical: boolean
}

/** Критическое событие — автозапись сервера проекта, а не диктовка владельца. */
export function isCriticalTitle(title: string): boolean {
  return String(title || '').toLowerCase().includes('критическое событие')
}

/** Строка записи: «#637 Критическое событие: Очередь отправки…». */
export function entryLabel(id: number, title: string): string {
  const text = String(title || '').trim()
  return text ? `#${id} ${text}` : `#${id}`
}

/** Строки разделов — для таблицы окна. */
export function basketRows(snapshot: BasketsSnapshot | null): BasketRow[] {
  const sections = snapshot?.sections ?? []
  return sections.map((section: BasketSection) => {
    const entries = (section.entries ?? []).map((entry) =>
      entryLabel(entry.id, entry.title)
    )
    const critical = (section.entries ?? []).some(
      (entry) => entry.critical || isCriticalTitle(entry.title)
    )
    return {
      section: section.section || DASH,
      error: section.error || '',
      entries,
      newCount: Number(section.new_count ?? 0),
      critical
    }
  })
}

/** Итог одной строкой: «MatricaRMZ: 4 новых · biblio: 0». */
export function basketSummary(snapshot: BasketsSnapshot | null): string {
  const rows = basketRows(snapshot)
  if (!rows.length) return 'снимок не пришёл'
  const fresh = rows.filter((row) => row.newCount > 0)
  if (!fresh.length) return 'новых записей нет'
  return fresh.map((row) => `${row.section}: ${row.newCount} новых`).join(' · ')
}

/** Счётчики для шапки вкладки. */
export function basketTotals(snapshot: BasketsSnapshot | null): {
  sections: number
  entries: number
  newCount: number
  critical: number
} {
  const rows = basketRows(snapshot)
  return {
    sections: rows.length,
    entries: rows.reduce((sum, row) => sum + row.entries.length, 0),
    newCount: rows.reduce((sum, row) => sum + row.newCount, 0),
    critical: rows.filter((row) => row.critical).length
  }
}
