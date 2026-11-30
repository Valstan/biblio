import { useCallback, useEffect, useState } from 'react'
import type { ReviewItem, ReviewQueue } from '@shared/types'
import { api } from '../api'
import {
  MERGE_CONFIRM_LABEL,
  mergeBusy,
  mergeButton,
  mergeConfirm,
  mergeIdle,
  mergeKey,
  mergeResult,
  reviewNotes,
  reviewRows,
  reviewSummary,
  reviewTone,
  type MergeState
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
 * ⚠️ **Кнопка «Слить» — решение владельца.** Мерж и выкладка остаются за
 * человеком: кнопка активна только у PR круга с зелёным CI, нажимается в
 * два шага (сначала «Слить», потом «Точно?»), и мёржит только владелец —
 * автоматического мержа нет. Кнопки «закрыть» нет: закрывать PR программа
 * не умеет.
 *
 * ⚠️ Данные спрашиваются у моста по таймеру: окно открывается раньше моста,
 * и разовый запрос в этот момент падает (мост ещё не поднялся).
 */

/** Как часто вкладка спрашивает очередь (секунд). */
const REVIEW_REFRESH_SECONDS = 15

export default function ReviewTab() {
  const [queue, setQueue] = useState<ReviewQueue | null>(null)
  const [note, setNote] = useState('')
  /** Состояние кнопки «Слить» по каждому PR (ключ — репозиторий и номер). */
  const [merges, setMerges] = useState<Record<string, MergeState>>({})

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

  /**
   * Слить PR — **по кнопке владельца** (шаг 2, после «Слить»).
   *
   * ⚠️ Мерж делает мост и только по решению человека: проверки (PR из круга,
   * PR открыт, CI зелёный) — у моста, а программа показывает причину
   * отказа словами.
   */
  const doMerge = async (item: ReviewItem) => {
    const key = mergeKey(item)
    setMerges((prev) => ({ ...prev, [key]: mergeBusy() }))
    try {
      const result = await api.reviewMerge(item.repo, item.number)
      setMerges((prev) => ({ ...prev, [key]: mergeResult(result) }))
      // ⚠️ Очередь **не** перечитываем сразу: слитый PR ушёл бы из списка,
      // и владелец не увидел бы «Слито» со ссылкой. Он уйдёт при следующей
      // штатной сверке (по таймеру).
    } catch (err) {
      setMerges((prev) => ({
        ...prev,
        [key]: mergeResult({
          ok: false,
          merged: false,
          error: String((err as Error).message || err)
        })
      }))
    }
  }

  const rows = reviewRows(queue)
  const items = queue?.items ?? []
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
                решение владельца: программа только показывает.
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
                    <th>Слить</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row, index) => {
                    // ⚠️ Строка окна и элемент моста идут в одном порядке
                    // (`reviewRows` ничего не убирает) — берём тот же PR.
                    const item = items[index]
                    const key = mergeKey(item)
                    const state = merges[key] ?? mergeIdle()
                    const button = mergeButton(item)
                    return (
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
                        {/* ⚠️ Кнопка «Слить» — решение владельца: активна
                            только у PR круга с зелёным CI, нажимается в два
                            шага, мёржит только человек. */}
                        <td>
                          {state.status === 'done' ? (
                            <button
                              className="ghost"
                              title={state.url}
                              onClick={() => void window.minigen.openExternal(state.url)}
                            >
                              {state.text}
                            </button>
                          ) : (
                            <div className="row">
                              <button
                                className="ghost"
                                disabled={!button.enabled || state.status === 'busy'}
                                title={button.hint}
                                onClick={() =>
                                  setMerges((prev) => ({
                                    ...prev,
                                    [key]: mergeConfirm(item)
                                  }))
                                }
                              >
                                {button.label}
                              </button>
                              {state.status === 'confirm' && (
                                <button
                                  className="primary"
                                  onClick={() => void doMerge(item)}
                                >
                                  {MERGE_CONFIRM_LABEL}
                                </button>
                              )}
                            </div>
                          )}
                          {state.status === 'failed' && (
                            <div className="chip bad">{state.text}</div>
                          )}
                          {state.status === 'confirm' && (
                            <div className="muted small">{state.text}</div>
                          )}
                          {state.status !== 'failed' &&
                            state.status !== 'confirm' &&
                            !button.enabled && (
                              <div className="muted small">{button.hint}</div>
                            )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            )}
            <p className="muted small">
              ⚠️ Мерж и выкладка — решение владельца: кнопка «Слить» есть, но
              нажимаете её вы (и только для PR круга с зелёным CI). Мерж —
              squash, ветку сносит человек руками. Кнопки «закрыть» нет.
            </p>
          </div>
        </>
      )}
    </section>
  )
}
