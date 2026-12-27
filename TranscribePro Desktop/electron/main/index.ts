/**
 * TranscribePro - Electron main process entry
 *
 * Lifecycle:
 *   1. app.ready → Start Python Daemon
 *   2. Python Daemon ready → Create main window
 * 3. Close → Stop Python Daemon → 
 */

import {
  app,
  BrowserWindow,
  Menu,
  ipcMain,
  shell,
  dialog,
  powerMonitor,
  systemPreferences,
} from 'electron'
import path from 'path'
import fs from 'fs'
import { logger } from './logger'
import { DAEMON_TOKEN, pythonDaemon } from './daemon';
import { DAEMON_PORT } from '../../src/shared/constants'
import { APP_DISPLAY_NAME } from '../../src/shared/product'
import { trayManager } from './tray'
import { hotkeyManager } from './hotkeys'
import { subtitleWindowManager } from './subtitle-window'
import { phraseWindowManager } from './phrase-window'
import { recordingCapsuleWindowManager } from './recording-capsule-window'
import { setupAutoUpdater } from './updater'
import { getCompletedUpdate, recordLaunchedVersion } from './update-completion'
import {
  applyStartupGpuFallback,
  attachAppDisplayRecovery,
  attachMainWindowRecovery,
} from './window-recovery'
import {
  isPathInsideDirectory,
  isSafeExternalUrl,
  isSafeLocalDirectoryPath,
  isTrustedWindowSender,
  protectWindowNavigation,
} from './security'

const dataDirOverride = (process.env.TRANSCRIBEPRO_DATA_DIR || '').trim()
// Pin the existing profile before setting Electron's public application name.
const defaultDataDir = app.isPackaged
  ? path.join(app.getPath('appData'), 'transcribepro-desktop')
  : path.join(app.getPath('temp'), 'transcribepro-desktop-dev')
const dataDir = dataDirOverride ? path.resolve(dataDirOverride) : defaultDataDir
fs.mkdirSync(dataDir, { recursive: true })
app.setPath('userData', dataDir)
app.setName(APP_DISPLAY_NAME)
applyStartupGpuFallback(dataDir)

// Keep one Electron main process in both packaged and development builds.
// Multiple dev instances share the same daemon port and would repeatedly
// terminate each other's Python process.
const APP_LOCK = app.requestSingleInstanceLock()
if (!APP_LOCK) {
  app.quit()
  process.exit(0)
}

let mainWindow: BrowserWindow | null = null
let disposeDisplayRecovery: (() => void) | null = null
let translationActive = false
let completedUpdate: string | null = null
if (app.isPackaged) {
  try {
    completedUpdate = getCompletedUpdate(dataDir, app.getVersion(), process.argv.includes('--updated'))
  } catch (error) {
    logger.warn(`Could not check for a completed update: ${error}`)
  }
}

// ============================================================
// 
// ============================================================
function resolveAppIcon(): string {
  const icon = process.platform === 'darwin' ? 'icon-256.png' : 'icon.ico'
  if (app.isPackaged) {
    return path.join(process.resourcesPath, 'build', icon)
  }
  return path.resolve(app.getAppPath(), 'build', icon)
}

function loadMainWindowContent(targetWindow: BrowserWindow): void {
  const loadPromise = !app.isPackaged && process.env.VITE_DEV_SERVER_URL
    ? targetWindow.loadURL(process.env.VITE_DEV_SERVER_URL)
    : targetWindow.loadFile(path.join(__dirname, '../../../dist/index.html'))
  loadPromise.catch((loadError) => {
    logger.error(`Main window loadURL/loadFile rejected: ${loadError}`)
  })
}

function reloadMainWindow(): void {
  if (mainWindow && !mainWindow.isDestroyed()) {
    loadMainWindowContent(mainWindow)
  }
}

function createMainWindow(): void {
  mainWindow = new BrowserWindow({
    width: 1280,
    height: 740,
    minWidth: 1100,
    minHeight: 640,
    show: false,
    frame: false,
    backgroundColor: '#0b1120',
    title: APP_DISPLAY_NAME,
    icon: resolveAppIcon(),
    webPreferences: {
      preload: path.join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })

  protectWindowNavigation(mainWindow)
  attachMainWindowRecovery(mainWindow, reloadMainWindow)
  // Load web page from dev server URL in development, or fall back to packaged HTML.
  loadMainWindowContent(mainWindow)

 // , 
  mainWindow.once('ready-to-show', () => {
    mainWindow?.show()
  })

  // DevTools are noisy in Electron; opt in when debugging renderer issues.
  if (!app.isPackaged && process.env.ELECTRON_OPEN_DEVTOOLS === '1') {
    mainWindow.webContents.openDevTools()
  }

  mainWindow.webContents.on('before-input-event', (event, input) => {
    if (input.type === 'keyDown' && (input.control || input.meta) && input.key.toLowerCase() === 'r') {
      event.preventDefault()
      mainWindow?.webContents.reload()
    }
  })

  // 
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isSafeExternalUrl(url, false)) {
      shell.openExternal(url)
    }
    return { action: 'deny' }
  })

  mainWindow.on('closed', () => {
    subtitleWindowManager.destroy()
    phraseWindowManager.destroy()
    recordingCapsuleWindowManager.destroy()
    mainWindow = null
  })

 logger.info('Main window ready')
}

// ============================================================
// IPC 
// ============================================================
function setupIPC(): void {
  // Expose daemon auth token only via trusted IPC instead of renderer process argv.
  ipcMain.on('get-daemon-token', (event) => {
    event.returnValue = isTrustedWindowSender(event) ? DAEMON_TOKEN : ''
  })
  ipcMain.handle('app-update-completed', event => {
    if (!isTrustedWindowSender(event) || event.sender !== mainWindow?.webContents) return null
    return completedUpdate
  })
  ipcMain.handle('app-update-completed-shown', (event, version: string) => {
    if (!isTrustedWindowSender(event) || event.sender !== mainWindow?.webContents || !completedUpdate || version !== completedUpdate) return
    try {
      recordLaunchedVersion(dataDir, completedUpdate)
    } catch (error) {
      logger.warn(`Could not record update completion: ${error}`)
    }
    completedUpdate = null
  })

 // ( → )
  ipcMain.on('translation-status', (event, isReceiving: boolean, isSending: boolean) => {
    if (!isTrustedWindowSender(event) || event.sender !== mainWindow?.webContents) return
    translationActive = isReceiving === true || isSending === true
    trayManager.updateStatus(isReceiving, isSending)
  })

  // Route standard window chrome controls to whichever trusted window sent the event.
  ipcMain.on('window-minimize', (event) => {
    if (!isTrustedWindowSender(event)) return
    const targetWin = BrowserWindow.fromWebContents(event.sender) ?? mainWindow
    if (targetWin && !targetWin.isDestroyed()) targetWin.minimize()
  })
  ipcMain.on('window-maximize', (event) => {
    if (!isTrustedWindowSender(event)) return
    const targetWin = BrowserWindow.fromWebContents(event.sender) ?? mainWindow
    if (!targetWin || targetWin.isDestroyed()) return
    if (targetWin.isMaximized()) targetWin.unmaximize()
    else targetWin.maximize()
  })
  ipcMain.on('window-close', (event) => {
    if (!isTrustedWindowSender(event)) return
    const targetWin = BrowserWindow.fromWebContents(event.sender) ?? mainWindow
    if (targetWin && !targetWin.isDestroyed()) targetWin.close()
  })

 // 
  ipcMain.on('subtitle-update', (event, direction, data) => {
    if (!isTrustedWindowSender(event) || event.sender !== mainWindow?.webContents) return
    if (direction === 'receive' || direction === 'send') subtitleWindowManager.sendTranslation(direction, data)
  })
  ipcMain.on('subtitle-window-ready', (event) => {
    if (isTrustedWindowSender(event) && subtitleWindowManager.owns(event.sender)) subtitleWindowManager.sendCurrentSubtitles()
  })

 // Toggle floating subtitles
  ipcMain.on('toggle-subtitle-window', (event) => {
    if (isTrustedWindowSender(event)) subtitleWindowManager.toggle()
  })
  ipcMain.on('close-subtitle-window', (event) => {
    if (isTrustedWindowSender(event) && subtitleWindowManager.owns(event.sender)) subtitleWindowManager.destroy()
  })
  ipcMain.on('toggle-phrase-window', (event) => {
    if (isTrustedWindowSender(event)) phraseWindowManager.toggle()
  })
  ipcMain.on('close-phrase-window', (event) => {
    if (isTrustedWindowSender(event) && phraseWindowManager.owns(event.sender)) phraseWindowManager.destroy()
  })
  ipcMain.on('phrase-window-always-on-top', (event, flag: boolean) => {
    if (isTrustedWindowSender(event) && typeof flag === 'boolean') phraseWindowManager.setAlwaysOnTop(flag)
  })

  // Recording safety capsule (Defense 2) & safety alert window attention
  ipcMain.on('recording-capsule-update', (event, data: unknown) => {
    if (!isTrustedWindowSender(event) || event.sender !== mainWindow?.webContents) return
    if (!data || typeof data !== 'object') return
    const payload = data as Record<string, unknown>
    recordingCapsuleWindowManager.update({
      active: Boolean(payload.active),
      offlineMode: Boolean(payload.offlineMode),
      receiving: Boolean(payload.receiving),
      sending: Boolean(payload.sending),
      enabled: payload.enabled !== false,
    })
  })
  ipcMain.on('recording-capsule-ready', (event) => {
    if (isTrustedWindowSender(event) && recordingCapsuleWindowManager.owns(event.sender)) {
      recordingCapsuleWindowManager.pushState()
    }
  })
  ipcMain.on('recording-capsule-stop', (event) => {
    if (!isTrustedWindowSender(event) || !recordingCapsuleWindowManager.owns(event.sender)) return
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('recording-capsule-action', 'stop_all')
    }
  })
  ipcMain.on('recording-capsule-focus-main', (event) => {
    if (!isTrustedWindowSender(event) || !recordingCapsuleWindowManager.owns(event.sender)) return
    if (mainWindow && !mainWindow.isDestroyed()) {
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.show()
      mainWindow.focus()
    }
  })
  ipcMain.on('safety-alert-attention', (event) => {
    if (!isTrustedWindowSender(event) || event.sender !== mainWindow?.webContents) return
    if (mainWindow && !mainWindow.isDestroyed()) {
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.show()
      mainWindow.setAlwaysOnTop(true)
      mainWindow.focus()
      mainWindow.flashFrame(true)
      setTimeout(() => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.setAlwaysOnTop(false)
        }
      }, 600)
    }
  })

 // Floating window font size
  ipcMain.on('subtitle-font-size', (event, size: number) => {
    if (isTrustedWindowSender(event) && Number.isFinite(size)) subtitleWindowManager.setFontSize(size)
  })

  // Control floating window ignore mouse events
  ipcMain.on('subtitle-ignore-mouse', (event, ignore: boolean) => {
    if (isTrustedWindowSender(event) && subtitleWindowManager.owns(event.sender) && typeof ignore === 'boolean') {
      subtitleWindowManager.setIgnoreMouse(ignore)
    }
  })

  // Forward settings changes from the main renderer to the floating window.
  // The renderer is responsible for shipping only the keys the floating
  // window actually consumes (mode, font size, color, etc.) - the manager
  // just relays the payload to the child webContents.
  ipcMain.on('subtitle-settings', (event, data: Record<string, unknown>) => {
    if (!isTrustedWindowSender(event)) return
    if (data && typeof data === 'object') {
      subtitleWindowManager.sendSettings(data)
    }
  })

  // Reverse direction: floating window asks the main renderer to persist a
  // settings change (e.g. user changed font size in the floating window).
  // We route it to the MAIN window (not the floating window itself) so
  // updateSettings can be called. The main renderer will then re-broadcast
  // via the `subtitle-settings` channel above so both windows reflect the
  // new value.
  ipcMain.on('subtitle-settings-request', (event, data: Record<string, unknown>) => {
    if (!isTrustedWindowSender(event)) return
    if (!data || typeof data !== 'object') return
    // Send to the main window (the one that isn't us).
    const targetWin = BrowserWindow.getAllWindows().find(
      (w) => !w.isDestroyed() && w.webContents.id !== event.sender.id,
    )
    if (targetWin) {
      targetWin.webContents.send('subtitle-settings-request', data)
    }
  })

 // Daemon 
  ipcMain.handle('open-external', async (event, url: string) => {
    if (!isTrustedWindowSender(event)) return { ok: false }
    const raw = String(url || '').trim()
    // http(s) for docs/releases; mailto for tips/support
    if (!isSafeExternalUrl(raw, true)) {
      logger.warn(`openExternal blocked URL: ${raw.slice(0, 32)}`)
      return { ok: false }
    }
    try {
      await shell.openExternal(raw)
      return { ok: true }
    } catch (err) {
      logger.error(`openExternal failed: ${err}`)
      return { ok: false }
    }
  })

  ipcMain.handle('open-path', async (event, targetPath: string) => {
    if (!isTrustedWindowSender(event)) return { ok: false }
    const raw = String(targetPath || '').trim()
    if (!isSafeLocalDirectoryPath(raw) || !isPathInsideDirectory(raw, dataDir)) {
      logger.warn(`openPath blocked unsafe or out-of-scope target: ${raw.slice(0, 64)}`)
      return { ok: false }
    }
    const resolvedDirectory = path.resolve(raw)
    try {
      // Create folder if missing (Windows Explorer cannot open a non-existent path).
      try {
        if (!fs.existsSync(resolvedDirectory)) {
          fs.mkdirSync(resolvedDirectory, { recursive: true })
        }
      } catch (mkdirErr) {
        logger.warn(`openPath mkdir failed: ${mkdirErr}`)
      }
      // Reject symlinks/junctions and files so shell.openPath only opens real directories.
      const targetStat = fs.lstatSync(resolvedDirectory)
      if (targetStat.isSymbolicLink() || !targetStat.isDirectory()) {
        logger.warn(`openPath blocked non-directory or symlink target: ${resolvedDirectory.slice(0, 64)}`)
        return { ok: false }
      }
      const err = await shell.openPath(resolvedDirectory)
      if (err) {
        logger.error(`openPath failed: ${err}`)
        return { ok: false, error: err }
      }
      return { ok: true }
    } catch (err) {
      logger.error(`openPath exception: ${err}`)
      return { ok: false }
    }
  })

  ipcMain.handle('daemon-status', (event) => isTrustedWindowSender(event) ? ({
    running: pythonDaemon.isRunning,
    port: DAEMON_PORT,
  }) : { running: false })

 // Daemon
  ipcMain.handle('daemon-restart', async (event) => {
    if (!isTrustedWindowSender(event)) return { ok: false }
    await pythonDaemon.restart()
    return { ok: true }
  })

  ipcMain.handle('hotkey-get-bindings', (event) => {
    if (!isTrustedWindowSender(event)) return []
    return hotkeyManager.getBindings()
  })

  ipcMain.handle('hotkey-update-bindings', async (event, bindings: { accelerator: string; action: string; description: string }[]) => {
    if (!isTrustedWindowSender(event) || !Array.isArray(bindings)) return { ok: false }
    hotkeyManager.registerAll(bindings)
    return { ok: true }
  })

  /** Re-read settings.json and re-register global shortcuts (no app restart). */
  ipcMain.handle('hotkey-reload-from-settings', async (event) => {
    if (!isTrustedWindowSender(event)) return { ok: false }
    hotkeyManager.registerAll()
    return { ok: true, bindings: hotkeyManager.getBindings() }
  })
}

// ============================================================
// 
// ============================================================

// : 
app.on('second-instance', () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore()
    mainWindow.focus()
  }
})

app.whenReady().then(async () => {
  logger.info('Electron ready')

  Menu.setApplicationMenu(null)

  if (process.platform === 'darwin' && systemPreferences.getMediaAccessStatus('microphone') === 'not-determined') {
    void systemPreferences.askForMediaAccess('microphone').catch((err) => {
      logger.warn(`macOS microphone permission request failed: ${err}`)
    })
  }

  // 1. Python Daemon
  try {
    await pythonDaemon.start()
    logger.info('Python Daemon ready')
  } catch (err) {
    logger.error(`Python Daemon failed: ${err}`)
  }

  // 2. IPC handlers (must be registered before any renderer loads)
  setupIPC()

  // 3. Main window
  createMainWindow()
  disposeDisplayRecovery = attachAppDisplayRecovery(dataDir, () => mainWindow, reloadMainWindow)

  // Surface hard daemon failures after auto-restart budget is exhausted
  pythonDaemon.onFailure((info) => {
    logger.error(`Daemon hard failure: ${info.message}`)
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('daemon-failed', info)
      mainWindow.show()
      mainWindow.focus()
    }
    dialog.showErrorBox('TranscribePro engine stopped', info.message)
  })

  // 4. Tray
  trayManager.init(mainWindow!)

  // 5. Global hotkeys
  hotkeyManager.init(mainWindow!)
  hotkeyManager.registerAll()

  // 6. Optional electron-updater (packaged + feed configured)
  setupAutoUpdater(() => mainWindow, () => translationActive)

  // 7. System lock-screen / sleep auto-stop (Defense against leaving capture active unattended)
  const notifySystemPowerStop = (reason: 'lock' | 'suspend') => {
    if (!translationActive) return
    logger.info(`System ${reason} detected while capture active — stopping streams for privacy`)
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('system-power-stop', reason)
    }
  }
  powerMonitor.on('lock-screen', () => notifySystemPowerStop('lock'))
  powerMonitor.on('suspend', () => notifySystemPowerStop('suspend'))

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createMainWindow()
    }
  })
})

// Close (macOS )
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit()
  }
})

// 
let quitStarted = false
app.on('before-quit', (event) => {
  if (quitStarted) return
  event.preventDefault()
  quitStarted = true
  void (async () => {
 logger.info(', ...')

 // 
  hotkeyManager.destroy()
  disposeDisplayRecovery?.()
  disposeDisplayRecovery = null

 // Close
  subtitleWindowManager.destroy()
  phraseWindowManager.destroy()
  recordingCapsuleWindowManager.destroy()

  // Stop Python Daemon
  await pythonDaemon.stop()

 // 
 trayManager.destroy()

 logger.info('Electron quit complete')
    app.quit()
  })()
})
