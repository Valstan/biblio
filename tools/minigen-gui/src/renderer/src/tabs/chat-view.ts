/**
 * Логика чата «Управляющего» — чистая, без React и без сети.
 *
 * Здесь то, что видит владелец: приветствие, свёртка вызовов инструментов
 * («Что сделано: N действий»), подробности вызова (полные аргументы и полный
 * результат — без обрезки) и сборка списка реплик из ответа моста.
 *
 * Проверяется тестом (`tests/chat-view.test.ts`): правило владельца —
 * приёмка правилом, а не «на глаз».
 */

import type { ChatMessage, ChatReply, PendingAction, ToolCall } from '@shared/types'

/**
 * Приветствие — локальное системное сообщение: всегда первое, на диск не
 * пишется (в файле истории его нет).
 */
const GREETING =
  'Я — Управляющий «МиниГена». Знаю устройство программы, вижу её состояние и выполняю действия через инструменты. Скажите, что проверить или починить: сеть и «минимаксы» у областей, состояние сессий, состояние самой программы.'

/** Что говорить, когда нейросеть не ответила и не сказала почему. */
const NO_MODEL =
  'Нейросеть недоступна. Управление остаётся у алгоритмических функций — сторожа продолжают работу.'

/**
 * Кто ведёт этот чат.
 *
 * ⚠️ Заказ владельца 28.11: «чат с агентом» — значит с **его** характером и
 * правилами, а не с характером программы. Поэтому приветствие зависит от
 * чата: у агента — своё имя и своя конституция, у Управляющего — устройство
 * программы.
 */
export interface ChatWho {
  /** Название агента (для чата агента внутри «МиниГена»). */
  title?: string
}

/**
 * Ход **не закончен** — по итогу последнего ответа агента.
 *
 * ⚠️ Живой случай 04.12: ответ заканчивался «достигнут лимит шагов», а нитка
 * выглядела сделанной: работа висела на полпути, и владелец не знал, что её
 * надо продолжать. Теперь это видно и есть кнопка «Продолжай».
 *
 * ⚠️ Если после последнего ответа владелец уже что-то писал — ход был новый,
 * и «не закончено» больше не про него.
 *
 * ⚠️ Статус (`limit`) — знак от моста; слова «лимит шагов» — запасной путь для
 * переписок, записанных до того, как статус стал в реплике.
 */
export function unfinishedTurn(messages: ChatMessage[]): boolean {
  const list = messages ?? []
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const message = list[i]
    if (message.role === 'user') return false
    if (message.role !== 'assistant') continue
    return message.status === 'limit' || (message.text || '').includes('лимит шагов')
  }
  return false
}

/**
 * Приветствие окна: первая реплика переписки.
 */
export function greetingText(who?: ChatWho): string {
  const title = (who?.title || '').trim()
  if (title) {
    return `Я — агент «${title}». Работаю в своём репозитории по своей конституции и выполняю действия через инструменты. Скажите, что сделать или починить.`
  }
  return GREETING
}

/** Приветствие окна: первая реплика переписки. */
export function greetingMessage(who?: ChatWho): ChatMessage {
  return { role: 'system', text: greetingText(who) }
}

/** Русская форма слова: 1 действие / 2-4 действия / 5+ действий. */
function pluralActions(count: number): string {
  const mod100 = count % 100
  const mod10 = count % 10
  if (mod100 >= 11 && mod100 <= 14) return `${count} действий`
  if (mod10 === 1) return `${count} действие`
  if (mod10 >= 2 && mod10 <= 4) return `${count} действия`
  return `${count} действий`
}

/**
 * Свёртка вызовов инструментов: «Что сделано: 3 действия».
 * Пустых вызовов нет — значит и свёртки нет.
 */
export function callsSummary(calls: ToolCall[]): string {
  const count = calls?.length ?? 0
  if (count <= 0) return ''
  return `Что сделано: ${pluralActions(count)}`
}

/**
 * Подробности вызова: имя инструмента, полные аргументы и полный результат.
 *
 * ⚠️ Обрезки нет: владелец открывает детали по требованию и должен увидеть
 * результат целиком, а не первые 400 символов.
 */
export function callDetails(call: ToolCall): { tool: string; args: string; result: string } {
  return {
    tool: call?.tool ?? '',
    args: stringify(call?.args ?? {}),
    result: stringify(call?.result)
  }
}

/**
 * Подробности ожидающего подтверждения: аргументы опасного действия.
 *
 * ⚠️ Сырой JSON в лице баннера — это «технический блок» (промт #129): владелец
 * видит, **что** требует подтверждения, а сами аргументы открывает по клику.
 */
export function pendingArgs(pending: PendingAction): string {
  return stringify(pending?.args ?? {})
}

/**
 * Пометка под баннером: действие ждало подтверждения **до** перезапуска окна.
 *
 * ⚠️ Честно для владельца (промт #129): он отвечает на вопрос, заданный до
 * перезапуска, — а не на новый. Без пометки он бы решил, что это свежий вопрос.
 */
export function pendingNote(pending: PendingAction): string {
  if (!pending?.restored) return ''
  return 'Это действие ждало вашего ответа до перезапуска окна.'
}

/**
 * Привести сообщения моста к виду окна: убрать мусор (пустой текст без
 * вызовов), сохранить порядок, вернуть приветствие первым.
 */
export function restoreMessages(stored: ChatMessage[], who?: ChatWho): ChatMessage[] {
  const clean = (stored ?? []).filter(isVisible).filter((message) => message.text !== GREETING)
  return [greetingMessage(who), ...clean]
}

/** Дописать реплику в переписку. */
export function appendMessage(messages: ChatMessage[], message: ChatMessage): ChatMessage[] {
  return [...(messages ?? []), message]
}

/**
 * Отправляет ли эта комбинация клавиш сообщение.
 *
 * ⚠️ Промт КАРМАНА #477: обычный Enter — **перенос строки**, отправка —
 * Ctrl+Enter (или Cmd+Enter на маке). Поле многострочное, иначе нельзя
 * написать задание в несколько строк.
 */
export function shouldSendOnKey(key: string, ctrlKey = false, metaKey = false): boolean {
  if (key !== 'Enter') return false
  return Boolean(ctrlKey || metaKey)
}

/**
 * Убрать из переписки реплику, которую **не отправили**.
 *
 * ⚠️ Мост не ответил ⇒ сообщение не ушло. Оставлять его в ленте как
 * отправленное — враньё; владелец должен увидеть, что текст остался в поле
 * и ждёт повтора.
 */
export function dropSentMessage(messages: ChatMessage[], sent: ChatMessage): ChatMessage[] {
  const list = messages ?? []
  const last = list[list.length - 1]
  if (!last || last !== sent) return list
  return list.slice(0, -1)
}

/**
 * Что оставить в поле после неудачной отправки.
 *
 * ⚠️ Текст задания терять нельзя. Но если владелец уже напечатал новое
 * сообщение — его не затираем.
 */
export function draftAfterFailure(sent: string, current: string): string {
  return (current ?? '').trim() ? current : sent
}

/**
 * Собрать реплики из ответа моста: ответ нейросети (текст и вызовы) — и,
 * если сбой, честная системная пометка с текстом ошибки.
 */
export function appendAssistant(messages: ChatMessage[], reply: ChatReply): ChatMessage[] {
  const next = [...(messages ?? [])]
  const text = (reply?.text ?? '').trim()
  const calls = reply?.calls ?? []
  if (text || calls.length > 0) {
    const message: ChatMessage = { role: 'assistant', text: reply.text ?? '' }
    if (calls.length > 0) message.calls = calls
    next.push(message)
  }
  if (reply?.status === 'unavailable' || reply?.status === 'error') {
    next.push({ role: 'system', text: reply.error || NO_MODEL })
  }
  return next
}

/** Реплика видна, если в ней есть текст, вызовы или приложенные файлы. */
function isVisible(message: ChatMessage): boolean {
  if (!message) return false
  if ((message.text ?? '').trim()) return true
  if ((message.calls?.length ?? 0) > 0) return true
  return (message.attachments?.length ?? 0) > 0
}

/**
 * Значение в текст: строка — как есть, остальное — JSON. Без обрезки.
 * `undefined` — пусто (такого значения в ответе моста быть не должно).
 */
function stringify(value: unknown): string {
  if (value === undefined) return ''
  if (typeof value === 'string') return value
  try {
    const text = JSON.stringify(value, null, 2)
    return text ?? String(value)
  } catch {
    return String(value)
  }
}
