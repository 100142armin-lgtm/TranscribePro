import { app, BrowserWindow } from 'electron'
import path from 'path'
import { fileURLToPath } from 'url'

export function isNetworkPath(value: string): boolean {
  return /^[\\/]{2}/.test(value)
}

const ASCII_CONTROL_PATTERN = /[\u0000-\u001f\u007f]/

/** Validate external URLs against strict scheme, host, and credential rules. */
export function isSafeExternalUrl(rawUrl: string, allowMailto = false): boolean {
  const trimmedUrl = String(rawUrl || '').trim()
  if (!trimmedUrl || ASCII_CONTROL_PATTERN.test(trimmedUrl)) return false
  let parsedUrl: URL
  try {
    parsedUrl = new URL(trimmedUrl)
  } catch {
    return false
  }
  if (parsedUrl.protocol === 'https:' || parsedUrl.protocol === 'http:') {
    if (!/^https?:\/\//i.test(trimmedUrl)) return false
    return Boolean(parsedUrl.hostname) && !parsedUrl.username && !parsedUrl.password
  }
  if (allowMailto && parsedUrl.protocol === 'mailto:') {
    const recipient = parsedUrl.pathname.trim()
    return recipient.includes('@') && !/\s/.test(recipient)
  }
  return false
}

/** Validate local directory targets before creating or opening them in shell. */
export function isSafeLocalDirectoryPath(targetPath: string): boolean {
  const trimmedPath = String(targetPath || '').trim()
  if (!trimmedPath || ASCII_CONTROL_PATTERN.test(trimmedPath)) return false
  if (isNetworkPath(trimmedPath)) return false
  return path.isAbsolute(trimmedPath)
}

/** Return true only when targetPath resolves to baseDir or a descendant inside baseDir. */
export function isPathInsideDirectory(targetPath: string, baseDir: string): boolean {
  if (!isSafeLocalDirectoryPath(targetPath) || !isSafeLocalDirectoryPath(baseDir)) return false
  const resolvedBase = path.resolve(baseDir)
  const resolvedTarget = path.resolve(targetPath)
  const baseCmp = process.platform === 'win32' ? resolvedBase.toLowerCase() : resolvedBase
  const targetCmp = process.platform === 'win32' ? resolvedTarget.toLowerCase() : resolvedTarget
  const rel = path.relative(baseCmp, targetCmp)
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel))
}

export function isProjectDaemonProcess(process: unknown, pythonExe: string): boolean {
  if (!process || typeof process !== 'object' || !path.isAbsolute(pythonExe)) return false
  const info = process as { ExecutablePath?: unknown; CommandLine?: unknown }
  return typeof info.ExecutablePath === 'string' && typeof info.CommandLine === 'string'
    && path.resolve(info.ExecutablePath).toLowerCase() === path.resolve(pythonExe).toLowerCase()
    && info.CommandLine.includes('runpy.run_module') && /\bcore\.server\b/.test(info.CommandLine)
}

export function isTrustedWindowSender(event: Electron.IpcMainEvent | Electron.IpcMainInvokeEvent): boolean {
  try {
    if (!event.senderFrame || event.senderFrame !== event.sender.mainFrame) return false
    if (!BrowserWindow.getAllWindows().some(win => !win.isDestroyed() && win.webContents.id === event.sender.id)) return false
    const url = new URL(event.senderFrame.url)
    if (url.protocol === 'file:') {
      return path.resolve(fileURLToPath(url)) === path.resolve(app.getAppPath(), 'dist/index.html')
    }
    const dev = !app.isPackaged && process.env.VITE_DEV_SERVER_URL
    if (!dev) return false
    const expected = new URL(dev)
    return !url.username && !url.password && url.origin === expected.origin && url.pathname === expected.pathname
  } catch {
    return false
  }
}

export function protectWindowNavigation(win: BrowserWindow): void {
  win.webContents.on('will-navigate', event => event.preventDefault())
  win.webContents.on('will-redirect', event => event.preventDefault())
  win.webContents.on('will-attach-webview', event => event.preventDefault())
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
}
