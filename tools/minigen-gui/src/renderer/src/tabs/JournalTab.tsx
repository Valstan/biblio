import { useCallback, useEffect, useState } from 'react'
import type { ErrorRecord, JournalLine, JournalReport } from '@shared/types'
import { api } from '../api'

/**
 * «Журнал» — журнал обслуживания и разбор ошибок. Критерий ядра №4.
 *
 * ⚠️ Два слоя, и они отвечают на разные вопросы:
 *
 * - **разбор** — «почему»: события, сгруппированные по причинам (отказ по
 *   очкам, смена входа, обрыв сети, …). Это то, что владельцу нужно, когда
 *   демон упал;
 * - **хвост журнала** — «что было»: последние строки как есть.
 *
 * Плюс **свои ошибки программы** — те, что мост записал о себе сам (критерий
 * «разбор ошибок» в узком смысле).
 */
export default function JournalTab() {
  const [report, setReport] = useState<JournalReport | null>(null)
  const [tail, setTail] = useState<JournalLine[]>([])
  const [errors, setErrors] = useState<ErrorRecord[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setBusy(true)
    setError('')
    try {
      const [rep, jr, errs] = await Promise.all([
        api.journalReport(1, 200),
        api.journal({ limit: 200 }),
        api.errors()
      ])
      setReport(rep)
      setTail(jr.lines ?? [])
      setErrors(errs.errors ?? [])
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), 10000)
    return () => window.clearInterval(timer)
  }, [load])

  const reasons = Object.entries(report?.by_reason ?? {})

  return (
    <div className="stack">
      {error && <div className="banner bad">⚠ {error}</div>}

      <section className="card">
        <div className="row spread">
          <h3>Разбор за сутки</h3>
          <button className="ghost" onClick={() => void load()} disabled={busy}>
            Обновить
          </button>
        </div>
        {reasons.length === 0 ? (
          <p className="muted">Событий с разбираемой причиной нет.</p>
        ) : (
          <table className="grid">
            <thead>
              <tr>
                <th>Причина</th>
                <th>Событий</th>
              </tr>
            </thead>
            <tbody>
              {reasons.map(([reason, count]) => (
                <tr key={reason}>
                  <td>{reason}</td>
                  <td>{count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {report?.events?.length ? (
          <div className="log">
            {report.events.slice(0, 40).map((event, index) => (
              <div className="log-line" key={`${event.ts}-${index}`}>
                <span className="muted small">{event.ts}</span>
                <span className="chip muted">{event.reason}</span>
                <span>{event.text}</span>
              </div>
            ))}
          </div>
        ) : null}
      </section>

      <section className="card">
        <h3>Свои ошибки программы</h3>
        {errors.length === 0 ? (
          <p className="muted">Критических ошибок программы не записано.</p>
        ) : (
          <div className="log">
            {errors.map((item, index) => (
              <div className="log-line" key={String(item.fingerprint ?? index)}>
                <span className="chip bad">сбой</span>
                <span>{String(item.text ?? item.fingerprint ?? '—')}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="card">
        <h3>Хвост журнала</h3>
        <p className="muted small">Файл: {report?.path ?? '—'}</p>
        <div className="log tall">
          {tail.length === 0 ? (
            <p className="muted">Журнал пуст.</p>
          ) : (
            tail.map((line, index) => (
              <div className="log-line" key={`${line.ts}-${index}`}>
                <span className="muted small">{line.ts}</span>
                <span>{line.text}</span>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  )
}
