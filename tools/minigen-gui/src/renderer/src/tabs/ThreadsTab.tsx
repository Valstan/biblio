import { useCallback, useEffect, useMemo, useState } from 'react'
import type {
  AgentChat,
  Area,
  DesktopSnapshot,
  FleetSnapshot,
  MachineSnapshot,
  Snapshot
} from '@shared/types'
import { api } from '../api'
import AgentsTab from './AgentsTab'
import FleetPanel from './FleetPanel'
import ThreadChat from './ThreadChat'
import { desktopScanNote, memoryLabel, whereLabel } from './desktop-view'
import {
  closeConfirmText,
  closePlan,
  threadRows,
  type ThreadRow
} from './threads-view'

/**
 * Объединённый экран «Агенты» — **список ниток слева, диалог справа**.
 *
 * ⚠️ Заказ владельца (01.12.2026, промт КАРМАНА #477): «вкладки с агентами и
 * с кругом флота в окне программы надо свести в одну, ниток не делить на „таких
 * и не таких“ — это одно и то же».
 *
 * Что на экране:
 * - **слева — единый список ниток**: и агенты программы, и воркеры круга
 *   флота, **без деления на группы**; режим запуска («свой десктоп» /
 *   «вкладка в „МиниГене“» / «без окна») — **столбец**, а не отдельный
 *   список; в строке видно название, область, что нитка делает, состояние
 *   словами, pid и репозиторий с веткой и рабочим деревом;
 * - **справа — диалог с выбранной ниткой**: с **историей** (у нитки внутри
 *   программы — из хранилища чатов, у нитки вне программы — из сессии
 *   области); переоткрытие показывает ту же историю;
 * - **закрытие нитки — одной кнопкой**: останавливает нитку и убирает
 *   переписку из списка; но ожидающий вопрос агента теряться не должен —
 *   закрытие **отказывается с причиной**, а строка остаётся в списке с
 *   пометкой «есть вопрос»;
 * - **данные флота сохранены** (таблица круга, счётчик живых агентов,
 *   свободные места, вопросы, ожидающие подтверждения) — они переехали
 *   вниз объединённого экрана, а не исчезли.
 *
 * ⚠️ Данные спрашиваются у моста по таймеру: окно открывается раньше моста,
 * и разовый запрос в этот момент падает (мост ещё не поднялся). Поэтому
 * спрашиваем и при монтировании, и по таймеру. Сбор флота и сбор машины
 * независимы: упал один — второй показывается как есть.
 */

/** Как часто экран спрашивает состояние флота (секунд). */
const FLEET_REFRESH_SECONDS = 10

interface Props {
  areas: Area[]
  snapshot: Snapshot | null
  run: (action: () => Promise<unknown>) => Promise<void>
  busy: boolean
  /** Агенты, запущенные **внутри** «МиниГена» и нитки круга флота. */
  agentChats: AgentChat[]
  /**
   * Нитка, выбранная снаружи (заказ владельца 04.12: «Открыть чат» ведёт
   * в список ниток, а не в отдельную вкладку).
   */
  selectedKey?: string
  /** Выбрать нитку (диалог справа). */
  onSelectThread?: (key: string) => void
  /** Открыть чат агента (переход в список ниток и выбор этой нитки). */
  onOpenChat: (key: string) => void
  /** Обновить список чатов (после остановки нитки). */
  onRefreshChats?: () => void
}

export default function ThreadsTab({
  areas,
  snapshot,
  run,
  busy,
  agentChats,
  selectedKey = '',
  onSelectThread,
  onOpenChat,
  onRefreshChats
}: Props) {
  const [fleet, setFleet] = useState<FleetSnapshot | null>(null)
  const [machine, setMachine] = useState<MachineSnapshot | null>(null)
  /** Снимок живого десктопа (промт КАРМАНА #511). */
  const [desktop, setDesktop] = useState<DesktopSnapshot | null>(null)
  /** Заметка экрана (например, отказ закрыть нитку с вопросом). */
  const [note, setNote] = useState('')
  /** Пояснения флота и машины — их показывает панель флота. */
  const [fleetNote, setFleetNote] = useState('')
  const [machineNote, setMachineNote] = useState('')
  /** Пояснение по живому десктопу (если мост не ответил). */
  const [desktopNote, setDesktopNote] = useState('')
  const [selected, setSelected] = useState('')
  const [closing, setClosing] = useState(false)

  /** Выбрать нитку: и список, и окно — одно и то же состояние. */
  const select = useCallback(
    (key: string) => {
      setSelected(key)
      onSelectThread?.(key)
    },
    [onSelectThread]
  )

  const load = useCallback(async () => {
    const [fleetResult, machineResult, desktopResult] = await Promise.allSettled([
      api.fleetStatus(),
      api.machineStatus(),
      api.desktopDiscover()
    ])
    if (fleetResult.status === 'fulfilled') {
      setFleet(fleetResult.value)
      setFleetNote('')
    } else {
      setFleetNote(`флот не спросили: ${String((fleetResult.reason as Error)?.message || fleetResult.reason)}`)
    }
    if (machineResult.status === 'fulfilled') {
      setMachine(machineResult.value)
      setMachineNote('')
    } else {
      setMachineNote(
        `машину не спросили: ${String((machineResult.reason as Error)?.message || machineResult.reason)}`
      )
    }
    if (desktopResult.status === 'fulfilled') {
      setDesktop(desktopResult.value)
      // ⚠️ Поиск десктопов отвечает **честно**: не удалось — значит не удалось,
      // и владелец видит причину, а не «десктопов нет» (живой случай 05.12).
      setDesktopNote(desktopScanNote(desktopResult.value.scan))
    } else {
      setDesktopNote(
        `живой десктоп не спросили: ${String((desktopResult.reason as Error)?.message || desktopResult.reason)}`
      )
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), FLEET_REFRESH_SECONDS * 1000)
    return () => window.clearInterval(timer)
  }, [load])

  /** Единый список ниток: агенты программы + нитки круга + живой десктоп. */
  const rows = useMemo(
    () => threadRows({ chats: agentChats, fleet, desktop }),
    [agentChats, fleet, desktop]
  )

  /**
   * Выбранная нитка.
   *
   * ⚠️ Если выбранной нитки больше нет (её остановили) — диалог не должен
   * молча остаться пустым: выбираем первую живую нитку.
   */
  const current = useMemo(() => {
    const found = rows.find((row) => row.key === selected)
    if (found) return found
    return rows[0] ?? null
  }, [rows, selected])

  useEffect(() => {
    if (!selected && rows.length > 0) select(rows[0].key)
    if (selected && !rows.some((row) => row.key === selected)) {
      select(rows[0]?.key ?? '')
    }
  }, [rows, selected, select])

  // ⚠️ Нитку могут выбрать **снаружи** (кнопка «Открыть чат» в реестре
  // агентов) — тогда диалог справа показывает именно её.
  useEffect(() => {
    if (selectedKey && selectedKey !== selected) select(selectedKey)
  }, [selectedKey, selected, select])

  /**
   * Закрыть нитку: остановить её и убрать переписку из списка.
   *
   * ⚠️ **Ожидающий вопрос не теряется**: если агент ждёт ответа владельца,
   * закрытие отказывается с причиной, а строка остаётся в списке с пометкой
   * «есть вопрос» (вопрос лежит на диске и виден в списке).
   */
  const closeThread = async (row: ThreadRow) => {
    const plan = closePlan(row)
    if (plan.action === 'refuse') {
      setNote(plan.reason)
      return
    }
    if (!window.confirm(closeConfirmText(row))) return
    setClosing(true)
    setNote('')
    try {
      if (plan.action === 'stop-agent') {
        // Своя нитка программы: останавливаем агента по его режиму
        // (вкладка / без окна / десктоп), переписка остаётся на диске.
        const res = await api.agentsChatStop(plan.slug)
        if (res.error) {
          setNote(res.error)
          return
        }
        // ⚠️ Нитка уходит из списка сама: мост убирает её запись из реестра.
        // Список обновляем сразу — иначе остановленная нитка ещё висит.
        setNote(`нитка «${row.title}» остановлена, переписка осталась на диске`)
        select('')
        onRefreshChats?.()
        await run(() => api.snapshot())
        return
      }
      // Нитка вне программы: закрываем **сессию** — беседа закрывается вместе
      // с ней (переписка остаётся на диске, её можно открыть снова).
      if (!plan.sessionId) {
        setNote(`у нитки «${row.title}» нет живой сессии — закрывать нечего`)
        return
      }
      const res = await api.sessionsClose(plan.area, plan.sessionId)
      if (res?.error) {
        setNote(`сессию не закрыли: ${res.error}`)
        return
      }
      setNote(`сессия нитки «${row.title}» закрыта, переписка осталась на диске`)
      select('')
      await load()
    } catch (err) {
      setNote(`закрыть не вышло: ${String((err as Error).message || err)}`)
    } finally {
      setClosing(false)
    }
  }

  return (
    <section className="threads-screen">
      <div className="row head">
        <h2>Агенты и флот</h2>
        <div className="row">
          <span className="muted small">ниток: {rows.length}</span>
          <button className="ghost" onClick={() => void load()}>
            Обновить
          </button>
        </div>
      </div>

      {note && <div className="banner">{note}</div>}

      {/* ⚠️ Живой десктоп владельца (промт КАРМАНА #511): сколько десктопов
          открыто и где программа их ищет. */}
      {desktopNote && <div className="banner">{desktopNote}</div>}
      {desktop && desktop.desktops.length > 0 && (
        <p className="muted small">
          Живых десктопов: {desktop.desktops.length} (
          {desktop.desktops.map((item) => item.title || item.key).join(', ')}) —
          программа нашла их сама, по каталогам данных и процессам MiniMax Code.
        </p>
      )}

      {/* ⚠️ Список слева, диалог справа (промт КАРМАНА #477). */}
      <div className="threads-layout">
        <aside className="card threads-list">
          <div className="row head">
            <h3>Нитки</h3>
            <span className="muted small">{rows.length}</span>
          </div>
          {rows.length === 0 ? (
            <p className="muted small">
              Ниток нет: ни агент программы, ни воркер круга сейчас не работает.
            </p>
          ) : (
            <ul className="thread-items">
              {rows.map((row) => (
                <li
                  key={row.key}
                  className={current?.key === row.key ? 'thread-item active' : 'thread-item'}
                >
                  <button className="thread-open" onClick={() => setSelected(row.key)}>
                    <div className="title ellipsis" title={row.title}>
                      {row.title}
                    </div>
                    <div className="muted small ellipsis">
                      {row.area || '—'} · {row.modeTitle}
                    </div>
                    {row.task && (
                      <div className="muted small ellipsis" title={row.task}>
                        делает: {row.task}
                      </div>
                    )}
                    <div className="chips">
                      <span className={`chip ${row.tone}`}>{row.state}</span>
                      {row.pending && <span className="chip warn">есть вопрос</span>}
                      {row.pid > 0 && <span className="chip muted">pid {row.pid}</span>}
                      {row.repo && (
                        <span className="chip muted" title={row.repo}>
                          {row.repo}
                        </span>
                      )}
                    </div>
                    {row.branch && (
                      <div className="muted small ellipsis">ветка: {row.branch}</div>
                    )}
                    {row.worktree && (
                      <div className="muted small ellipsis" title={row.worktree}>
                        дерево: {row.worktree}
                      </div>
                    )}
                    {/* ⚠️ «Где исполняется» и «сколько памяти» (промт #511). */}
                    {row.where && (
                      <div className="muted small ellipsis" title={row.where}>
                        где: {whereLabel(row.where)}
                      </div>
                    )}
                    {row.memoryMb > 0 && (
                      <div className="muted small">память: {memoryLabel(row.memoryMb)}</div>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <p className="muted small">
            Две нитки одного репозитория в разных деревьях — не конфликт: «одна
            область — одна сессия» относится к одному рабочему дереву.
          </p>
        </aside>

        <div className="threads-chat">
          <ThreadChat row={current} onClose={(row) => void closeThread(row)} busy={closing} />
        </div>
      </div>

      {/* ⚠️ Данные флота сохранены: таблица круга, счётчик живых агентов,
          свободные места, вопросы и ожидающие подтверждения. */}
      <FleetPanel
        snapshot={fleet}
        machine={machine}
        note={fleetNote}
        machineNote={machineNote}
        onRefresh={() => void load()}
      />

      {/* ⚠️ Реестр агентов, области и действия над ними — на месте. */}
      <AgentsTab
        areas={areas}
        snapshot={snapshot}
        run={run}
        busy={busy}
        agentChats={agentChats}
        onOpenChat={onOpenChat}
        onRefreshChats={onRefreshChats}
      />
    </section>
  )
}
