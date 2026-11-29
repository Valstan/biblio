import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { fitActions, type AgentAction, type ActionMode } from './agent-actions'

interface Props {
  /** Кнопки ряда — порядок постоянный (см. `agent-actions.ts`). */
  actions: AgentAction[]
  /** Что делать по нажатию (по ключу действия). */
  onAction: (key: string) => void
  /** Ряд временно недоступен (идёт действие). */
  disabled?: boolean
}

/**
 * Ряд кнопок управления агентом — **в одну строку** (заказ владельца 29.11).
 *
 * ⚠️ **Почему так сложно.** Раньше кнопки были обычными словами («Старт»,
 * «Стоп», «Перезапуск», «Новый вход», «Папка», «Удалить», «Восстановить»),
 * и ряд переносился на две-три строки — строка агента распухала, а таблица
 * выглядела неопрятно. Теперь:
 *
 * - ряд **никогда не переносится** — одна строка на агента;
 * - если места хватает — кнопки **с надписями** (обычное состояние);
 * - если не хватает — кнопки **со значками**, а подпись появляется **над**
 *   кнопкой при наведении (собственная подсказка, не системная: та лезет
 *   вниз и теряется среди соседей);
 * - не влезают даже значки — ряд прокручивается по горизонтали, но остаётся
 *   одной строкой.
 *
 * Место измеряет сам браузер: надписи включаются, измеряется нужная ширина,
 * потом — ширина со значками, и решение принимается по обеим ширинам (см.
 * `fitActions` — правило проверяется приёмкой).
 */
export default function ActionRow({ actions, onAction, disabled }: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const [tip, setTip] = useState<{ left: number; bottom: number; action: AgentAction } | null>(null)

  /** Измерить место и выбрать режим: надписи или значки. */
  const fit = useCallback(() => {
    const el = ref.current
    if (!el) return
    const buttons = Array.from(el.querySelectorAll<HTMLElement>('.act'))
    if (buttons.length === 0) return
    const style = window.getComputedStyle(el)
    const gap = parseFloat(style.columnGap || style.gap || '0') || 0
    const width = (mode: ActionMode): number => {
      // Режим переключаем прямо на узле — без перерисовки окна: так ряд не
      // мигает, а измерение идёт по тому виду, который мы и хотим увидеть.
      el.dataset.mode = mode
      const sum = buttons.reduce((total, button) => total + button.offsetWidth, 0)
      return sum + gap * Math.max(0, buttons.length - 1)
    }
    const available = el.clientWidth
    const result = fitActions({
      available,
      labels: width('labels'),
      icons: width('icons')
    })
    el.dataset.mode = result.mode
    el.dataset.overflow = result.overflow ? '1' : '0'
  }, [])

  // Ключ набора кнопок — чтобы перемерить, когда набор изменился.
  const signature = useMemo(() => actions.map((action) => action.key).join(','), [actions])

  useLayoutEffect(() => {
    fit()
  }, [fit, signature])

  useEffect(() => {
    const el = ref.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => fit())
    observer.observe(el)
    return () => observer.disconnect()
  }, [fit])

  /**
   * Подсказка **над** кнопкой — отдельным слоем в `body`.
   *
   * ⚠️ Почему не `title` у кнопки: системная подсказка браузера появляется
   * **внизу** и теряется между соседними строками, а владелец просил надпись
   * **над** кнопкой. Свой слой рисуем поверх таблицы (у таблицы
   * `overflow: hidden` — свой слой обрезался бы по краю).
   */
  const showTip = (event: React.SyntheticEvent<HTMLButtonElement>, action: AgentAction) => {
    const rect = event.currentTarget.getBoundingClientRect()
    const mode = ref.current?.dataset.mode === 'icons' ? 'icons' : 'labels'
    const above = rect.top > 80
    setTip({
      left: Math.min(Math.max(rect.left + rect.width / 2, 90), window.innerWidth - 90),
      bottom: above ? window.innerHeight - rect.top : window.innerHeight - rect.bottom,
      action: mode === 'icons' ? action : { ...action, label: '' }
    })
  }

  return (
    <>
      <div className="act-row" ref={ref} data-mode="labels" data-overflow="0">
        {actions.map((action) => (
          <button
            key={action.key}
            type="button"
            className={`act${action.danger ? ' danger-ghost' : ''}`}
            data-act={action.key}
            disabled={disabled}
            aria-label={action.label}
            onMouseEnter={(event) => showTip(event, action)}
            onMouseLeave={() => setTip(null)}
            onFocus={(event) => showTip(event, action)}
            onBlur={() => setTip(null)}
            onClick={() => onAction(action.key)}
          >
            <span className="act-glyph" aria-hidden="true">
              {action.glyph}
            </span>
            <span className="act-label">{action.label}</span>
          </button>
        ))}
      </div>
      {tip &&
        createPortal(
          <div
            className="act-tip"
            role="tooltip"
            style={{ left: tip.left, bottom: tip.bottom, transform: 'translate(-50%, -100%)' }}
          >
            {tip.action.label && <span className="act-tip-name">{tip.action.label}</span>}
            {tip.action.hint && <span className="act-tip-hint">{tip.action.hint}</span>}
          </div>,
          document.body
        )}
    </>
  )
}
