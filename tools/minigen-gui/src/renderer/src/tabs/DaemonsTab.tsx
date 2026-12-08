import { useCallback, useEffect, useState } from 'react'
import type { DaemonStatus } from '@shared/types'
import { api } from '../api'

/**
 * «Демоны» — запуск, останов, перезапуск. Критерий ядра №1.
 *
 * ⚠️ Надзиратель — **ровно один** на машину: его держит системная блокировка
 * `supervisor.lock`. Поэтому в шапке видно, кто именно надзирает (это окно или
 * фоновый режим) — иначе непонятно, почему кнопка «поднять» ничего не
 * изменила.
 */
export default function DaemonsTab() {
  const [status, setStatus] = useState<DaemonStatus | null>(null)
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    try {
      setStatus(await api.daemonsStatus())
    } catch (err) {
      setError(String((err as Error).message || err))
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), 5000)
    return () => window.clearInterval(timer)
  }, [load])

  const act = async (name: string, what: 'start' | 'stop' | 'restart') => {
    setBusy(`${what}:${name}`)
    setNote('')
    setError('')
    try {
      const res = await api[what === 'start' ? 'daemonsStart' : what === 'stop' ? 'daemonsStop' : 'daemonsRestart'](
        name
      )
      const payload = res as { ok?: boolean; why?: string; error?: string }
      setNote(
        payload?.why ||
          (payload?.ok === false ? payload?.error || 'не вышло' : 'сделано')
      )
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy('')
      await load()
    }
  }

  const supervisor = status?.supervisor
  const daemons = status?.daemons ?? []

  return (
    <div className="stack">
      <section className="card">
        <div className="row spread">
          <h3>Демоны</h3>
          <div className="row">
            <button className="ghost" onClick={() => void act('', 'start')} disabled={busy !== ''}>
              Поднять все
            </button>
            <button className="ghost" onClick={() => void act('', 'restart')} disabled={busy !== ''}>
              Перезапустить все
            </button>
            <button className="ghost" onClick={() => void act('', 'stop')} disabled={busy !== ''}>
              Остановить все
            </button>
          </div>
        </div>
        {error && <div className="banner bad">⚠ {error}</div>}
        {note && <div className="banner">{note}</div>}
        <p className="muted small">
          {supervisor?.is_self
            ? 'Надзиратель — это окно.'
            : supervisor?.alive
              ? 'Надзиратель — фоновый режим.'
              : 'Надзирателя нет: окно поднимет его сам (если это разрешено настройкой).'}
        </p>
      </section>

      <section className="card">
        {daemons.length === 0 ? (
          <p className="muted">Список демонов пуст — папка демонов не найдена.</p>
        ) : (
          <table className="grid">
            <thead>
              <tr>
                <th>Демон</th>
                <th>Роль</th>
                <th>Состояние</th>
                <th>Действия</th>
              </tr>
            </thead>
            <tbody>
              {daemons.map((daemon) => (
                <tr key={daemon.script}>
                  <td>
                    <strong>{daemon.name}</strong>
                    <div className="muted small">{daemon.script}</div>
                  </td>
                  <td className="muted">{daemon.role}</td>
                  <td>
                    <span className={`chip ${daemon.alive ? 'ok' : 'bad'}`}>
                      {daemon.alive ? 'жив' : daemon.exists ? 'не жив' : 'нет на диске'}
                    </span>
                    {daemon.pids?.length ? (
                      <div className="muted small">pid: {daemon.pids.join(', ')}</div>
                    ) : null}
                  </td>
                  <td className="row">
                    <button
                      className="ghost"
                      onClick={() => void act(daemon.name, 'start')}
                      disabled={busy !== ''}
                    >
                      Поднять
                    </button>
                    <button
                      className="ghost"
                      onClick={() => void act(daemon.name, 'restart')}
                      disabled={busy !== ''}
                    >
                      Перезапустить
                    </button>
                    <button
                      className="ghost"
                      onClick={() => void act(daemon.name, 'stop')}
                      disabled={busy !== ''}
                    >
                      Остановить
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  )
}
