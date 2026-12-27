/**
 * TranscribePro - Preload security bridge
 *
 * Exposes safe APIs to renderer via contextBridge,
 * Never enables nodeIntegration or exposes raw ipcRenderer.send.
 */

import { contextBridge, ipcRenderer } from 'electron'
import type { AppUpdateStatus, Direction, FloatingSubtitle, FloatingSubtitles, RecordingCapsuleState } from '../../src/types'

let cachedDaemonToken = ''

function resolveDaemonToken(): string {
  if (!cachedDaemonToken) {
    const receivedToken = ipcRenderer.sendSync('get-daemon-token')
    cachedDaemonToken = typeof receivedToken === 'string' ? receivedToken : ''
  }
  return cachedDaemonToken
}

/**
 * Safe API definition:
 * - 
 * - ipcRenderer call invoke/on ,
 * send/sendSync 
 */
const api = {
  getDaemonToken: (): string => resolveDaemonToken(),
 // === ===
  minimize: () => ipcRenderer.send('window-minimize'),
  maximize: () => ipcRenderer.send('window-maximize'),
  close: () => ipcRenderer.send('window-close'),

 // === ===
 /** () */
  setTranslationStatus: (isReceiving: boolean, isSending: boolean) => {
    ipcRenderer.send('translation-status', isReceiving, isSending)
  },

 // === ===
 /** */
  sendSubtitleUpdate: (direction: Direction, data: FloatingSubtitle | null) => {
    ipcRenderer.send('subtitle-update', direction, data)
  },
  requestFloatingSubtitles: () => {
    ipcRenderer.send('subtitle-window-ready')
  },
 /** Toggle floating subtitles */
  toggleSubtitleWindow: () => {
    ipcRenderer.send('toggle-subtitle-window')
  },
  closeSubtitleWindow: () => {
    ipcRenderer.send('close-subtitle-window')
  },
  togglePhraseWindow: () => {
    ipcRenderer.send('toggle-phrase-window')
  },
  closePhraseWindow: () => {
    ipcRenderer.send('close-phrase-window')
  },
  setPhraseWindowAlwaysOnTop: (flag: boolean) => {
    ipcRenderer.send('phrase-window-always-on-top', flag)
  },
  /** SettingsFloating window font size */
  setSubtitleFontSize: (size: number) => {
    ipcRenderer.send('subtitle-font-size', size)
  },
  /** Control floating window ignore mouse events */
  setSubtitleIgnoreMouse: (ignore: boolean) => {
    ipcRenderer.send('subtitle-ignore-mouse', ignore)
  },
  /** Push a slimmed-down settings subset to the floating window so it can
   *  reflect mode/font/color changes made in the main renderer without the
   *  floating window having to poll. */
  sendSubtitleSettings: (data: Record<string, unknown>) => {
    ipcRenderer.send('subtitle-settings', data)
  },
  /** Floating window sends a settings change back to the main renderer.
   *  Main applies it via updateSettings and then re-broadcasts so both
   *  windows stay in sync. */
  requestSubtitleSettingsChange: (data: Record<string, unknown>) => {
    ipcRenderer.send('subtitle-settings-request', data)
  },

 // === Daemon ===
 /** Python Daemon */
  getDaemonStatus: (): Promise<{ running: boolean; port: number }> => {
    return ipcRenderer.invoke('daemon-status')
  },
 /** Python Daemon */
  restartDaemon: (): Promise<{ ok: boolean }> => {
    return ipcRenderer.invoke('daemon-restart')
  },

  /** Open https/http URL in the system browser (updates, docs, …) */
  openExternal: (url: string): Promise<{ ok: boolean }> => {
    return ipcRenderer.invoke('open-external', url)
  },

  /** Reveal a local folder/file in the OS file manager */
  openPath: (targetPath: string): Promise<{ ok: boolean }> => {
    return ipcRenderer.invoke('open-path', targetPath)
  },

 // === ===
  getHotkeyBindings: (): Promise<{ accelerator: string; action: string; description: string }[]> => {
    return ipcRenderer.invoke('hotkey-get-bindings')
  },
  updateHotkeyBindings: (bindings: { accelerator: string; action: string; description: string }[]): Promise<{ ok: boolean }> => {
    return ipcRenderer.invoke('hotkey-update-bindings', bindings)
  },
  /** Re-register hotkeys from settings.json after save (no restart). */
  reloadHotkeysFromSettings: (): Promise<{ ok: boolean }> => {
    return ipcRenderer.invoke('hotkey-reload-from-settings')
  },

 // === () ===
 /** */
  onTrayAction: (callback: (action: string) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, action: string) => callback(action)
    ipcRenderer.on('tray-action', handler)
 // Cancel
    return () => ipcRenderer.removeListener('tray-action', handler)
  },
 /** */
  onHotkeyAction: (callback: (action: string) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, action: string) => callback(action)
    ipcRenderer.on('hotkey-action', handler)
    return () => ipcRenderer.removeListener('hotkey-action', handler)
  },
  /** Fired when Python daemon exhausts automatic restarts */
  onDaemonFailed: (callback: (info: { attempts: number; maxAttempts: number; message: string }) => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      info: { attempts: number; maxAttempts: number; message: string },
    ) => callback(info)
    ipcRenderer.on('daemon-failed', handler)
    return () => ipcRenderer.removeListener('daemon-failed', handler)
  },
  /** electron-updater status (packaged builds) */
  checkForAppUpdate: (): Promise<{ ok: boolean; message?: string }> => {
    return ipcRenderer.invoke('app-update-check')
  },
  installAppUpdate: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('app-update-install'),
  getCompletedAppUpdate: (): Promise<string | null> => ipcRenderer.invoke('app-update-completed'),
  markCompletedAppUpdateShown: (version: string): Promise<void> => ipcRenderer.invoke('app-update-completed-shown', version),
  getAppUpdateStatus: (): Promise<AppUpdateStatus> => {
    return ipcRenderer.invoke('app-update-status')
  },
  onAppUpdateStatus: (callback: (payload: AppUpdateStatus) => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      payload: AppUpdateStatus,
    ) => callback(payload)
    ipcRenderer.on('app-update-status', handler)
    return () => ipcRenderer.removeListener('app-update-status', handler)
  },
 /** () */
  onSubtitleUpdate: (callback: (data: FloatingSubtitles) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, data: FloatingSubtitles) => callback(data)
    ipcRenderer.on('subtitle-update', handler)
    return () => ipcRenderer.removeListener('subtitle-update', handler)
  },
 /** Floating window font size */
  onSubtitleFontSize: (callback: (size: number) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, size: number) => callback(size)
    ipcRenderer.on('subtitle-font-size', handler)
    return () => ipcRenderer.removeListener('subtitle-font-size', handler)
  },
  /** Receive a settings update pushed by the main renderer. Used by the
   *  floating window to keep its mode/font/color in sync without polling. */
  onSubtitleSettings: (callback: (data: Record<string, unknown>) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, data: Record<string, unknown>) => callback(data)
    ipcRenderer.on('subtitle-settings', handler)
    return () => ipcRenderer.removeListener('subtitle-settings', handler)
  },
  /** Main renderer subscribes to settings changes that originate from the
   *  floating window (reverse direction). */
  onSubtitleSettingsRequest: (callback: (data: Record<string, unknown>) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, data: Record<string, unknown>) => callback(data)
    ipcRenderer.on('subtitle-settings-request', handler)
    return () => ipcRenderer.removeListener('subtitle-settings-request', handler)
  },
  updateRecordingCapsule: (state: RecordingCapsuleState) => {
    ipcRenderer.send('recording-capsule-update', state)
  },
  requestRecordingCapsuleState: () => {
    ipcRenderer.send('recording-capsule-ready')
  },
  onRecordingCapsuleState: (callback: (state: RecordingCapsuleState) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, state: RecordingCapsuleState) => callback(state)
    ipcRenderer.on('recording-capsule-state', handler)
    return () => ipcRenderer.removeListener('recording-capsule-state', handler)
  },
  stopRecordingFromCapsule: () => {
    ipcRenderer.send('recording-capsule-stop')
  },
  focusMainWindowFromCapsule: () => {
    ipcRenderer.send('recording-capsule-focus-main')
  },
  onRecordingCapsuleAction: (callback: (action: 'stop_all') => void) => {
    const handler = (_event: Electron.IpcRendererEvent, action: 'stop_all') => callback(action)
    ipcRenderer.on('recording-capsule-action', handler)
    return () => ipcRenderer.removeListener('recording-capsule-action', handler)
  },
  bringToFrontForSafetyAlert: () => {
    ipcRenderer.send('safety-alert-attention')
  },
  onSystemPowerStop: (callback: (reason: 'lock' | 'suspend') => void) => {
    const handler = (_event: Electron.IpcRendererEvent, reason: 'lock' | 'suspend') => callback(reason)
    ipcRenderer.on('system-power-stop', handler)
    return () => ipcRenderer.removeListener('system-power-stop', handler)
  },
}

// window.electronAPI
contextBridge.exposeInMainWorld('electronAPI', api)

// TypeScript 
export type ElectronAPI = typeof api
