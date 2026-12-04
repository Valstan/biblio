/**
 * Правая половина объединённого экрана — **диалог с выбранной ниткой**.
 *
 * ⚠️ Промт КАРМАНА #477: «слева имена, справа диалог с историей». Открытие
 * нитки показывает **историю переписки**, а переоткрытие — ту же историю, а
 * не пустой чат.
 *
 * Откуда история:
 * - **чат внутри программы** — переписка ведётся программой (`ChatTab`:
 *   хранилище чатов + подтверждения), её можно продолжать;
 * - **нитка вне программы** (воркер круга в своём worktree) — переписка лежит
 *   в базе области (`sessions.read`), и она **только для чтения**: отвечать
 *   нитке из окна программы нельзя (её ведёт круг).
 */

import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import ChatTab from './ChatTab'
import {
  SEND_HINT,
  SEND_LABEL,
  SEND_PLACEHOLDER,
  SWITCH_HINT,
  SWITCH_LABEL,
  memoryLabel,
  sendResultText,
  switchConfirmText,
  whereLabel
} from './desktop-view'
import {
  forgetThreadHistory,
  loadThreadHistory,
  threadMessages,
  type ThreadMessage
} from './thread-history'
import {
  emptyHistoryNote,
  historyTarget,
  type HistoryTarget,
  type ThreadRow
} from './threads-view'

interface Props {
  /** Выбранная нитка (null — ничего не выбрано). */
  row: ThreadRow | null
  /** Закрыть нитку (остановить и убрать переписку из списка). */
  onClose: (row: ThreadRow) => void
  /** Занятость окна (кнопки закрытия). */
  busy?: boolean
}

export default function ThreadChat({ row, onClose, busy = false }: Props) {
  const [messages, setMessages] = useState<ThreadMessage[]>([])
  const [note, setNote] = useState('')
  const [loading, setLoading] = useState(false)
  /** Текст команды в живую сессию (промт КАРМАНА #511). */
  const [command, setCommand] = useState('')
  /** Ответ моста на отправку — словами. */
  const [sendNote, setSendNote] = useState('')
  /** Отправка идёт — ждём итог. */
  const [sending, setSending] = useState(false)
  /** Смена аккаунта идёт. */
  const [switching, setSwitching] = useState(false)
  /** Владелец нажал «всё равно» — снимаем запреты стражи сторожа. */
  const [force, setForce] = useState(false)
  // ⚠️ Цель — **по ссылке**: иначе загрузчик истории пересоздаётся на каждой
  // отрисовке, и эффект чтения истории крутит окно по кругу.
  const target = useMemo(() => (row ? historyTarget(row) : null), [row])
  /**
   * Откуда переписка — **три случая**, а не два:
   * - `chat` — чат внутри программы (хранилище чатов);
   * - `session` — нитка вне программы (сессия области), только для чтения;
   * - `none` — истории нет: честная пустая лента.
   *
   * ⚠️ Третий случай важен: без него нитка без переписки и без сессии
   * показала бы **чат «Управляющего»** с живым полем ввода — то есть
   * отправить можно было бы не туда.
   */
  const kind = target?.kind ?? 'none'
  const sessionKind = kind === 'session'
  const chatKind = kind === 'chat'
  const desktopKind = kind === 'desktop'
  const slug = target?.slug ?? ''
  const sessionId = target?.sessionId ?? ''
  const desktopKey = target?.desktopKey ?? ''

  /** Read the thread history (from cache or from the bridge). */
  const load = useCallback(
    async (force: boolean) => {
      if (!sessionKind && !desktopKind) return
      if (!sessionId) return
      const item: HistoryTarget = {
        kind: desktopKind ? 'desktop' : 'session',
        chatKey: '',
        slug,
        sessionId,
        desktopKey: desktopKey ?? ''
      }
      if (force) forgetThreadHistory(item)
      setLoading(true)
      try {
        const items = await loadThreadHistory(item, async (req) => {
          // ⚠️ A live desktop session is read by the **area key**: the area may
          // not be in the registry — and its history is still visible.
          const res = desktopKind
            ? await api.desktopRead(req.desktopKey ?? '', req.sessionId)
            : await api.sessionsRead(req.slug, req.sessionId)
          return threadMessages(res?.messages)
        })
        setMessages(items)
        setNote('')
      } catch (err) {
        setNote(`историю нитки не принесли: ${(err as Error).message}`)
      } finally {
        setLoading(false)
      }
    },
    [sessionKind, desktopKind, sessionId, slug, desktopKey]
  )

  useEffect(() => {
    setMessages([])
    setNote('')
    setSendNote('')
    setCommand('')
    if (sessionKind || desktopKind) void load(false)
  }, [row?.key, sessionKind, desktopKind, load])

  /**
   * Послать команду в живую сессию (промт КАРМАНА #511).
   *
   * ⚠️ Отправка идёт **в фоне** (мост отвечает сразу, а команда может идти
   * минутами) ⇒ итог спрашиваем по токену, а не ждём в ответе.
   */
  const sendCommand = async () => {
    if (!desktopKind || !desktopKey || !sessionId) return
    const text = (command || '').trim() || 'Продолжай.'
    setSending(true)
    setSendNote('команда уходит в сессию…')
    try {
      const started = await api.desktopSend(desktopKey, sessionId, text, force)
      if (started.error) {
        setSendNote(`команда не ушла: ${started.error}`)
        return
      }
      const token = started.token || ''
      let last = started
      for (let i = 0; i < 30 && !last.done; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 1000))
        last = await api.desktopSendResult(token)
      }
      setSendNote(sendResultText(last))
      if (last.ok) {
        setCommand('')
        void load(true)
      }
    } catch (err) {
      setSendNote(`команда не ушла: ${(err as Error).message}`)
    } finally {
      setSending(false)
    }
  }

  /**
   * Сменить аккаунт области живого десктопа (промт КАРМАНА #511).
   *
   * ⚠️ Это берёт **аккаунт из пула КАРМАНА** — поэтому спрашиваем владельца
   * и говорим, что будет.
   */
  const switchAccount = async () => {
    if (!desktopKind || !desktopKey) return
    const title = row?.area || row?.title || desktopKey
    if (!window.confirm(switchConfirmText(title))) return
    setSwitching(true)
    setSendNote('смена аккаунта…')
    try {
      const res = await api.desktopSwitchAccount(desktopKey)
      if (res.error) {
        setSendNote(`аккаунт не сменили: ${res.error}`)
        return
      }
      setSendNote(
        res.ok
          ? `аккаунт сменён: ${res.why || 'готово'}`
          : `не сменили: ${res.why || 'причина неизвестна'}`
      )
    } catch (err) {
      setSendNote(`аккаунт не сменили: ${(err as Error).message}`)
    } finally {
      setSwitching(false)
    }
  }

  if (!row) {
    return (
      <div className="card thread-chat empty">
        <p className="muted">Выберите нитку слева — здесь появится её переписка.</p>
      </div>
    )
  }

  return (
    <div className="card thread-chat">
      <div className="row head">
        <h2>{row.title}</h2>
        <div className="row">
          {(sessionKind || desktopKind) && (
            <button className="ghost" onClick={() => void load(true)} disabled={loading}>
              Обновить историю
            </button>
          )}
          <button
            className="ghost"
            onClick={() => onClose(row)}
            disabled={busy}
            title="Завершить сессию: агент остановится и перестанет жечь очки, переписка останется на диске"
          >
            Завершить сессию
          </button>
        </div>
      </div>

      {/* Факты о нитке: режим, состояние, дерево и ветка (промт #477, п. 6). */}
      <div className="chips thread-facts">
        <span className={`chip ${row.tone}`}>{row.state}</span>
        <span className="chip muted">режим: {row.modeTitle}</span>
        {row.area && <span className="chip muted">область: {row.area}</span>}
        {row.pid > 0 && <span className="chip muted">pid {row.pid}</span>}
        {row.repo && <span className="chip muted">{row.repo}</span>}
        {row.branch && <span className="chip muted">ветка: {row.branch}</span>}
        {row.worktree && (
          <span className="chip muted" title={row.worktree}>
            дерево: {row.worktree}
          </span>
        )}
        {/* ⚠️ «Где исполняется» и «сколько памяти» (промт КАРМАНА #511:
            владелец жаловался — «не вижу, где они выполняются». */}
        {row.where && (
          <span className="chip muted" title={row.where}>
            где: {whereLabel(row.where)}
          </span>
        )}
        {row.memoryMb > 0 && (
          <span className="chip muted">память: {memoryLabel(row.memoryMb)}</span>
        )}
        {row.pending && <span className="chip warn">есть вопрос</span>}
      </div>
      {row.task && <p className="muted small thread-task">делает: {row.task}</p>}

      {note && <div className="banner bad">{note}</div>}

      {sessionKind || desktopKind ? (
        <>
          <div className="chat-log">
            {messages.length === 0 && !loading && (
              <div className="bubble system muted">{emptyHistoryNote(row)}</div>
            )}
            {messages.map((message, index) => (
              <div key={index} className={`bubble ${message.role}`}>
                <div className="text">{message.text}</div>
              </div>
            ))}
            {loading && <div className="bubble system muted">история читается…</div>}
          </div>
          {desktopKind ? (
            /* ⚠️ Живой десктоп владельца (промт КАРМАНА #511): этой сессией
               можно управлять из окна — послать команду и сменить аккаунт. */
            <div className="thread-desktop">
              <div className="row">
                <input
                  className="grow"
                  value={command}
                  placeholder={SEND_PLACEHOLDER}
                  onChange={(event) => setCommand(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' && !event.shiftKey) {
                      event.preventDefault()
                      void sendCommand()
                    }
                  }}
                />
                <button onClick={() => void sendCommand()} disabled={sending}>
                  {SEND_LABEL}
                </button>
              </div>
              <label className="muted small row">
                <input
                  type="checkbox"
                  checked={force}
                  onChange={(event) => setForce(event.target.checked)}
                />
                <span>всё равно разбудить (снять запреты стражи сторожа)</span>
              </label>
              <div className="row">
                <button
                  className="ghost"
                  onClick={() => void switchAccount()}
                  disabled={switching}
                  title={SWITCH_HINT}
                >
                  {SWITCH_LABEL}
                </button>
              </div>
              {sendNote && <div className="banner">{sendNote}</div>}
              <p className="muted small">{SEND_HINT}</p>
            </div>
          ) : (
            <p className="muted small">
              Нитка работает вне программы: её переписку ведёт круг. Из окна её
              видно и можно закрыть вместе с сессией, но отправить ей реплику отсюда
              нельзя — это делает круг.
            </p>
          )}
        </>
      ) : chatKind ? (
        <ChatTab chat={row.chatKey} agentTitle={row.title} title={row.title} />
      ) : (
        <>
          {/* ⚠️ Истории нет — честная пустая лента с пояснением, а не тишина
              и не чужой чат «Управляющего» с живым полем ввода. */}
          <div className="chat-log">
            <div className="bubble system muted">{emptyHistoryNote(row)}</div>
          </div>
          <p className="muted small">
            У этой нитки нет ни переписки, ни живой сессии — написать ей пока
            нечем. Когда нитка начнёт работать, переписка появится здесь.
          </p>
        </>
      )}
    </div>
  )
}
