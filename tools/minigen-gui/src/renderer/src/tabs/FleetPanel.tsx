import type { FleetSnapshot, MachineSnapshot } from '@shared/types'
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
 * Данные флота — **в объединённом экране** (промт КАРМАНА #477).
 *
 * ⚠️ Заказ владельца 01.12: «функция не снимается — данные круга, счётчик
 * живых, свободные места остаются видны». Поэтому содержимое бывшей вкладки
 * «Флот» переехало **целиком** и без правок: та же таблица круга, тот же
 * счётчик живых агентов, те же свободные места, та же нагрузка, тот же
 * Сарафан и те же воркеры.
 *
 * ⚠️ Модуль **читает данные**, а не спрашивает их сам: сбор делает
 * `ThreadsTab` (он же перерисовывает список ниток из того же снимка), а
 * панель только рисует. Так мост не спрашивается дважды подряд.
 */

interface Props {
  /** Снимок флота (`fleet.status`). */
  snapshot: FleetSnapshot | null
  /** Снимок машины (`machine.status`). */
  machine: MachineSnapshot | null
  /** Пояснение: флот не спросили. */
  note?: string
  /** Пояснение: машину не спросили. */
  machineNote?: string
  /** Обновить снимки. */
  onRefresh?: () => void
}

export default function FleetPanel({
  snapshot,
  machine,
  note = '',
  machineNote = '',
  onRefresh
}: Props) {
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
    <section className="fleet-panel">
      <div className="row head">
        <h2>Флот</h2>
        <div className="row">
          <span className="muted small">{turnLabel(snapshot)}</span>
          {onRefresh && (
            <button className="ghost" onClick={onRefresh}>
              Обновить
            </button>
          )}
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
