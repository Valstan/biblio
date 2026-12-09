import { contextBridge, ipcRenderer } from 'electron'
import type { BridgeEvent } from '../shared/types'

/**
 * Мост окна и главного процесса. Окно не имеет прямого доступа к Node —
 * только эти функции.
 *
 * ⚠️ После рефакторинга (заказ владельца 08.12.2026) здесь **пять** функций
 * (было девять). Убраны те, что кормили вырезанные экраны: выбор файлов для
 * чата (чат убран), путь перетащенного файла (то же), буфер обмена и
 * сохранение текста (инструкция по установке и выгрузка базы убраны),
 * флаги дымовой проверки CSV (экспорт статистики убран).
 */
const api = {
  /** Вызвать команду программы (тот же реестр, что у ядра). */
  call(cmd: string, args: Record<string, unknown> = {}): Promise<unknown> {
    return ipcRenderer.invoke('minigen:call', cmd, args)
  },
  /** Открыть папку в проводнике. */
  openExternal(path: string): Promise<boolean> {
    return ipcRenderer.invoke('minigen:open-external', path)
  },
  /** Перезапустить окно (после обновления программы). */
  relaunch(): Promise<boolean> {
    return ipcRenderer.invoke('minigen:relaunch')
  },
  /** Из какой сборки запущено окно (коммит, вшитый при сборке). */
  buildInfo(): Promise<{ commit: string }> {
    return ipcRenderer.invoke('minigen:build-info')
  },
  /** Состояние моста прямо сейчас (событие могло прийти до подписки окна). */
  bridgeStatus(): Promise<{ alive: boolean; message: string }> {
    return ipcRenderer.invoke('minigen:bridge-status')
  },
  /** События моста: он упал / поднялся. */
  onEvent(handler: (event: BridgeEvent) => void): () => void {
    const listener = (_event: unknown, payload: BridgeEvent) => handler(payload)
    ipcRenderer.on('minigen:event', listener)
    return () => ipcRenderer.removeListener('minigen:event', listener)
  }
}

contextBridge.exposeInMainWorld('minigen', api)

export type MinigenApi = typeof api
