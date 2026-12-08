import { useCallback, useEffect, useState } from 'react'
import type { OwnerQuestionsSnapshot, Snapshot } from '@shared/types'
import { api } from '../api'

/**
 * «Решения» — то, что решает владелец. Критерий ядра №5.
 *
 * ⚠️ Два вида решений, и разница важна:
 *
 * - **смена входа области** — по кнопке у области: мост зовёт единственную
 *   реализацию входа (`minimax-switch.py pull --apply`). Это **решение
 *   владельца**, а не автоматика: автоматической ротацией занимается
 *   лайт-версия, и две версии, меняющие один вход подряд, сожгут аккаунты
 *   из пула;
 * - **вопросы владельца** — файл `owner-questions.json` на машине: ответ
 *   кнопкой, ровно один из вариантов.
 */
export default function DecisionsTab({ snapshot }: { snapshot: Snapshot | null }) {
  const [questions, setQuestions] = useState<OwnerQuestionsSnapshot | null>(null)
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')
  const [error, setError] = useState('')

  const areas = snapshot?.areas ?? []

  const load = useCallback(async () => {
    try {
      setQuestions(await api.questionsList())
    } catch (err) {
      setError(String((err as Error).message || err))
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), 15000)
    return () => window.clearInterval(timer)
  }, [load])

  const relogin = async (slug: string) => {
    setBusy(slug)
    setNote('')
    setError('')
    try {
      const res = await api.relogin(slug)
      if (res.ok) {
        setNote(
          `${res.slug || slug}: вход сменён (${res.source || 'источник неизвестен'})` +
            (res.seamless ? ' — без перезапуска десктопа' : '')
        )
      } else {
        setError(`${res.slug || slug}: ${res.why || res.error || 'не вышло'}`)
      }
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy('')
    }
  }

  const answer = async (id: string, choice: string) => {
    setBusy(id)
    setNote('')
    setError('')
    try {
      const res = await api.questionsAnswer(id, choice)
      if (res.ok) {
        setNote('ответ записан')
        await load()
      } else {
        setError(res.error || 'ответ не принят')
      }
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy('')
    }
  }

  const open = (questions?.questions ?? []).filter((item) => item.state !== 'answered')
  const answered = (questions?.questions ?? []).filter((item) => item.state === 'answered')

  return (
    <div className="stack">
      {error && <div className="banner bad">⚠ {error}</div>}
      {note && <div className="banner">{note}</div>}

      <section className="card">
        <h3>Сменить вход области</h3>
        <p className="muted small">
          Это решение владельца: мост берёт аккаунт из пула и ставит его в
          область. Открытый десктоп подхватывает новый вход сам — перезапуск
          не нужен.
        </p>
        {areas.length === 0 ? (
          <p className="muted">Областей нет.</p>
        ) : (
          <table className="grid">
            <thead>
              <tr>
                <th>Область</th>
                <th>Нынешний вход</th>
                <th>Действие</th>
              </tr>
            </thead>
            <tbody>
              {areas.map((area) => (
                <tr key={area.slug}>
                  <td>
                    <strong>{area.title || area.slug}</strong>
                    <div className="muted small">{area.slug}</div>
                  </td>
                  <td>
                    {area.facts?.email || area.account?.email || '—'}
                    <div className="muted small">{area.account?.state ?? ''}</div>
                  </td>
                  <td>
                    <button
                      className="ghost"
                      onClick={() => void relogin(area.slug)}
                      disabled={busy !== ''}
                    >
                      {busy === area.slug ? 'меняю…' : 'Сменить вход'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card">
        <h3>Вопросы владельца</h3>
        {questions?.note && <p className="muted small">{questions.note}</p>}
        {open.length === 0 && answered.length === 0 ? (
          <p className="muted">Вопросов нет.</p>
        ) : null}
        {open.map((item) => (
          <div className="question" key={item.id}>
            <h4>{item.title || item.id}</h4>
            {item.text && <p className="muted">{item.text}</p>}
            <div className="row">
              {item.options.map((option) => (
                <button
                  key={option}
                  className="ghost"
                  onClick={() => void answer(item.id, option)}
                  disabled={busy !== ''}
                >
                  {option}
                </button>
              ))}
            </div>
          </div>
        ))}
        {answered.length ? (
          <details className="muted small">
            <summary>Решённые вопросы ({answered.length})</summary>
            {answered.map((item) => (
              <div key={item.id} className="question">
                <strong>{item.title || item.id}</strong>
                <div>ответ: {item.answer || '—'}</div>
                <div className="muted small">{item.answered_at}</div>
              </div>
            ))}
          </details>
        ) : null}
      </section>
    </div>
  )
}
