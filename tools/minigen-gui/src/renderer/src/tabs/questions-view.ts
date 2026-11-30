/**
 * Логика вкладки «Вопросы» — чистая, без React и без сети.
 *
 * Здесь то, что показывает окно: вопросы открытые и решённые, подписи,
 * проверка ответа и тексты кнопок. Всё это проверяется тестом
 * (`tests/questions-view.test.ts`) — правило владельца: приёмка правилом,
 * а не «на глаз».
 *
 * ⚠️ Никаких выдуманных данных: чего нет в файле вопросов — того на экране
 * нет. Пустой файл — честная пустая страница («Открытых вопросов нет»), а не
 * придуманные вопросы.
 *
 * ⚠️ Ответ — **ровно один** из вариантов: чужой вариант записать нельзя,
 * иначе файл начнёт врать о том, что ответил владелец.
 */

import type { OwnerQuestion, OwnerQuestionsSnapshot } from '@shared/types'

/** Тон подписи: цвет чипа в окне. */
export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'muted'

/** Значок «нет данных» — тот же, что в остальном окне. */
const DASH = '—'

/** Состояния вопроса (словами — как в файле вопросов). */
export const STATE_OPEN = 'open'
export const STATE_ANSWERED = 'answered'

/** Тексты кнопок ответа — их видит владелец. */
export const CHOOSE_LABEL = 'Выбрать'
export const CONFIRM_LABEL = 'Точно?'

/** Итог ответа — словами, а не «сделано». */
export const ANSWER_OK_TEXT = 'Ответ записан'
export const ANSWER_FAIL_PREFIX = 'Не записалось:'

/** Вопрос — в виде, который показывает окно. */
export interface QuestionView {
  /** идентификатор вопроса */
  id: string
  /** заголовок */
  title: string
  /** текст вопроса */
  text: string
  /** варианты ответа */
  options: string[]
  /** состояние («open» / «answered») */
  state: string
  /** выбранный ответ (пусто — не отвечен) */
  answer: string
  /** когда отвечено словами («30.11.2026») */
  answeredAt: string
  /** «Ответ: <текст> · 30.11.2026» */
  answeredLabel: string
}

/**
 * Дата словами: «30.11.2026».
 *
 * ⚠️ Метка приходит из моста ISO (московское время), поэтому разбираем
 * первые десять символов: владельцу тут хватает дня.
 */
export function dateLabel(iso: string): string {
  const value = (iso || '').trim()
  if (value.length < 10) return DASH
  const parts = value.slice(0, 10).split('-')
  if (parts.length !== 3) return DASH
  return `${parts[2]}.${parts[1]}.${parts[0]}`
}

/** Ответ решённого вопроса словами: «Ответ: Да · 30.11.2026». */
export function answeredLabel(question: OwnerQuestion): string {
  const answer = (question?.answer || '').trim()
  if (!answer) return DASH
  const when = dateLabel(question?.answered_at || '')
  return when === DASH ? `Ответ: ${answer}` : `Ответ: ${answer} · ${when}`
}

/** Вопрос моста → вид окна (пустые поля — тоже поля). */
export function questionView(item: OwnerQuestion): QuestionView {
  const question = item ?? ({} as OwnerQuestion)
  return {
    id: question.id || '',
    title: question.title || DASH,
    text: question.text || '',
    options: Array.isArray(question.options) ? question.options : [],
    state: question.state || STATE_OPEN,
    answer: question.answer || '',
    answeredAt: dateLabel(question.answered_at || ''),
    answeredLabel: answeredLabel(question)
  }
}

/**
 * Разделить вопросы на открытые и решённые.
 *
 * ⚠️ Решены не по наличию ответа, а по состоянию из файла: ответ без
 * состояния — это не «решено» (файл могли править руками).
 */
export function groupQuestions(items: OwnerQuestion[] | undefined): {
  open: QuestionView[]
  answered: QuestionView[]
} {
  const open: QuestionView[] = []
  const answered: QuestionView[] = []
  for (const item of items ?? []) {
    const view = questionView(item)
    if ((view.state || '').trim() === STATE_ANSWERED) {
      answered.push(view)
    } else {
      open.push(view)
    }
  }
  return { open, answered }
}

/** Сводка: «Открытых вопросов: 2 · решено: 3». */
export function questionsSummary(snapshot: OwnerQuestionsSnapshot | null): string {
  if (!snapshot) return 'вопросы не спросили'
  const { open, answered } = groupQuestions(snapshot.questions)
  return `Открытых вопросов: ${open.length} · решено: ${answered.length}`
}

/** Тон сводки: есть открытые — ждём владельца, пусто — тихо. */
export function questionsTone(snapshot: OwnerQuestionsSnapshot | null): Tone {
  if (!snapshot) return 'bad'
  const { open } = groupQuestions(snapshot.questions)
  return open.length > 0 ? 'warn' : 'muted'
}

/** Пустая страница — честная, без выдумок. */
export function questionsEmptyText(snapshot: OwnerQuestionsSnapshot | null): string {
  if (!snapshot) return 'Вопросы ещё не спросили.'
  const { open } = groupQuestions(snapshot.questions)
  return open.length === 0 ? 'Открытых вопросов нет.' : ''
}

/** Можно ли записать такой ответ: он должен быть **ровно одним** из вариантов. */
export function answerAllowed(
  question: { options?: string[] } | null,
  answer: string
): boolean {
  if (!question) return false
  const chosen = (answer || '').trim()
  if (!chosen) return false
  return (question.options ?? []).some((option) => (option || '').trim() === chosen)
}

/** Почему ответ нельзя записать (пусто — можно). */
export function answerError(
  question: { options?: string[] } | null,
  answer: string
): string {
  if (!question) return 'вопрос не найден'
  const chosen = (answer || '').trim()
  if (!chosen) return 'ответ не выбран'
  if (!answerAllowed(question, chosen)) {
    return `ответ «${chosen}» — не один из вариантов вопроса`
  }
  return ''
}

/** Итог ответа словами: «Ответ записан» / «Не записалось: причина». */
export function answerResultText(ok: boolean, error?: string): string {
  if (ok) return ANSWER_OK_TEXT
  const reason = (error || '').trim() || 'причина неизвестна'
  return `${ANSWER_FAIL_PREFIX} ${reason}`
}
