import { describe, expect, it } from 'vitest'
import type { OwnerQuestionsSnapshot } from '../src/shared/types'
import {
  ANSWER_FAIL_PREFIX,
  ANSWER_OK_TEXT,
  CHOOSE_LABEL,
  CONFIRM_LABEL,
  answerAllowed,
  answerError,
  answerResultText,
  dateLabel,
  groupQuestions,
  questionView,
  questionsEmptyText,
  questionsSummary,
  questionsTone
} from '../src/renderer/src/tabs/questions-view'
import { TABS } from '../src/renderer/src/tabs/tabs'

/**
 * Вкладка «Вопросы» в окне «МиниГена» (заказ владельца от 30.11: вопросы
 * к владельцу и ответ **кнопкой**, без чата с агентом).
 *
 * Проверяем то, что владелец увидит: вкладка **есть** в окне и идёт после
 * «На проверку», вопросы делятся на открытые и решённые, ответ принимается
 * только из вариантов, кнопки называются «Выбрать» и «Точно?», а пустой
 * файл — честная пустая страница, а не выдуманные вопросы.
 */

function question(over: Partial<OwnerQuestionsSnapshot['questions'][number]> = {}) {
  return {
    id: 'sarafan-login',
    title: 'Область Сарафана в пуле',
    text: 'Пул пуст: ни одного входа в MiniMax.',
    options: ['Да, включить в пул', 'Нет, не трогать'],
    state: 'open',
    answer: '',
    answered_at: '',
    ...over
  }
}

function snapshot(over: Partial<OwnerQuestionsSnapshot> = {}): OwnerQuestionsSnapshot {
  return {
    questions: [
      question(),
      question({
        id: 'sarafan-section',
        title: 'Токен раздела SARAFAN',
        options: ['Мозг выпишет сам', 'Починить DNS', 'Оставить как есть'],
        state: 'answered',
        answer: 'Оставить как есть',
        answered_at: '2026-11-30T18:05:00+03:00'
      })
    ],
    ...over
  }
}

describe('вкладка «Вопросы»', () => {
  it('вкладка есть в окне и идёт после «На проверку»', () => {
    const ids = TABS.map((item) => item.id)
    expect(ids).toContain('questions')
    expect(TABS.map((item) => item.label)).toContain('Вопросы')
    expect(ids.indexOf('questions')).toBe(ids.indexOf('review') + 1)
  })

  it('вопросы делятся на открытые и решённые', () => {
    const { open, answered } = groupQuestions(snapshot().questions)
    expect(open).toHaveLength(1)
    expect(open[0].id).toBe('sarafan-login')
    expect(answered).toHaveLength(1)
    expect(answered[0].id).toBe('sarafan-section')
    expect(answered[0].answer).toBe('Оставить как есть')
    expect(answered[0].answeredAt).toBe('30.11.2026')
  })

  it('сводка и тон: открытые вопросы ждут владельца', () => {
    expect(questionsSummary(snapshot())).toContain('Открытых вопросов: 1')
    expect(questionsSummary(snapshot())).toContain('решено: 1')
    expect(questionsTone(snapshot())).toBe('warn')
    expect(questionsTone(snapshot({ questions: [] }))).toBe('muted')
    expect(questionsTone(null)).toBe('bad')
  })

  it('пустой файл — честная пустая страница, без выдумок', () => {
    const empty = snapshot({ questions: [] })
    expect(groupQuestions(empty.questions).open).toEqual([])
    expect(questionsEmptyText(empty)).toBe('Открытых вопросов нет.')
    expect(questionsEmptyText(null)).toBe('Вопросы ещё не спросили.')
    expect(questionsSummary(null)).toBe('вопросы не спросили')
  })

  it('ответ принимается только из вариантов', () => {
    const item = question()
    expect(answerAllowed(item, 'Да, включить в пул')).toBe(true)
    expect(answerAllowed(item, 'а может и да')).toBe(false)
    expect(answerAllowed(item, '')).toBe(false)
    expect(answerAllowed(null, 'Да, включить в пул')).toBe(false)
    expect(answerError(item, 'а может и да')).toContain('не один из вариантов')
    expect(answerError(item, '')).toBe('ответ не выбран')
    expect(answerError(item, 'Да, включить в пул')).toBe('')
  })

  it('тексты кнопок и итог ответа', () => {
    expect(CHOOSE_LABEL).toBe('Выбрать')
    expect(CONFIRM_LABEL).toBe('Точно?')
    expect(answerResultText(true)).toBe(ANSWER_OK_TEXT)
    expect(answerResultText(true)).toBe('Ответ записан')
    expect(answerResultText(false, 'файл не записан')).toBe(
      `${ANSWER_FAIL_PREFIX} файл не записан`
    )
    expect(answerResultText(false)).toContain('причина неизвестна')
  })

  it('подписи: заголовок, текст, дата ответа', () => {
    const view = questionView(question())
    expect(view.title).toBe('Область Сарафана в пуле')
    expect(view.text).toContain('Пул пуст')
    expect(view.options).toHaveLength(2)
    expect(view.answeredAt).toBe('—')
    expect(dateLabel('2026-11-30T18:05:00+03:00')).toBe('30.11.2026')
    expect(dateLabel('')).toBe('—')
    const solved = questionView(
      question({
        state: 'answered',
        answer: 'Нет, не трогать',
        answered_at: '2026-11-30T18:05:00+03:00'
      })
    )
    expect(solved.answeredLabel).toBe('Ответ: Нет, не трогать · 30.11.2026')
  })
})
