/**
 * Поле ввода чата — **многострочное**.
 *
 * Заказ владельца (промт КАРМАНА #477): «поле ввода сделать многострочным»,
 * «Enter = перенос строки, отправка — Ctrl/Cmd+Enter (и/или явная кнопка
 * „Отправить“), поле растёт под текст, кнопка отправки видна всегда».
 *
 * ⚠️ Правило одно на все чаты программы («Управляющий», агенты программы,
 * нитки круга): обычный Enter **не отправляет** — он переносит строку. Иначе
 * владелец не может написать задание в несколько строк.
 *
 * ⚠️ Текст при ошибке **не теряется**: отправка не сбрасывает поле, пока мост
 * не принял сообщение. Пропавший текст — худший вид «ошибки» для владельца.
 */

import { useEffect, useRef, type ReactNode } from 'react'

/** Подсказка под полем — одинаковая во всех чатах. */
export const CHAT_INPUT_HINT = 'Enter — перенос строки, Ctrl+Enter (Cmd+Enter) — отправить'

/** Минимальная высота поля (строк). */
const MIN_ROWS = 3
/** Максимальная высота поля (строк) — дальше поле скроллится. */
const MAX_ROWS = 18

interface Props {
  /** Текст в поле. */
  value: string
  /** Изменился текст. */
  onChange: (value: string) => void
  /** Отправить (по кнопке или Ctrl+Enter). */
  onSend: () => void
  /** Поле заблокировано (модель думает, история грузится). */
  disabled?: boolean
  /** Подсказка в пустом поле. */
  placeholder?: string
  /** Слева от поля (кнопка «Прикрепить файл»). */
  before?: ReactNode
  /** Справа от поля (кнопки). */
  after?: ReactNode
}

/**
 * Многострочное поле ввода с растущей высотой и всегда видимой кнопкой
 * отправки.
 */
export default function ChatInput({
  value,
  onChange,
  onSend,
  disabled = false,
  placeholder = '',
  before,
  after
}: Props) {
  const ref = useRef<HTMLTextAreaElement | null>(null)

  /** Поле растёт под текст — но не бесконечно: дальше оно скроллится. */
  const grow = () => {
    const node = ref.current
    if (!node) return
    node.style.height = 'auto'
    const styles = window.getComputedStyle(node)
    const line = parseFloat(styles.lineHeight || '18') || 18
    const max = line * MAX_ROWS
    const wanted = node.scrollHeight
    node.style.height = `${Math.min(Math.max(wanted, line * MIN_ROWS), max)}px`
  }

  useEffect(() => {
    grow()
  }, [value])

  return (
    <div className="row chat-input">
      {before}
      <textarea
        ref={ref}
        className="chat-textarea"
        value={value}
        rows={MIN_ROWS}
        placeholder={placeholder}
        disabled={disabled}
        onChange={(event) => {
          onChange(event.target.value)
          grow()
        }}
        onKeyDown={(event) => {
          // ⚠️ Enter **не отправляет**: он переносит строку. Отправка — только
          // Ctrl+Enter (или Cmd+Enter на маке) либо кнопкой «Отправить».
          if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
            event.preventDefault()
            if (!disabled) onSend()
          }
        }}
      />
      {after}
      <button
        className="primary"
        onClick={() => {
          if (!disabled) onSend()
        }}
        disabled={disabled}
        title={CHAT_INPUT_HINT}
      >
        Отправить
      </button>
    </div>
  )
}
