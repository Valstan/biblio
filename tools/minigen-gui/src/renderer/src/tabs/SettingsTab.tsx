import { useCallback, useEffect, useState } from 'react'
import type { OwnerService, ProgramVersion, Settings } from '@shared/types'
import { api } from '../api'

/**
 * «Настройки» — плюс **переключатель режима обслуживания** (полная ↔ лайт).
 *
 * ⚠️ Критерий ядра №2. Переключение — одной кнопкой, тем же маркером
 * `minigen-account-owner.json`, который читают обе версии:
 *
 * - `owner=lite` + **живой** pid ⇒ ротацию главного десктопа ведёт
 *   лайт-версия, а полная версия главный десктоп не трогает вовсе;
 * - `owner=full` ⇒ ведёт полная версия.
 *
 * ⚠️ Мёртвый владелец ⇒ маркер считается пустым, и ротацию забирает та
 * версия, которая реально работает.
 */
export default function SettingsTab({
  settings,
  onSaved
}: {
  settings: Settings | null
  onSaved: (settings: Settings) => void
}) {
  const [form, setForm] = useState<Settings | null>(settings)
  const [owner, setOwner] = useState<OwnerService | null>(null)
  const [version, setVersion] = useState<ProgramVersion | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    if (settings && !form) setForm(settings)
  }, [settings, form])

  const load = useCallback(async () => {
    try {
      setOwner(await api.ownerStatus())
    } catch (err) {
      setError(String((err as Error).message || err))
    }
    try {
      setVersion(await api.programVersion())
    } catch {
      /* версия не критична */
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), 5000)
    return () => window.clearInterval(timer)
  }, [load])

  const save = async (patch: Partial<Settings>) => {
    setBusy(true)
    setError('')
    setNote('')
    try {
      const saved = await api.saveSettings(patch)
      onSaved(saved)
      setForm(saved)
      setNote('сохранено')
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }

  const switchOwner = async (target: 'lite' | 'full') => {
    const label = target === 'lite' ? 'лайт-версию' : 'полную версию'
    if (!window.confirm(`Перевести обслуживание главного десктопа на ${label}?`)) return
    setBusy(true)
    setError('')
    setNote('')
    try {
      const res = await api.ownerSwitch(target)
      if (res.ok) {
        setNote(res.why || 'переключено')
        await load()
      } else {
        setError(res.error || res.why || 'не вышло')
      }
    } catch (err) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }

  const liteOwns = owner?.owner === 'lite' && owner.alive

  return (
    <div className="stack">
      {error && <div className="banner bad">⚠ {error}</div>}
      {note && <div className="banner">{note}</div>}

      <section className="card">
        <h3>Обслуживание главного десктопа</h3>
        <div className="row">
          <span className={`chip ${liteOwns ? 'ok' : 'muted'}`}>
            {owner?.service ?? 'режим неизвестен'}
          </span>
          {owner?.alive ? (
            <span className="muted small">владелец маркера: pid {owner.pid}</span>
          ) : (
            <span className="muted small">живого владельца маркера нет</span>
          )}
        </div>
        {owner?.note ? <p className="muted small">{owner.note}</p> : null}
        <div className="row">
          <button
            className="ghost"
            onClick={() => void switchOwner('lite')}
            disabled={busy || !owner?.lite_installed}
          >
            Перевести на лайт-версию
          </button>
          <button className="ghost" onClick={() => void switchOwner('full')} disabled={busy}>
            Вернуть полной версии
          </button>
        </div>
        {!owner?.lite_installed ? (
          <p className="muted small">
            Лайт-версия на машину не поставлена — переключиться на неё нельзя
            (ставится `tools/minigen-lite/install.ps1`).
          </p>
        ) : null}
      </section>

      <section className="card">
        <h3>Программа</h3>
        <div className="row">
          <span className="chip muted">
            {version?.commit ? `${version.installed ? 'установленная копия' : 'рабочее дерево'} ${version.commit}` : 'версия неизвестна'}
          </span>
        </div>
        {version?.running_from ? (
          <p className="muted small">
            Живёт здесь: {version.running_from}
          </p>
        ) : null}
      </section>

      <section className="card">
        <h3>Настройки</h3>
        <div className="row">
          <label>
            Как часто обновлять, мс
            <input
              type="number"
              min={1000}
              step={500}
              value={form?.refreshMs ?? 5000}
              onChange={(event) =>
                setForm((prev) => (prev ? { ...prev, refreshMs: Number(event.target.value) } : prev))
              }
            />
          </label>
          <label>
            Строк журнала
            <input
              type="number"
              min={20}
              step={20}
              value={form?.journalTail ?? 200}
              onChange={(event) =>
                setForm((prev) => (prev ? { ...prev, journalTail: Number(event.target.value) } : prev))
              }
            />
          </label>
        </div>
        <div className="row">
          <label className="check">
            <input
              type="checkbox"
              checked={form?.manageDaemons ?? true}
              onChange={(event) =>
                setForm((prev) =>
                  prev ? { ...prev, manageDaemons: event.target.checked } : prev
                )
              }
            />
            Демонов поднимает программа
          </label>
        </div>
        <div className="row">
          <label>
            Модель (пусто — родная у области)
            <input
              type="text"
              value={form?.model ?? ''}
              onChange={(event) =>
                setForm((prev) => (prev ? { ...prev, model: event.target.value } : prev))
              }
            />
          </label>
          <label>
            Усилие (пусто — родное у области)
            <input
              type="text"
              value={form?.modelEffort ?? ''}
              onChange={(event) =>
                setForm((prev) => (prev ? { ...prev, modelEffort: event.target.value } : prev))
              }
            />
          </label>
        </div>
        <div className="row">
          <button
            className="primary"
            disabled={busy || !form}
            onClick={() => form && void save(form)}
          >
            Сохранить
          </button>
        </div>
      </section>
    </div>
  )
}
