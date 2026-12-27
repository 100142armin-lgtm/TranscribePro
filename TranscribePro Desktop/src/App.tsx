/**
 * TranscribePro - Main app component
 *
 * Layout:
 *   ┌─────────────────────────────────────────────────────┐
 *   │  TitleBar (36px)                                    │
 *   ├──────┬──────────────────────────────────────────────┤
 *   │      │  ConsolePage                                 │
 *   │ Sid  │  ┌─ ControlCard ──────────────────────────┐  │
 * │ ebar │ │ Receive / Send + │ │
 *   │ (48  │  └────────────────────────────────────────┘  │
 *   │ px)  │  ┌─ SubtitlePanel ────────────────────────┐  │
 * │ │ │ (to accommodate) │ │
 *   │      │  └────────────────────────────────────────┘  │
 *   ├──────┴──────────────────────────────────────────────┤
 *   │  WS Status Bar (28px)                               │
 *   └─────────────────────────────────────────────────────┘
 */

import React, { useState, useEffect, useCallback, useRef, type ReactNode } from 'react'
import { Navigate, Route, RouterProvider, Routes, createHashRouter, matchPath, useLocation, useNavigate } from 'react-router-dom'
import { ConsolePage } from './pages/ConsolePage'
import { HistoryPage } from './pages/HistoryPage'
import { RecordingsPage } from './pages/RecordingsPage'
import { GlossaryPage } from './pages/GlossaryPage'
import { PhrasesPage } from './features/phrases/PhrasesPage'
import { SettingsPage } from './pages/SettingsPage'
import { AppUpdateNotice } from './components/AppUpdateNotice'
import { StartupPrivacyNoticeModal } from './components/StartupPrivacyNoticeModal'
import { RecordingSafetyModal, type RecordingSafetyAlertState } from './components/RecordingSafetyModal'
import { UsageNoticeModal } from './components/UsageNoticeModal'
import { USAGE_NOTICE_REVISION, shouldShowUsageNotice } from './shared/usageNotice'
import {
  markCopyProgressForDirection,
  resetDirectionSessionState,
  setLastSessionForDirection,
  setLiveSubtitlesForDirection,
  setSpeechOutputState,
  setStreamStatusForDirection,
  useCopyProgress,
  useIsAppBusy,
  useLastSessions,
  useLiveSubtitles,
  useSpeechOutput,
  useStreamStatus,
} from './shared/liveSessionStore'
import {
  DEFAULT_SAFETY_GUARD_CONFIG,
  SAFETY_SPEECH_RMS_THRESHOLD,
  SAFETY_SPIKE_WINDOW_MS,
  evaluateSafetyGuard,
  normalizeSafetyConfig,
  type SafetyAlertReason,
  type SafetyGuardConfig,
} from './shared/recordingSafetyGuard'
import { ByoSupportPage } from './pages/ByoSupportPage'
import { StatsPage } from './pages/StatsPage'
import { APP_DISPLAY_NAME, APP_VERSION } from './shared/product'
import { applyTheme } from './shared/theme'
import {
  applySpeechOutputStatus,
  consumeBufferedSpeechStatus,
  type SpeechStatus,
} from './shared/speechStatusBuffer'
import { isResumeDivider } from './shared/sessionResume'
import { upsertBoundedSubtitle } from './shared/subtitleBuffer'
import {
  BookIcon, ChatIcon, LogoIcon, RecordIcon, HistoryIcon, SettingsIcon,
  ChartIcon, MicIcon, MinusIcon, MaximizeIcon, CloseIcon, RefreshIcon,
} from './components/Icons'
import { useWebSocket } from './hooks/useWebSocket'
import { api } from './api/client'
import type { Direction, StatusData, WSEvent, SubtitleEntry, TranslationResult } from './types'

/* () */
const TitleBar: React.FC = () => {
  const { t } = useTranslation()
  return (
  <div className="title-bar">
    <div className="tb-left">
      <LogoIcon size={16} />
      <span className="tb-name">{APP_DISPLAY_NAME}</span>
      <span className="tb-ver">v{APP_VERSION}</span>
    </div>
    <div className="tb-spacer" />
    <div className="tb-right">
      <button type="button" className="tb-win-btn" aria-label={t('window.minimize', 'Minimize')} title={t('window.minimize', 'Minimize')} onClick={() => { if (window.electronAPI?.minimize) window.electronAPI.minimize(); else window.close() }}><MinusIcon size={10} /></button>
      <button type="button" className="tb-win-btn" aria-label={t('window.maximize', 'Maximize or restore')} title={t('window.maximize', 'Maximize or restore')} onClick={() => { if (window.electronAPI?.maximize) window.electronAPI.maximize(); else window.close() }}><MaximizeIcon size={10} /></button>
      <button type="button" className="tb-win-btn tb-close" aria-label={t('window.close', 'Close window')} title={t('window.close', 'Close window')} onClick={() => { if (window.electronAPI?.close) window.electronAPI.close(); else window.close() }}><CloseIcon size={10} /></button>
    </div>
  </div>
  )
}

type NavItem = {
  key: string
  path: string
  icon: React.FC<{ size?: number }>
  label: string
  /** Paths that should highlight this item (e.g. console covers / and /send) */
  match?: (path: string) => boolean
}

/** Primary sidebar: frequent destinations, one click. */
const PRIMARY_NAV: NavItem[] = [
  {
    key: 'console',
    path: '/',
    icon: MicIcon,
    label: 'Console',
    match: (path) => path === '/' || path === '/send',
  },
  { key: 'history', path: '/history', icon: HistoryIcon, label: 'History' },
  { key: 'glossary', path: '/glossary', icon: BookIcon, label: 'Glossary' },
  { key: 'phrases', path: '/phrases', icon: ChatIcon, label: 'Phrases' },
  { key: 'recordings', path: '/recordings', icon: RecordIcon, label: 'Recordings' },
  { key: 'stats', path: '/stats', icon: ChartIcon, label: 'Stats' },
]

const isNavActive = (item: NavItem, currentPath: string) =>
  item.match ? item.match(currentPath) : currentPath === item.path

interface SidebarProps {
  currentPath: string
  onNavigate: (path: string) => void
  connected: boolean
  onRestartDaemon: () => void
  showLabels: boolean
  onOpenUsageNotice: () => void
}

const Sidebar: React.FC<SidebarProps> = ({ currentPath, onNavigate, connected, onRestartDaemon, showLabels, onOpenUsageNotice }) => {
  const { t, locale, setLocale } = useTranslation()
  const { toast } = useFeedback()
  const [localMenuOpen, setLocalMenuOpen] = useState(false)
  const [aboutOpen, setAboutOpen] = useState(false)
  const [quickMenu, setQuickMenu] = useState<'language' | 'theme' | null>(null)
  const [theme, setTheme] = useState(
    () => (document.documentElement.getAttribute('data-theme-pref') as 'dark' | 'light' | 'system') || 'dark',
  )
  // Tracks the in-flight setLanguage / setAppTheme requests so that when
  // the user clicks two language/theme items in quick succession, only the
  // LAST response decides the rollback target. The previous implementation
  // snapshotted `previousLocale = locale` at call time, so the second
  // click captured the first click's optimistic value and a failed first
  // call would rewind to the wrong language after the second call had
  // already moved past it.
  const localeRequestSeq = useRef(0)
  const themeRequestSeq = useRef(0)
  const localMenuRef = useRef<HTMLDivElement>(null)
  const navItems = [...PRIMARY_NAV, { key: 'support', path: '/support', icon: BookIcon, label: 'About' }]
  useEffect(() => {
    const onTheme = (event: Event) => {
      const detail = (event as CustomEvent<{ preference: 'dark' | 'light' | 'system' }>).detail
      if (detail?.preference) setTheme(detail.preference)
    }
    window.addEventListener('app-theme-change', onTheme)
    return () => window.removeEventListener('app-theme-change', onTheme)
  }, [])

  useEffect(() => {
    if (!localMenuOpen) return
    const closeMenu = (event: MouseEvent) => {
      if (!localMenuRef.current?.contains(event.target as Node)) {
        setLocalMenuOpen(false)
        setQuickMenu(null)
      }
    }
    document.addEventListener('mousedown', closeMenu)
    return () => document.removeEventListener('mousedown', closeMenu)
  }, [localMenuOpen])

  const setLanguage = async (language: 'zh' | 'en' | 'ja' | 'ko' | 'fr' | 'es') => {
    // Snapshot the previous locale so we can roll back if the daemon
    // rejects the save. Without rollback, the user sees French in the
    // current session, but on next launch the language reverts to the
    // previous one with no explanation.
    //
    // Important: snapshot at call time but only honor the rollback if
    // this is still the latest in-flight request. Otherwise a slow
    // first response could rewind the UI after a faster second click
    // had already moved on to a new language.
    const previousLocale = locale
    const seq = ++localeRequestSeq.current
    setLocale(language)
    try {
      await api.updateSettings({ app_language: language })
    } catch (error) {
      console.error('Failed to save app_language setting:', error)
      if (localeRequestSeq.current === seq) {
        setLocale(previousLocale)
        const reason = error instanceof Error ? error.message : String(error)
        toast(
          t('app.setting_save_failed', 'Could not save your language choice ({reason}). The previous language will be restored.', { reason }),
          'error',
        )
      }
    }
    setQuickMenu(null)
    setLocalMenuOpen(false)
  }

  const setAppTheme = async (nextTheme: 'dark' | 'light' | 'system') => {
    const previousTheme = theme
    const seq = ++themeRequestSeq.current
    setTheme(nextTheme)
    applyTheme(nextTheme)
    try {
      await api.updateSettings({ app_theme: nextTheme })
    } catch (error) {
      console.error('Failed to save app_theme setting:', error)
      if (themeRequestSeq.current === seq) {
        setTheme(previousTheme)
        applyTheme(previousTheme)
        const reason = error instanceof Error ? error.message : String(error)
        toast(
          t('app.theme_save_failed', 'Could not save your theme choice ({reason}). The previous theme will be restored.', { reason }),
          'error',
        )
      }
    }
    setQuickMenu(null)
    setLocalMenuOpen(false)
  }
  return (
  <div className={`sidebar ${showLabels ? 'sidebar--expanded' : ''}`}>
    <div className="sidebar-nav" role="navigation" aria-label={t('sidebar.nav', 'Main navigation')}>
      {navItems.map((item) => (
        <button
          key={item.key}
          type="button"
          className={`sidebar-btn ${isNavActive(item, currentPath) ? 'active' : ''}`}
          onClick={() => onNavigate(item.path)}
          title={t(`sidebar.${item.key}`, item.label)}
          aria-current={isNavActive(item, currentPath) ? 'page' : undefined}
        >
          <item.icon size={18} />
          {showLabels && <span className="sidebar-label">{t(`sidebar.${item.key}`, item.label)}</span>}
        </button>
      ))}
    </div>
    <div className="sidebar-footer">
      {localMenuOpen && <div className="sidebar-local-popover" ref={localMenuRef}>
        <div className="sidebar-local-menu">
          <button type="button" onClick={() => setQuickMenu((menu) => menu === 'language' ? null : 'language')}>{t('menu.ui_language', 'Interface language')} <span>›</span></button>
          <button type="button" onClick={() => setQuickMenu((menu) => menu === 'theme' ? null : 'theme')}>{t('menu.ui_theme', 'Interface theme')} <span>›</span></button>
          <div className="sidebar-local-menu-sep" />
          <button
            type="button"
            onMouseEnter={() => setQuickMenu(null)}
            onClick={() => {
              setLocalMenuOpen(false)
              setQuickMenu(null)
              setAboutOpen(true)
            }}
          >
            {t('menu.about', 'About TranscribePro')} <span>v{APP_VERSION}</span>
          </button>
        </div>
        {quickMenu === 'language' && <div className="sidebar-quick-menu">
          {[['zh', '中文简体'], ['en', 'English'], ['ja', '日本語'], ['ko', '한국어'], ['fr', 'Français'], ['es', 'Español']].map(([value, label]) => <button type="button" key={value} onClick={() => setLanguage(value as 'zh' | 'en' | 'ja' | 'ko' | 'fr' | 'es')}>{label}<span>{locale === value && '✓'}</span></button>)}
        </div>}
        {quickMenu === 'theme' && <div className="sidebar-quick-menu">
          {([
            ['dark', t('settings.general.theme_dark', 'Dark')],
            ['light', t('settings.general.theme_light', 'Light')],
            ['system', t('settings.general.theme_system', 'System')],
          ] as const).map(([value, label]) => <button type="button" key={value} onClick={() => setAppTheme(value)}>{label}<span>{theme === value && '✓'}</span></button>)}
        </div>}
      </div>}
      <button
        type="button"
        className={`sidebar-local ${localMenuOpen ? 'is-open' : ''}`}
        onMouseDown={(event) => event.stopPropagation()}
        onClick={() => { setLocalMenuOpen((open) => !open); setQuickMenu(null) }}
        title={
          connected
              ? t('menu.engine_connected', 'Local mode: engine connected')
              : t('menu.engine_disconnected', 'Local mode: engine disconnected')
        }
      >
        <span className="sidebar-avatar" aria-hidden="true">T</span>
        {showLabels && (
          <span className="sidebar-local-text">
            <strong>{t('menu.local_mode', '本地模式')}</strong>
            <small>{t('menu.on_device', '本机运行')}</small>
          </span>
        )}
      </button>
      <button type="button" className={`sidebar-btn sidebar-settings ${currentPath === '/settings' ? 'active' : ''}`} onClick={() => onNavigate('/settings')} title={t('sidebar.settings', 'Settings')}>
        <SettingsIcon size={16} />
        {showLabels && <span className="sidebar-label">{t('sidebar.settings', 'Settings')}</span>}
      </button>
      <div className="sidebar-daemon" title={connected ? t('menu.engine_connected', 'Engine connected') : t('menu.engine_disconnected', 'Engine disconnected')}>
        <span className={`sbd-dot ${connected ? 'on' : 'off'}`} />
        {!connected && (
          <button
            type="button"
            className="sbd-restart"
            onClick={onRestartDaemon}
            title={t('errors.reconnect', 'Reconnect')}
            aria-label={t('errors.reconnect', 'Reconnect')}
          >
            <RefreshIcon size={12} />
          </button>
        )}
      </div>
    </div>
    <AboutDialog
      open={aboutOpen}
      onClose={() => setAboutOpen(false)}
      onOpenSettings={(tab) => onNavigate(tab ? `/settings?tab=${tab}` : '/settings')}
      onOpenUsageNotice={onOpenUsageNotice}
    />
  </div>
  )
}

interface ConsoleRouteProps {
  streamType: Direction
  sendCommand: (data: Record<string, any>) => void
  onCopyProgress: (direction: Direction, scope: number, through: number) => void
  onRetryTranslation: (direction: Direction, part: SubtitleEntry) => Promise<void>
  subtitleSplitView: boolean
  onToggleSubtitleSplitView: () => void
  privateSwitchNonce: number
}

const ConsoleRoute: React.FC<ConsoleRouteProps> = React.memo(({
  streamType,
  sendCommand,
  onCopyProgress,
  onRetryTranslation,
  subtitleSplitView,
  onToggleSubtitleSplitView,
  privateSwitchNonce,
}) => {
  const streamStatus = useStreamStatus()
  const speechOutput = useSpeechOutput()
  const subtitleEntries = useLiveSubtitles()
  const lastSessions = useLastSessions()
  const copyProgress = useCopyProgress()
  return (
    <ConsolePage
      streamType={streamType}
      streamStatus={streamStatus}
      speechOutput={speechOutput}
      sendCommand={sendCommand}
      subtitleEntries={subtitleEntries}
      lastSessions={lastSessions}
      copyProgress={copyProgress}
      onCopyProgress={onCopyProgress}
      onRetryTranslation={onRetryTranslation}
      subtitleSplitView={subtitleSplitView}
      onToggleSubtitleSplitView={onToggleSubtitleSplitView}
      privateSwitchNonce={privateSwitchNonce}
    />
  )
})

const AppShell: React.FC = () => {
  const navigate = useNavigate()
  const location = useLocation()
  const { toast } = useFeedback()
  const [connected, setConnected] = useState(false)
  const [daemonHardFail, setDaemonHardFail] = useState<string | null>(null)
  const [diagBusy, setDiagBusy] = useState(false)
  const [diagHint, setDiagHint] = useState('')
  const [showSidebarLabels, setShowSidebarLabels] = useState(false)
  const [showOnboarding, setShowOnboarding] = useState(false)
  const [usageNoticeMode, setUsageNoticeMode] = useState<'mandatory' | 'review' | null>(null)
  const [previousNoticeVersion, setPreviousNoticeVersion] = useState('')
  const [startupNoticeOpen, setStartupNoticeOpen] = useState(false)
  const [startupOfflineMode, setStartupOfflineMode] = useState<boolean | null>(null)
  const [privateSwitchNonce, setPrivateSwitchNonce] = useState(0)
  const [offlineMode, setOfflineMode] = useState(false)
  const offlineModeRef = useRef(false)
  offlineModeRef.current = offlineMode
  const [safetyConfig, setSafetyConfig] = useState<SafetyGuardConfig>(DEFAULT_SAFETY_GUARD_CONFIG)
  const [safetyAlert, setSafetyAlert] = useState<RecordingSafetyAlertState | null>(null)
  const startupNoticeShownRef = useRef(false)
  const lastActivityAtRef = useRef<number>(Date.now())
  const lastVolumeSpikeAtRef = useRef<number>(0)
  const lastCloudConfirmAtRef = useRef<number>(Date.now())
  const activeAlertReasonRef = useRef<SafetyAlertReason | null>(null)
  const activeAlertStartedAtRef = useRef<number | null>(null)
  const pendingPrivateSwitchAfterStopRef = useRef(false)
  // Support page for BYO keeps the main chrome (sidebar); settings is full workspace.
  const isSettingsWorkspace = Boolean(matchPath('/settings', location.pathname))
  const { t, setLocale } = useTranslation()
  const translationStatus = useRef<Record<Direction, StatusData>>({
    receive: { direction: 'receive', status: 'Stopped', running: false },
    send: { direction: 'send', status: 'Stopped', running: false },
  })
  const streamStatus = useStreamStatus()
  const isAppBusy = useIsAppBusy()
  const [subtitleSplitView, setSubtitleSplitView] = useState(false)
  // Keep live subtitles in external liveSessionStore so 50ms caption flushes
  // only re-render ConsoleRoute and never stall SettingsPage or HistoryPage.
  const liveSubtitleMaps = useRef<Record<Direction, Map<number, SubtitleEntry>>>({
    receive: new Map(),
    send: new Map(),
  })
  const pendingSpeechStatuses = useRef<Record<Direction, Map<number, SpeechStatus>>>({
    receive: new Map(),
    send: new Map(),
  })
  const resumeDividerSeq = useRef(0)
  const subtitleFlushTimers = useRef<Record<Direction, number | null>>({ receive: null, send: null })
  const scheduleSubtitleFlush = useCallback((direction: Direction, immediate: boolean) => {
    const pending = subtitleFlushTimers.current[direction]
    if (immediate) {
      if (pending !== null) {
        window.clearTimeout(pending)
        subtitleFlushTimers.current[direction] = null
      }
      setLiveSubtitlesForDirection(direction, Array.from(liveSubtitleMaps.current[direction].values()))
      return
    }
    if (pending !== null) return
    subtitleFlushTimers.current[direction] = window.setTimeout(() => {
      subtitleFlushTimers.current[direction] = null
      setLiveSubtitlesForDirection(direction, Array.from(liveSubtitleMaps.current[direction].values()))
    }, 50)
  }, [])
  useEffect(() => () => {
    (['receive', 'send'] as const).forEach((dir) => {
      const timer = subtitleFlushTimers.current[dir]
      if (timer !== null) window.clearTimeout(timer)
    })
  }, [])
  const resetLiveSubtitles = useCallback((direction: Direction) => {
    const pending = subtitleFlushTimers.current[direction]
    if (pending !== null) {
      window.clearTimeout(pending)
      subtitleFlushTimers.current[direction] = null
    }
    liveSubtitleMaps.current[direction].clear()
    pendingSpeechStatuses.current[direction].clear()
    window.electronAPI?.sendSubtitleUpdate(direction, null)
    resetDirectionSessionState(direction)
  }, [])
  const markSubtitlesCopied = useCallback((direction: Direction, scope: number, through: number) => {
    markCopyProgressForDirection(direction, scope, through)
  }, [])
  const retrySubtitleTranslation = useCallback(async (direction: Direction, part: SubtitleEntry) => {
    if (!part.translationFailed || !part.historyEntryId || !part.sessionId) return
    const result = await api.retryHistoryTranslation(part.sessionId, part.historyEntryId)
    const map = liveSubtitleMaps.current[direction]
    const current = map.get(part.sentenceId)
    if (!current?.translationFailed || current.historyEntryId !== result.id || current.sessionId !== part.sessionId) return
    const updated = { ...current, translatedText: result.text, translationFailed: false }
    map.set(part.sentenceId, updated)
    const entries = Array.from(map.values())
    setLiveSubtitlesForDirection(direction, entries)
    if (entries.at(-1) === updated) {
      window.electronAPI?.sendSubtitleUpdate(direction, {
        sourceText: updated.sourceText,
        translatedText: updated.translatedText,
        isFinal: updated.isFinal,
      })
    }
  }, [])
  const handleDaemonEvent = useCallback((event: WSEvent) => {
    window.dispatchEvent(new CustomEvent('transcribepro-ws', { detail: event }))
    if (event.type === 'volume') {
      const level = Number(event.data?.value ?? 0)
      if (Number.isFinite(level) && level >= SAFETY_SPEECH_RMS_THRESHOLD) {
        const now = Date.now()
        if (now - lastVolumeSpikeAtRef.current <= SAFETY_SPIKE_WINDOW_MS) {
          lastActivityAtRef.current = now
        }
        lastVolumeSpikeAtRef.current = now
      }
      return
    }
    if (event.type === 'privacy_auto_stop') {
      if (event.data?.reason === 'chinese_detected') {
        activeAlertReasonRef.current = null
        activeAlertStartedAtRef.current = null
        window.electronAPI?.bringToFrontForSafetyAlert?.()
        setSafetyAlert({
          mode: 'stopped',
          reason: 'chinese_detected',
          offlineMode: false,
          thresholdMinutes: 0,
        })
      }
      return
    }
    if (event.type === 'asr_partial') {
      lastActivityAtRef.current = Date.now()
      return
    }
    if (event.type === 'speech_output') {
      if (event.data.status === 'playing' || event.data.status === 'played') {
        lastActivityAtRef.current = Date.now()
      }
      const dir: Direction = event.data.direction === 'receive' ? 'receive' : 'send'
      if (dir === 'send') setSpeechOutputState(event.data)
      const map = liveSubtitleMaps.current[dir]
      if (applySpeechOutputStatus(map, pendingSpeechStatuses.current[dir], event.data)) {
        scheduleSubtitleFlush(dir, true)
      }
    }
    if (event.type === 'session_ended') {
      const { direction, session_id: sessionId, session_name: sessionName, sentence_count: sentenceCount } = event.data
      if (sessionId && (sentenceCount || 0) > 0) {
        setLastSessionForDirection(direction, {
          sessionId,
          sessionName: sessionName || '',
          endedAt: Date.now(),
          sentenceCount,
        })
      }
    }
    if (event.type === 'status') {
      const direction = event.data.direction as Direction
      const previousStatus = translationStatus.current[direction]
      if (event.data.status === 'Running' && (!previousStatus.running || previousStatus.status === 'Stopping')) {
        if (direction === 'send') setSpeechOutputState(null)
        if (event.data.resumed) {
          const map = liveSubtitleMaps.current[direction]
          const existing = Array.from(map.values())
          const hasRealEntries = existing.some((entry) => !isResumeDivider(entry))
          const lastEntry = existing.at(-1)
          if (hasRealEntries && (!lastEntry || !isResumeDivider(lastEntry))) {
            const dividerId = --resumeDividerSeq.current
            map.set(dividerId, {
              sentenceId: dividerId,
              sourceText: '',
              translatedText: '',
              isFinal: true,
              speakerId: 0,
              timestamp: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
              sessionId: event.data.session_id,
              entryKind: 'resume_divider',
            })
            scheduleSubtitleFlush(direction, true)
          }
        } else if (!previousStatus.text_only) {
          resetLiveSubtitles(direction)
        }
      }
      translationStatus.current = {
        ...translationStatus.current,
        [event.data.direction]: event.data,
      }
      setStreamStatusForDirection(direction, event.data)
      window.electronAPI?.setTranslationStatus(
        translationStatus.current.receive.running,
        translationStatus.current.send.running,
      )
    }
    if (event.type === 'translation') {
      lastActivityAtRef.current = Date.now()
      const result = event.data as TranslationResult
      const direction = result.direction as Direction
      const map = liveSubtitleMaps.current[direction]
      const previous = map.get(result.sentence_id)
      if (!previous && !result.source_text && !result.text) return
      const entry: SubtitleEntry = {
        sentenceId: result.sentence_id,
        sourceText: result.source_text ?? previous?.sourceText ?? '',
        translatedText: result.text || previous?.translatedText || '',
        isFinal: result.is_final ?? true,
        speakerId: result.speaker_id ?? previous?.speakerId ?? 0,
        timestamp: previous?.timestamp ?? new Date().toLocaleTimeString('zh-CN', {
          hour: '2-digit', minute: '2-digit', second: '2-digit',
        }),
        startMs: result.start_ms ?? previous?.startMs,
        endMs: result.end_ms ?? previous?.endMs,
        speechStatus: consumeBufferedSpeechStatus(
          pendingSpeechStatuses.current[direction],
          result.sentence_id,
          previous?.speechStatus,
        ),
        translationFailed: result.translation_failed,
        historyEntryId: result.history_entry_id,
        sessionId: result.session_id,
        inputKind: result.input_kind ?? previous?.inputKind,
      }
      upsertBoundedSubtitle(map, entry)
      scheduleSubtitleFlush(direction, entry.isFinal)
      window.electronAPI?.sendSubtitleUpdate(direction, {
        sourceText: entry.sourceText,
        translatedText: entry.translatedText,
        isFinal: entry.isFinal,
      })
    }
  }, [resetLiveSubtitles, scheduleSubtitleFlush])
  const { connect, send: sendCommand } = useWebSocket({
    autoReconnect: true,
    onEvent: handleDaemonEvent,
  })

  useEffect(() => {
    const onSubtitleClear = (event: Event) => {
      const direction = (event as CustomEvent<{ direction?: Direction }>).detail?.direction
      const targets: Direction[] = direction ? [direction] : ['receive', 'send']
      targets.forEach(resetLiveSubtitles)
    }
    window.addEventListener('subtitle-clear', onSubtitleClear)
    return () => window.removeEventListener('subtitle-clear', onSubtitleClear)
  }, [resetLiveSubtitles])

  useEffect(() => { connect() }, [connect])

 // Checking
  useEffect(() => {
    const check = async () => {
      try {
        setConnected(await api.healthCheck())
      } catch { setConnected(false) }
    }
    check()
    const timer = setInterval(check, 8000)
    return () => clearInterval(timer)
  }, [])

 // + 
  useEffect(() => {
    if (!connected) return
    api.getSettings()
      .then((data) => {
        const themePref = (data.app_theme || 'dark') as 'dark' | 'light' | 'system'
        applyTheme(themePref)
        const lang = data.app_language || 'zh'
        const allowed = ['zh', 'en', 'ja', 'ko', 'fr', 'es']
        if (allowed.includes(lang)) setLocale(lang as any)
        setShowSidebarLabels(data.sidebar_show_labels ?? false)
        const isOffline = Boolean(data.offline_mode)
        setOfflineMode(isOffline)
        setStartupOfflineMode(isOffline)
        setSafetyConfig(normalizeSafetyConfig(data))
        const needsMandatoryNotice = shouldShowUsageNotice(data, APP_VERSION)
        if (needsMandatoryNotice) {
          setPreviousNoticeVersion(String(data.acknowledged_notice_app_version || ''))
          setUsageNoticeMode('mandatory')
        }
        if (!startupNoticeShownRef.current) {
          startupNoticeShownRef.current = true
          if (!needsMandatoryNotice) {
            setStartupNoticeOpen(true)
          }
        }
        // Onboarding flow
        // Show first-run wizard until explicitly completed
        if (!data.tutorial_completed) setShowOnboarding(true)
      })
      .catch(() => {})
  }, [connected, setLocale])

  useEffect(() => {
    const handleSidebarLabels = (event: Event) => setShowSidebarLabels(Boolean((event as CustomEvent<boolean>).detail))
    window.addEventListener('sidebar-labels-change', handleSidebarLabels)
    return () => window.removeEventListener('sidebar-labels-change', handleSidebarLabels)
  }, [])

  useEffect(() => {
    const onOfflineChange = (event: Event) => {
      const next = Boolean((event as CustomEvent<boolean>).detail)
      setOfflineMode(next)
      setStartupOfflineMode(next)
      lastCloudConfirmAtRef.current = Date.now()
      if (next && activeAlertReasonRef.current === 'cloud_duration') {
        activeAlertReasonRef.current = null
        activeAlertStartedAtRef.current = null
        setSafetyAlert(null)
      }
    }
    const onSafetySettings = (event: Event) => {
      const detail = (event as CustomEvent<Partial<SafetyGuardConfig>>).detail
      if (detail && typeof detail === 'object') {
        setSafetyConfig((prev) => ({ ...prev, ...detail }))
      }
    }
    window.addEventListener('offline-mode-change', onOfflineChange)
    window.addEventListener('safety-settings-change', onSafetySettings)
    return () => {
      window.removeEventListener('offline-mode-change', onOfflineChange)
      window.removeEventListener('safety-settings-change', onSafetySettings)
    }
  }, [])

  const anyStreamRunning = streamStatus.receive.running || streamStatus.send.running
  const prevAnyStreamRunningRef = useRef(false)

  // Defense 2: keep the always-on-top recording capsule synced with live stream & mode state.
  useEffect(() => {
    window.electronAPI?.updateRecordingCapsule?.({
      active: anyStreamRunning,
      offlineMode,
      receiving: streamStatus.receive.running,
      sending: streamStatus.send.running,
      enabled: safetyConfig.capsuleEnabled,
    })
  }, [anyStreamRunning, offlineMode, streamStatus.receive.running, streamStatus.send.running, safetyConfig.capsuleEnabled])

  // Track start/stop transitions for Defense 1 & Defense 3 timers and post-stop Private switch.
  useEffect(() => {
    const wasRunning = prevAnyStreamRunningRef.current
    prevAnyStreamRunningRef.current = anyStreamRunning
    if (anyStreamRunning && !wasRunning) {
      const now = Date.now()
      lastActivityAtRef.current = now
      lastVolumeSpikeAtRef.current = 0
      lastCloudConfirmAtRef.current = now
      activeAlertReasonRef.current = null
      activeAlertStartedAtRef.current = null
      setSafetyAlert((curr) => (curr?.mode === 'stopped' ? null : curr))
    } else if (!anyStreamRunning && wasRunning) {
      activeAlertReasonRef.current = null
      activeAlertStartedAtRef.current = null
      setSafetyAlert((curr) => (curr?.mode === 'countdown' ? null : curr))
      if (pendingPrivateSwitchAfterStopRef.current) {
        pendingPrivateSwitchAfterStopRef.current = false
        const onConsole = location.pathname === '/' || location.pathname === '/send'
        if (!onConsole) navigate('/')
        setPrivateSwitchNonce((n) => n + 1)
      }
    }
  }, [anyStreamRunning, location.pathname, navigate])

  // Defense 1 (silence auto-stop) & Defense 3 (45-min Cloud confirmation) ticker.
  useEffect(() => {
    if (!anyStreamRunning) return
    const timer = window.setInterval(() => {
      const now = Date.now()
      const verdict = evaluateSafetyGuard({
        nowMs: now,
        active: true,
        offlineMode,
        lastActivityAtMs: lastActivityAtRef.current,
        lastCloudConfirmAtMs: lastCloudConfirmAtRef.current,
        activeAlertReason: activeAlertReasonRef.current,
        activeAlertStartedAtMs: activeAlertStartedAtRef.current,
        config: safetyConfig,
      })
      if (verdict.kind === 'none') {
        if (activeAlertReasonRef.current !== null) {
          activeAlertReasonRef.current = null
          activeAlertStartedAtRef.current = null
          setSafetyAlert((curr) => (curr?.mode === 'countdown' ? null : curr))
        }
        return
      }
      if (verdict.kind === 'warn' && verdict.reason) {
        const isFreshAlert = activeAlertReasonRef.current !== verdict.reason
        if (isFreshAlert) {
          activeAlertReasonRef.current = verdict.reason
          activeAlertStartedAtRef.current = now
          window.electronAPI?.bringToFrontForSafetyAlert?.()
        }
        setSafetyAlert({
          mode: 'countdown',
          reason: verdict.reason,
          offlineMode,
          secondsLeft: verdict.secondsLeft ?? 30,
          thresholdMinutes: verdict.thresholdMinutes ?? 0,
        })
        return
      }
      if (verdict.kind === 'auto_stop' && verdict.reason) {
        activeAlertReasonRef.current = null
        activeAlertStartedAtRef.current = null
        sendCommand({ command: 'stop_all' })
        window.electronAPI?.bringToFrontForSafetyAlert?.()
        setSafetyAlert({
          mode: 'stopped',
          reason: verdict.reason,
          offlineMode,
          thresholdMinutes: verdict.thresholdMinutes ?? 0,
        })
      }
    }, 1000)
    return () => window.clearInterval(timer)
  }, [anyStreamRunning, offlineMode, safetyConfig, sendCommand])

  // Settings page toggled the live-captions checkbox; forward as a WS
  // command so the running pipeline (re)attaches its streaming tap
  // without a session restart.
  useEffect(() => {
    const handleLiveCaptions = (event: Event) => {
      const detail = (event as CustomEvent<boolean | undefined>).detail
      sendCommand(
        typeof detail === 'boolean'
          ? { command: 'toggle_live_captions', enabled: detail }
          : { command: 'toggle_live_captions' },
      )
    }
    window.addEventListener('live-captions-toggle', handleLiveCaptions)
    return () => window.removeEventListener('live-captions-toggle', handleLiveCaptions)
  }, [sendCommand])

  // Settings that the floating subtitle window cares about (mode, font
  // size, colour, opacity). Forwarded via IPC so the floating window does
  // not have to poll the daemon. Works whether the floating window is
  // already open or opens later - the push is fire-and-forget.
  useEffect(() => {
    const handleSubtitleSettings = (event: Event) => {
      const detail = (event as CustomEvent<Record<string, unknown>>).detail
      if (detail && typeof detail === 'object' && window.electronAPI?.sendSubtitleSettings) {
        window.electronAPI.sendSubtitleSettings(detail)
      }
    }
    window.addEventListener('subtitle-settings-change', handleSubtitleSettings)
    return () => window.removeEventListener('subtitle-settings-change', handleSubtitleSettings)
  }, [])

  // Reverse direction: the floating window changed a control. The main
  // renderer persists it via updateSettings (the same path the settings
  // page uses). The SettingsPage.onSettingsSaved event then re-broadcasts
  // via the handler above so both windows stay in sync.
  useEffect(() => {
    const unsub = window.electronAPI?.onSubtitleSettingsRequest?.((data) => {
      if (!data || typeof data !== 'object') return
      // Sanity check: only accept the keys we know about. Prevents the
      // floating window from clobbering unrelated settings.
      const allowed: ReadonlyArray<string> = [
        'subtitle_mode',
        'subtitle_floating_font_size',
        'subtitle_color',
        'subtitle_opacity',
      ]
      const patch: Record<string, unknown> = {}
      for (const k of allowed) {
        if (k in data) patch[k] = (data as Record<string, unknown>)[k]
      }
      if (Object.keys(patch).length === 0) return
      api.updateSettings(patch as any).then(() => {
        // Re-broadcast through the same window event the SettingsPage
        // uses; the listener above forwards to the floating window.
        window.dispatchEvent(
          new CustomEvent('subtitle-settings-change', { detail: patch }),
        )
      }).catch((error: any) => {
        // The floating window already updated its UI; if the daemon
        // rejects the save, surface the failure so the user can tell
        // that the change will not persist across restart.
        const reason = String(error?.message || error || 'unknown error')
        console.error('Failed to save subtitle settings from floating window:', error)
        toast(
          t('app.subtitle_setting_save_failed', 'Could not save subtitle setting ({reason}). Change will be lost on restart.', { reason }),
          'error',
        )
      })
    })
    return () => { unsub?.() }
  }, [])

  // Keep system theme in sync when OS preference changes
  useEffect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => {
      const pref = document.documentElement.getAttribute('data-theme-pref') as 'dark' | 'light' | 'system' | null
      if (pref === 'system') applyTheme('system')
    }
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  const handleNavigate = (path: string) => {
    navigate(path, path.startsWith('/settings') ? { state: { returnTo: location.pathname } } : undefined)
  }

  /** Primary nav pages already have sidebar — no redundant "back" chrome */
  const pageShell = (page: React.ReactNode) => (
    <div className="page-shell">{page}</div>
  )

  const handleRestartDaemon = async () => {
    setDaemonHardFail(null)
    setDiagHint('')
    if (window.electronAPI) await window.electronAPI.restartDaemon()
  }

  const handleCopyDiagnostics = async () => {
    setDiagBusy(true)
    setDiagHint('')
    try {
      const pack = await api.getDiagnostics()
      await navigator.clipboard.writeText(JSON.stringify(pack, null, 2))
      setDiagHint(t('errors.diagnostics_copied', 'Diagnostics copied to clipboard'))
    } catch {
      setDiagHint(t('errors.diagnostics_failed', 'Could not copy diagnostics'))
    } finally {
      setDiagBusy(false)
      setTimeout(() => setDiagHint(''), 4000)
    }
  }

  useEffect(() => {
    if (!window.electronAPI) return
    const handleAction = (action: string) => {
      if (action === 'toggle_subtitle') window.electronAPI?.toggleSubtitleWindow()
      else if (['toggle_receive', 'toggle_send', 'toggle_all'].includes(action)) sendCommand({ command: action })
    }
    const unsubTray = window.electronAPI.onTrayAction(handleAction)
    const unsubHotkey = window.electronAPI.onHotkeyAction(handleAction)
    const unsubCapsule = window.electronAPI.onRecordingCapsuleAction?.((action) => {
      if (action === 'stop_all') {
        activeAlertReasonRef.current = null
        activeAlertStartedAtRef.current = null
        setSafetyAlert(null)
        sendCommand({ command: 'stop_all' })
      }
    })
    const unsubPowerStop = window.electronAPI.onSystemPowerStop?.(() => {
      activeAlertReasonRef.current = null
      activeAlertStartedAtRef.current = null
      sendCommand({ command: 'stop_all' })
      setSafetyAlert({
        mode: 'stopped',
        reason: 'system_lock',
        offlineMode: offlineModeRef.current,
        thresholdMinutes: 0,
      })
    })
    const unsubFail = window.electronAPI.onDaemonFailed?.((info) => {
      setDaemonHardFail(info.message)
      setConnected(false)
    })
    return () => {
      unsubTray()
      unsubHotkey()
      unsubCapsule?.()
      unsubPowerStop?.()
      unsubFail?.()
    }
  }, [sendCommand])

  const toggleSubtitleSplitView = useCallback(() => setSubtitleSplitView(open => !open), [])
  const consoleRouteProps = {
    sendCommand,
    onCopyProgress: markSubtitlesCopied,
    onRetryTranslation: retrySubtitleTranslation,
    subtitleSplitView,
    onToggleSubtitleSplitView: toggleSubtitleSplitView,
    privateSwitchNonce,
  }

  return (
    <div className="app">
      <TitleBar />
      <div className="app-body">
        {!isSettingsWorkspace && <Sidebar
          currentPath={location.pathname}
          onNavigate={handleNavigate}
          connected={connected}
          onRestartDaemon={handleRestartDaemon}
          showLabels={showSidebarLabels}
          onOpenUsageNotice={() => setUsageNoticeMode('review')}
        />}
        <main className={`main-area ${location.pathname === '/' || location.pathname === '/send' ? 'main-area--console' : ''}`}>
          <AppUpdateNotice busy={
            showOnboarding || Boolean(usageNoticeMode) || startupNoticeOpen || Boolean(safetyAlert) || isAppBusy
          } />
          {(!connected || daemonHardFail) && (
            <div className={`conn-banner ${daemonHardFail ? 'conn-banner--danger' : ''}`} role="alert">
              <div className="conn-banner-text">
                <strong>
                  {daemonHardFail
                    ? t('errors.engine_crashed', 'Local engine stopped')
                    : t('errors.engine_disconnected', 'Engine disconnected')}
                </strong>
                <span>
                  {daemonHardFail
                    || t('errors.engine_disconnected_hint', 'Realtime translation needs the local engine. Retry or restart the app.')}
                  {diagHint ? ` · ${diagHint}` : ''}
                </span>
              </div>
              <div className="conn-banner-actions">
                <button
                  type="button"
                  className="conn-retry conn-retry--ghost"
                  disabled={diagBusy}
                  onClick={() => void handleCopyDiagnostics()}
                >
                  {diagBusy
                    ? '…'
                    : t('errors.action_diagnostics', 'Copy diagnostics')}
                </button>
                <button type="button" className="conn-retry" onClick={() => void handleRestartDaemon()}>
                  {t('errors.reconnect', 'Reconnect')}
                </button>
              </div>
            </div>
          )}
          <Routes>
            <Route path="/" element={<ConsoleRoute {...consoleRouteProps} streamType="receive" />} />
            <Route path="/send" element={<ConsoleRoute {...consoleRouteProps} streamType="send" />} />
            <Route path="/recordings" element={pageShell(<RecordingsPage />)} />
            <Route path="/glossary" element={pageShell(<GlossaryPage />)} />
            <Route path="/phrases" element={pageShell(<PhrasesPage />)} />
            <Route path="/history" element={pageShell(<HistoryPage />)} />
            <Route path="/stats" element={pageShell(<StatsPage />)} />
            <Route path="/settings" element={<SettingsPage />} />
            {/* /billing is a legacy alias from the pre-BYO build; BYO has no
                billing surface, so it resolves to the support page. */}
            <Route path="/billing" element={<Navigate to="/support" replace />} />
            <Route path="/support" element={pageShell(<ByoSupportPage />)} />
          </Routes>
        </main>
      </div>
      {showOnboarding && usageNoticeMode !== 'mandatory' && (
        <OnboardingFlow
          onComplete={() => {
            setShowOnboarding(false)
            api.getSettings()
              .then((data) => setStartupOfflineMode(Boolean(data.offline_mode)))
              .catch(() => {})
          }}
        />
      )}
      {startupNoticeOpen && !showOnboarding && usageNoticeMode !== 'mandatory' && (
        <StartupPrivacyNoticeModal
          open
          offlineMode={startupOfflineMode}
          onClose={() => setStartupNoticeOpen(false)}
          onSwitchPrivate={() => {
            setStartupNoticeOpen(false)
            const onConsole = location.pathname === '/' || location.pathname === '/send'
            if (!onConsole) navigate('/')
            setPrivateSwitchNonce((n) => n + 1)
          }}
        />
      )}
      <UsageNoticeModal
        open={usageNoticeMode !== null}
        mode={usageNoticeMode || 'review'}
        appVersion={APP_VERSION}
        previousVersion={previousNoticeVersion}
        onAcknowledge={async () => {
          await api.updateSettings({
            acknowledged_notice_app_version: APP_VERSION,
            acknowledged_notice_revision: USAGE_NOTICE_REVISION,
            acknowledged_notice_at: new Date().toISOString(),
          })
          setPreviousNoticeVersion(APP_VERSION)
          setUsageNoticeMode(null)
        }}
        onCloseReview={() => setUsageNoticeMode(null)}
      />
      <RecordingSafetyModal
        alert={safetyAlert}
        onStopNow={() => {
          activeAlertReasonRef.current = null
          activeAlertStartedAtRef.current = null
          setSafetyAlert(null)
          sendCommand({ command: 'stop_all' })
        }}
        onContinue={() => {
          const now = Date.now()
          lastActivityAtRef.current = now
          if (safetyAlert?.reason === 'cloud_duration') {
            lastCloudConfirmAtRef.current = now
          }
          activeAlertReasonRef.current = null
          activeAlertStartedAtRef.current = null
          setSafetyAlert(null)
        }}
        onStopAndSwitchPrivate={() => {
          activeAlertReasonRef.current = null
          activeAlertStartedAtRef.current = null
          setSafetyAlert(null)
          if (streamStatus.receive.running || streamStatus.send.running) {
            pendingPrivateSwitchAfterStopRef.current = true
            sendCommand({ command: 'stop_all' })
          } else {
            const onConsole = location.pathname === '/' || location.pathname === '/send'
            if (!onConsole) navigate('/')
            setPrivateSwitchNonce((n) => n + 1)
          }
        }}
        onDismissStopped={() => setSafetyAlert(null)}
      />
    </div>
  )
}

import { ErrorBoundary } from './components/ErrorBoundary'
import { OnboardingFlow } from './components/OnboardingFlow'
import { FeedbackProvider, useFeedback } from './components/AppFeedback'
import { AboutDialog } from './components/AboutDialog'
import { I18nProvider, useTranslation, Locale } from './i18n'
import { SubtitleWindowPage } from './pages/SubtitleWindowPage'
import { RecordingCapsulePage } from './pages/RecordingCapsulePage'

const AppContent: React.FC = () => {
  const location = useLocation()
  const isSubtitle = Boolean(matchPath('/subtitle', location.pathname))
  const isPhrasesPopout = Boolean(matchPath('/phrases-popout', location.pathname))
  const isRecordingCapsule = Boolean(matchPath('/recording-capsule', location.pathname))

  if (isSubtitle) {
    return (
      <Routes>
        <Route path="/subtitle" element={<SubtitleWindowPage />} />
      </Routes>
    )
  }
  if (isPhrasesPopout) {
    return (
      <Routes>
        <Route path="/phrases-popout" element={<PhrasesPage popout />} />
      </Routes>
    )
  }
  if (isRecordingCapsule) {
    return (
      <Routes>
        <Route path="/recording-capsule" element={<RecordingCapsulePage />} />
      </Routes>
    )
  }

  return <AppShell />
}

const LocalizedErrorBoundary: React.FC<{ children: ReactNode }> = ({ children }) => {
  const { t } = useTranslation()
  return <ErrorBoundary t={t}>{children}</ErrorBoundary>
}

const appRouter = createHashRouter([{
  path: '*', element: <LocalizedErrorBoundary><AppContent /></LocalizedErrorBoundary>,
}])

const App: React.FC = () => (
  <I18nProvider>
    <LocalizedErrorBoundary>
      <FeedbackProvider>
        <RouterProvider router={appRouter} />
      </FeedbackProvider>
    </LocalizedErrorBoundary>
  </I18nProvider>
)

export default App
