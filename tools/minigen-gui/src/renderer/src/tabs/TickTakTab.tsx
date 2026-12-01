import { useCallback, useEffect, useState } from 'react'
import type { TickSettings, TickStatus, TickTarget } from '@shared/types'
import { api } from '../api'
import {
  actionTone,
  enabledCount,
  experienceRows,
  journalRows,
  planLabel,
  planTone,
  promptProblem,
  pulseLabel,
  sentCount,
  serviceLabel,
  serviceTone,
  settingsSummary,
  targetRows
} from './tiktak-view'

/**
 * Вкладка «ТИК-ТАК» — **круглосуточный планировщик работы агентов**.
 *
 * Решение владельца (D-274): отдельная служба в программе, которая будит
 * агентов по расписанию (у каждой цели свой интервал: 5 мин, 10 мин, час,
 * сутки) и сама следит за собой.
 *
 * Что показывает:
 * - **состояние службы**: жив планировщик или молчит, последний пульс;
 * - **решение адаптации**: «частота снижена: мало памяти» — видно, почему
 *   планировщик стал звать реже (нагрузка машины, свободные места флота);
 * - **цели**: имя, область, интервал, вкл/выкл и **промт** — с правкой
 *   прямо в окне;
 * - **журнал последних тиков**: кого разбудили, кого — нет и почему;
 * - **накопленный опыт**: что сработало, а что нет.
 *
 * ⚠️ Главный переключатель «служба включена/выключена» — **решение
 * владельца**, поэтому он живёт здесь, а не в инструментах нейросети:
 * включать круглосуточный будильник — его дело (D-274).
 */

export default function TickTakTab() {
  const [settings, setSettings] = useState<TickSettings | null>(null)
  const [status, setStatus] = useState<TickStatus | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  /** правки промтов: имя цели → новый текст */
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  /** заметка об опыте */
  const [experienceText, setExperienceText] = useState('')

  const load = useCallback(async () => {
    try {
      const [cfg, st] = await Promise.all([api.tickGet(), api.tickStatus()])
      setSettings(cfg)
      setStatus(st)
      setNote('')
      setDrafts({})
    } catch (err) {
      setNote(`планировщик не спросили: ${String((err as Error)?.message || err)}`)
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), 15000)
    return () => window.clearInterval(timer)
  }, [load])

  /** Включить или выключить саму службу — решение владельца. */
  const toggleService = async () => {
    if (!settings) return
    setBusy(true)
    try {
      const next = await api.tickEnable(!settings.enabled)
      setSettings(next)
      setNote('')
    } catch (err) {
      setNote(`переключатель не сработал: ${String((err as Error)?.message || err)}`)
    } finally {
      setBusy(false)
    }
  }

  /** Сохранить промт цели (и её интервал — если поменяли). */
  const saveTarget = async (target: TickTarget) => {
    const draft = drafts[target.name] ?? target.message
    const problem = promptProblem(draft)
    if (problem) {
      setNote(problem)
      return
    }
    setBusy(true)
    try {
      const next = await api.tickSet({ target: target.name, message: draft })
      setSettings(next)
      setNote(`промт цели «${target.name}» сохранён`)
    } catch (err) {
      setNote(`промт не сохранён: ${String((err as Error)?.message || err)}`)
    } finally {
      setBusy(false)
    }
  }

  /** Включить или выключить цель. */
  const toggleTarget = async (target: TickTarget) => {
    setBusy(true)
    try {
      const next = await api.tickSet({ target: target.name, targetEnabled: !target.enabled })
      setSettings(next)
      setNote('')
    } catch (err) {
      setNote(`цель не переключена: ${String((err as Error)?.message || err)}`)
    } finally {
      setBusy(false)
    }
  }

  /** Проход планировщика сейчас — кнопкой владельца. */
  const runNow = async () => {
    setBusy(true)
    try {
      const res = await api.tickRun()
      if (res.ok === false) {
        setNote(res.error || 'проход не удался')
      } else {
        setNote(
          `проход: разбужено ${(res.sent ?? []).length}, пропущено ${(res.skipped ?? []).length}` +
            (res.why ? ` · ${res.why}` : '')
        )
      }
      await load()
    } catch (err) {
      setNote(`проход не удался: ${String((err as Error)?.message || err)}`)
    } finally {
      setBusy(false)
    }
  }

  /** Записать заметку об опыте — чтобы опыт не потерялся. */
  const saveExperience = async () => {
    const text = experienceText.trim()
    if (!text) return
    setBusy(true)
    try {
      const res = await api.tickExperienceAdd(text)
      if (res.ok === false) {
        setNote(res.error || 'заметку не записали')
        return
      }
      setExperienceText('')
      setNote('заметка об опыте записана')
      await load()
    } catch (err) {
      setNote(`заметку не записали: ${String((err as Error)?.message || err)}`)
    } finally {
      setBusy(false)
    }
  }

  const targets = targetRows(settings)
  const journal = journalRows(status)
  const experience = experienceRows(status)

  return (
    <section>
      <div className="row head">
        <h2>ТИК-ТАК</h2>
        <div className="row">
          <span className={`chip ${serviceTone(status?.service)}`}>
            {serviceLabel(status?.service)}
          </span>
          <button className="ghost" onClick={() => void load()} disabled={busy}>
            Обновить
          </button>
        </div>
      </div>

      {note && <div className="banner">{note}</div>}

      {/* Служба: состояние, пульс, адаптация. */}
      <div className="card">
        <h3>Служба</h3>
        <div className="cards">
          <div className="card">
            <div className="num">{enabledCount(settings)}</div>
            <div className="muted">целей включено</div>
          </div>
          <div className="card">
            <span className={`chip ${planTone(status?.plan)}`}>{planLabel(status?.plan)}</span>
          </div>
          <div className="card">
            <span className="muted small">{pulseLabel(status?.service)}</span>
          </div>
        </div>
        <div className="row">
          <button className="ghost" onClick={() => void toggleService()} disabled={busy || !settings}>
            {settings?.enabled ? 'Выключить службу' : 'Включить службу'}
          </button>
          <button className="ghost" onClick={() => void runNow()} disabled={busy}>
            Проход сейчас
          </button>
        </div>
        <p className="muted small">
          {settingsSummary(settings)}
          {settings ? ` · проход каждые ${settings.intervalSec} с` : ''}
        </p>
        {settings && (
          <p className="muted small">
            Пороги адаптации: CPU ≥ {settings.thresholds.cpuHigh}% · свободная память &lt;{' '}
            {settings.thresholds.ramLowMb} МБ · свободных мест ≤ {settings.thresholds.minFreePlaces}.
            Когда машина занята — планировщик зовёт реже и меньше целей за раз, и это видно
            в журнале.
          </p>
        )}
      </div>

      {/* Цели: главное здесь — промт (его и правит управляющий). */}
      <div className="card">
        <h3>Цели</h3>
        {targets.length === 0 ? (
          <p className="muted small">
            Целей пока нет. Их заводит владелец (или управляющий — через инструмент
            «tick.set»).
          </p>
        ) : (
          <table className="grid compact">
            <thead>
              <tr>
                <th>Цель</th>
                <th>Область</th>
                <th>Интервал</th>
                <th>Состояние</th>
                <th>Промт</th>
                <th>Действия</th>
              </tr>
            </thead>
            <tbody>
              {targets.map((row) => {
                const source = (settings?.targets ?? []).find(
                  (item) => item.name === row.name
                ) as TickTarget | undefined
                const draft = drafts[row.name] ?? row.message
                return (
                  <tr key={row.name}>
                    <td>
                      <span className="title">{row.name}</span>
                    </td>
                    <td className="muted">{row.area}</td>
                    <td className="muted">{row.interval}</td>
                    <td>
                      <span className={`chip ${row.tone}`}>
                        {row.enabled ? 'включена' : 'выключена'}
                      </span>
                    </td>
                    <td>
                      <textarea
                        className="tick-prompt"
                        value={draft}
                        onChange={(event) =>
                          setDrafts((list) => ({ ...list, [row.name]: event.target.value }))
                        }
                      />
                    </td>
                    <td className="act-cell">
                      <button
                        className="ghost"
                        onClick={() => void saveTarget(source ?? ({ name: row.name } as TickTarget))}
                        disabled={busy}
                      >
                        Сохранить
                      </button>
                      <button
                        className="ghost"
                        onClick={() => void toggleTarget(source ?? ({ name: row.name } as TickTarget))}
                        disabled={busy}
                      >
                        {row.enabled ? 'Выключить' : 'Включить'}
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </div>

      {/* Журнал последних тиков. */}
      <div className="card">
        <h3>Журнал тиков</h3>
        {journal.length === 0 ? (
          <p className="muted small">Тиков ещё не было — журнал пуст.</p>
        ) : (
          <table className="grid compact">
            <thead>
              <tr>
                <th>Когда</th>
                <th>Цель</th>
                <th>Что произошло</th>
                <th>Почему</th>
              </tr>
            </thead>
            <tbody>
              {journal.map((row) => (
                <tr key={row.key}>
                  <td className="muted small">{row.at}</td>
                  <td>
                    <span className="title">{row.target}</span>
                  </td>
                  <td>
                    <span className={`chip ${row.tone}`}>{row.action}</span>
                  </td>
                  <td className="muted small">
                    {row.why || '—'}
                    {row.planWhy && <div className="muted small">{row.planWhy}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="muted small">
          Разбужено за последние проходы: {sentCount(status)}. Журнал лежит в базе программы
          отдельным видом данных — в общем контейнере, а не в своей таблице.
        </p>
      </div>

      {/* Накопленный опыт: что сработало, а что нет. */}
      <div className="card">
        <h3>Опыт планировщика</h3>
        {experience.length === 0 ? (
          <p className="muted small">
            Опыта пока нет. Его накапливает управляющий агент (инструмент «tick.experience»).
          </p>
        ) : (
          <table className="grid compact">
            <thead>
              <tr>
                <th>Когда</th>
                <th>Цель</th>
                <th>Итог</th>
                <th>Заметка</th>
              </tr>
            </thead>
            <tbody>
              {experience.map((row) => (
                <tr key={row.key}>
                  <td className="muted small">{row.at}</td>
                  <td className="muted">{row.target || '—'}</td>
                  <td>
                    <span className={`chip ${row.tone}`}>{row.outcome || '—'}</span>
                  </td>
                  <td className="muted small">{row.text}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <div className="row">
          <input
            value={experienceText}
            placeholder="что сработало или что нет"
            onChange={(event) => setExperienceText(event.target.value)}
          />
          <button className="ghost" onClick={() => void saveExperience()} disabled={busy}>
            Записать
          </button>
        </div>
      </div>
    </section>
  )
}
