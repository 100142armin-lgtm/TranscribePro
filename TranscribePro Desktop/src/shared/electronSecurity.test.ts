import { afterEach, expect, test, vi } from 'vitest'
import path from 'path'
import { pathToFileURL } from 'url'

vi.mock('electron', () => ({
  app: { isPackaged: true, getAppPath: () => process.cwd() },
  BrowserWindow: { getAllWindows: () => [{ isDestroyed: () => false, webContents: { id: 7 } }] },
}))

import { app } from 'electron'
import {
  isNetworkPath,
  isPathInsideDirectory,
  isProjectDaemonProcess,
  isSafeExternalUrl,
  isSafeLocalDirectoryPath,
  isTrustedWindowSender,
  protectWindowNavigation,
} from '../../electron/main/security'

test('network directory guard blocks Windows forward, backward and mixed separators', () => {
  for (const target of ['//host/share', '\\\\host\\share', '\\/host/share', '/\\host/share', '\\\\?\\UNC\\host\\share']) {
    expect(isNetworkPath(target)).toBe(true)
  }
  for (const target of ['C:\\exports', 'D:/exports', 'reports']) expect(isNetworkPath(target)).toBe(false)
})

test('stale daemon cleanup requires the project interpreter and server module', () => {
  const executable = path.resolve('.runtime/python314/python.exe')
  const process = { ExecutablePath: executable, CommandLine: 'python -c runpy.run_module("core.server", run_name="__main__")' }
  expect(isProjectDaemonProcess(process, executable)).toBe(true)
  expect(isProjectDaemonProcess({ ...process, ExecutablePath: path.resolve('other/python.exe') }, executable)).toBe(false)
  expect(isProjectDaemonProcess({ ...process, CommandLine: 'python notebook.py' }, executable)).toBe(false)
  expect(isProjectDaemonProcess({ ...process, CommandLine: 'runpy.run_module("core.server_fake")' }, executable)).toBe(false)
  expect(isProjectDaemonProcess(process, 'python')).toBe(false)
  expect(isProjectDaemonProcess(null, executable)).toBe(false)
})

afterEach(() => { Object.assign(app, { isPackaged: true }); delete process.env.VITE_DEV_SERVER_URL })

test('IPC allows only the application main frame and its packaged page or explicit dev URL', () => {
  const frame = { url: pathToFileURL(path.resolve('dist/index.html')).href + '#/subtitle' }
  const event = { sender: { id: 7, mainFrame: frame }, senderFrame: frame } as any
  expect(isTrustedWindowSender(event)).toBe(true)
  expect(isTrustedWindowSender({ ...event, senderFrame: { ...frame } })).toBe(false)
  expect(isTrustedWindowSender({ ...event, sender: { id: 8, mainFrame: frame } })).toBe(false)
  for (const url of ['https://attacker.invalid/', 'file:///C:/other/index.html', 'about:blank']) {
    frame.url = url
    expect(isTrustedWindowSender(event)).toBe(false)
  }
  process.env.VITE_DEV_SERVER_URL = 'http://localhost:5175/'
  frame.url = 'http://localhost:5175/#/subtitle'
  expect(isTrustedWindowSender(event)).toBe(false)
  Object.assign(app, { isPackaged: false })
  expect(isTrustedWindowSender(event)).toBe(true)
  frame.url = 'http://localhost:5175.evil.invalid/'
  expect(isTrustedWindowSender(event)).toBe(false)
})

test('navigation, redirects, webviews and child windows are blocked', () => {
  const handlers = new Map<string, Function>()
  let popup: Function = () => null
  protectWindowNavigation({ webContents: {
    on: (name: string, handler: Function) => handlers.set(name, handler),
    setWindowOpenHandler: (handler: Function) => { popup = handler },
  } } as any)
  for (const name of ['will-navigate', 'will-redirect', 'will-attach-webview']) {
    const preventDefault = vi.fn()
    handlers.get(name)!({ preventDefault })
    expect(preventDefault).toHaveBeenCalledOnce()
  }
  expect(popup()).toEqual({ action: 'deny' })
})

test('external URL validator allows http(s)/mailto cleanly and blocks malformed or unsafe schemes', () => {
  expect(isSafeExternalUrl('https://github.com/example/repo')).toBe(true)
  expect(isSafeExternalUrl('http://localhost:5175/docs')).toBe(true)
  expect(isSafeExternalUrl('mailto:support@example.com', true)).toBe(true)

  for (const blockedUrl of [
    '',
    'https:evil.example',
    'https://user:pass@example.com/',
    'javascript:alert(1)',
    'file:///C:/Windows/System32/calc.exe',
    'ms-msdt:/id',
    'https://example.com/\r\nInjected',
  ]) {
    expect(isSafeExternalUrl(blockedUrl, true)).toBe(false)
  }
  expect(isSafeExternalUrl('mailto:support@example.com', false)).toBe(false)
})

test('local directory validator requires absolute non-UNC paths without control chars', () => {
  expect(isSafeLocalDirectoryPath(path.resolve('exports'))).toBe(true)
  for (const unsafePath of ['', 'relative/folder', '//host/share', '\\\\host\\share', 'C:\\exports\0bad']) {
    expect(isSafeLocalDirectoryPath(unsafePath)).toBe(false)
  }
})

test('open-path containment allows only base directory and descendants', () => {
  const base = path.resolve('app-data-root')
  expect(isPathInsideDirectory(base, base)).toBe(true)
  expect(isPathInsideDirectory(path.join(base, 'logs'), base)).toBe(true)
  expect(isPathInsideDirectory(path.join(base, 'recordings', 'sub'), base)).toBe(true)
  expect(isPathInsideDirectory(path.resolve('app-data-root-sibling'), base)).toBe(false)
  expect(isPathInsideDirectory(path.join(base, '..', 'escape'), base)).toBe(false)
  expect(isPathInsideDirectory('\\\\host\\share', base)).toBe(false)
})
