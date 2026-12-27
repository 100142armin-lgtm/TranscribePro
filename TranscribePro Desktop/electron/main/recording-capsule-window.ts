/**
 * TranscribePro - Floating Recording Status Capsule
 *
 * Compact always-on-top desktop pill shown only while receive/send audio capture
 * is active, giving team members an unmistakable Cloud (red) vs Private (green)
 * visual cue and a one-click Stop button even when the main window is minimized.
 */

import { BrowserWindow, screen, app, type WebContents } from 'electron'
import path from 'path'
import fs from 'fs'
import { logger } from './logger'
import { protectWindowNavigation } from './security'
import type { RecordingCapsuleState } from '../../src/types'

interface CapsuleWindowState {
  x?: number
  y?: number
}

const CAPSULE_WIDTH = 248
const CAPSULE_HEIGHT = 44

function stateFile(): string {
  return path.join(app.getPath('userData'), 'recording-capsule-state.json')
}

function loadState(): CapsuleWindowState {
  try {
    const file = stateFile()
    if (fs.statSync(file).size > 4096) return {}
    const raw = fs.readFileSync(file, 'utf-8')
    const parsed = JSON.parse(raw)
    if (parsed && typeof parsed === 'object') return parsed as CapsuleWindowState
  } catch {
    /* first run or unreadable state file */
  }
  return {}
}

function saveState(state: CapsuleWindowState): void {
  try {
    fs.writeFileSync(stateFile(), JSON.stringify(state, null, 2), 'utf-8')
  } catch (err) {
    logger.warn(`Failed to save recording capsule state: ${err}`)
  }
}

function pickInitialGeometry(): Electron.Rectangle {
  const saved = loadState()
  const { x, y } = saved
  const display = typeof x === 'number' && typeof y === 'number'
    ? screen.getAllDisplays().find(({ bounds }) =>
      x >= bounds.x && x < bounds.x + bounds.width && y >= bounds.y && y < bounds.y + bounds.height)
    : undefined
  const area = (display ?? screen.getPrimaryDisplay()).workArea
  const left = display && x != null ? x : area.x + area.width - CAPSULE_WIDTH - 24
  const top = display && y != null ? y : area.y + 18
  return {
    x: Math.round(Math.max(area.x, Math.min(area.x + area.width - CAPSULE_WIDTH, left))),
    y: Math.round(Math.max(area.y, Math.min(area.y + area.height - CAPSULE_HEIGHT, top))),
    width: CAPSULE_WIDTH,
    height: CAPSULE_HEIGHT,
  }
}

export class RecordingCapsuleWindowManager {
  private win: BrowserWindow | null = null
  private _saveTimer: NodeJS.Timeout | null = null
  private _state: RecordingCapsuleState = {
    active: false,
    offlineMode: false,
    receiving: false,
    sending: false,
    enabled: true,
  }

  private persistPosition(): void {
    if (!this.win || this.win.isDestroyed()) return
    const bounds = this.win.getBounds()
    saveState({ x: bounds.x, y: bounds.y })
    this._saveTimer = null
  }

  private scheduleSave(): void {
    if (this._saveTimer) clearTimeout(this._saveTimer)
    this._saveTimer = setTimeout(() => this.persistPosition(), 400)
  }

  private ensureWindow(): BrowserWindow {
    if (this.win && !this.win.isDestroyed()) return this.win
    const geometry = pickInitialGeometry()
    const win = new BrowserWindow({
      ...geometry,
      show: false,
      transparent: true,
      frame: false,
      alwaysOnTop: true,
      skipTaskbar: true,
      resizable: false,
      minimizable: false,
      maximizable: false,
      fullscreenable: false,
      hasShadow: false,
      webPreferences: {
        preload: path.join(__dirname, '../preload/index.js'),
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
      },
    })
    this.win = win
    win.setBounds(geometry)
    win.setAlwaysOnTop(true, 'screen-saver')
    win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })
    // Hide the floating Stop capsule during screen sharing / meeting recordings.
    win.setContentProtection(true)
    protectWindowNavigation(win)

    const devServerUrl = !app.isPackaged && process.env.VITE_DEV_SERVER_URL?.replace(/\/$/, '')
    const loadPromise = devServerUrl
      ? win.loadURL(`${devServerUrl}/#/recording-capsule`)
      : win.loadFile(path.join(__dirname, '../../../dist/index.html'), {
          hash: '/recording-capsule',
        })
    loadPromise.catch((err) => {
      logger.error(`Recording capsule window failed to load: ${err}`)
    })

    win.webContents.on('did-fail-load', (_event, errorCode, errorDescription, validatedURL) => {
      logger.error(`Recording capsule failed to load (${errorCode} ${errorDescription}): ${validatedURL}`)
    })
    win.once('ready-to-show', () => {
      if (this._state.active && this._state.enabled && !win.isDestroyed()) {
        win.showInactive()
        win.setAlwaysOnTop(true, 'screen-saver')
        this.pushState()
      }
    })
    win.on('move', () => this.scheduleSave())
    win.on('close', () => {
      if (this._saveTimer) clearTimeout(this._saveTimer)
      this.persistPosition()
    })
    win.on('closed', () => {
      this.win = null
    })
    return win
  }

  update(nextState: RecordingCapsuleState): void {
    this._state = {
      active: Boolean(nextState.active),
      offlineMode: Boolean(nextState.offlineMode),
      receiving: Boolean(nextState.receiving),
      sending: Boolean(nextState.sending),
      enabled: nextState.enabled !== false,
    }
    const shouldShow = this._state.active && this._state.enabled
    if (!shouldShow) {
      if (this.win && !this.win.isDestroyed() && this.win.isVisible()) {
        this.win.hide()
      }
      return
    }
    const existed = this.win !== null && !this.win.isDestroyed()
    const win = this.ensureWindow()
    if (existed) {
      if (!win.isVisible()) {
        win.showInactive()
      }
      win.setAlwaysOnTop(true, 'screen-saver')
      this.pushState()
    }
  }

  pushState(): void {
    if (this.win && !this.win.isDestroyed()) {
      this.win.webContents.send('recording-capsule-state', this._state)
    }
  }

  owns(sender: WebContents): boolean {
    return this.win !== null && !this.win.isDestroyed() && this.win.webContents === sender
  }

  destroy(): void {
    if (this._saveTimer) {
      clearTimeout(this._saveTimer)
      this._saveTimer = null
    }
    if (this.win && !this.win.isDestroyed()) {
      this.win.close()
    }
    this.win = null
  }
}

export const recordingCapsuleWindowManager = new RecordingCapsuleWindowManager()
