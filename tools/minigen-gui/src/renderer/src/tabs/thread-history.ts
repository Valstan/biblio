/**
 * История переписки нитки — с кэшем в окне.
 *
 * ⚠️ Промт КАРМАНА #477: «открытие нитки показывает историю, переоткрытие —
 * ту же историю, а не пустой чат».
 *
 * Откуда берётся история:
 * - **нитка внутри программы** — из хранилища чатов (`chat.history`, файл на
 *   диске машины);
 * - **нитка вне программы** — из базы области (`sessions.read`, сообщения
 *   сессии).
 *
 * Кэш нужен для одного: переоткрытие нитки не должно ни терять ленту, ни
 * заново дёргать мост на каждый клик. Явное «Обновить» кэш сбрасывает.
 */

import type { HistoryTarget } from './threads-view'

/** Реплика переписки нитки (в том виде, в каком её отдал мост). */
export interface ThreadMessage {
  role: string
  text: string
  /** Время реплики (мс) — если мост его отдал. */
  at?: number
}

/** Загрузчик истории (мост — в окне, подделка — в тесте). */
export type HistoryLoader = (target: HistoryTarget) => Promise<ThreadMessage[]>

/** Кэш окна: ключ истории → реплики. */
const cache = new Map<string, ThreadMessage[]>()

/** Ключ истории в кэше. */
export function historyCacheKey(target: HistoryTarget): string {
  if (target.kind === 'chat') return `chat:${target.chatKey}`
  if (target.kind === 'session') return `session:${target.sessionId}`
  // ⚠️ У живой сессии десктопа ключ — **область + сессия**: одна и та же
  // сессия в разных областях — разные переписки.
  if (target.kind === 'desktop') return `desktop:${target.desktopKey}:${target.sessionId}`
  return ''
}

/**
 * Взять историю нитки.
 *
 * ⚠️ Повторное открытие той же нитки отдаёт **ту же** ленту: кэш отдаётся
 * без обращения к мосту.
 */
export async function loadThreadHistory(
  target: HistoryTarget,
  loader: HistoryLoader
): Promise<ThreadMessage[]> {
  const key = historyCacheKey(target)
  if (!key) return []
  const cached = cache.get(key)
  if (cached) return cached
  const messages = await loader(target)
  cache.set(key, messages)
  return messages
}

/** Забыть историю (кнопка «Обновить»: перечитать у моста). */
export function forgetThreadHistory(target: HistoryTarget): void {
  const key = historyCacheKey(target)
  if (key) cache.delete(key)
}

/** Есть ли уже загруженная история (без обращения к мосту). */
export function cachedThreadHistory(target: HistoryTarget): ThreadMessage[] | undefined {
  const key = historyCacheKey(target)
  return key ? cache.get(key) : undefined
}

/** Привести реплику моста к виду окна (пустые — выбрасываем). */
export function threadMessages(raw: unknown): ThreadMessage[] {
  const list = Array.isArray(raw) ? raw : []
  const out: ThreadMessage[] = []
  for (const item of list) {
    if (!item || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    const text = String(record.text ?? '').trim()
    if (!text) continue
    const message: ThreadMessage = {
      role: String(record.role ?? 'assistant'),
      text
    }
    const at = Number(record.at ?? 0)
    if (Number.isFinite(at) && at > 0) message.at = at
    out.push(message)
  }
  return out
}
