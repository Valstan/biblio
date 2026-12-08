import { useCallback, useEffect, useState } from 'react'
import type { Area, AreaPoints, Snapshot } from '@shared/types'
import { api } from '../api'

/**
 * «Состояние» — индикация: вход, аккаунт, очки, режим обслуживания.
 *
 * ⚠️ Критерий ядра: «индикация состояния входа/аккаунта/очков». Экран
 * **читает** и ничего не меняет: решения владельца — на вкладке «Решения».
 */
export default function StatusTab({ snapshot }: { snapshot: Snapshot | null }) {
  const [points, setPoints] = useState<AreaPoints | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')

  const areas: Area[] = snapshot?.areas ?? []
  const owner = snapshot?.owner
  const daemons = snapshot?.daemons

  /**
   * Очки — это **сеть**: запрос к панели вендора занимает секунды. Поэтому по
   * кнопке, а не по таймеру; мост кэширует их на минуту.
   */
  const loadPoints = useCallback(async (force = false) => {
    setBusy(true)
    setNote('')
    try {
      const data = await api.points(undefined, force)
      setPoints(data)
      const pending = data.pending?.length ?? 0
      setNote(
        pending
          ? `очки ещё считаются для ${pending} област(и) — обновите через минуту`
          : 'очки обновлены'
      )
    } catch (err) {
      setNote(`очки не пришли: ${String((err as Error).message || err)}`)
    } finally {
      setBusy(false)
    }
  }, [])

  useEffect(() => {
    void loadPoints(false)
  }, [loadPoints])

  const pointsOf = (slug: string): string => {
    const value = points?.points?.[slug]
    if (!value) return '—'
    const today = value.points_today
    if (typeof today !== 'number') return '—'
    return String(today)
  }

  return (
    <div className="stack">
      <section className="card">
        <h3>Обслуживание главного десктопа</h3>
        <div className="row">
          <span className={`chip ${owner?.owner === 'lite' ? 'ok' : 'muted'}`}>
            {owner?.service ?? 'режим неизвестен'}
          </span>
          {owner?.owner === 'lite' && <span className="chip ok">ротацию ведёт лайт-версия</span>}
          {owner?.owner === 'full' && <span className="chip muted">ротацию ведёт полная версия</span>}
          <span className="muted">
            {owner?.lite_installed
              ? 'лайт-версия поставлена'
              : 'лайт-версия не поставлена'}
          </span>
          {owner?.lite_daemon_running && <span className="chip ok">служба лайта жива</span>}
        </div>
        <p className="muted small">
          Переключатель «полная ↔ лайт» — на вкладке «Настройки».
        </p>
      </section>

      <section className="card">
        <div className="row spread">
          <h3>Области и их вход</h3>
          <button className="ghost" onClick={() => void loadPoints(true)} disabled={busy}>
            Обновить очки
          </button>
        </div>
        {note && <p className="muted small">{note}</p>}
        {areas.length === 0 ? (
          <p className="muted">Областей нет — конфиг не прочитан?</p>
        ) : (
          <table className="grid">
            <thead>
              <tr>
                <th>Область</th>
                <th>Десктоп</th>
                <th>Вход</th>
                <th>Аккаунт</th>
                <th>Очки</th>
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
                    <span className={`chip ${area.running ? 'ok' : 'muted'}`}>
                      {area.running ? 'жив' : 'не запущен'}
                    </span>
                  </td>
                  <td>{area.account?.state ?? '—'}</td>
                  <td>
                    {area.facts?.email || area.account?.email || '—'}
                    {area.facts?.expires_in_min ? (
                      <div className="muted small">
                        токен ещё {area.facts.expires_in_min} мин
                      </div>
                    ) : null}
                  </td>
                  <td>{pointsOf(area.slug)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card">
        <h3>Демоны</h3>
        <div className="row">
          <span className={`chip ${daemons && daemons.alive_count === daemons.total ? 'ok' : 'bad'}`}>
            {daemons ? `живы ${daemons.alive_count} из ${daemons.total}` : 'неизвестно'}
          </span>
          <span className="muted small">подробности — на вкладке «Демоны»</span>
        </div>
      </section>
    </div>
  )
}
