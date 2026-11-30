import { useCallback, useEffect, useState } from 'react'
import type { OwnerQuestionsSnapshot } from '@shared/types'
import { api } from '../api'
import {
  CHOOSE_LABEL,
  CONFIRM_LABEL,
  answerError,
  answerResultText,
  groupQuestions,
  questionsEmptyText,
  questionsSummary,
  questionsTone
} from './questions-view'

/**
 * Вкладка «Вопросы» — открытые вопросы к владельцу и ответ **кнопкой**.
 *
 * Что показывает:
 * - **сводку**: «Открытых вопросов: N · решено: M»;
 * - **карточки вопросов**: заголовок, текст и варианты ответа;
 * - **блок «Решено»**: отвеченные вопросы с самим ответом и датой.
 *
 * ⚠️ Ответ — **в два шага**: сначала владелец выбирает вариант («Выбрать»),
 * потом подтверждает («Точно?»). Мерк ответ не пишет: запись идёт через
 * мост, и мост откажет, если ответ — не один из вариантов.
 *
 * ⚠️ Честная пустота: вопросов нет — так и написано («Открытых вопросов
 * нет»), а если файл не прочитан — мост объясняет почему, и это видно.
 *
 * ⚠️ Данные спрашиваются у моста по таймеру: окно открывается раньше моста,
 * и разовый запрос в этот момент падает (мост ещё не поднялся).
 */

/** Как часто вкладка спрашивает вопросы (секунд). */
const QUESTIONS_REFRESH_SECONDS = 20

/** Шаг ответа на вопрос. */
type Step = 'choose' | 'confirm' | 'busy' | 'done' | 'failed'

/** Состояние ответа по одному вопросу. */
interface AnswerState {
  step: Step
  /** выбранный вариант */
  chosen: string
  /** итог словами («Ответ записан» / «Не записалось: …») */
  text: string
}

export default function QuestionsTab() {
  const [snapshot, setSnapshot] = useState<OwnerQuestionsSnapshot | null>(null)
  const [note, setNote] = useState('')
  const [states, setStates] = useState<Record<string, AnswerState>>({})

  const load = useCallback(async () => {
    try {
      setSnapshot(await api.questionsList())
      setNote('')
    } catch (err) {
      setNote(`вопросы не принесли: ${String((err as Error).message || err)}`)
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(
      () => void load(),
      QUESTIONS_REFRESH_SECONDS * 1000
    )
    return () => window.clearInterval(timer)
  }, [load])

  const { open, answered } = groupQuestions(snapshot?.questions)
  const tone = questionsTone(snapshot)

  /** Шаг 1: владелец выбрал вариант. */
  const choose = (id: string, option: string) => {
    setStates((prev) => ({
      ...prev,
      [id]: { step: 'confirm', chosen: option, text: '' }
    }))
  }

  /** Шаг 2: подтверждение — пишем ответ через мост. */
  const confirm = async (id: string, option: string) => {
    setStates((prev) => ({
      ...prev,
      [id]: { step: 'busy', chosen: option, text: '' }
    }))
    try {
      const result = await api.questionsAnswer(id, option)
      if (result?.ok) {
        setStates((prev) => ({
          ...prev,
          [id]: { step: 'done', chosen: option, text: answerResultText(true) }
        }))
        // Список перечитываем: вопрос уедет в «Решено», а не останется
        // висеть открытым (иначе окно врало бы).
        await load()
        return
      }
      setStates((prev) => ({
        ...prev,
        [id]: {
          step: 'failed',
          chosen: option,
          text: answerResultText(false, result?.error)
        }
      }))
    } catch (err) {
      setStates((prev) => ({
        ...prev,
        [id]: {
          step: 'failed',
          chosen: option,
          text: answerResultText(false, String((err as Error).message || err))
        }
      }))
    }
  }

  const empty = questionsEmptyText(snapshot)

  return (
    <section>
      <div className="row head">
        <h2>Вопросы</h2>
        <div className="row">
          <span className="muted small">вопросы к вам — ответ кнопкой</span>
          <button className="ghost" onClick={() => void load()}>
            Обновить
          </button>
        </div>
      </div>

      {note && <div className="banner bad">{note}</div>}

      {snapshot?.note && (
        <div className="banner warn">{snapshot.note}</div>
      )}

      {!snapshot && !note && <div className="banner">Вопросы ещё не спросили.</div>}

      {snapshot && (
        <>
          <div className="cards">
            <div className="card">
              <span className={`chip ${tone}`}>{questionsSummary(snapshot)}</span>
            </div>
            <div className="card">
              <div className="num">{open.length}</div>
              <div className="muted">открытых вопросов</div>
            </div>
            <div className="card">
              <div className="num">{answered.length}</div>
              <div className="muted">решено</div>
            </div>
          </div>

          <div className="card">
            <h3>Открытые вопросы</h3>
            {open.length === 0 ? (
              <p className="muted small">{empty}</p>
            ) : (
              open.map((question) => {
                const state = states[question.id]
                return (
                  <div key={question.id} style={{ marginBottom: 12 }}>
                    <div className="title">{question.title}</div>
                    {question.text && (
                      <p className="muted small">{question.text}</p>
                    )}
                    <div className="muted small">{CHOOSE_LABEL}:</div>
                    <div className="chips">
                      {question.options.map((option) => (
                        <button
                          key={option}
                          className="ghost"
                          disabled={state?.step === 'busy'}
                          onClick={() => choose(question.id, option)}
                        >
                          {option}
                        </button>
                      ))}
                    </div>
                    {state?.step === 'confirm' && (
                      <div className="row" style={{ marginTop: 6 }}>
                        <span className="muted small">
                          {CHOOSE_LABEL}: {state.chosen}
                        </span>
                        <button
                          className="primary"
                          onClick={() => void confirm(question.id, state.chosen)}
                        >
                          {CONFIRM_LABEL}
                        </button>
                        <span className="muted small">
                          {answerError(question, state.chosen)}
                        </span>
                      </div>
                    )}
                    {state?.step === 'busy' && (
                      <div className="muted small">записываю…</div>
                    )}
                    {state?.step === 'done' && (
                      <div className="chip ok">{state.text}</div>
                    )}
                    {state?.step === 'failed' && (
                      <div className="chip bad">{state.text}</div>
                    )}
                  </div>
                )
              })
            )}
          </div>

          {/* Решённые вопросы — свёрнуты: ответ виден, но не мешает. */}
          <div className="card">
            <details>
              <summary className="title">
                Решено ({answered.length})
              </summary>
              {answered.length === 0 ? (
                <p className="muted small">Решённых вопросов пока нет.</p>
              ) : (
                answered.map((question) => (
                  <div key={question.id} style={{ marginTop: 8 }}>
                    <div className="title">{question.title}</div>
                    <div className="muted small">{question.answeredLabel}</div>
                  </div>
                ))
              )}
            </details>
          </div>
        </>
      )}
    </section>
  )
}
