import { useCallback, useEffect, useState } from 'react'
import type { DaySnapshot } from '@shared/types'
import { api } from '../api'
import {
  agentRows,
  daySummary,
  intervalLabel,
  notesOf,
  sourceRows,
  sourceTone,
  silentRows,
  taskRows,
  unservedRows,
  unwatchedRows,
  UNWATCHED_CAPTION,
  WINDOW_CHOICES,
  windowText
} from './day-view'

/**
 * Вкладка «Сутки» — **кто работал и обслуживался за прошедшие сутки, а кто
 * молчал**.
 *
 * Заказ владельца (промт КАРМАНА #432): «вкладка в программе, в которой
 * будет показываться, какие агенты запускались и обслуживались за прошедшие
 * сутки, с какого по какое время они работали, что примерно делали, а какие
 * агенты не работали и какие проекты не обслуживались» + «сегодня ночью кто
 * работал, кто развивал свои проекты, а кто нет — не понятно».
 *
 * Что показывает:
 * - **сводку**: «Работали: 5 из 22 · молчали: 17»;
 * - **по каждому агенту**: работал или молчал, интервал работы, какие задания
 *   (номер промта КАРМАНА, проект, короткое название) и обслуживался ли
 *   (вход / сеть / сторож) — с подтверждением по журналу;
 * - **список «молчали»** и **список «не обслуживались»** — у каждой строки
 *   причина словами;
 * - **источники** сводки: откуда взята каждая часть и что с источником не
 *   так (где источник молчит — говорится прямо).
 *
 * ⚠️ **Ничего не выдумывается**: где источник молчит — «нет данных» с
 * причиной, а не пустота.
 *
 * ⚠️ Сбор идёт **в мосте** и кэшируется там; окно спрашивает по таймеру и по
 * кнопке «Обновить», поэтому открытие вкладки не блокирует интерфейс.
 */

/** Как часто вкладка спрашивает сводку (секунд). */
const DAY_REFRESH_SECONDS = 15

export default function DayTab() {
  const [snapshot, setSnapshot] = useState<DaySnapshot | null>(null)
  const [hours, setHours] = useState(24)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async (force = false) => {
    try {
      const data = await api.daySummary(hours, force)
      setSnapshot(data)
      setNote('')
    } catch (err) {
      setNote(`сводку не спросили: ${String((err as Error)?.message || err)}`)
    }
  }, [hours])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), DAY_REFRESH_SECONDS * 1000)
    return () => window.clearInterval(timer)
  }, [load])

  /** Переключить окно — пересобрать сразу, а не ждать таймера. */
  const switchWindow = async (next: number) => {
    setHours(next)
    setBusy(true)
    try {
      const data = await api.daySummary(next, true)
      setSnapshot(data)
      setNote('')
    } catch (err) {
      setNote(`сводку не спросили: ${String((err as Error)?.message || err)}`)
    } finally {
      setBusy(false)
    }
  }

  const agents = agentRows(snapshot)
  const tasks = taskRows(snapshot)
  const silent = silentRows(snapshot)
  const unserved = unservedRows(snapshot)
  const unwatched = unwatchedRows(snapshot)
  const sources = sourceRows(snapshot)
  const notes = notesOf(snapshot)

  return (
    <section>
      <div className="row head">
        <h2>Сутки</h2>
        <div className="row">
          <span className="muted small">{windowText(snapshot)}</span>
          <button className="ghost" onClick={() => void load(true)} disabled={busy}>
            Обновить
          </button>
        </div>
      </div>

      {/* Окно сбора переключается: по умолчанию — сутки. */}
      <div className="card">
        <h3>Окно</h3>
        <div className="window-switch">
          {WINDOW_CHOICES.map((item) => (
            <button
              key={item.hours}
              className={`window-btn ${hours === item.hours ? 'on' : 'off'}`}
              onClick={() => void switchWindow(item.hours)}
              disabled={busy}
              aria-pressed={hours === item.hours}
              title={`Показать за ${item.label}`}
            >
              {item.label}
            </button>
          ))}
        </div>
        <p className="muted small">
          Окно меняет, за какой срок собрана сводка: сутки по умолчанию.
          {snapshot?.refreshing ? ' Сводка обновляется — подождите немного.' : ''}
        </p>
      </div>

      {note && <div className="banner bad">{note}</div>}

      {notes.map((text) => (
        <div className="banner warn" key={text}>
          {text}
        </div>
      ))}

      {!snapshot && !note && <div className="banner">Сводку ещё не собрали.</div>}

      {snapshot && (
        <>
          <div className="cards">
            <div className="card">
              <div className="num">{agents.filter((row) => row.worked).length}</div>
              <div className="muted">работали за окно</div>
            </div>
            <div className="card">
              <div className="num">{silent.length}</div>
              <div className="muted">молчали</div>
            </div>
            <div className="card">
              <div className="num">{unserved.length}</div>
              <div className="muted">проектов не обслужено</div>
            </div>
            {unwatched.length > 0 && (
              <div className="card">
                <div className="num">{unwatched.length}</div>
                <div className="muted">разделов не под надзором</div>
              </div>
            )}
            <div className="card">
              <span className="chip ok">{daySummary(snapshot)}</span>
            </div>
          </div>

          {/* По каждому агенту: работал или молчал, интервал, задания,
              обслуживание. */}
          <div className="card">
            <h3>Агенты за окно</h3>
            {agents.length === 0 ? (
              <p className="muted small">Список областей не прочитан.</p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Агент</th>
                    <th>Раздел</th>
                    <th>Состояние</th>
                    <th>Когда работал</th>
                    <th>Задания</th>
                    <th>Вход</th>
                    <th>Сеть</th>
                    <th>Сторож</th>
                    <th>Откуда</th>
                  </tr>
                </thead>
                <tbody>
                  {agents.map((row) => (
                    <tr key={row.slug}>
                      <td>
                        <span className="title">{row.title}</span>
                      </td>
                      <td className="muted">{row.section}</td>
                      <td>
                        <span className={`chip ${row.tone}`}>
                          {row.worked ? 'работал' : 'молчал'}
                        </span>
                        {row.live ? ' •' : ''}
                      </td>
                      <td className="muted small">
                        {row.interval}
                        {row.sessions ? ` · сессий: ${row.sessions}` : ''}
                      </td>
                      <td className="muted small">
                        {row.tasks}
                        {row.taskTitles.length > 0 && (
                          <div className="muted small">
                            {row.taskTitles.join(' · ')}
                          </div>
                        )}
                      </td>
                      <td className="muted small">{row.login}</td>
                      <td className="muted small">{row.network}</td>
                      <td className="muted small">
                        {row.watcher}
                        {/* ⚠️ Чем подтверждено — словами: у флотной области
                            молчание сторожа объяснено (запрет второго водителя,
                            D-249), и без этой строки оно читалось бы как
                            «сторож проглядел область» (промт #444). */}
                        {row.notes.length > 0 && (
                          <div className="muted small">
                            {row.notes.join(' · ')}
                          </div>
                        )}
                      </td>
                      <td className="muted small">{row.source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          {/* Отдельным списком — «молчали» и «не обслуживались». */}
          <div className="card">
            <h3>Молчали</h3>
            {silent.length === 0 ? (
              <p className="muted small">
                Молчащих нет: за окно у каждой области была сессия.
              </p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Агент</th>
                    <th>Раздел</th>
                    <th>Причина</th>
                    <th>Откуда</th>
                  </tr>
                </thead>
                <tbody>
                  {silent.map((row) => (
                    <tr key={row.slug}>
                      <td>
                        <span className="title">{row.title}</span>
                      </td>
                      <td className="muted">{row.section}</td>
                      <td className="muted small">{row.reason}</td>
                      <td className="muted small">{row.source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="card">
            <h3>Проекты не обслуживались</h3>
            {unserved.length === 0 ? (
              <p className="muted small">
                Необслуженных проектов нет: все задания разделов взяты.
              </p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Проект</th>
                    <th>Задание</th>
                    <th>Причина</th>
                    <th>Откуда</th>
                  </tr>
                </thead>
                <tbody>
                  {unserved.map((row) => (
                    <tr key={`${row.section}:${row.reason}`}>
                      <td>
                        <span className="title">{row.section}</span>
                      </td>
                      <td className="muted small">{row.title}</td>
                      <td className="muted small">{row.reason}</td>
                      <td className="muted small">{row.source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          {/* Отдельным списком — разделы, за которыми никто не следит.
              Там лежат невзятые задания, которые ждут владельца: это не
              брак обслуживания (промт КАРМАНА #444). */}
          {unwatched.length > 0 && (
            <div className="card">
              <h3>Не под надзором</h3>
              <p className="muted small">{UNWATCHED_CAPTION}</p>
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Раздел</th>
                    <th>Задание</th>
                    <th>Причина</th>
                    <th>Откуда</th>
                  </tr>
                </thead>
                <tbody>
                  {unwatched.map((row) => (
                    <tr key={`${row.section}:${row.reason}`}>
                      <td>
                        <span className="title">{row.section}</span>
                      </td>
                      <td className="muted small">{row.title}</td>
                      <td className="muted small">{row.reason}</td>
                      <td className="muted small">{row.source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* Что делали: задания по номеру промта КАРМАНА. */}
          <div className="card">
            <h3>Какие задания выполняли</h3>
            {tasks.length === 0 ? (
              <p className="muted small">
                За окно ни одного задания с номером промта не найдено.
              </p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Промт</th>
                    <th>Проект</th>
                    <th>Название</th>
                    <th>Полоса</th>
                    <th>Когда</th>
                    <th>Агент</th>
                    <th>Откуда</th>
                  </tr>
                </thead>
                <tbody>
                  {tasks.map((row, index) => (
                    <tr key={`${row.slug}:${row.promptId}:${index}`}>
                      <td>
                        <span className="title">#{row.promptId}</span>
                      </td>
                      <td className="muted">{row.project}</td>
                      <td className="muted small">{row.name}</td>
                      <td className="muted">{row.lane || '—'}</td>
                      <td className="muted small">{intervalLabel(row.fromMs, row.toMs)}</td>
                      <td className="muted small">{row.title}</td>
                      <td className="muted small">{row.source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          {/* Откуда взята сводка — у каждой части виден источник. */}
          <div className="card">
            <h3>Источники сводки</h3>
            <table className="grid compact">
              <thead>
                <tr>
                  <th>Источник</th>
                  <th>Состояние</th>
                  <th>Что не так</th>
                </tr>
              </thead>
              <tbody>
                {sources.map((source) => (
                  <tr key={source.id}>
                    <td>
                      <span className="title">{source.label}</span>
                    </td>
                    <td>
                      <span className={`chip ${sourceTone(source)}`}>
                        {source.ok ? 'прочитан' : 'нет данных'}
                      </span>
                    </td>
                    <td className="muted small">{source.why || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="muted small">
              Сводка собрана из существующих механизмов программы: базы рантайма
              областей, журнал демонов, состояние сторожа сессий, реестр
              флотного круга и канал промтов КАРМАНА. Своего списка «кто
              работал» в программе нет.
            </p>
          </div>
        </>
      )}
    </section>
  )
}
