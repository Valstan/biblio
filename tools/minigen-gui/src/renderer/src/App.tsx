import { useCallback, useEffect, useRef, useState } from 'react'
import type { ProgramVersion, Settings, Snapshot } from '@shared/types'
import { api } from './api'
import { headerStatus } from './tabs/header-status'
import { TABS, type TabId } from './tabs/tabs'
import StatusTab from './tabs/StatusTab'
import DaemonsTab from './tabs/DaemonsTab'
import JournalTab from './tabs/JournalTab'
import DecisionsTab from './tabs/DecisionsTab'
import SettingsTab from './tabs/SettingsTab'

/**
 * Окно «МиниГена» после рефакторинга (заказ владельца 08.12.2026).
 *
 * ⚠️ Было **16 вкладок** и 455 строк этого файла; стало **5 вкладок** и
 * ~150 строк. Всё, что не отвечало пяти критериям ядра, ушло вместе с
 * кодом, который его кормил (см. `tabs/tabs.ts` — там таблица «было →
 * стало → почему»).
 *
 * Правило окна прежнее: **окно не делает работу само** — оно спрашивает
 * Python-мост и показывает ответ. Мост, в свою очередь, зовёт боевые демоны.
 */
export default function App() {
  const [tab, setTab] = useState<TabId>('status')
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [settings, setSettings] = useState<Settings | null>(null)
  const [version, setVersion] = useState<ProgramVersion | null>(null)
  const [bridge, setBridge] = useState({ alive: false, message: 'мост не запущен' })
  const [error, setError] = useState('')
  const failures = useRef(0)
  const retryTimer = useRef<number | null>(null)
  /**
   * Снимок уже идёт — новый не начинаем.
   *
   * ⚠️ Мост обрабатывает запросы **по очереди**, а снимок состояния идёт
   * секунды (он читает журнал и спрашивает демонов). Интервал опроса — 5 с ⇒
   * без запрета очередь моста растёт без предела, и вкладки получают «мост не
   * ответил».
   */
  const inFlight = useRef(false)

  const refresh = useCallback(async (): Promise<void> => {
    if (inFlight.current) return
    inFlight.current = true
    try {
      const snap = await api.snapshot()
      setSnapshot(snap)
      if (snap.version) setVersion(snap.version)
      setError('')
      failures.current = 0
    } catch (err) {
      setError(String((err as Error).message || err))
      // ⚠️ Мост поднимается чуть позже окна: первый снимок может прийти на
      // «мост не запущен» — и владелец видел пустую шапку до следующей
      // штатной перезагрузки. Спрашиваем ещё раз — коротко и с повтором.
      failures.current += 1
      if (failures.current <= 5) {
        if (retryTimer.current !== null) window.clearTimeout(retryTimer.current)
        retryTimer.current = window.setTimeout(() => {
          void refresh()
        }, 700)
      }
    } finally {
      inFlight.current = false
    }
  }, [])

  useEffect(() => {
    void refresh()
    api.settings().then(setSettings).catch(() => undefined)
    api.programVersion().then(setVersion).catch(() => undefined)
    // Состояние моста спрашиваем сами: событие о старте моста могло прийти
    // **до** подписки окна — и шапка долго показывала «мост не запущен».
    void window.minigen
      .bridgeStatus()
      .then((status) => setBridge(status))
      .catch(() => undefined)
    return window.minigen.onEvent((event) => {
      setBridge({ alive: event.alive, message: event.message })
    })
  }, [refresh])

  const interval = settings?.refreshMs ?? 5000
  useEffect(() => {
    const timer = window.setInterval(() => {
      void refresh()
    }, Math.max(1000, interval))
    return () => window.clearInterval(timer)
  }, [interval, refresh])

  const head = headerStatus(snapshot, version, bridge)
  const owner = snapshot?.owner

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">МГ</span>
          <div>
            <h1>МиниГен</h1>
            <span className="sub">
              {head.areasLabel}
              {head.versionLabel ? ` · ${head.versionLabel}` : ''}
              {head.configBroken ? ' · конфиг не читается!' : ''}
            </span>
          </div>
        </div>
        <div className="topbar-actions">
          {owner ? (
            <span className={`chip ${owner.owner === 'lite' && owner.alive ? 'ok' : 'muted'}`}>
              обслуживание: {owner.service}
            </span>
          ) : null}
          <span className={`chip ${head.daemonTone}`}>{head.daemonLabel}</span>
          <span className={`chip ${head.supervisorTone}`}>{head.supervisorLabel}</span>
          <span className={`status ${head.bridgeTone}`}>{head.bridgeLabel}</span>
          <button className="ghost" onClick={() => void refresh()}>
            Обновить
          </button>
        </div>
      </header>

      <nav className="tabs">
        {TABS.map((item) => (
          <button
            key={item.id}
            className={tab === item.id ? 'tab active' : 'tab'}
            onClick={() => setTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </nav>

      {error && <div className="banner bad">⚠ {error}</div>}

      <main className="content">
        {tab === 'status' && <StatusTab snapshot={snapshot} />}
        {tab === 'daemons' && <DaemonsTab />}
        {tab === 'journal' && <JournalTab />}
        {tab === 'decisions' && <DecisionsTab snapshot={snapshot} />}
        {tab === 'settings' && (
          <SettingsTab settings={settings} onSaved={setSettings} />
        )}
      </main>
    </div>
  )
}
