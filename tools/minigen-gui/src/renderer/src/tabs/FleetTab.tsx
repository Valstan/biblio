import { useCallback, useEffect, useState } from 'react'
import type { FleetSnapshot, MachineSnapshot } from '@shared/types'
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
import {
  agentRows,
  agentsSummary,
  areaRows,
  loadSummary,
  loadTone,
  sarafanAgents,
  sarafanRows,
  topRows
} from './machine-view'

/**
 * Вкладка «Флот» — **правда о машине**: кто реально живёт, что он делает,
 * кто чем грузит комп и что происходит с Сарафаном.
 *
 * Заказ владельца (30.11): «в МиниГене бардак, вкладка Агенты показывает одних
 * агентов, а вкладка Флот показывает каких-то других, а где искать правду
 * непонятно… нагрузку на комп бы где-то показывать, кто чем грузит комп, какие
 * агенты грузят и на сколько… сарафан можно показать насколько грузит, у него
 * куча дел должна быть работать, постоянные волны, обработки инфы, там в нём ещё
 * должны агенты грузиться… узнать бы хоть, реально крутятся и работают там у
 * него агенты или так просто на бумажке написано что есть».
 *
 * Что показывает:
 * - **сводку**: «Живых агентов: 7 из 6» и сколько мест свободно;
 * - **управляющего и смотрителя** флота: живы ли;
 * - **круг флота**: состав, состояние каждого проекта, приоритет, воркер, живые
 *   промты раздела и текущий ход;
 * - **всех живых агентов машины**: кто это (круг, смена, программа) и что он
 *   делает — одна правда, а не две вкладки с разными списками;
 * - **нагрузку**: процессор, память, кто чем грузит, кто сколько занимает;
 * - **Сарафан**: стек (веб, beat, worker, волна, радар, вк-бот, redis, postgres)
 *   и его агенты прямо сейчас.
 *
 * ⚠️ Данные спрашиваются у моста по таймеру: окно открывается раньше моста,
 * и разовый запрос в этот момент падает (мост ещё не поднялся). Поэтому
 * спрашиваем и при монтировании, и по таймеру. Сбор флота и сбор машины
 * независимы: упал один — второй показывается как есть.
 */

/** Как часто вкладка спрашивает состояние (секунд). */
const FLEET_REFRESH_SECONDS = 10

export default function FleetTab() {
  const [snapshot, setSnapshot] = useState<FleetSnapshot | null>(null)
  const [machine, setMachine] = useState<MachineSnapshot | null>(null)
  const [note, setNote] = useState('')
  const [machineNote, setMachineNote] = useState('')

  const load = useCallback(async () => {
    const [fleetResult, machineResult] = await Promise.allSettled([
      api.fleetStatus(),
      api.machineStatus()
    ])
    if (fleetResult.status === 'fulfilled') {
      setSnapshot(fleetResult.value)
      setNote('')
    } else {
      setNote(`флот не спросили: ${String((fleetResult.reason as Error)?.message || fleetResult.reason)}`)
    }
    if (machineResult.status === 'fulfilled') {
      setMachine(machineResult.value)
      setMachineNote('')
    } else {
      setMachineNote(
        `машину не спросили: ${String((machineResult.reason as Error)?.message || machineResult.reason)}`
      )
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

  const agents = agentRows(machine)
  const top = topRows(machine)
  const areas = areaRows(machine)
  const sarafan = sarafanRows(machine)
  const sarafanLive = sarafanAgents(machine)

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
      {machineNote && <div className="banner bad">{machineNote}</div>}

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

          {/* ⚠️ Одна правда о живых: все агенты машины с указанием, кто их
              ведёт (круг, смена, программа). Раньше вкладки «Агенты» и «Флот»
              показывали разные списки, и правду найти было негде. */}
          <div className="card">
            <h3>Живые агенты машины</h3>
            <p className="muted small">{agentsSummary(machine)}</p>
            {agents.length === 0 ? (
              <p className="muted small">
                {machine
                  ? 'Живых сессий на машине нет.'
                  : 'Список живых агентов не прочитан.'}
              </p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Область</th>
                    <th>Кто ведёт</th>
                    <th>Что делает</th>
                    <th>Состояние</th>
                  </tr>
                </thead>
                <tbody>
                  {agents.map((row) => (
                    <tr key={`${row.area}:${row.title}`}>
                      <td className="muted">{row.area}</td>
                      <td className="muted">{row.owner}</td>
                      <td>
                        <span className="title">{row.title}</span>
                      </td>
                      <td className="muted">{row.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {sessions.length > 0 && (
              <p className="muted small">
                Сессий в базе машины: {sessions.length}. Подробности (id, время) —
                в журнале сессий.
              </p>
            )}
          </div>

          {/* Нагрузка: кто чем грузит комп (заказ владельца 30.11). */}
          <div className="card">
            <h3>Нагрузка на компьютер</h3>
            <div className="chips">
              <span className={`chip ${loadTone(machine)}`}>{loadSummary(machine)}</span>
            </div>
            <p className="muted small">
              Момент снятия — при обновлении вкладки. Пороги тревоги: загрузка
              выше 85 % или свободно меньше 1 ГБ (D-266: на шести агентах машина
              уходит в своп).
            </p>
            {top.length === 0 ? (
              <p className="muted small">Сбор нагрузки не отработал.</p>
            ) : (
              <table className="grid compact">
                <thead>
                  <tr>
                    <th>Процесс</th>
                    <th>CPU</th>
                    <th>RAM</th>
                    <th>Команда</th>
                  </tr>
                </thead>
                <tbody>
                  {top.map((row) => (
                    <tr key={`${row.name}:${row.pid}`}>
                      <td>
                        <span className="title">{row.name}</span>
                      </td>
                      <td className="muted">{row.cpu} %</td>
                      <td className="muted">{row.ramMb} МБ</td>
                      <td className="muted small">{row.cmd}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {areas.length > 0 && (
              <>
                <h3>Кто сколько занимает</h3>
                <table className="grid compact">
                  <thead>
                    <tr>
                      <th>Область</th>
                      <th>Процессов</th>
                      <th>RAM</th>
                      <th>CPU</th>
                    </tr>
                  </thead>
                  <tbody>
                    {areas.map((row) => (
                      <tr key={row.area}>
                        <td className="muted">{row.area}</td>
                        <td className="muted">{row.procs}</td>
                        <td className="muted">{row.ramMb} МБ</td>
                        <td className="muted">{row.cpu} %</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </div>

          {/* Сарафан: реально ли его стек и агенты работают. */}
          <div className="card">
            <h3>Сарафан</h3>
            {sarafan.length === 0 ? (
              <p className="muted small">Стек Сарафана не прочитан.</p>
            ) : (
              <>
                <table className="grid compact">
                  <thead>
                    <tr>
                      <th>Юнит</th>
                      <th>Жив</th>
                      <th>Процесс</th>
                      <th>CPU</th>
                      <th>RAM</th>
                      <th>Подробность</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sarafan.map((row) => (
                      <tr key={row.name}>
                        <td>
                          <span className="title">{row.name}</span>
                        </td>
                        <td>
                          <span className={`dot ${row.alive ? 'ok' : 'bad'}`} />
                          {row.alive ? 'да' : 'нет'}
                        </td>
                        <td className="muted">{row.pid || '—'}</td>
                        <td className="muted">{row.cpu} %</td>
                        <td className="muted">{row.ramMb} МБ</td>
                        <td className="muted small">{row.detail}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="muted small">
                  {sarafanLive.length === 0
                    ? 'Агента Сарафана сейчас нет: его волны и обработки идут в Celery, а собственный агент ждёт свободного места на машине.'
                    : `Агент Сарафана жив: ${sarafanLive
                        .map((row) => row.title)
                        .join(' · ')}`}
                </p>
              </>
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
