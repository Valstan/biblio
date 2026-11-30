import { useCallback, useEffect, useState } from 'react'
import type { FleetSnapshot } from '@shared/types'
import { api } from '../api'
import {
  circleRows,
  fleetSummary,
  fleetTone,
  notesOf,
  processLabel,
  sessionRows,
  turnLabel,
  workerRows
} from './fleet-view'

/**
 * Вкладка «Флот» — сколько агентов живо на этой машине, какие и где
 * свободные места (заказ владельца 30.11: «где мне смотреть сколько и
 * какие агенты запущены и работают? гдето бы в интерфейсе каком то,
 * например в МиниГене показывать»).
 *
 * Что показывает:
 * - **сводку**: «Живых агентов: 7 из 6» и сколько мест свободно;
 * - **управляющего и смотрителя** флота: живы ли;
 * - **круг флота**: состав (из реестра владельца), состояние каждого
 *   проекта, приоритет, воркер и текущий ход;
 * - **живые сессии**: область, задача, id сессии, состояние и с какого
 *   времени.
 *
 * ⚠️ Данные спрашиваются у моста по таймеру: окно открывается раньше моста,
 * и разовый запрос в этот момент падает (мост ещё не поднялся). Поэтому
 * спрашиваем и при монтировании, и по таймеру.
 */

/** Как часто вкладка спрашивает состояние флота (секунд). */
const FLEET_REFRESH_SECONDS = 10

export default function FleetTab() {
  const [snapshot, setSnapshot] = useState<FleetSnapshot | null>(null)
  const [note, setNote] = useState('')

  const load = useCallback(async () => {
    try {
      setSnapshot(await api.fleetStatus())
      setNote('')
    } catch (err) {
      setNote(`флот не спросили: ${String((err as Error).message || err)}`)
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), FLEET_REFRESH_SECONDS * 1000)
    return () => window.clearInterval(timer)
  }, [load])

  const circle = circleRows(snapshot)
  const sessions = sessionRows(snapshot)
  const workers = workerRows(snapshot)
  const notes = notesOf(snapshot)
  const tone = fleetTone(snapshot)

  return (
    <section>
      <div className="row head">
        <h2>Флот</h2>
        <div className="row">
          <span className="muted small">{turnLabel(snapshot)}</span>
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

      {!snapshot && !note && <div className="banner">Флот ещё не спросили.</div>}

      {snapshot && (
        <>
          <div className="cards">
            <div className="card">
              <div className="num">{snapshot.live}</div>
              <div className="muted">живых агентов</div>
            </div>
            <div className="card">
              <div className="num">{snapshot.cap}</div>
              <div className="muted">потолок на машину</div>
            </div>
            <div className="card">
              <div className="num">{snapshot.free}</div>
              <div className="muted">свободно мест</div>
            </div>
            <div className="card">
              <span className={`chip ${tone}`}>{fleetSummary(snapshot)}</span>
            </div>
          </div>

          <div className="card">
            <h3>Кто ведёт флот</h3>
            <div className="chips">
              <span className={`chip ${snapshot.manager?.alive ? 'ok' : 'bad'}`}>
                управляющий: {processLabel(snapshot.manager)}
              </span>
              <span className={`chip ${snapshot.watcher?.alive ? 'ok' : 'bad'}`}>
                смотритель: {processLabel(snapshot.watcher)}
              </span>
            </div>
            <p className="muted small">
              Потолок общий на всю машину: место занимают все агенты — и круга,
              и других каруселей, и сам Управляющий.
            </p>
          </div>

          <div className="card">
            <h3>Круг флота</h3>
            {circle.length === 0 ? (
              <p className="muted small">
                Круг пуст: реестр проектов не прочитан. Остальное на вкладке
                показано по-настоящему.
              </p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Проект</th>
                    <th>Область</th>
                    <th>Приоритет</th>
                    <th>Состояние</th>
                    <th>Сессия</th>
                    <th>Воркер</th>
                    <th>Промты</th>
                    <th>Репозиторий</th>
                    <th>Заметка</th>
                  </tr>
                </thead>
                <tbody>
                  {circle.map((row) => (
                    <tr key={row.section}>
                      <td>
                        <span className="title">{row.section}</span>
                      </td>
                      <td className="muted">{row.area}</td>
                      <td className="muted">{row.priority || '—'}</td>
                      <td>
                        <span className={`chip ${row.tone}`}>{row.state}</span>
                      </td>
                      {/* ⚠️ Вердикт **сторожа** по последней сессии области
                          (30.11): «готова», «управляющий», … Нет вердикта —
                          «—»: классификация чужая, выдумывать её нельзя. */}
                      <td className="muted">{row.session}</td>
                      <td className="muted">{row.worker}</td>
                      <td className="muted">
                        {row.prompts}
                        {row.promptTitles.length > 0 && (
                          <div className="muted small">
                            {row.promptTitles.join(' · ')}
                          </div>
                        )}
                      </td>
                      <td className="muted small">{row.repo}</td>
                      <td className="muted small">{row.note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="card">
            <h3>Живые агенты</h3>
            {sessions.length === 0 ? (
              <p className="muted small">Живых сессий на машине нет.</p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Область</th>
                    <th>Задача</th>
                    <th>Сессия</th>
                    <th>Состояние</th>
                    <th>С какого времени</th>
                  </tr>
                </thead>
                <tbody>
                  {sessions.map((row) => (
                    <tr key={`${row.area}:${row.sessionId}`}>
                      <td className="muted">{row.area}</td>
                      <td>
                        <span className="title">{row.title}</span>
                      </td>
                      <td className="muted small">{row.sessionId}</td>
                      <td className="muted">{row.status}</td>
                      <td className="muted small">{row.since}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="card">
            <h3>Воркеры проектов</h3>
            {workers.length === 0 ? (
              <p className="muted small">Воркеров нет: круг ещё не поднял их.</p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Проект</th>
                    <th>Процесс</th>
                    <th>Жив</th>
                    <th>С какого времени</th>
                  </tr>
                </thead>
                <tbody>
                  {workers.map((row) => (
                    <tr key={row.section}>
                      <td className="muted">{row.section}</td>
                      <td className="muted">{row.pid || '—'}</td>
                      <td>
                        <span className={`dot ${row.alive ? 'ok' : 'bad'}`} />
                        {row.alive ? 'да' : 'нет'}
                      </td>
                      <td className="muted small">{row.since}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </>
      )}
    </section>
  )
}
