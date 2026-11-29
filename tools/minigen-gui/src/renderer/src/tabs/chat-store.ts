/**
 * Состояние переписки «Управляющего» — вне компонента.
 *
 * Переписка живёт в модуле окна, а не в `useState` внутри вкладки: вкладка
 * в окне ставится условием (`{tab === 'chat' && <ChatTab />}`), поэтому при
 * уходе на другую вкладку компонент размонтируется и `useState` обнулился бы.
 * Здесь переписка остаётся на месте и после возвращения на вкладку.
 *
 * ⚠️ Здесь же живёт **ожидающее подтверждение** (`pending`) и **занятость**
 * (`busy`). Это не украшение, а часть состояния чата:
 * - подтверждение опасного действия — это вопрос Управляющего владельцу. Если
 *   оно живёт в компоненте, уход на другую вкладку **молча съедает** вопрос:
 *   владелец возвращается и не видит, что на него ждут ответа (промт #129);
 * - занятость нужна, чтобы после возвращения на вкладку нельзя было слать
 *   вторую реплику, пока первая ещё думается.
 *
 * ⚠️ Стор — **только в памяти окна**. На диск историю пишет мост
 * (`chat.history`); окно её читает и рисует, но файл не ведёт.
 *
 * Подписка в React — через `useSyncExternalStore`: массив реплик меняется
 * ссылкой, поэтому снимок стабилен между отрисовками.
 */

import type { ChatMessage, PendingAction } from '@shared/types'

/** Слушатель изменений переписки. */
type Listener = () => void

/**
 * Состояние одного чата: переписка, ожидающее подтверждение, занятость.
 *
 * ⚠️ **Чатов теперь несколько** (заказ владельца 28.11: «чаты с агентами
 * организуй в МиниГене»): у «Управляющего» и у каждого агента — своё.
 * Поэтому состояние лежит по ключу чата, а не одно на окно.
 */
interface ChatState {
  messages: ChatMessage[]
  pending: PendingAction | undefined
  busy: boolean
}

/** Состояния чатов: ключ → состояние (пустой ключ — «Управляющий»). */
const states = new Map<string, ChatState>()

/** Текущая переписка. Пока её не сменили — та же самая ссылка. */
let messages: ChatMessage[] = []
/** Опасное действие, ждущее подтверждения владельца (ссылка стабильна). */
let pending: PendingAction | undefined = undefined
/** Модель думает — отправлять вторую реплику нельзя. */
let busy = false

const listeners = new Set<Listener>()

/** Состояние чата по ключу (заводится при первом обращении). */
function stateOf(key: string): ChatState {
  const id = key || ''
  let state = states.get(id)
  if (!state) {
    state = { messages: [], pending: undefined, busy: false }
    states.set(id, state)
  }
  return state
}

/** Переписка сейчас (одна и та же ссылка, пока список не сменили). */
export function getMessages(key = ''): ChatMessage[] {
  if (!key) return messages
  return stateOf(key).messages
}

/** Заменить переписку целиком и позвать подписчиков. */
export function setMessages(next: ChatMessage[], key = ''): void {
  if (!key) {
    messages = next
    notify()
    return
  }
  stateOf(key).messages = next
  notify()
}

/** Подписаться на изменения; возвращает отписку. */
export function subscribe(listener: Listener, key = ''): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** Очистить переписку (кнопка «Очистить»). */
export function reset(key = ''): void {
  if (!key) {
    messages = []
    pending = undefined
    busy = false
    notify()
    return
  }
  const state = stateOf(key)
  state.messages = []
  state.pending = undefined
  state.busy = false
  notify()
}

/** Восстановить переписку из истории моста — список заменяется целиком. */
export function restore(stored: ChatMessage[], key = ''): void {
  if (!key) {
    messages = stored
    notify()
    return
  }
  stateOf(key).messages = stored
  notify()
}

/** Ожидающее подтверждение (или `undefined`, если его нет). */
export function getPending(key = ''): PendingAction | undefined {
  if (!key) return pending
  return stateOf(key).pending
}

/** Поставить (или снять) ожидающее подтверждение. */
export function setPending(next: PendingAction | undefined, key = ''): void {
  if (!key) {
    pending = next
    notify()
    return
  }
  stateOf(key).pending = next
  notify()
}

/** Модель думает? */
export function getBusy(key = ''): boolean {
  if (!key) return busy
  return stateOf(key).busy
}

/** Пометить: модель думает (или закончила). */
export function setBusy(next: boolean, key = ''): void {
  if (!key) {
    busy = next
    notify()
    return
  }
  stateOf(key).busy = next
  notify()
}

/** Позвать подписчиков (копия списка — подписка может отписаться на ходу). */
function notify(): void {
  for (const listener of [...listeners]) listener()
}
