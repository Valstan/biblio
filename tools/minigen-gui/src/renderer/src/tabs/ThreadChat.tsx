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
  const slug = target?.slug ?? ''
  const sessionId = target?.sessionId ?? ''

  /** Прочитать историю нитки (из кэша или у моста). */
  const load = useCallback(
    async (force: boolean) => {
      if (!sessionKind || !sessionId) return
      const item: HistoryTarget = { kind: 'session', chatKey: '', slug, sessionId }
      if (force) forgetThreadHistory(item)
      setLoading(true)
      try {
        const items = await loadThreadHistory(item, async (req) => {
          const res = await api.sessionsRead(req.slug, req.sessionId)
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
    [sessionKind, sessionId, slug]
  )

  useEffect(() => {
    setMessages([])
    setNote('')
    if (sessionKind) void load(false)
  }, [row?.key, sessionKind, load])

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
          {sessionKind && (
            <button className="ghost" onClick={() => void load(true)} disabled={loading}>
              Обновить историю
            </button>
          )}
          <button
            className="ghost"
            onClick={() => onClose(row)}
            disabled={busy}
            title="Закрыть нитку вместе с сессией"
          >
            Закрыть нитку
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
        {row.pending && <span className="chip warn">есть вопрос</span>}
      </div>
      {row.task && <p className="muted small thread-task">делает: {row.task}</p>}

      {note && <div className="banner bad">{note}</div>}

      {sessionKind ? (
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
          <p className="muted small">
            Нитка работает вне программы: её переписку ведёт круг. Из окна её
            видно и можно закрыть вместе с сессией, но отправить ей реплику отсюда
            нельзя — это делает круг.
          </p>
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
