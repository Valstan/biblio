import { useCallback, useEffect, useState } from 'react'
import type { ReviewQueue } from '@shared/types'
import { api } from '../api'
import {
  reviewNotes,
  reviewRows,
  reviewSummary,
  reviewTone
} from './review-view'

/**
 * Вкладка «На проверку» — очередь открытых PR круга флота.
 *
 * Что показывает:
 * - **сводку**: «готово к мержу: N» и «всего открытых PR: M»;
 * - **очередь**: проект, номер PR, тема, состояние проверок, пометка
 *   промта КАРМАНА в теле PR и готовность к мержу;
 * - **непрочитанные проекты**: репозиторий недоступен или `gh` сорвался —
 *   сказано словами, список при этом не теряется.
 *
 * ⚠️ **Кнопок мержа здесь нет.** Мерж и выкладка — решение владельца:
 * граница автономии программы с владельцем в этой части ещё не согласована,
 * и мост читает GitHub только на чтение.
 *
 * ⚠️ Данные спрашиваются у моста по таймеру: окно открывается раньше моста,
 * и разовый запрос в этот момент падает (мост ещё не поднялся).
 */

/** Как часто вкладка спрашивает очередь (секунд). */
const REVIEW_REFRESH_SECONDS = 15

export default function ReviewTab() {
  const [queue, setQueue] = useState<ReviewQueue | null>(null)
  const [note, setNote] = useState('')

  const load = useCallback(async () => {
    try {
      setQueue(await api.reviewQueue())
      setNote('')
    } catch (err) {
      setNote(`очередь не принесли: ${String((err as Error).message || err)}`)
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(
      () => void load(),
      REVIEW_REFRESH_SECONDS * 1000
    )
    return () => window.clearInterval(timer)
  }, [load])

  const rows = reviewRows(queue)
  const notes = reviewNotes(queue)
  const tone = reviewTone(queue)

  return (
    <section>
      <div className="row head">
        <h2>На проверку</h2>
        <div className="row">
          <span className="muted small">открытые PR проектов круга</span>
          <button className="ghost" onClick={() => void load()}>
            Обновить
          </button>
        </div>
      </div>

      {note && <div className="banner bad">{note}</div>}

      {notes.map((text) => (
        <div className="banner warn" key={text}>
          {text}
        </div>
      ))}

      {!queue && !note && <div className="banner">Очередь ещё не спросили.</div>}

      {queue && (
        <>
          <div className="cards">
            <div className="card">
              <span className={`chip ${tone}`}>{reviewSummary(queue)}</span>
            </div>
            <div className="card">
              <div className="num">{queue.ready ?? 0}</div>
              <div className="muted">готовы к мержу</div>
            </div>
            <div className="card">
              <div className="num">{queue.total ?? 0}</div>
              <div className="muted">открытых PR</div>
            </div>
          </div>

          <div className="card">
            <h3>Очередь</h3>
            {rows.length === 0 ? (
              <p className="muted small">
                Открытых PR нет: круг ещё не открыл ни одного. Мерж и выкладка —
                решение владельца, программа только показывает.
              </p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Проект</th>
                    <th>PR</th>
                    <th>Тема</th>
                    <th>CI</th>
                    <th>Промт</th>
                    <th>Готов к мержу</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={`${row.project}:${row.number}`}>
                      <td>
                        <span className="title">{row.project}</span>
                        <div className="muted small">{row.repo}</div>
                      </td>
                      <td className="muted">{row.pr}</td>
                      <td>
                        <span className="title">{row.title}</span>
                        <div className="muted small">
                          {row.mergeable} · {row.created}
                        </div>
                      </td>
                      <td>
                        <span className={`chip ${row.ciTone}`}>{row.ci}</span>
                        <div className="muted small">{row.checks}</div>
                      </td>
                      <td className="muted">{row.prompt}</td>
                      <td>
                        <span className={`chip ${row.readyTone}`}>{row.ready}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <p className="muted small">
              ⚠️ Мерж и выкладка — решение владельца: в очереди нет ни кнопки
              «слить», ни кнопки «закрыть».
            </p>
          </div>
        </>
      )}
    </section>
  )
}
