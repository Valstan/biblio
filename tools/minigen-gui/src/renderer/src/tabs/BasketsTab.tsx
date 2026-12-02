import { useEffect, useState } from 'react'
import type { BasketsSnapshot } from '@shared/types'
import { api } from '../api'
import { basketRows, basketSummary, basketTotals, DASH } from './baskets-view'

/**
 * «Корзины» — что лежит в корзинах промтов разделов машины.
 *
 * Заказ владельца (02.12.2026): «я ничего этого не вижу и не в курне, что это
 * работает». Здесь видно: какой раздел, что в нём лежит, что пришло нового и
 * где критическое событие (такое приходит от сервера проекта само — его взяла
 * в работу полоса, а владелец должен знать об этом без подсказки).
 */

const REFRESH_MS = 15000

export default function BasketsTab() {
  const [snapshot, setSnapshot] = useState<BasketsSnapshot | null>(null)
  const [error, setError] = useState('')

  const load = async () => {
    try {
      const data = await api.baskets()
      setSnapshot(data)
      setError('')
      return data
    } catch (err) {
      setError(String((err as Error)?.message || err))
      return null
    }
  }

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), REFRESH_MS)
    return () => window.clearInterval(timer)
  }, [])

  const rows = basketRows(snapshot)
  const totals = basketTotals(snapshot)

  return (
    <section>
      <div className="row head">
        <h2>Корзины промтов разделов</h2>
        <div className="row">
          <span className="muted small">{basketSummary(snapshot)}</span>
          <button className="ghost" onClick={() => void load()}>
            Обновить
          </button>
        </div>
      </div>

      <div className="cards">
        <div className="card">
          <div className="num">{totals.sections}</div>
          <div className="muted">разделов на машине</div>
        </div>
        <div className="card">
          <div className="num">{totals.entries}</div>
          <div className="muted">записей в корзинах</div>
        </div>
        <div className="card">
          <div className="num">{totals.newCount}</div>
          <div className="muted">новых (не объявлено)</div>
        </div>
        <div className="card">
          <div className="num">{totals.critical}</div>
          <div className="muted">разделов с критическим событием</div>
        </div>
      </div>

      {error && <p className="muted small">корзины не прочитаны: {error}</p>}

      <table className="grid compact">
        <thead>
          <tr>
            <th>раздел</th>
            <th>что в корзине</th>
            <th>новых</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr>
              <td colSpan={3} className="muted small">
                снимок не пришёл
              </td>
            </tr>
          )}
          {rows.map((row) => (
            <tr key={row.section}>
              <td>
                {row.section}
                {row.critical && <span className="muted small"> · критическое событие</span>}
              </td>
              <td>
                {row.error ? (
                  <span className="muted small">не прочитан: {row.error}</span>
                ) : row.entries.length ? (
                  row.entries.map((line) => (
                    <div key={line} className="small">
                      {line}
                    </div>
                  ))
                ) : (
                  <span className="muted small">{DASH}</span>
                )}
              </td>
              <td>{row.newCount || DASH}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <p className="muted small">
        Записи «Критическое событие: …» приходят от сервера проекта сами — их
        берёт в работу полоса. Владелец видит их здесь, а не «в чужом разделе».
      </p>
    </section>
  )
}
