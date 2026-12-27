/**
 * TranscribePro Desktop - Settings page
 *
 * Appearance, services, recognition, translation, voice, subtitles, data and updates.
 * All changes synced to Python daemon via REST API
 */

import React, { useState, useEffect, useRef } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../api/client'
import type { AppSettings, ProviderModelType, ProviderProfile } from '../types'
import { useTranslation } from '../i18n'
import { languageOptions, colorOptions } from '../shared/constants'
import { applyTheme } from '../shared/theme'
import { APP_VERSION } from '../shared/product'
import { PROVIDER_PRESETS, isLiveSpeechModel, type ProviderPreset } from '../shared/providerPresets'
import { CloseIcon, CheckCircleIcon } from '../components/Icons'
import { SettingsSection } from '../components/SettingsSection'
import { GoogleTtsSetup } from '../components/GoogleTtsSetup'
import { GeminiLiveSettings } from '../components/GeminiLiveSettings'
import { QuickCloudSetupCard } from '../components/QuickCloudSetupCard'
import { ProviderBrandIcon } from '../components/ProviderBrandIcon'
import { ProviderModelPicker } from '../components/ProviderModelPicker'
import { ProviderSidebar } from '../components/ProviderSidebar'
import { SubtitleSettingsPreview } from '../components/SubtitleSettingsPreview'
import { useFeedback } from '../components/AppFeedback'
import { normalizeSubtitleMode } from '../shared/subtitleMode'
import { useSettingsLeaveGuard } from '../hooks/useSettingsLeaveGuard'
import {
  getVisibleSettingsTabs,
  isGeminiLiveHidingLegacyTabs,
  resolveActiveSettingsTab,
  type SettingsTabKey,
} from '../shared/settingsVisibility'

type TabKey = SettingsTabKey

/** Settings for user-provided services and local engines. */
const APP_TABS: { key: TabKey; labelKey: string }[] = [
  { key: 'general', labelKey: 'settings.tab.general' },
  { key: 'api', labelKey: 'settings.tab.api' },
  { key: 'mt', labelKey: 'settings.tab.mt' },
  { key: 'asr', labelKey: 'settings.tab.asr' },
  { key: 'tts', labelKey: 'settings.tab.tts' },
  { key: 'subtitle', labelKey: 'settings.tab.subtitle' },
  { key: 'data', labelKey: 'settings.tab.data' },
  { key: 'advanced', labelKey: 'settings.tab.advanced' },
]

interface SettingsPageProps {
  // for future use
}

export const SettingsPage: React.FC<SettingsPageProps> = () => {
  const navigate = useNavigate()
  const location = useLocation()
  const returnTo = ['/', '/send', '/history', '/glossary', '/recordings', '/stats', '/support'].includes(location.state?.returnTo)
    ? location.state.returnTo : '/'
  const [searchParams] = useSearchParams()
  const { t, setLocale } = useTranslation()
  const [settings, setSettings] = useState<AppSettings | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [activeTab, setActiveTab] = useState<TabKey>('general')
  const hideLegacySpeechTabs = isGeminiLiveHidingLegacyTabs(settings)
  const visibleTabs = getVisibleSettingsTabs(APP_TABS, settings)
  const [googleTtsUsage, setGoogleTtsUsage] = useState<Awaited<ReturnType<typeof api.getGoogleTtsUsage>> | null>(null)
  const [previewBusy, setPreviewBusy] = useState(false)
  const stopTtsPreview = useRef<(() => void) | null>(null)
  const [message, setMessageText] = useState('')
  const [messageKind, setMessageKind] = useState<'info' | 'success' | 'error'>('info')
  const setMessage = (text: string, kind: 'info' | 'success' | 'error' = 'info') => {
    setMessageText(text)
    setMessageKind(kind)
  }
  // Local button-level state for the "Save profile" button. The user
  // explicitly asked to keep all feedback in the button itself — no
  // toasts, no inline page banner.
  const [saveStatus, setSaveStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle')
  const [saveError, setSaveError] = useState('')
  const [selectedProviderId, setSelectedProviderId] = useState('')
  const [diagBusy, setDiagBusy] = useState(false)
  const [updateBusy, setUpdateBusy] = useState(false)
  const [appUpdate, setAppUpdate] = useState<{ event: string; message?: string; version?: string; percent?: number } | null>(null)
  useEffect(() => {
    let active = true
    let receivedEvent = false
    const unsubscribe = window.electronAPI?.onAppUpdateStatus?.(payload => {
      receivedEvent = true
      if (active) setAppUpdate(payload)
    })
    void window.electronAPI?.getAppUpdateStatus?.().then(payload => {
      if (active && !receivedEvent) setAppUpdate(payload)
    }).catch(() => {})
    return () => { active = false; unsubscribe?.() }
  }, [])
  const [updateInfo, setUpdateInfo] = useState<{
    configured: boolean
    update_available: boolean
    current_version: string
    version: string | null
    url: string
    changelog: string
    message: string
  } | null>(null)
  /** Local draft for Groq keys (server never returns raw secrets) */
  const [groqDraftKeys, setGroqDraftKeys] = useState<string[]>([''])
  const [groqReveal, setGroqReveal] = useState<boolean[]>([false])
  const [groqDirty, setGroqDirty] = useState(false)
  const groqDraftRef = useRef<string[]>([''])
  const [ollamaStatus, setOllamaStatus] = useState<string | null>(null)
  const [checkingOllama, setCheckingOllama] = useState(false)
  const [showOllamaAdvanced, setShowOllamaAdvanced] = useState(false)
  const [addingModelType, setAddingModelType] = useState<ProviderModelType | null>(null)
  const [modelNameDraft, setModelNameDraft] = useState('')
  const [editingModelId, setEditingModelId] = useState<string | null>(null)
  const [editingModelName, setEditingModelName] = useState('')
  const [editingModelType, setEditingModelType] = useState<ProviderModelType>('text')
  const [providerDraftDirty, setProviderDraftDirty] = useState(false)
  const [providerTests, setProviderTests] = useState<Record<string, 'verified' | 'failed'>>({})
  const [discoveredModels, setDiscoveredModels] = useState<string[]>([])
  const [fetchingModels, setFetchingModels] = useState(false)
  const providerTestRevision = useRef(0)

  useEffect(() => {
    setDiscoveredModels([])
  }, [selectedProviderId])
  const pageRef = useRef<HTMLDivElement | null>(null)
  const failoverMenuRef = useRef<HTMLDetailsElement | null>(null)

  useEffect(() => {
    const closeFailoverMenu = (event: PointerEvent) => {
      const menu = failoverMenuRef.current
      if (menu?.open && event.target instanceof Node && !menu.contains(event.target)) {
        menu.open = false
      }
    }
    document.addEventListener('pointerdown', closeFailoverMenu)
    return () => document.removeEventListener('pointerdown', closeFailoverMenu)
  }, [])

  const setGroqDraft = (keys: string[]) => {
    const next = keys.length ? keys : ['']
    groqDraftRef.current = next
    setGroqDraftKeys(next)
  }

  const hydrateGroqDraft = (s: AppSettings) => {
    const storedCount = Math.max(1, Number(s.groq_api_key_count || 0) || (s.has_groq_api_key ? 1 : 0) || 1)
    // Empty drafts = "type to replace"; stored keys stay server-side until save.
    setGroqDraft(Array.from({ length: storedCount }, () => ''))
    setGroqReveal(Array.from({ length: storedCount }, () => false))
    setGroqDirty(false)
  }

  useEffect(() => {
    api.getSettings().then((s) => {
      setSettings(s)
      setSelectedProviderId(s.text_provider_profile || s.provider_profiles?.[0]?.id || '')
      setLoading(false)
    }).catch(() => setLoading(false))
  }, [])

  const googleTtsSelected = settings?.tts_engine === 'google'
  useEffect(() => {
    if (activeTab !== 'tts' || !googleTtsSelected || saving) return
    let active = true
    const refresh = () => {
      void api.getGoogleTtsUsage().then((usage) => {
        if (active) setGoogleTtsUsage(usage)
      }).catch(() => {
        if (active) setGoogleTtsUsage(null)
      })
    }
    refresh()
    const timer = window.setInterval(refresh, 5000)
    return () => { active = false; window.clearInterval(timer) }
  }, [activeTab, googleTtsSelected, saving])

  // Deep-link: /settings?tab=api|asr|mt|tts|subtitle|advanced
  useEffect(() => {
    const tab = (searchParams.get('tab') || '').toLowerCase() as TabKey
    if (!APP_TABS.some((item) => item.key === tab)) return
    setActiveTab(resolveActiveSettingsTab(tab, settings))
  }, [searchParams, hideLegacySpeechTabs])

  useEffect(() => {
    const resolved = resolveActiveSettingsTab(activeTab, settings)
    if (resolved !== activeTab) {
      setActiveTab(resolved)
    }
  }, [hideLegacySpeechTabs, activeTab])

  // When the profile section becomes dirty again, clear any lingering
  // "Saved" badge on the button so the user knows the previous save
  // result no longer reflects the current state.
  useEffect(() => {
    if (providerDraftDirty && saveStatus === 'saved') {
      setSaveStatus('idle')
    }
  }, [providerDraftDirty])

  const { toast, confirm } = useFeedback()

  useEffect(() => {
    setMessage('')
    pageRef.current?.closest('.main-area')?.scrollTo({ top: 0 })
    // The web preview scrolls the document; the desktop has its own scroll container.
    if (!pageRef.current?.closest('.main-area')) window.scrollTo({ top: 0 })
  }, [activeTab])
  useEffect(() => () => { stopTtsPreview.current?.() }, [])

  const editingModel = settings?.provider_profiles?.find((profile) => profile.id === selectedProviderId)
    ?.models?.find((model) => model.id === editingModelId)
  const modelDraftDirty = Boolean(addingModelType && modelNameDraft.trim())
    || Boolean(editingModel && (editingModelName !== editingModel.name || editingModelType !== editingModel.type))
  useSettingsLeaveGuard(providerDraftDirty || groqDirty || modelDraftDirty)

  const copyDiagnostics = async () => {
    setDiagBusy(true)
    try {
      const pack = await api.getDiagnostics()
      const text = JSON.stringify(pack, null, 2)
      await navigator.clipboard.writeText(text)
      const msg = t('settings.advanced.diagnostics_copied', 'Diagnostics copied (secrets redacted)')
      setMessage(msg)
      toast(msg, 'success')
    } catch {
      const msg = t('settings.advanced.diagnostics_failed', 'Could not build diagnostics')
      setMessage(msg, 'error')
      toast(msg, 'error')
    }
    setDiagBusy(false)
    setTimeout(() => setMessage(''), 4000)
  }

  const downloadDiagnostics = async () => {
    setDiagBusy(true)
    try {
      const blob = await api.downloadDiagnostics()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `transcribepro-diagnostics-${new Date().toISOString().slice(0, 10)}.json`
      a.click()
      URL.revokeObjectURL(url)
      const msg = t('settings.advanced.diagnostics_downloaded', 'Diagnostics file downloaded')
      setMessage(msg)
      toast(msg, 'success')
    } catch {
      const msg = t('settings.advanced.diagnostics_failed', 'Could not build diagnostics')
      setMessage(msg, 'error')
      toast(msg, 'error')
    }
    setDiagBusy(false)
    setTimeout(() => setMessage(''), 4000)
  }

  const openLogsFolder = async () => {
    try {
      // Ensures server creates the directory if missing (dev Temp userData starts empty).
      const paths = await api.getDataPaths()
      const target = paths.logs?.path || paths.root
      if (!target) {
        toast(t('settings.advanced.logs_open_failed', 'Could not open logs folder'), 'error')
        return
      }
      if (window.electronAPI?.openPath) {
        const res = await window.electronAPI.openPath(target)
        if (res && res.ok === false) {
          // Fallback: copy path so user can still navigate manually
          try { await navigator.clipboard.writeText(target) } catch { /* ignore */ }
          toast(
            t(
              'settings.advanced.logs_open_failed_copy',
              'Could not open folder (may be empty/missing). Path copied: {path}',
              { path: target },
            ),
            'error',
          )
          return
        }
        toast(t('settings.advanced.logs_opened', 'Logs folder opened'), 'success')
      } else {
        await navigator.clipboard.writeText(target)
        toast(t('settings.advanced.logs_path_copied', 'Logs path copied'), 'info')
      }
    } catch (err: any) {
      toast(err?.message || t('settings.advanced.logs_open_failed', 'Could not open logs folder'), 'error')
    }
  }

  const clearLocalData = async () => {
    const ok = await confirm({
      title: t('settings.advanced.clear_data_title', 'Clear local data'),
      message: t(
        'settings.advanced.clear_data_confirm',
        'Delete history, recordings, stats and translation cache on this PC?\n\nAPI keys, settings, glossary and downloaded models are kept.',
      ),
      danger: true,
      confirmLabel: t('settings.advanced.clear_data_btn', 'Clear data'),
    })
    if (!ok) return
    setDiagBusy(true)
    try {
      const res = await api.clearLocalData({
        history: true,
        recordings: true,
        stats: true,
        cache: true,
      })
      if (res.history) {
        try {
          localStorage.removeItem('transcribepro.sessionBriefs.v1')
          localStorage.removeItem('transcribepro.sessionSummaries.v1')
          localStorage.removeItem('transcribepro.sessionReviewedActions.v1')
        } catch { /* ignore */ }
      }
      const msg =
        res.status === 'ok'
          ? t(
              'settings.advanced.clear_data_ok',
              'Local data cleared ({n} recording files removed).',
              { n: res.recordings_deleted },
            )
          : t(
              'settings.advanced.clear_data_partial',
              'Partial clear — some items failed. Check diagnostics.',
            )
      setMessage(msg, res.status === 'ok' ? 'success' : 'error')
      toast(msg, res.status === 'ok' ? 'success' : 'error')
      window.dispatchEvent(new CustomEvent('history-reload'))
    } catch (err: any) {
      const msg = err?.message || t('settings.advanced.clear_data_failed', 'Could not clear local data')
      setMessage(msg, 'error')
      toast(msg, 'error')
    }
    setDiagBusy(false)
    setTimeout(() => setMessage(''), 5000)
  }

  const applyHotkeysFromSettings = (s: AppSettings) => {
    if (!window.electronAPI?.reloadHotkeysFromSettings && !window.electronAPI?.updateHotkeyBindings) return
    // Prefer re-read from disk (same path daemon just wrote).
    if (window.electronAPI.reloadHotkeysFromSettings) {
      void window.electronAPI.reloadHotkeysFromSettings()
      return
    }
    const toElectron = (pythonKey: string): string | null => {
      const parts = String(pythonKey || '').toLowerCase().split('+').map((p) => p.trim()).filter(Boolean)
      if (parts.length === 0) return null
      const KEY_RE = /^[a-z0-9]$|^f([1-9]|1\d|2[0-4])$|^(tab|enter|escape|backspace|delete|insert|home|end|pageup|pagedown|up|down|left|right|numlock|capslock|printscreen|scrolllock|pause|num0|num1|num2|num3|num4|num5|num6|num7|num8|num9|numdec|numadd|numsub|nummult|numdiv|minus|plus|equal|comma|period|slash|backslash|semicolon|quote|backquote|bracketleft|bracketright)$/
      const mapped: string[] = []
      for (const raw of parts) {
        let mappedPart: string
        if (raw === 'ctrl') mappedPart = 'CommandOrControl'
        else if (raw === 'shift') mappedPart = 'Shift'
        else if (raw === 'alt') mappedPart = 'Alt'
        else if (raw === 'space') mappedPart = 'Space'
        else if (raw === 'cmd') mappedPart = 'CommandOrControl'
        else if (raw === 'super' || raw === 'meta' || raw === 'win') return null
        else if (KEY_RE.test(raw)) {
          mappedPart = raw.charAt(0).toUpperCase() + raw.slice(1)
        } else return null
        mapped.push(mappedPart)
      }
      const last = mapped[mapped.length - 1]
      if (last === 'CommandOrControl' || last === 'Shift' || last === 'Alt') return null
      return mapped.join('+')
    }
    const map: { key: keyof AppSettings; action: string; description: string }[] = [
      { key: 'hotkey_toggle_receive', action: 'toggle_receive', description: 'Toggle receive' },
      { key: 'hotkey_toggle_send', action: 'toggle_send', description: 'Toggle microphone captions' },
      { key: 'hotkey_toggle_subtitle', action: 'toggle_subtitle', description: 'Toggle floating subtitles' },
      { key: 'hotkey_toggle_all', action: 'toggle_all', description: 'Toggle all translation' },
    ]
    const bindings = map
      .map((m) => {
        const raw = String((s as any)[m.key] || '').trim()
        if (!raw) return null
        const accelerator = toElectron(raw)
        if (!accelerator) return null
        return { accelerator, action: m.action, description: m.description }
      })
      .filter(Boolean) as { accelerator: string; action: string; description: string }[]
    if (bindings.length) void window.electronAPI.updateHotkeyBindings(bindings)
  }

  const update = async <K extends keyof AppSettings>(key: K, value: AppSettings[K]) => {
    if (!settings) return
    const leavingOfflineMode =
      (key === 'mt_engine' && value === 'auto')
      || (key === 'live_speech_mode' && value === 'gemini_live')
      || (key === 'asr_engine' && value === 'custom_openai')
      || (key === 'tts_engine' && (value === 'openai' || value === 'google'))
    const next = {
      ...settings,
      [key]: value,
      ...(leavingOfflineMode ? { offline_mode: false } : {}),
    }
    // Offline mode pins local engines in the UI immediately.
    if (key === 'offline_mode' && value === true) {
      next.asr_engine = 'local'
      next.mt_engine = 'local_ollama'
      next.tts_engine = 'local'
      next.live_speech_mode = 'pipeline'
    }
    setSettings(next)
    setSaving(true)
    try {
      const payload: Partial<AppSettings> =
        key === 'offline_mode' && value === true
          ? {
              offline_mode: true,
              asr_engine: 'local',
              mt_engine: 'local_ollama',
              tts_engine: 'local',
            }
          : leavingOfflineMode
            ? { [key]: value, offline_mode: false }
            : { [key]: value }
      const res = await api.updateSettings(payload as any)
      // Server may echo pinned offline engines.
      if (res && typeof res === 'object') {
        const echoed = res as Partial<AppSettings>
        if (echoed.asr_engine || echoed.mt_engine || echoed.tts_engine || typeof echoed.offline_mode === 'boolean') {
          setSettings((prev) => (prev ? { ...prev, ...echoed } : prev))
        }
        if (typeof echoed.offline_mode === 'boolean') {
          window.dispatchEvent(new CustomEvent('offline-mode-change', { detail: echoed.offline_mode }))
        }
      }
      setMessage(t('settings.saved', 'Saved'), 'success')
      if (key === 'sidebar_show_labels') {
        window.dispatchEvent(new CustomEvent('sidebar-labels-change', { detail: value }))
      }
      if (
        key === 'safety_capsule_enabled'
        || key === 'safety_cloud_silence_minutes'
        || key === 'safety_private_silence_minutes'
        || key === 'safety_cloud_confirm_minutes'
      ) {
        window.dispatchEvent(new CustomEvent('safety-settings-change', {
          detail: {
            ...(key === 'safety_capsule_enabled' ? { capsuleEnabled: Boolean(value) } : {}),
            ...(key === 'safety_cloud_silence_minutes' ? { cloudSilenceMinutes: Number(value) } : {}),
            ...(key === 'safety_private_silence_minutes' ? { privateSilenceMinutes: Number(value) } : {}),
            ...(key === 'safety_cloud_confirm_minutes' ? { cloudConfirmMinutes: Number(value) } : {}),
          },
        }))
      }
      if (key === 'asr_live_captions') {
        // Apply the change to the running pipeline without a restart.
        // App.tsx listens for this event and forwards it as a WS command.
        window.dispatchEvent(new CustomEvent('live-captions-toggle', { detail: !!value }))
      }
      if (key === 'app_language') {
        const allowed = ['zh', 'en', 'ja', 'ko', 'fr', 'es']
        if (allowed.includes(value as string)) {
          setLocale(value as any)
          setMessage('')
        }
      }
      // Forward the slim set of settings the floating subtitle window
      // cares about. App.tsx relays it to the child window via IPC.
      const subtitleKeys: (keyof AppSettings)[] = [
        'subtitle_mode',
        'subtitle_floating_font_size',
        'subtitle_color',
        'subtitle_opacity',
      ]
      if (subtitleKeys.includes(key as any)) {
        window.dispatchEvent(
          new CustomEvent('subtitle-settings-change', { detail: { [key]: value } })
        )
      }
      if (key === 'app_theme') {
        applyTheme(value as 'dark' | 'light' | 'system')
      }
      if (String(key).startsWith('hotkey_')) {
        applyHotkeysFromSettings({ ...next, ...(res as any) })
      }
    } catch (exc: any) {
      const detail = String(exc?.message || '').trim()
      const msg = detail
        ? t('settings.save_failed_with_reason', 'Save failed: {reason}', { reason: detail })
        : t('settings.save_failed', 'Save failed')
      setMessage(msg, 'error')
    }
    setSaving(false)
    setTimeout(() => setMessage(''), 2000)
  }

  const updateLocal = <K extends keyof AppSettings>(key: K, value: AppSettings[K]) => {
    if (settings) setSettings({ ...settings, [key]: value })
  }

  const updateTextProvider = async (value: string) => {
    if (!settings) return
    const textModelId = (settings.provider_profiles || []).find((profile) => profile.id === value)?.models
      ?.find((model) => model.type === 'text')?.id || ''
    const updates = {
      api_provider: 'custom_openai' as const,
      text_provider_profile: value,
      text_model_id: textModelId,
      asr_provider_profile: settings.asr_provider_profile || value,
      // Keep local ASR if already selected; only default cloud engine when not local.
      ...(settings.asr_engine === 'local' ? {} : { asr_engine: 'custom_openai' as const }),
    }
    setSettings({ ...settings, ...updates })
    setSaving(true)
    try {
      await api.updateSettings(updates)
      setMessage(t('settings.saved', 'Saved'), 'success')
    } catch (exc: any) {
      const detail = String(exc?.message || '').trim()
      const msg = detail
        ? t('settings.save_failed_with_reason', 'Save failed: {reason}', { reason: detail })
        : t('settings.save_failed', 'Save failed')
      setMessage(msg, 'error')
    }
    setSaving(false)
    setTimeout(() => setMessage(''), 2000)
  }

  /** TTS preview: synthesize and play audio */
  const playTtsPreview = async (s: AppSettings) => {
    stopTtsPreview.current?.()
    setPreviewBusy(true)
    try {
      const voice = s.tts_engine === 'edge'
        ? s.tts_voice_edge
        : s.tts_engine === 'openai'
          ? s.tts_openai_voice
          : s.tts_engine === 'sherpa'
            ? (s.tts_sherpa_voice || 'female')
            : undefined
      const language = s.tts_engine === 'google'
        ? 'fr'
        : s.tts_engine === 'edge'
          ? ((voice || '').startsWith('pt-PT') ? 'pt-PT' : (voice || '').startsWith('pt-BR') ? 'pt-BR' : (voice || '').split('-')[0])
          : s.tts_engine === 'sherpa'
            ? ((voice || '').startsWith('pt_pt_') ? 'pt-PT' : (voice || '').startsWith('pt_br_') ? 'pt-BR' : (s.last_send_target_lang || 'pt-PT'))
            : s.last_send_target_lang || 'en'
      const samples: Record<string, string> = {
        zh: '你好，这是 TranscribePro 的语音试听。',
        en: 'Hello, this is a TranscribePro voice preview.',
        fr: 'Bonjour, ceci est un aperçu vocal de TranscribePro.',
        pt: 'Olá, esta é uma pré-visualização de voz do TranscribePro.',
        'pt-PT': 'Olá, esta é uma pré-visualização de voz do TranscribePro.',
        'pt-BR': 'Olá, esta é uma pré-visualização de voz do TranscribePro.',
        ja: 'こんにちは。TranscribePro の音声テストです。',
        ko: '안녕하세요. TranscribePro 음성 테스트입니다.',
      }
      const sample = s.tts_engine === 'google'
        ? "Bonjour, merci d'avoir pris le temps de venir. Est-ce qu'on peut en parler demain matin ?"
        : samples[language] || samples[language.split('-')[0]] || '1, 2, 3.'
      const preview = await api.ttsPreview(sample, voice, language, s.tts_engine)
      const blob = new Blob([preview.buffer], { type: preview.mime })
      const url = URL.createObjectURL(blob)
      const audio = new Audio(url)
      audio.volume = Math.max(0, Math.min(1, (s.tts_volume ?? 100) / 100))
      audio.muted = s.tts_mute ?? false
      const cleanup = () => {
        audio.pause()
        URL.revokeObjectURL(url)
        if (stopTtsPreview.current === cleanup) stopTtsPreview.current = null
      }
      stopTtsPreview.current = cleanup
      audio.onended = cleanup
      audio.onerror = cleanup
      try {
        await audio.play()
      } catch (error) {
        cleanup()
        throw error
      }
 setMessage('Play...')
    } catch (e: any) {
      setMessage(`Preview failed: ${e.message}`, 'error')
    } finally {
      setPreviewBusy(false)
    }
  }

  const updateGroqKey = (index: number, value: string) => {
    setGroqDirty(true)
    const prev = groqDraftRef.current.length ? [...groqDraftRef.current] : ['']
    while (prev.length <= index) prev.push('')
    prev[index] = value
    setGroqDraft(prev)
  }

  const addGroqKey = () => {
    setGroqDirty(true)
    const prev = groqDraftRef.current.length ? [...groqDraftRef.current] : ['']
    setGroqDraft([...prev, ''])
    setGroqReveal((r) => [...(r.length ? r : prev.map(() => false)), false])
  }

  const removeGroqKey = (index: number) => {
    setGroqDirty(true)
    const prev = groqDraftRef.current.length ? [...groqDraftRef.current] : ['']
    const next = prev.filter((_, i) => i !== index)
    setGroqDraft(next.length ? next : [''])
    setGroqReveal((r) => {
      const nr = r.filter((_, i) => i !== index)
      return nr.length ? nr : [false]
    })
  }

  const toggleGroqReveal = (index: number) => {
    setGroqReveal((prev) => {
      const next = prev.length ? [...prev] : groqDraftRef.current.map(() => false)
      while (next.length <= index) next.push(false)
      next[index] = !next[index]
      return next
    })
  }

  const saveGroqKeys = async () => {
    if (!settings || !groqDirty) return
    const slots = groqDraftRef.current.map((k) => (k || '').trim())
    const filled = slots.filter(Boolean)

    setSaving(true)
    try {
      // If every visible slot has a value → full replace (saves 1..N new keys).
      // If some slots empty → merge (empty keeps already-stored key at that index).
      if (filled.length > 0 && filled.length === slots.length) {
        await api.updateSettings({
          groq_keys_replace: true,
          groq_api_key: filled[0] || '',
          groq_api_keys: filled.slice(1),
        } as any)
      } else {
        await api.updateSettings({
          groq_keys_merge: true,
          groq_key_slots: slots,
        } as any)
      }
      const refreshed = await api.getSettings()
      setSettings(refreshed)
      hydrateGroqDraft(refreshed)
      const count = Number(refreshed.groq_api_key_count || 0)
      setMessage(
        count > 0
          ? t('settings.api.keys_saved_n', 'Saved {n} key(s).', { n: count })
          : t('settings.saved', 'Saved'),
      )
    } catch {
      setMessage(t('settings.save_failed', 'Save failed'))
    }
    setSaving(false)
    setTimeout(() => setMessage(''), 3000)
  }

  // Mark the profile section as having unsaved edits AND reset the
  // Save button back to its idle state. Every editing helper routes
  // through this so the button state stays in sync with reality.
  const markProviderDraftDirty = () => {
    providerTestRevision.current += 1
    setProviderTests({})
    setProviderDraftDirty(true)
    setSaveStatus((current) => (current === 'saved' ? 'idle' : current))
  }

  const updateProviderProfile = (profileId: string, key: keyof ProviderProfile, value: string) => {
    if (!settings) return
    setSettings({
      ...settings,
      provider_profiles: (settings.provider_profiles || []).map((profile) =>
        profile.id === profileId ? { ...profile, [key]: value } : profile,
      ),
    })
    markProviderDraftDirty()
  }

  const addProviderProfile = (preset?: ProviderPreset) => {
    if (!settings) return
    const id = crypto.randomUUID()
    const profile: ProviderProfile = preset
      ? {
          id,
          name: preset.name,
          base_url: preset.base_url,
          api_key: '',
          api_format: preset.api_format,
          text_model: preset.text_model,
          models: [{ id: `${preset.id}-text`, type: 'text' as ProviderModelType, name: preset.text_model }],
        }
      : {
          id,
          name: t('settings.api.new_provider_name', 'New provider'),
          base_url: '',
          api_key: '',
          api_format: 'chat_completions',
          models: [],
        }
    const profiles = [...(settings.provider_profiles || []), profile]
    setSettings({
      ...settings,
      provider_profiles: profiles,
      api_provider: 'custom_openai',
      text_provider_profile: settings.text_provider_profile || id,
      asr_provider_profile: settings.asr_provider_profile || id,
      asr_engine: 'custom_openai',
    })
    setSelectedProviderId(id)
    markProviderDraftDirty()
  }

  const saveProviderProfiles = async () => {
    if (!settings) return
    const revision = providerTestRevision.current
    setSaving(true)
    setSaveStatus('saving')
    setSaveError('')
    try {
      const saved = await api.updateSettings({ provider_profiles: settings.provider_profiles })
      if (revision !== providerTestRevision.current) {
        setSaveStatus('idle')
        setSaving(false)
        return
      }
      const profiles = saved.provider_profiles
      if (profiles) setSettings((current) => current && { ...current, provider_profiles: profiles })
      setProviderDraftDirty(false)
      setSaveStatus('saved')
      setSaving(false)
      // Auto-revert the button back to its idle label after 1.6s so the
      // user can save again without the success state lingering.
      window.setTimeout(() => {
        setSaveStatus((current) => (current === 'saved' ? 'idle' : current))
      }, 1600)
    } catch (exc: any) {
      const detail = String(exc?.message || '').trim()
      setSaveError(detail || t('settings.save_failed', 'Save failed'))
      setSaveStatus('error')
      setSaving(false)
    }
  }

  const removeProviderProfile = (profileId: string) => {
    if (!settings) return
    const profiles = settings.provider_profiles.filter((profile) => profile.id !== profileId)
    setSettings({ ...settings, provider_profiles: profiles })
    setSelectedProviderId(profiles[0]?.id || '')
    markProviderDraftDirty()
  }

  const testProviderProfile = async (profileId: string) => {
    if (providerDraftDirty) {
      const msg = t('settings.api.save_first', 'Save the profile first before testing')
      setMessage(msg)
      toast(msg, 'error')
      return
    }
    setMessage(t('settings.api.testing', 'Testing connection…'))
    const revision = providerTestRevision.current
    try {
      await api.testProvider(profileId)
      if (revision !== providerTestRevision.current) return
      setProviderTests(current => ({ ...current, [profileId]: 'verified' }))
      const ok = t('settings.connection_ok', 'Connection verified')
      setMessage(ok, 'success')
      toast(ok, 'success')
    } catch (exc: any) {
      // Surface the *server* error message so users know what to fix
      if (revision !== providerTestRevision.current) return
      setProviderTests(current => ({ ...current, [profileId]: 'failed' }))
      // (e.g. wrong API key, bad base URL, network down).
      const detail = String(exc?.message || '').trim()
      const msg = detail
        ? t('settings.connection_failed_with_reason', 'Connection failed: {reason}', { reason: detail })
        : t('settings.connection_failed', 'Connection failed')
      setMessage(msg, 'error')
      toast(msg, 'error')
    }
  }

  const isDuplicateModel = (profileId: string, type: ProviderModelType, name: string, exceptId?: string) => {
    const profile = settings?.provider_profiles.find((item) => item.id === profileId)
    const duplicate = profile?.models?.some((model) =>
      model.id !== exceptId && model.type === type && model.name.trim() === name,
    )
    if (duplicate) toast(t('settings.api.model_duplicate', 'This model is already listed for this purpose.'), 'error')
    return duplicate
  }

  const addProviderModelEntry = (profileId: string, modelType: ProviderModelType, rawName: string) => {
    const name = rawName.trim()
    if (!settings || !name || isDuplicateModel(profileId, modelType, name)) return false
    const profiles = (settings.provider_profiles || []).map((profile) => profile.id !== profileId
      ? profile
      : {
          ...profile,
          models: [...(profile.models || []), {
            id: crypto.randomUUID(),
            type: modelType,
            name,
          }],
        })
    setSettings({ ...settings, provider_profiles: profiles })
    markProviderDraftDirty()
    return true
  }

  const addProviderModel = (profileId: string) => {
    if (!addingModelType) return
    if (!addProviderModelEntry(profileId, addingModelType, modelNameDraft)) return
    setAddingModelType(null)
    setModelNameDraft('')
  }

  const fetchSelectedProviderModels = async (profileId: string) => {
    if (providerDraftDirty) {
      const msg = t('settings.api.save_first', 'Save the profile first before testing')
      setMessage(msg)
      toast(msg, 'error')
      return
    }
    setFetchingModels(true)
    try {
      const response = await api.fetchProviderModels(profileId)
      const fetched = response.models || []
      setDiscoveredModels(fetched)
      if (fetched.length === 0) {
        toast(t('settings.api.models_empty', 'No models returned by this provider.'), 'info')
      } else {
        toast(t('settings.api.models_fetched', 'Found {count} models', { count: fetched.length }), 'success')
      }
    } catch (exc: any) {
      const detail = String(exc?.message || '').trim()
      const msg = detail
        ? t('settings.connection_failed_with_reason', 'Connection failed: {reason}', { reason: detail })
        : t('settings.connection_failed', 'Connection failed')
      setMessage(msg, 'error')
      toast(msg, 'error')
    } finally {
      setFetchingModels(false)
    }
  }

  const removeProviderModel = (profileId: string, modelId: string) => {
    if (!settings) return
    const profiles = (settings.provider_profiles || []).map((profile) => profile.id !== profileId
      ? profile
      : { ...profile, models: (profile.models || []).filter((model) => model.id !== modelId) })
    setSettings({ ...settings, provider_profiles: profiles })
    markProviderDraftDirty()
  }

  const saveProviderModelName = (profileId: string, modelId: string) => {
    const name = editingModelName.trim()
    if (!settings || !name || isDuplicateModel(profileId, editingModelType, name, modelId)) return
    const profiles = (settings.provider_profiles || []).map((profile) => profile.id !== profileId
      ? profile
      : {
          ...profile,
          models: (profile.models || []).map((model) => model.id === modelId
            ? { ...model, name, type: editingModelType }
            : model),
        })
    setSettings({ ...settings, provider_profiles: profiles })
    markProviderDraftDirty()
    setEditingModelId(null)
  }

  const testProviderModel = async (profileId: string, modelId: string) => {
    if (providerDraftDirty) {
      const msg = t('settings.api.save_first', 'Save the profile first before testing')
      setMessage(msg)
      toast(msg, 'error')
      return
    }
    setMessage(t('settings.api.testing_model', 'Testing model…'))
    try {
      const result = await api.testProviderModel(profileId, modelId)
      const ok = t('settings.api.model_ok', 'Model available: {model}', { model: result.model })
      setMessage(ok, 'success')
      toast(ok, 'success')
    } catch (exc: any) {
      const detail = String(exc?.message || '').trim()
      const msg = detail
        ? t('settings.api.model_failed_with_reason', 'Model test failed: {reason}', { reason: detail })
        : t('settings.api.model_failed', 'Model test failed')
      setMessage(msg, 'error')
      toast(msg, 'error')
    }
  }

  const checkOllama = async () => {
    setCheckingOllama(true)
    setOllamaStatus(null)
    try {
      const result = await api.checkConnectivity()
      const check = result.checks.find((item) => item.id === 'ollama')
      setOllamaStatus(check?.ok ? t('settings.mt.ollama_ready', 'Ollama ready') : t('settings.mt.ollama_not_found', 'Ollama not detected: install, start Ollama, and pull the model.'))
    } catch {
      setOllamaStatus(t('settings.mt.ollama_check_failed', 'Cannot detect Ollama. Make sure it is running on this machine.'))
    } finally {
      setCheckingOllama(false)
    }
  }

  if (loading) return <div className="page-loading">{t('settings.loading', 'Loading settings...')}</div>
  if (!settings) return <div className="page-error">{t('settings.load_error', 'Cannot load settings. Checking daemon…')}</div>

  const selectedProvider = (settings.provider_profiles || []).find(
    (profile) => profile.id === selectedProviderId,
  ) || settings.provider_profiles?.[0]

  const renderTab = () => {
    switch (activeTab) {
      /* ==================== General ==================== */
      case 'general':
        return (
          <div className="s-group s-group--stack">
            <SettingsSection
              title={t('settings.general.theme_title', 'App Theme')}
              description={t('settings.general.appearance_desc', 'Look and feel of the workspace.')}
            >
              <label className="srow">
                <span className="slabel">{t('settings.general.theme_label', 'Theme')}</span>
                <select value={settings.app_theme} onChange={(e) => update('app_theme', e.target.value as any)}>
                  <option value="dark">{t('settings.general.theme_dark', 'Dark')}</option>
                  <option value="light">{t('settings.general.theme_light', 'Light')}</option>
                  <option value="system">{t('settings.general.theme_system', 'System')}</option>
                </select>
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.general.lang_label', 'Language')}</span>
                <select value={settings.app_language || 'zh'} onChange={(e) => update('app_language', e.target.value)}>
                  <option value="zh">{t('settings.lang_zh', '简体中文')}</option>
                  <option value="en">English</option>
                  <option value="ja">{t('settings.lang_ja', '日本語')}</option>
                  <option value="ko">한국어</option>
                  <option value="fr">Français</option>
                  <option value="es">{t('settings.lang_es', 'Español')}</option>
                </select>
              </label>
            </SettingsSection>
            <SettingsSection title={t('settings.general.behavior_title', 'Behavior')}>
              <label className="srow">
                <span className="slabel">{t('settings.general.remember_lang', 'Remember language selection')}</span>
                <input type="checkbox" checked={settings.remember_language ?? true} onChange={(e) => update('remember_language', e.target.checked)} />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.general.sidebar_labels', 'Show sidebar labels')}</span>
                <input type="checkbox" checked={settings.sidebar_show_labels ?? false} onChange={(e) => update('sidebar_show_labels', e.target.checked)} />
              </label>
            </SettingsSection>
            <SettingsSection
              title={t('settings.safety.title', 'Recording Safety Guard')}
              description={t('settings.safety.desc', 'Prevents accidental Cloud upload when you forget to stop after a call.')}
            >
              <label className="srow">
                <span className="slabel">{t('settings.safety.capsule', 'Floating desktop Stop capsule while active')}</span>
                <input
                  type="checkbox"
                  checked={settings.safety_capsule_enabled ?? true}
                  onChange={(e) => update('safety_capsule_enabled', e.target.checked)}
                />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.safety.chinese_guard', 'Auto-stop Cloud Receive if internal Chinese speech is detected')}</span>
                <input
                  type="checkbox"
                  checked={settings.receive_chinese_privacy_guard ?? true}
                  onChange={(e) => update('receive_chinese_privacy_guard', e.target.checked)}
                />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.safety.cloud_silence', 'Cloud Mode silence auto-stop')}</span>
                <select
                  value={String(settings.safety_cloud_silence_minutes ?? 3)}
                  onChange={(e) => update('safety_cloud_silence_minutes', parseInt(e.target.value, 10) || 0)}
                >
                  <option value="2">{t('settings.safety.minutes_n', '{n} min', { n: 2 })}</option>
                  <option value="3">{t('settings.safety.minutes_n_rec', '{n} min (Recommended)', { n: 3 })}</option>
                  <option value="5">{t('settings.safety.minutes_n', '{n} min', { n: 5 })}</option>
                  <option value="10">{t('settings.safety.minutes_n', '{n} min', { n: 10 })}</option>
                  <option value="0">{t('settings.safety.off', 'Off')}</option>
                </select>
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.safety.private_silence', 'Private Mode silence auto-stop')}</span>
                <select
                  value={String(settings.safety_private_silence_minutes ?? 10)}
                  onChange={(e) => update('safety_private_silence_minutes', parseInt(e.target.value, 10) || 0)}
                >
                  <option value="5">{t('settings.safety.minutes_n', '{n} min', { n: 5 })}</option>
                  <option value="10">{t('settings.safety.minutes_n_rec', '{n} min (Recommended)', { n: 10 })}</option>
                  <option value="20">{t('settings.safety.minutes_n', '{n} min', { n: 20 })}</option>
                  <option value="30">{t('settings.safety.minutes_n', '{n} min', { n: 30 })}</option>
                  <option value="0">{t('settings.safety.off', 'Off')}</option>
                </select>
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.safety.cloud_confirm', 'Cloud Mode periodic safety check')}</span>
                <select
                  value={String(settings.safety_cloud_confirm_minutes ?? 45)}
                  onChange={(e) => update('safety_cloud_confirm_minutes', parseInt(e.target.value, 10) || 0)}
                >
                  <option value="30">{t('settings.safety.minutes_n', '{n} min', { n: 30 })}</option>
                  <option value="45">{t('settings.safety.minutes_n_rec', '{n} min (Recommended)', { n: 45 })}</option>
                  <option value="60">{t('settings.safety.minutes_n', '{n} min', { n: 60 })}</option>
                  <option value="0">{t('settings.safety.off', 'Off')}</option>
                </select>
              </label>
            </SettingsSection>
            <SettingsSection
              title={t('settings.advanced.hotkey_title', 'Hotkeys')}
              description={t('settings.advanced.hotkey_desc', 'Format example: ctrl+shift+r, alt+1, ctrl+shift+space')}
            >
            <label className="srow">
              <span className="slabel">{t('settings.advanced.hotkey_receive', 'Toggle receive')}</span>
              <input type="text" value={settings.hotkey_toggle_receive ?? 'ctrl+shift+r'}
                onChange={(e) => update('hotkey_toggle_receive', e.target.value)}
                style={{ width: 160, fontFamily: 'monospace', fontSize: 12 }} />
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.advanced.hotkey_send', 'Toggle send')}</span>
              <input type="text" value={settings.hotkey_toggle_send ?? 'ctrl+shift+s'}
                onChange={(e) => update('hotkey_toggle_send', e.target.value)}
                style={{ width: 160, fontFamily: 'monospace', fontSize: 12 }} />
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.advanced.hotkey_subtitle', 'Toggle subtitles')}</span>
              <input type="text" value={settings.hotkey_toggle_subtitle ?? 'ctrl+shift+t'}
                onChange={(e) => update('hotkey_toggle_subtitle', e.target.value)}
                style={{ width: 160, fontFamily: 'monospace', fontSize: 12 }} />
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.advanced.hotkey_all', 'Toggle all')}</span>
              <input type="text" value={settings.hotkey_toggle_all ?? 'ctrl+shift+space'}
                onChange={(e) => update('hotkey_toggle_all', e.target.value)}
                style={{ width: 160, fontFamily: 'monospace', fontSize: 12 }} />
            </label>
            <p className="s-hint">{t('settings.advanced.hotkey_hint', 'Hotkeys apply immediately after saving (no restart).')}</p>
            </SettingsSection>

          </div>
        )

      /* ==================== API ==================== */
      case 'api':
        return (
          <div className="s-group s-group--stack s-group--providers">
            <QuickCloudSetupCard
              settings={settings}
              onApplied={(next, profileId) => {
                setSettings(next)
                setSelectedProviderId(profileId)
                setProviderDraftDirty(false)
              }}
              onBackToWorkspace={() => navigate('/')}
            />
            <SettingsSection
              title={t('settings.api.profiles_title', 'Providers')}
              className="s-section--providers"
            >
            <div className="provider-tools">
              <div className="provider-failover">
                <span className="provider-failover-title">{t('settings.api.failover_title', 'Provider failover')}</span>
                <label className="provider-failover-toggle">
                  <input
                    type="checkbox"
                    checked={!!settings.provider_failover_enabled}
                    onChange={(e) => update('provider_failover_enabled', e.target.checked)}
                  />
                  <span>{t('settings.api.failover_enable', 'Enable automatic failover')}</span>
                </label>
                {settings.provider_failover_enabled && (
                  <details ref={failoverMenuRef} className="provider-failover-menu">
                    <summary>{t('settings.api.failover_select', 'Select backup providers')}</summary>
                    <div className="provider-failover-options">
                      {(settings.provider_profiles || []).map((profile) => {
                        const isPrimary = profile.id === (settings.text_provider_profile || settings.provider_profiles?.[0]?.id)
                        return (
                          <label key={profile.id} className={isPrimary ? 'provider-failover-primary' : undefined}>
                            <input
                              type="checkbox"
                              checked={isPrimary || (settings.provider_failover_profiles || []).includes(profile.id)}
                              disabled={isPrimary}
                              onChange={(e) => {
                                const current = settings.provider_failover_profiles || []
                                const next = e.target.checked
                                  ? Array.from(new Set([...current, profile.id]))
                                  : current.filter((id) => id !== profile.id)
                                void update('provider_failover_profiles', next)
                              }}
                            />
                            <span>{profile.name}{isPrimary ? ` (${t('settings.api.failover_primary_badge', 'Primary')})` : ''}</span>
                          </label>
                        )
                      })}
                      {(settings.provider_profiles || []).length === 0 && (
                        <span className="provider-failover-empty">
                          {t('settings.api.failover_none', 'No providers available')}
                        </span>
                      )}
                    </div>
                  </details>
                )}
              </div>
            </div>
            <div className="provider-panel">
              <ProviderSidebar
                profiles={settings.provider_profiles || []}
                selectedProviderId={selectedProviderId}
                providerTests={providerTests}
                onSelectProvider={setSelectedProviderId}
                onAddProvider={(preset) => addProviderProfile(preset)}
                t={t}
              />
              <div className="provider-editor">
                {selectedProvider ? <>
                  <div className="provider-editor-heading">
                    <div>
                      <div className="provider-editor-title">
                        <ProviderBrandIcon name={selectedProvider.name} baseUrl={selectedProvider.base_url} size={26} />
                        <strong>{selectedProvider.name}</strong>
                      </div>
                      <span>{t('settings.api.provider_desc', 'Configure connection info; then select models on the corresponding tab.')}</span>
                    </div>
                    <div className="provider-editor-actions">
                      <button type="button" className="provider-icon-button" title={t('settings.api.test_connection', 'Test connection')} aria-label={t('settings.api.test_connection', 'Test connection')} onClick={() => testProviderProfile(selectedProvider.id)}>
                        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11a8.1 8.1 0 0 0-15.5-2M4 5v4h4M4 13a8.1 8.1 0 0 0 15.5 2M20 19v-4h-4" /></svg>
                      </button>
                      <button type="button" className="provider-icon-button provider-icon-button--danger" title={t('settings.api.remove', 'Remove provider')} aria-label={t('settings.api.remove', 'Remove provider')} onClick={() => removeProviderProfile(selectedProvider.id)}>
                        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M10 11v6m4-6v6M9 7l1-3h4l1 3m-9 0 1 13h10l1-13" /></svg>
                      </button>
                    </div>
                  </div>
              <label className="srow">
                <span className="slabel">{t('settings.api.profile_name', 'Profile name')}</span>
                <input type="text" value={selectedProvider.name} onChange={(e) => updateProviderProfile(selectedProvider.id, 'name', e.target.value)} />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.api.base_url', 'Base URL')}</span>
                <input type="text" value={selectedProvider.base_url} onChange={(e) => updateProviderProfile(selectedProvider.id, 'base_url', e.target.value)} placeholder="https://api.openai.com/v1" />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.api.api_key', 'API key')}</span>
                <input type="password" value={selectedProvider.api_key} onChange={(e) => updateProviderProfile(selectedProvider.id, 'api_key', e.target.value)} placeholder={selectedProvider.has_api_key ? t('settings.api.key_stored', 'Key stored securely') : 'sk-...'} title={selectedProvider.has_api_key ? t('settings.api.key_stored_title', 'Key is stored securely. Click the field to replace it.') : undefined} />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.api.api_format', 'API format')}</span>
                <select value={selectedProvider.api_format || 'chat_completions'} onChange={(e) => updateProviderProfile(selectedProvider.id, 'api_format', e.target.value)}>
                  <option value="chat_completions">{t('settings.api.format_chat', 'Chat Completions (/chat/completions)')}</option>
                  <option value="responses">{t('settings.api.format_responses', 'Responses (/responses)')}</option>
                  <option value="anthropic_messages">{t('settings.api.format_anthropic', 'Anthropic Messages (/messages)')}</option>
                </select>
              </label>
              <section className="model-library" aria-label={t('settings.api.model_library', 'Model library')}>
                <div className="model-library-head">
                  <span>{t('settings.api.model_library', 'Model library')}</span>
                  <div className="model-library-actions">
                    <button
                      type="button"
                      className="s-btn"
                      disabled={fetchingModels}
                      onClick={() => void fetchSelectedProviderModels(selectedProvider.id)}
                    >
                      {fetchingModels
                        ? t('settings.api.fetching_models', 'Fetching…')
                        : t('settings.api.fetch_models', 'Fetch models')}
                    </button>
                    {!addingModelType && <button type="button" className="s-btn" onClick={() => setAddingModelType('text')}>{t('settings.api.add_model', '+ Add model')}</button>}
                  </div>
                </div>
                <div className="model-library-list">
                  {(selectedProvider.models || []).map((model) => (
                    <div className="model-library-row" key={model.id}>
                      {editingModelId === model.id ? (
                        <select className="model-kind-edit" aria-label={t('settings.api.model_purpose', 'Model purpose')} value={editingModelType} onChange={(e) => setEditingModelType(e.target.value as ProviderModelType)}>
                          <option value="text">{t('settings.model_type_text', 'Translation')}</option>
                          <option value="asr">{t('settings.model_type_asr', 'Speech Recognition')}</option>
                          <option value="tts">{t('settings.model_type_tts', 'Text-to-Speech')}</option>
                        </select>
                      ) : (
                        <span className={`model-kind model-kind--${model.type}`}>
                          {isLiveSpeechModel(model.name)
                            ? t('settings.model_type_live', 'Realtime speech')
                            : model.type === 'text'
                              ? t('settings.model_type_text', 'Translation')
                              : model.type === 'asr'
                                ? t('settings.model_type_asr', 'Recognition')
                                : t('settings.model_type_tts', 'Output')}
                        </span>
                      )}
                      {editingModelId === model.id ? (
                        <input
                          className="model-name-edit"
                          value={editingModelName}
                          onChange={(e) => setEditingModelName(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') saveProviderModelName(selectedProvider.id, model.id)
                            if (e.key === 'Escape') setEditingModelId(null)
                          }}
                          autoFocus
                        />
                      ) : <code title={model.name}>{model.name}</code>}
                      <div className="model-row-actions">
                        {editingModelId === model.id ? <>
                          <button type="button" className="model-action" title={t('settings.api.save', 'Save')} aria-label={t('settings.api.save', 'Save')} onClick={() => saveProviderModelName(selectedProvider.id, model.id)}>✓</button>
                          <button type="button" className="model-action" title={t('common.cancel', 'Cancel')} aria-label={t('common.cancel', 'Cancel')} onClick={() => setEditingModelId(null)}><CloseIcon size={12} /></button>
                        </> : <>
                          <button type="button" className="model-action" title={t('settings.api.test_model', 'Test model')} aria-label={t('settings.api.test_model', 'Test model')} onClick={() => testProviderModel(selectedProvider.id, model.id)}>
                            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11a8.1 8.1 0 0 0-15.5-2M4 5v4h4M4 13a8.1 8.1 0 0 0 15.5 2M20 19v-4h-4" /></svg>
                          </button>
                          <button type="button" className="model-action" title={t('settings.api.edit_model', 'Edit model')} aria-label={t('settings.api.edit_model', 'Edit model')} onClick={() => { setEditingModelId(model.id); setEditingModelName(model.name); setEditingModelType(model.type) }}>
                            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m4 16.5-.7 3.2 3.2-.7L18 7.5 15.5 5 4 16.5ZM14.5 6l2.5 2.5" /></svg>
                          </button>
                          <button type="button" className="model-action model-action--danger" title={t('settings.api.remove_model', 'Remove model')} aria-label={t('settings.api.remove_model', 'Remove model')} onClick={() => removeProviderModel(selectedProvider.id, model.id)}>
                            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M10 11v6m4-6v6M9 7l1-3h4l1 3m-9 0 1 13h10l1-13" /></svg>
                          </button>
                        </>}
                      </div>
                    </div>
                  ))}
                  {(selectedProvider.models || []).length === 0 && !addingModelType && <p className="model-library-empty">{t('settings.api.no_models', 'No models added yet')}</p>}
                </div>
                {String(selectedProvider.base_url || '').toLowerCase().includes('generativelanguage.googleapis.com') && (
                  <p className="s-hint">
                    {t(
                      'settings.api.gemini_live_library_hint',
                      'Gemini Live models do not need to be added here — saving your API key is enough. Keep 1 text model (e.g. gemini-2.5-flash) if you use AI briefs or history retry.',
                    )}
                  </p>
                )}
                {discoveredModels.length > 0 && (
                  <ProviderModelPicker
                    discoveredModels={discoveredModels}
                    existingModels={selectedProvider.models || []}
                    targetType={addingModelType || 'text'}
                    onSelectModel={(modelName) => {
                      const targetType = addingModelType || 'text'
                      if (addProviderModelEntry(selectedProvider.id, targetType, modelName)) {
                        toast(t('settings.api.model_added', 'Added model: {model}', { model: modelName }), 'success')
                      }
                    }}
                    onClose={() => setDiscoveredModels([])}
                  />
                )}
                {addingModelType && <div className="model-library-add">
                  <div className="model-name-input">
                    <select aria-label={t('settings.api.model_purpose', 'Model purpose')} value={addingModelType} onChange={(e) => setAddingModelType(e.target.value as ProviderModelType)}>
                      <option value="text">{t('settings.model_type_text', 'Translation')}</option>
                      <option value="asr">{t('settings.model_type_asr', 'Speech Recognition')}</option>
                      <option value="tts">{t('settings.model_type_tts', 'Text-to-Speech')}</option>
                    </select>
                    <input type="text" aria-label={t('settings.api.model_id', 'Model ID')} value={modelNameDraft} onChange={(e) => setModelNameDraft(e.target.value)} placeholder={t('settings.api.model_placeholder', 'Enter model ID, e.g. llama-3.3-70b-versatile')} autoFocus />
                    <button type="button" className="model-action model-action--confirm" title={t('settings.api.add_model', 'Add model')} aria-label={t('settings.api.add_model', 'Add model')} onClick={() => addProviderModel(selectedProvider.id)}>+</button>
                    <button type="button" className="model-action" title={t('common.cancel', 'Cancel')} aria-label={t('common.cancel', 'Cancel')} onClick={() => { setAddingModelType(null); setModelNameDraft('') }}><CloseIcon size={12} /></button>
                  </div>
                </div>}
              </section>
              <div className="srow">
                <span className="slabel" />
                <div className="srow-input-group">
                  <button
                    className={
                      's-btn'
                      + (saveStatus === 'saved' ? ' s-btn--saved' : '')
                      + (saveStatus === 'error' ? ' s-btn--save-error' : '')
                      + (saveStatus !== 'saved' && saveStatus !== 'error' ? ' s-btn--primary' : '')
                    }
                    onClick={saveProviderProfiles}
                    disabled={saving}
                    aria-busy={saving}
                    title={saveStatus === 'error' ? saveError : undefined}
                  >
                    {saveStatus === 'saving' && (
                      <>
                        <span className="s-btn-spinner" aria-hidden="true" />
                        {t('settings.api.saving', 'Saving…')}
                      </>
                    )}
                    {saveStatus === 'saved' && (
                      <>
                        <CheckCircleIcon size={12} />
                        {t('settings.saved', 'Saved')}
                      </>
                    )}
                    {saveStatus === 'error' && (
                      <>
                        <CloseIcon size={12} />
                        {t('settings.save_failed', 'Save failed')}
                      </>
                    )}
                    {saveStatus === 'idle' && (providerDraftDirty
                      ? t('settings.api.save_changes', 'Save changes *')
                      : t('settings.api.save_profile', 'Save profile'))}
                  </button>
                </div>
              </div>
                </> : (
                  <div className="provider-empty">
                    <strong>{t('settings.api.empty_title', 'Add a provider')}</strong>
                    <span>
                      {t(
                        'settings.api.empty_desc',
                        'Example: name “Groq”, Base URL https://api.groq.com/openai/v1, your API key, ASR model whisper-large-v3-turbo, text model openai/gpt-oss-120b.',
                      )}
                    </span>
                    <button type="button" className="s-btn s-btn--primary" style={{ marginTop: 12 }} onClick={() => addProviderProfile()}>
                      {t('settings.api.add_provider', '+ Add provider')}
                    </button>
                  </div>
                )}
              </div>
            </div>
            <p className="s-hint">{t('settings.api.hint', 'Provider keys are stored in the OS keychain.')}</p>
            </SettingsSection>
            <SettingsSection
              title={t('settings.general.offline_title', 'Offline mode')}
              description={t(
                'settings.general.offline_hint',
                'Uses local engines only: ASR = faster-whisper, MT = Ollama, TTS = Windows SAPI. Requires Ollama running for translation. No cloud API keys are used while enabled.',
              )}
            >
              <label className="srow">
                <span className="slabel">{t('settings.general.offline_enable', 'Enable offline mode')}</span>
                <input
                  type="checkbox"
                  checked={!!settings.offline_mode}
                  onChange={(e) => update('offline_mode', e.target.checked)}
                />
              </label>
              {settings.offline_mode && (
                <p className="s-hint">
                  {t(
                    'settings.general.offline_active',
                    'Active: ASR→Local, MT→Ollama, TTS→Windows SAPI. Turn off offline mode to use cloud providers again.',
                  )}
                </p>
              )}
              <details className="offline-wizard">
                <summary className="offline-wizard-title">
                  {t('settings.general.offline_wizard_title', 'Offline setup checklist')}
                </summary>
                <ol className="offline-wizard-steps">
                  <li>
                    <strong>{t('settings.general.offline_step1_title', '1. Local speech recognition')}</strong>
                    <span>
                      {t(
                        'settings.general.offline_step1_desc',
                        'Switch ASR to Local (faster-whisper). First run downloads a model into models/ — keep the app online once, then it works offline.',
                      )}
                    </span>
                    <div className="offline-wizard-actions">
                      <button
                        type="button"
                        className="s-btn"
                        onClick={() => setActiveTab('asr')}
                      >
                        {t('settings.general.offline_goto_asr', 'Open Speech Recognition')}
                      </button>
                    </div>
                  </li>
                  <li>
                    <strong>{t('settings.general.offline_step2_title', '2. Install & start Ollama')}</strong>
                    <span>
                      {t(
                        'settings.general.offline_step2_desc',
                        'Install Ollama from ollama.com, start it, then pull a chat model (e.g. gemma2:9b). Translation needs Ollama running on this PC.',
                      )}
                    </span>
                    <div className="offline-wizard-actions">
                      <button
                        type="button"
                        className="s-btn"
                        onClick={() => setActiveTab('mt')}
                      >
                        {t('settings.general.offline_goto_mt', 'Open Translation')}
                      </button>
                      <button
                        type="button"
                        className="s-btn"
                        onClick={() => void checkOllama()}
                      >
                        {t('settings.mt.ollama_check', 'Check Ollama')}
                      </button>
                      {ollamaStatus && <span className="offline-wizard-status">{ollamaStatus}</span>}
                    </div>
                  </li>
                  <li>
                    <strong>{t('settings.general.offline_step3_title', '3. Voice playback')}</strong>
                    <span>
                      {t(
                        'settings.general.offline_step3_desc',
                        'Offline mode pins TTS to Windows SAPI (built-in). No cloud voice key required.',
                      )}
                    </span>
                  </li>
                  <li>
                    <strong>{t('settings.general.offline_step4_title', '4. Enable offline mode')}</strong>
                    <span>
                      {t(
                        'settings.general.offline_step4_desc',
                        'Flip the switch above when steps 1–3 look good. You can still open History / Glossary offline; only live translate needs the local engines.',
                      )}
                    </span>
                  </li>
                </ol>
              </details>
            </SettingsSection>
          </div>
        )

      /* ==================== ASR ==================== */
      case 'asr':
        return (
          <div className="s-group s-group--stack">
            <SettingsSection title={t('settings.asr.engine_title', 'Speech Recognition')}>
            <label className="srow">
              <span className="slabel">{t('settings.asr.engine_label', 'Recognition engine')}</span>
              <select
                value={settings.asr_engine === 'local' ? 'local' : 'cloud'}
                onChange={(e) => {
                  const next = e.target.value === 'local' ? 'local' : 'custom_openai'
                  update('asr_engine', next as AppSettings['asr_engine'])
                }}
              >
                <option value="cloud">{t('settings.asr.engine_cloud', 'Cloud provider (OpenAI-compatible)')}</option>
                <option value="local">{t('settings.asr.engine_local', 'Local (faster-whisper)')}</option>
              </select>
            </label>

            {settings.asr_engine === 'local' ? (
              <>
                <label className="srow">
                  <span className="slabel">{t('settings.asr.local_model', 'Local model')}</span>
                  <select
                    value={settings.asr_local_model || 'tiny'}
                    onChange={(e) => update('asr_local_model', e.target.value)}
                  >
                    <option value="tiny">{t('settings.asr.local_model_tiny', 'tiny — fastest, lowest quality (~75 MB)')}</option>
                    <option value="base">{t('settings.asr.local_model_base', 'base — balanced (~150 MB)')}</option>
                    <option value="small">{t('settings.asr.local_model_small', 'small — better accuracy (~500 MB)')}</option>
                    <option value="medium">{t('settings.asr.local_model_medium', 'medium — high accuracy (~1.5 GB)')}</option>
                    <option value="large-v3">{t('settings.asr.local_model_large', 'large-v3 — best quality (~3 GB)')}</option>
                  </select>
                </label>
                <label className="srow">
                  <span className="slabel">{t('settings.asr.local_device', 'Device')}</span>
                  <select
                    value={settings.asr_local_device || 'cpu'}
                    onChange={(e) => update('asr_local_device', e.target.value)}
                  >
                    <option value="cpu">CPU</option>
                    <option value="cuda">CUDA (NVIDIA GPU)</option>
                  </select>
                </label>
                <p className="s-hint">
                  {t(
                    'settings.asr.local_hint',
                    'No API key required. The model downloads once into the app data folder (models/), then works offline. CPU int8 is used by default. First run may take a few minutes.',
                  )}
                </p>
                <LocalAsrStatusHint />
              </>
            ) : (
              <>
                <label className="srow">
                  <span className="slabel">{t('settings.asr.profile', 'ASR provider')}</span>
                  <select
                    value={settings.asr_provider_profile || settings.text_provider_profile || ''}
                    onChange={(e) => {
                      const profile = (settings.provider_profiles || []).find((item) => item.id === e.target.value)
                      update('asr_provider_profile', e.target.value)
                      update('asr_model_id', profile?.models?.find((model) => model.type === 'asr')?.id || '')
                    }}
                  >
                    {(settings.provider_profiles || []).length === 0 && (
                      <option value="">{t('settings.api.empty_title', 'Add a provider first')}</option>
                    )}
                    {(settings.provider_profiles || []).map((profile) => (
                      <option key={profile.id} value={profile.id}>{profile.name}</option>
                    ))}
                  </select>
                </label>
                {(() => {
                  const profile = (settings.provider_profiles || []).find(
                    (item) => item.id === (settings.asr_provider_profile || settings.text_provider_profile),
                  )
                  return profile && (
                    <label className="srow">
                      <span className="slabel">{t('settings.api.asr_model', 'ASR model')}</span>
                      <select value={settings.asr_model_id || profile.models?.find((model) => model.type === 'asr')?.id || ''}
                        onChange={(e) => update('asr_model_id', e.target.value)}>
                        {(profile.models || []).filter((model) => model.type === 'asr').length === 0 && (
                          <option value="">{t('settings.api.add_asr_model_first', 'Add an ASR model on the API page first')}</option>
                        )}
                        {(profile.models || []).filter((model) => model.type === 'asr').map((model) => (
                          <option key={model.id} value={model.id}>{model.name}</option>
                        ))}
                      </select>
                    </label>
                  )
                })()}
                <p className="s-hint">
                  {t('settings.asr.profile_hint', 'Choose the provider and model used for speech recognition.')}
                </p>
                <label className="srow">
                  <span className="slabel">{t('settings.asr.cloud_glossary_hints')}</span>
                  <input type="checkbox" checked={!!settings.asr_cloud_glossary_hints}
                    aria-describedby="cloud-glossary-hints-description"
                    onChange={event => update('asr_cloud_glossary_hints', event.target.checked)} />
                </label>
                <p className="s-hint" id="cloud-glossary-hints-description">{t('settings.asr.cloud_glossary_hints_desc')}</p>
                <div className="srow">
                  <button type="button" className="s-btn" onClick={() => setActiveTab('api')}>
                    {t('settings.api.manage_services', 'Manage services & models')}
                  </button>
                </div>
              </>
            )}
            </SettingsSection>

            <SettingsSection title={t('settings.asr.lang_title', 'Input Language')}>
            <label className="srow">
              <span className="slabel">{t('settings.asr.lang_label', 'Source Language')}</span>
              <select value={settings.asr_language} onChange={(e) => update('asr_language', e.target.value)}>
                {languageOptions(t, { includeAuto: true }).map((l) => <option key={l.code} value={l.code}>{l.label}</option>)}
              </select>
            </label>
            </SettingsSection>

            <SettingsSection title={t('settings.audio.detection_title', 'Voice activity detection')}>
            <label className="srow">
              <span className="slabel">{t('settings.audio.vad_engine', 'VAD engine')}</span>
              <select
                value={settings.vad_engine || 'silero'}
                onChange={(e) => update('vad_engine', e.target.value)}
              >
                <option value="auto">{t('settings.audio.vad_auto', 'Auto — neural Silero with fallback')}</option>
                <option value="silero">{t('settings.audio.vad_silero', 'Silero (neural, recommended)')}</option>
                <option value="energy">{t('settings.audio.vad_energy', 'Energy only (legacy)')}</option>
              </select>
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.asr.live_captions', 'Live partial captions')}</span>
              <input type="checkbox" checked={settings.asr_live_captions ?? false} onChange={(e) => update('asr_live_captions', e.target.checked)} />
            </label>
            <p className="s-hint">
              {t('settings.asr.live_captions_hint', 'Shows a streaming draft while speaking (~180 MB zh/en model, one-time download). Final lines still use the high-accuracy engine.')}
            </p>
            <label className="srow">
              <span className="slabel">{t('settings.general.vad_duration', 'VAD silence duration')}</span>
              <div className="srow-input-group">
                <input type="range" min={0.2} max={3} step={0.1} value={settings.vad_silence_duration ?? 1.3}
                  onChange={(e) => update('vad_silence_duration', parseFloat(e.target.value))} />
                <span className="srow-value">{settings.vad_silence_duration ?? 1.3}s</span>
              </div>
            </label>
            </SettingsSection>
            <SettingsSection
              title={t('settings.subtitle.diarization', 'Speaker diarization')}
              description={t(
                'settings.subtitle.diarization_hint',
                'On receive audio, similar voices become Speaker 1/2/3… Neural uses sherpa-onnx embeddings (downloads ~38 MB once). Acoustic needs no model. Higher threshold = stricter (more speakers). Send is always Me. Resets each session.',
              )}
            >
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.diarization_enable', 'Enable speaker detection')}</span>
              <input
                type="checkbox"
                checked={settings.speaker_diarization_enabled ?? false}
                onChange={(e) => update('speaker_diarization_enabled', e.target.checked)}
              />
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.diarization_backend', 'Embedding engine')}</span>
              <select
                value={settings.speaker_diarization_backend || 'auto'}
                disabled={!settings.speaker_diarization_enabled}
                onChange={(e) => update('speaker_diarization_backend', e.target.value)}
              >
                <option value="auto">{t('settings.subtitle.diarization_backend_auto', 'Auto — neural if available, else acoustic')}</option>
                <option value="neural">{t('settings.subtitle.diarization_backend_neural', 'Neural (sherpa-onnx)')}</option>
                <option value="acoustic">{t('settings.subtitle.diarization_backend_acoustic', 'Acoustic only (no download)')}</option>
              </select>
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.diarization_model', 'Neural model')}</span>
              <select
                value={settings.speaker_embedding_model || 'eres2net_base'}
                disabled={!settings.speaker_diarization_enabled || settings.speaker_diarization_backend === 'acoustic'}
                onChange={(e) => update('speaker_embedding_model', e.target.value)}
              >
                <option value="eres2net_base">{t('settings.subtitle.diarization_model_eres2net', '3D-Speaker ERes2Net base (~38 MB)')}</option>
                <option value="titanet_small">{t('settings.subtitle.diarization_model_titanet', 'NeMo TitaNet small EN (~38 MB)')}</option>
              </select>
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.diarization_th', 'Similarity threshold')}</span>
              <div className="srow-input-group">
                <input
                  type="range"
                  min={0.3}
                  max={0.9}
                  step={0.05}
                  value={settings.speaker_similarity_threshold ?? 0.6}
                  disabled={!settings.speaker_diarization_enabled}
                  onChange={(e) => update('speaker_similarity_threshold', parseFloat(e.target.value))}
                />
                <span className="srow-value">{(settings.speaker_similarity_threshold ?? 0.6).toFixed(2)}</span>
              </div>
            </label>
            <SpeakerDiarizationStatusHint enabled={!!settings.speaker_diarization_enabled} />
            </SettingsSection>
          </div>
        )

      /* ==================== MT ==================== */
      case 'mt': {
        const legacyTranslationSections = (
          <>
            <SettingsSection title={t('settings.mt.engine_title', 'Translation Engine')}>
              <label className="srow">
                <span className="slabel">{t('settings.mt.engine_label', 'Translation mode')}</span>
                <select value={settings.mt_engine} onChange={(e) => {
                  setOllamaStatus(null)
                  update('mt_engine', e.target.value as any)
                }}>
                  <option value="auto">{t('settings.mt.engine_auto', 'Configured API provider')}</option>
                  <option value="local_ollama">{t('settings.mt.engine_ollama', 'Ollama - local (Gemma 2 / Llama / Qwen)')}</option>
                </select>
              </label>
            </SettingsSection>

            {settings.mt_engine === 'local_ollama' && (
              <SettingsSection
                title={t('settings.mt.ollama_title', 'Local translation')}
                description={t('settings.mt.ollama_hint_no_key', 'No API key needed. Install and start Ollama, then pull a model.')}
              >
                <label className="srow">
                  <span className="slabel">{t('settings.mt.ollama_model', 'Model Name')}</span>
                  <input type="text" value={settings.ollama_model || 'gemma2:9b'}
                    onChange={(e) => {
                      setOllamaStatus(null)
                      update('ollama_model', e.target.value)
                    }}
                    placeholder="gemma2:9b" />
                </label>
                <div className="srow">
                  <span className="slabel">{t('settings.mt.ollama_status', 'Local status')}</span>
                  <div className="srow-input-group">
                    <button type="button" className="s-btn s-btn--primary" onClick={checkOllama} disabled={checkingOllama}>
                      {checkingOllama ? t('settings.mt.ollama_checking', 'Checking…') : t('settings.mt.ollama_check', 'Check Ollama')}
                    </button>
                    {ollamaStatus && <span className="srow-value">{ollamaStatus}</span>}
                  </div>
                </div>
                <p className="s-hint">{t('settings.mt.ollama_pull_hint', 'CLI download example:')} <code>ollama pull {settings.ollama_model || 'gemma2:9b'}</code></p>
                <div className="srow">
                  <span className="slabel">{t('settings.mt.ollama_show_advanced', 'Advanced settings')}</span>
                  <button type="button" className="s-btn" onClick={() => setShowOllamaAdvanced((value) => !value)}>
                    {showOllamaAdvanced ? t('settings.mt.ollama_hide_advanced', 'Hide advanced settings') : t('settings.mt.ollama_show_advanced', 'Advanced settings')}
                  </button>
                </div>
                {showOllamaAdvanced && (
                  <label className="srow">
                    <span className="slabel">{t('settings.mt.ollama_url', 'Local server URL')}</span>
                    <input type="text" value={settings.ollama_base_url || 'http://localhost:11434'}
                      onChange={(e) => update('ollama_base_url', e.target.value)}
                      placeholder="http://localhost:11434" />
                  </label>
                )}
              </SettingsSection>
            )}

            {settings.mt_engine === 'auto' && (
              <SettingsSection
                title={t('settings.mt.provider_title', 'Translation & Insight provider')}
                description={t('settings.mt.api_hint', 'API mode uses the Base URL and API key saved on the API page.')}
              >
                <p className="s-hint">{t('settings.mt.shared_model_hint', 'This text model is shared by live translation, AI briefs and insights.')}</p>
                <label className="srow">
                  <span className="slabel">{t('settings.mt.provider_profile', 'Provider')}</span>
                  <select
                    value={settings.text_provider_profile || settings.provider_profiles?.[0]?.id || ''}
                    onChange={(e) => updateTextProvider(e.target.value)}
                  >
                    {(settings.provider_profiles || []).length === 0 && (
                      <option value="">{t('settings.api.empty_title', 'Add a provider first')}</option>
                    )}
                    {(settings.provider_profiles || []).map((profile) => (
                      <option key={profile.id} value={profile.id}>{profile.name}</option>
                    ))}
                  </select>
                </label>
                {(() => {
                  const profile = (settings.provider_profiles || []).find(
                    (item) => item.id === (settings.text_provider_profile || settings.provider_profiles?.[0]?.id),
                  )
                  return profile && (
                    <label className="srow">
                      <span className="slabel">{t('settings.api.text_model', 'Text / Insight model')}</span>
                      <select value={settings.text_model_id || profile.models?.find((model) => model.type === 'text')?.id || ''}
                        onChange={(e) => update('text_model_id', e.target.value)}>
                        {(profile.models || []).filter((model) => model.type === 'text').length === 0 && (
                          <option value="">{t('settings.api.add_text_model_first', 'Add a text model on the API page first')}</option>
                        )}
                        {(profile.models || []).filter((model) => model.type === 'text').map((model) => (
                          <option key={model.id} value={model.id}>{model.name}</option>
                        ))}
                      </select>
                    </label>
                  )
                })()}
              </SettingsSection>
            )}
          </>
        )
        return (
          <div className="s-group s-group--stack">
            <GeminiLiveSettings
              settings={settings}
              onChange={update}
              onAddGemini={() => {
                setActiveTab('api')
                addProviderProfile(PROVIDER_PRESETS.find((preset) => preset.id === 'gemini'))
              }}
            />
            {hideLegacySpeechTabs ? (
              <>
                <p className="s-hint settings-live-hidden-hint">
                  {t(
                    'settings.gemini_live.hidden_tabs_hint',
                    'Speech recognition and voice synthesis settings are hidden because Gemini Live handles live audio end-to-end. Switch back to Standard pipeline to configure them.',
                  )}
                </p>
                <details className="settings-legacy-disclosure">
                  <summary className="settings-legacy-summary">
                    {t(
                      'settings.gemini_live.legacy_text_toggle',
                      'Text & insight model (optional — for summaries, briefs & history retry)',
                    )}
                  </summary>
                  <div className="s-group s-group--stack">{legacyTranslationSections}</div>
                </details>
              </>
            ) : legacyTranslationSections}
          </div>
        )
      }

      /* ==================== TTS ==================== */
      case 'tts':
        return (
          <div className="s-group s-group--stack">
            <SettingsSection title={t('settings.tts.engine_title', 'Text-to-Speech Engine')}>
            <label className="srow">
              <span className="slabel">{t('settings.tts.engine_label', 'TTS Engine')}</span>
              <div className="srow-control-group">
                <select value={settings.tts_engine} onChange={(e) => update('tts_engine', e.target.value as AppSettings['tts_engine'])}>
                  <option value="edge">{t('settings.tts.engine_edge', 'Edge TTS - Free online voice')}</option>
                  <option value="google">{t('settings.tts.engine_google', 'Google Chirp 3 HD - French')}</option>
                  <option value="sherpa">{t('settings.tts.engine_sherpa', 'Sherpa neural - Offline, natural voice')}</option>
                  <option value="openai">{t('settings.tts.engine_openai', 'OpenAI-compatible TTS - Paid API')}</option>
                  <option value="local">{t('settings.tts.engine_local', 'Windows SAPI - Built-in offline voice')}</option>
                </select>
                <button className="s-btn s-btn--primary" onClick={() => playTtsPreview(settings)} disabled={previewBusy || saving}
                  style={{ fontSize: 10, padding: '4px 10px', height: 26 }}>
                  {t('settings.tts.test', 'Test')}
                </button>
              </div>
            </label>

            {googleTtsSelected && <>
              <label className="srow">
                <span className="slabel">{t('settings.tts.voice', 'TTS Voice')}</span>
                <select value={settings.tts_google_voice} disabled={saving}
                  onChange={(e) => void update('tts_google_voice', e.target.value)}>
                  <optgroup label={t('settings.tts.google_voice_male', 'Male voices')}>
                    {settings.tts_google_voices?.male.map((name) => <option key={name}>{name}</option>)}
                  </optgroup>
                  <optgroup label={t('settings.tts.google_voice_female', 'Female voices')}>
                    {settings.tts_google_voices?.female.map((name) => <option key={name}>{name}</option>)}
                  </optgroup>
                </select>
              </label>
              <GoogleTtsSetup />
              <p className="s-hint">
                {t('settings.tts.google_hint', 'French text is sent to Google Cloud using your local Google Cloud sign-in. Live playback switches to Henri if the next line exceeds the monthly limit or Google is unavailable.')}
              </p>
              <div className="srow">
                <span className="slabel">{t('settings.tts.google_usage_label', 'Google characters this month')}</span>
                <div className="srow-control-group">
                  <span>
                    {googleTtsUsage
                      ? `${googleTtsUsage.used.toLocaleString()} / ${googleTtsUsage.limit.toLocaleString()}`
                      : '—'}
                  </span>
                </div>
              </div>
              <form className="srow" onSubmit={(event) => {
                event.preventDefault()
                const limit = Number(new FormData(event.currentTarget).get('limit'))
                void update('tts_google_monthly_limit', limit)
              }}>
                <label className="slabel" htmlFor="google-tts-limit">
                  {t('settings.tts.google_limit', 'Monthly character limit')}
                </label>
                <div className="srow-control-group">
                  <input id="google-tts-limit" name="limit" type="number" min={0} step={1} required
                    max={Number.MAX_SAFE_INTEGER} defaultValue={settings.tts_google_monthly_limit}
                    aria-describedby="google-tts-limit-hint" style={{ width: 110 }} />
                  <button type="submit" className="s-btn" disabled={saving}>
                    {t('settings.api.save', 'Save changes')}
                  </button>
                </div>
              </form>
              <p className="s-hint" id="google-tts-limit-hint">
                {t('settings.tts.google_limit_hint', 'Google includes 1,000,000 characters per billing account each month and may charge for additional use. Enter 0 to pause Google voice.')}
              </p>
            </>}

            {settings.tts_engine === 'sherpa' && <>
              <label className="srow">
                <span className="slabel">{t('settings.tts.sherpa_voice', 'Offline neural voice')}</span>
                <div className="srow-control-group">
                  <select
                    value={settings.tts_sherpa_voice ?? 'female'}
                    onChange={(e) => update('tts_sherpa_voice', e.target.value)}
                  >
                    <option value="female">{t('settings.tts.sherpa_voice_female', 'Female (Default · Auto by language)')}</option>
                    <option value="male">{t('settings.tts.sherpa_voice_male', 'Male (Auto by language)')}</option>
                    <option value="pt_pt_dii">{t('settings.tts.sherpa_voice_pt_pt_dii', 'Portuguese (EU/Africa) Female — Dii')}</option>
                    <option value="pt_br_dii">{t('settings.tts.sherpa_voice_pt_br_dii', 'Portuguese (Brazil) Female — Dii')}</option>
                    <option value="pt_pt_tugao">{t('settings.tts.sherpa_voice_pt_pt_tugao', 'Portuguese (EU/Africa) Male — Tugão')}</option>
                    <option value="pt_pt_miro">{t('settings.tts.sherpa_voice_pt_pt_miro', 'Portuguese (EU/Africa) Male — Miro')}</option>
                    <option value="pt_br_faber">{t('settings.tts.sherpa_voice_pt_br_faber', 'Portuguese (Brazil) Male — Faber')}</option>
                    <option value="pt_br_miro">{t('settings.tts.sherpa_voice_pt_br_miro', 'Portuguese (Brazil) Male — Miro')}</option>
                  </select>
                  <button
                    type="button"
                    className="s-btn"
                    disabled={previewBusy}
                    onClick={() => void playTtsPreview(settings)}
                  >
                    {previewBusy
                      ? t('settings.gemini_live.previewing_voice', 'Previewing…')
                      : t('settings.gemini_live.preview_voice', 'Preview')}
                  </button>
                </div>
              </label>
              <p className="s-hint">
                {t('settings.tts.sherpa_hint', '100% offline neural voices (Chinese/English default to Female; Portuguese supports Female Dii and Male Tugão/Faber/Miro). First preview or use downloads the voice pack once (~64–95 MB).')}
              </p>
            </>}
            {settings.tts_engine === 'edge' && <label className="srow">
              <span className="slabel">{t('settings.tts.edge_voice', 'Edge Voice')}</span>
              <select value={settings.tts_voice_edge ?? 'zh-CN-XiaoxiaoNeural'}
                onChange={(e) => update('tts_voice_edge', e.target.value)}>
                <option value="zh-CN-XiaoxiaoNeural">{t('settings.tts.voice_zh_f', 'Chinese Female - Xiaoxiao')}</option>
                <option value="zh-CN-YunxiNeural">{t('settings.tts.voice_zh_m', 'Chinese Male - Yunxi')}</option>
                <option value="pt-PT-RaquelNeural">{t('settings.tts.voice_pt_pt_f', 'Portuguese (EU/Africa) Female - Raquel')}</option>
                <option value="pt-BR-FranciscaNeural">{t('settings.tts.voice_pt_br_f', 'Portuguese (Brazil) Female - Francisca')}</option>
                <option value="en-US-JennyNeural">{t('settings.tts.voice_en_f', 'English Female - Jenny')}</option>
                <option value="en-US-GuyNeural">{t('settings.tts.voice_en_m', 'English Male - Guy')}</option>
                <option value="fr-FR-DeniseNeural">{t('settings.tts.voice_fr_f', 'French Female - Denise')}</option>
                <option value="fr-FR-HenriNeural">{t('settings.tts.voice_fr_m', 'French Male - Henri')}</option>
                <option value="ja-JP-NanamiNeural">{t('settings.tts.voice_ja_f', 'Japanese Female - Nanami')}</option>
                <option value="ko-KR-SunHiNeural">{t('settings.tts.voice_ko_f', 'Korean Female - SunHi')}</option>
              </select>
            </label>}

            {settings.tts_engine === 'openai' && <>
              <label className="srow">
                <span className="slabel">{t('settings.tts.profile', 'TTS profile')}</span>
                <select value={settings.tts_provider_profile || settings.provider_profiles?.[0]?.id || ''} onChange={(e) => {
                  const profile = (settings.provider_profiles || []).find((item) => item.id === e.target.value)
                  update('tts_provider_profile', e.target.value)
                  update('tts_model_id', profile?.models?.find((model) => model.type === 'tts' && !isLiveSpeechModel(model.name))?.id || '')
                }}>
                  {(settings.provider_profiles || []).length === 0 && (
                    <option value="">{t('settings.api.empty_title', 'Add a provider first')}</option>
                  )}
                  {(settings.provider_profiles || []).filter((profile) => {
                    const fmt = profile.api_format || 'chat_completions'
                    return fmt === 'chat_completions' || fmt === 'responses'
                  }).map((profile) => <option key={profile.id} value={profile.id}>{profile.name}</option>)}
                </select>
              </label>
              {(() => {
                const profile = (settings.provider_profiles || []).find(
                  (item) => item.id === (settings.tts_provider_profile || settings.provider_profiles?.[0]?.id),
                )
                return profile && <label className="srow">
                <span className="slabel">{t('settings.tts.model', 'TTS Model')}</span>
                <select value={settings.tts_model_id || profile.models?.find((model) => model.type === 'tts' && !isLiveSpeechModel(model.name))?.id || ''}
                  onChange={(e) => update('tts_model_id', e.target.value)}>
                  {(profile.models || []).filter((model) => model.type === 'tts' && !isLiveSpeechModel(model.name)).length === 0 && (
                    <option value="">{t('settings.api.add_tts_model_first', 'Add a TTS model on the API page first')}</option>
                  )}
                  {(profile.models || []).filter((model) => model.type === 'tts' && !isLiveSpeechModel(model.name)).map((model) => (
                    <option key={model.id} value={model.id}>{model.name}</option>
                  ))}
                </select>
                </label>
              })()}
              <label className="srow">
                <span className="slabel">{t('settings.tts.voice', 'TTS Voice')}</span>
                <input type="text" list="openai-tts-voices" value={settings.tts_openai_voice ?? 'alloy'}
                  onChange={(e) => update('tts_openai_voice', e.target.value)}
                  placeholder="alloy" />
                <datalist id="openai-tts-voices">
                  {['alloy', 'ash', 'ballad', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer', 'verse'].map((voiceName) => (
                    <option key={voiceName} value={voiceName} />
                  ))}
                </datalist>
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.tts.openai_instructions', 'Voice style instructions')}</span>
                <input
                  type="text"
                  value={settings.tts_openai_instructions ?? ''}
                  onChange={(e) => update('tts_openai_instructions', e.target.value)}
                  placeholder={t('settings.tts.openai_instructions_placeholder', 'Optional for gpt-4o-mini-tts, e.g. Calm, natural interpreter tone')}
                />
              </label>
            </>}

            {!googleTtsSelected && <p className="s-hint">
              {settings.tts_engine === 'edge'
                ? t('settings.tts.hint_edge', 'Edge TTS needs no API key. Text is sent to Microsoft. Uses this voice for matching target languages; otherwise selects a voice for the target language.')
                : settings.tts_engine === 'openai'
                  ? t('settings.tts.hint_openai', 'OpenAI-compatible TTS uses the key and base URL from the API page.')
                  : settings.tts_engine === 'sherpa'
                    ? t('settings.tts.engine_sherpa', 'Sherpa — offline neural voice')
                    : t('settings.tts.hint_local', 'Windows SAPI uses built-in offline voices.')}
            </p>}
            </SettingsSection>
          </div>
        )
      /* ==================== Subtitle ==================== */
      case 'subtitle':
        return (
          <div className="s-group s-group--stack">
            <SettingsSection title={t('settings.subtitle.preview', 'Live preview')}>
              <SubtitleSettingsPreview settings={settings} />
            </SettingsSection>
            <SettingsSection title={t('settings.subtitle.view_title', 'Subtitle Appearance')}>
            <div className="srow">
              <span className="slabel">{t('settings.subtitle.floating_window', 'Floating subtitles')}</span>
              <button className="s-btn s-btn--primary" onClick={() => window.electronAPI?.toggleSubtitleWindow()}>
                {t('settings.subtitle.toggle_floating_window', 'Show / hide')}
              </button>
            </div>
            <p className="s-hint">{t('settings.subtitle.floating_window_hint', 'Shortcut: Ctrl+Shift+T')}</p>
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.panel_fs', 'Panel font size')}</span>
              <div className="srow-input-group">
                <input type="range" min={9} max={24} step={1} value={settings.subtitle_panel_font_size ?? 11}
                  onChange={(e) => update('subtitle_panel_font_size', parseInt(e.target.value))} />
                <span className="srow-value">{settings.subtitle_panel_font_size ?? 11}px</span>
              </div>
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.float_fs', 'Floating window font size')}</span>
              <div className="srow-input-group">
                <input type="range" min={12} max={48} step={1} value={settings.subtitle_floating_font_size ?? 18}
                  onChange={(e) => update('subtitle_floating_font_size', parseInt(e.target.value))} />
                <span className="srow-value">{settings.subtitle_floating_font_size ?? 18}px</span>
              </div>
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.opacity', 'Background opacity')}</span>
              <div className="srow-input-group">
                <input type="range" min={0.1} max={1} step={0.05} value={settings.subtitle_opacity ?? 0.8}
                  onChange={(e) => update('subtitle_opacity', parseFloat(e.target.value))} />
                <span className="srow-value">{Math.round((settings.subtitle_opacity ?? 0.8) * 100)}%</span>
              </div>
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.color', 'Default text color')}</span>
              <select value={settings.subtitle_color ?? '#ececec'} onChange={(e) => update('subtitle_color', e.target.value)}>
                {colorOptions(t).map((c) => (
                  <option key={c.value} value={c.value}>{c.label}</option>
                ))}
              </select>
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.subtitle.mode', 'Display mode')}</span>
              <select value={normalizeSubtitleMode(settings.subtitle_mode)} onChange={(e) => update('subtitle_mode', e.target.value)}>
                <option value="bilingual">{t('subtitle.mode_bilingual', 'Bilingual')}</option>
                <option value="side_by_side">{t('subtitle.mode_sidebyside', 'Side by side')}</option>
                <option value="target_only">{t('subtitle.mode_target', 'Target only')}</option>
                <option value="source_only">{t('subtitle.mode_source', 'Source only')}</option>
              </select>
            </label>
            <p className="s-hint">
              {t(
                'settings.subtitle.zh_default_hint',
                'Language code zh defaults to Simplified Chinese (简体中文) in live subtitles and translations.',
              )}
            </p>

            </SettingsSection>
          </div>
        )

      case 'data':
        return (
          <div className="s-group s-group--stack">
            <SettingsSection title={t('settings.data.recordings_title', 'Recording storage')}>
            <label className="srow">
              <span className="slabel">{t('settings.general.auto_record', 'Auto-record')}</span>
              <input type="checkbox" checked={settings.auto_record ?? true} onChange={(e) => update('auto_record', e.target.checked)} />
            </label>
            <label className="srow">
              <span className="slabel">{t('settings.general.recordings_retention', 'Keep recordings (days)')}</span>
              <div className="srow-input-group">
                <select
                  value={String(settings.recordings_retention_days ?? 0)}
                  onChange={(e) => update('recordings_retention_days', parseInt(e.target.value, 10) || 0)}
                >
                  <option value="0">{t('settings.general.recordings_retention_forever', 'Forever')}</option>
                  <option value="7">{t('settings.general.recordings_retention_n', '{n} days', { n: 7 })}</option>
                  <option value="14">{t('settings.general.recordings_retention_n', '{n} days', { n: 14 })}</option>
                  <option value="30">{t('settings.general.recordings_retention_n', '{n} days', { n: 30 })}</option>
                  <option value="90">{t('settings.general.recordings_retention_n', '{n} days', { n: 90 })}</option>
                </select>
              </div>
            </label>
            <p className="s-hint">
              {t(
                'settings.general.recordings_retention_hint',
                'Older files are removed when you open the Recordings library. 0 = never auto-delete.',
              )}
            </p>
            <div className="srow">
              <button type="button" className="s-btn" onClick={() => navigate('/recordings')}>
                {t('sidebar.recordings', 'Recordings')}
              </button>
            </div>
            </SettingsSection>
            <SettingsSection title={t('settings.automation.title', 'Post-session Automation')}>
              <label className="srow">
                <span className="slabel">{t('settings.automation.enable', 'Run automatically when a session stops')}</span>
                <input type="checkbox" checked={settings.automation_enabled ?? false} onChange={(e) => update('automation_enabled', e.target.checked)} />
              </label>
              <p className="s-hint">
                {t('settings.automation.hint', 'Off by default. When a session stops, the selected actions run once in the background — never during recording.')}
              </p>
              <label className="srow">
                <span className="slabel">{t('settings.automation.brief', 'AI brief with action items (one LLM call)')}</span>
                <input type="checkbox" checked={settings.automation_summary_enabled ?? true} onChange={(e) => update('automation_summary_enabled', e.target.checked)} />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.automation.terms', 'Glossary term candidates (local, free)')}</span>
                <input type="checkbox" checked={settings.automation_glossary_candidates ?? true} onChange={(e) => update('automation_glossary_candidates', e.target.checked)} />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.automation.docx', 'Export DOCX transcript')}</span>
                <input type="checkbox" checked={settings.automation_export_docx ?? true} onChange={(e) => update('automation_export_docx', e.target.checked)} />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.automation.srt', 'Export SRT subtitles')}</span>
                <input type="checkbox" checked={settings.automation_export_srt ?? false} onChange={(e) => update('automation_export_srt', e.target.checked)} />
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.automation.export_dir', 'Export folder (empty = default)')}</span>
                <div className="srow-input-group">
                  <input
                    value={settings.automation_export_dir ?? ''}
                    onChange={(e) => update('automation_export_dir', e.target.value)}
                    placeholder="D:\\TranscribePro\\exports"
                  />
                </div>
              </label>
              <label className="srow">
                <span className="slabel">{t('settings.automation.webhook', 'Webhook URL (optional)')}</span>
                <div className="srow-input-group">
                  <input
                    value={settings.automation_webhook_url ?? ''}
                    onChange={(e) => update('automation_webhook_url', e.target.value)}
                    placeholder="https://example.com/hook"
                  />
                </div>
              </label>
              <p className="s-hint">
                {t('settings.automation.webhook_hint', 'If set, a JSON report is POSTed after each automated run.')}
              </p>
            </SettingsSection>

            <SettingsSection
              className="s-section--danger"
              title={t('settings.advanced.clear_data_title', 'Clear local data')}
              description={t(
                'settings.advanced.clear_data_hint',
                'Remove history transcripts, recordings, stats and MT cache. API keys, settings and downloaded models are kept.',
              )}
            >
              <div className="srow">
                <span className="slabel">{t('settings.advanced.clear_data_label', 'Local cache')}</span>
                <button
                  type="button"
                  className="s-btn s-btn--danger"
                  disabled={diagBusy}
                  onClick={() => void clearLocalData()}
                >
                  {t('settings.advanced.clear_data_btn', 'Clear history & recordings')}
                </button>
              </div>
            </SettingsSection>

          </div>
        )

      /* ==================== Advanced ==================== */
      case 'advanced':
        return (
          <div className="s-group s-group--stack">
            <SettingsSection
              title={t('settings.advanced.diagnostics_title', 'Diagnostics')}
              description={t(
                'settings.advanced.diagnostics_hint',
                'Copy a redacted pack (settings, devices, engine status, log tails) for troubleshooting. API keys are never included.',
              )}
            >
            <div className="srow">
              <span className="slabel">{t('settings.advanced.diagnostics_actions', 'Support pack')}</span>
              <div className="srow-input-group" style={{ gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className="s-btn s-btn--primary" disabled={diagBusy} onClick={() => void copyDiagnostics()}>
                  {diagBusy ? '…' : t('settings.advanced.diagnostics_copy', 'Copy diagnostics')}
                </button>
                <button type="button" className="s-btn" disabled={diagBusy} onClick={() => void downloadDiagnostics()}>
                  {t('settings.advanced.diagnostics_download', 'Download JSON')}
                </button>
                <button type="button" className="s-btn" disabled={diagBusy} onClick={() => void openLogsFolder()}>
                  {t('settings.advanced.open_logs', 'Open logs folder')}
                </button>
              </div>
            </div>
            <p className="s-hint">
              {t(
                'settings.advanced.diagnostics_one_click',
                'One click copies a redacted JSON report to the clipboard — paste it into chat or email for support.',
              )}
            </p>
            </SettingsSection>

            <SettingsSection
              title={t('settings.advanced.updates_title', 'Updates')}
              description={t(
                'settings.advanced.updates_hint',
                'TranscribePro checks for updates at startup and every 6 hours. Downloads run in the background. Choose when to install and restart.',
              )}
            >
            <div className="srow">
              <span className="slabel">{t('settings.advanced.updates_version', 'App version')}</span>
              <span className="srow-value" style={{ fontVariantNumeric: 'tabular-nums' }}>
                v{updateInfo?.current_version || APP_VERSION}
              </span>
            </div>
            <div className="srow">
              <span className="slabel">{t('settings.advanced.updates_actions', 'Check for updates')}</span>
              <div className="srow-input-group" style={{ gap: 8, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="s-btn s-btn--primary"
                  disabled={updateBusy}
                  onClick={() => {
                    setUpdateBusy(true)
                    // JSON is a fallback; it may describe a different release feed.
                    const electronCheck = window.electronAPI?.checkForAppUpdate?.() ?? Promise.resolve(null)
                    void Promise.all([
                      electronCheck.catch(() => null),
                      api.checkForUpdate().catch(() => null),
                    ])
                      .then(([electronRes, jsonRes]) => {
                        if (electronRes?.ok) {
                          setUpdateInfo(null)
                          window.dispatchEvent(new Event('app-update-show'))
                          return
                        }
                        if (jsonRes) {
                          setUpdateInfo(jsonRes)
                          return
                        }
                        setUpdateInfo({
                          configured: Boolean(electronRes?.ok),
                          update_available: false,
                          current_version: APP_VERSION,
                          version: electronRes?.version ?? null,
                          url: '',
                          changelog: '',
                          message:
                            electronRes?.message
                            || t('settings.advanced.updates_failed', 'Update check failed'),
                        })
                      })
                      .finally(() => setUpdateBusy(false))
                  }}
                >
                  {updateBusy
                    ? t('settings.advanced.updates_checking', 'Checking…')
                    : t('settings.advanced.updates_check', 'Check now')}
                </button>
                {updateInfo?.update_available && updateInfo.url && (
                  <button
                    type="button"
                    className="s-btn"
                    onClick={() => {
                      const url = updateInfo.url
                      if (window.electronAPI?.openExternal) {
                        void window.electronAPI.openExternal(url)
                      } else {
                        window.open(url, '_blank', 'noopener,noreferrer')
                      }
                    }}
                  >
                    {t('settings.advanced.updates_download', 'Open download')}
                  </button>
                )}
              </div>
            </div>
            {appUpdate && appUpdate.event !== 'idle' && (
              <p className="s-hint" role="status" aria-live="polite">
                {t(`settings.advanced.update_status_${appUpdate.event}`, appUpdate.message || '', {
                  version: appUpdate.version || '?',
                  percent: Math.round(appUpdate.percent || 0),
                })}
              </p>
            )}
            {updateInfo && (
              <p className="s-hint" style={{ marginTop: 4 }}>
                {updateInfo.update_available
                  ? t('settings.advanced.updates_available', 'Update available: v{version}', {
                      version: updateInfo.version || '?',
                    })
                  : updateInfo.message
                    || (updateInfo.configured
                      ? t('settings.advanced.updates_latest', 'You are on the latest version')
                      : t('settings.advanced.updates_not_configured', 'Update URL not configured yet'))}
                {updateInfo.changelog ? (
                  <span style={{ display: 'block', marginTop: 6, whiteSpace: 'pre-wrap', maxHeight: 120, overflow: 'auto' }}>
                    {updateInfo.changelog.slice(0, 600)}
                  </span>
                ) : null}
              </p>
            )}
            </SettingsSection>

            <SettingsSection title={t('settings.advanced.other_title', 'Onboarding')}>
            <label className="srow">
              <span className="slabel">{t('settings.advanced.tutorial', 'Tutorial completed')}</span>
              <div className="srow-input-group">
                <input type="checkbox" checked={settings.tutorial_completed ?? false}
                  onChange={(e) => update('tutorial_completed', e.target.checked)} />
                <button className="s-btn s-btn--danger" style={{ marginLeft: 12 }}
                  onClick={() => update('tutorial_completed', false)}>
                  {t('settings.advanced.tutorial_reset', 'Reset tutorial hints')}
                </button>
              </div>
            </label>
            </SettingsSection>

          </div>
        )
    }
  }

  return (
    <div
      className="settings-page"
      ref={pageRef}
      onClick={(event) => {
        const menu = failoverMenuRef.current
        if (menu?.open && event.target instanceof Node && !menu.contains(event.target)) {
          menu.open = false
        }
      }}
    >
      <div className="settings-layout">
        <aside className="settings-nav" aria-label={t('settings.categories', 'Settings categories')}>
          <button type="button" className="settings-back" onClick={() => navigate(returnTo)}>
            ← {t('settings.back', 'Back to workspace')}
          </button>
          {visibleTabs.map((tab) => (
            <button type="button" key={tab.key} className={`settings-nav-item ${activeTab === tab.key ? 'active' : ''}`}
              aria-current={activeTab === tab.key ? 'page' : undefined} onClick={() => setActiveTab(tab.key)}>
              {t(tab.labelKey)}
              {tab.key === 'api' && providerDraftDirty && <span className="settings-draft-mark" aria-label={t('settings.api.unsaved_title', 'Unsaved provider changes')}>•</span>}
            </button>
          ))}
        </aside>
        <div className="settings-content">
          <h2>{t(APP_TABS.find((tab) => tab.key === activeTab)?.labelKey || '')}</h2>
          <p className="settings-content-lead">
            {activeTab === 'general' && t('settings.lead.general', 'Appearance, language, and workspace preferences.')}
            {activeTab === 'api' && t('settings.lead.api', 'Providers and model library for recognition, translation, and TTS.')}
            {activeTab === 'asr' && t('settings.lead.asr', 'How speech is turned into text — cloud or fully local.')}
            {activeTab === 'mt' && t('settings.lead.mt', 'How text is translated between languages.')}
            {activeTab === 'tts' && t('settings.lead.tts', 'How translated speech is spoken back.')}
            {activeTab === 'subtitle' && t('settings.lead.subtitle', 'Fonts, colors, layout and floating subtitles.')}
            {activeTab === 'data' && t('settings.lead.data', 'Recording storage, retention and post-session actions.')}
            {activeTab === 'advanced' && t('settings.lead.advanced', 'Software updates, diagnostics and onboarding.')}
          </p>
          <p className="settings-save-note">
            {activeTab === 'api'
              ? t('settings.api.manual_save_hint', 'Connection details and models require Save profile. Other switches save automatically.')
              : t('settings.auto_save_hint', 'Changes are saved automatically.')}
          </p>
          <div className="setting-group" key={activeTab}>
            {renderTab()}
          </div>
        </div>
      </div>

      <div className="setting-foot">
        {message && (
          <div className={`st-toast ${messageKind === 'error' ? 'err' : messageKind === 'success' ? 'ok' : ''}`} role="status" aria-live="polite">
            {message}
          </div>
        )}
        {saving && <div className="st-toast saving">{t('settings.saving', 'Saving...')}</div>}
      </div>
    </div>
  )
}

/** Speaker diarization backend/model status + optional prepare (download). */
const SpeakerDiarizationStatusHint: React.FC<{ enabled: boolean }> = ({ enabled }) => {
  const { t } = useTranslation()
  const [status, setStatus] = useState<{
    neural_installed?: boolean
    neural_ready?: boolean
    model_file_ready?: boolean
    engine?: string
    backend_pref?: string
    load_error?: string | null
  } | null>(null)
  const [busy, setBusy] = useState(false)

  const refresh = () => {
    api.getSpeakerStatus()
      .then(setStatus)
      .catch(() => setStatus(null))
  }

  useEffect(() => {
    if (!enabled) return
    refresh()
  }, [enabled])

  if (!enabled) return null
  if (!status) {
    return <p className="s-hint">{t('settings.subtitle.diarization_status_checking', 'Checking speaker engine…')}</p>
  }

  const neuralOk = status.neural_ready || status.model_file_ready
  return (
    <div className="srow" style={{ alignItems: 'flex-start' }}>
      <span className="slabel">{t('settings.subtitle.diarization_status', 'Status')}</span>
      <div style={{ flex: 1 }}>
        <p className="s-hint" style={{ margin: 0 }}>
          {!status.neural_installed
            ? t('settings.subtitle.diarization_no_sherpa', 'sherpa-onnx not installed — using acoustic fallback. pip install sherpa-onnx')
            : neuralOk
              ? t('settings.subtitle.diarization_neural_ready', 'Neural embedding ready (or model on disk).')
              : t('settings.subtitle.diarization_neural_pending', 'Neural model not downloaded yet — first session will fetch it, or click Prepare.')}
          {status.load_error ? ` · ${status.load_error}` : ''}
        </p>
        {status.neural_installed && !status.neural_ready && (
          <button
            type="button"
            className="s-btn s-btn--primary"
            style={{ marginTop: 8 }}
            disabled={busy}
            onClick={async () => {
              setBusy(true)
              try {
                await api.prepareSpeakerModel()
                refresh()
              } catch {
                refresh()
              } finally {
                setBusy(false)
              }
            }}
          >
            {busy
              ? t('settings.subtitle.diarization_preparing', 'Downloading…')
              : t('settings.subtitle.diarization_prepare', 'Prepare neural model')}
          </button>
        )}
      </div>
    </div>
  )
}

/** Lightweight local ASR package/model status (no download side effects). */
const LocalAsrStatusHint: React.FC = () => {
  const { t } = useTranslation()
  const [preparing, setPreparing] = useState(false)
  const [prepareError, setPrepareError] = useState('')
  const [status, setStatus] = useState<{
    available: boolean
    model: string
    loaded: boolean
    models_dir: string
    error?: string | null
    load_error?: string | null
  } | null>(null)

  useEffect(() => {
    let cancelled = false
    api.getLocalAsrStatus()
      .then((res) => {
        if (!cancelled) setStatus(res)
      })
      .catch(() => {
        if (!cancelled) {
          setStatus({
            available: false,
            model: 'tiny',
            loaded: false,
            models_dir: '',
            error: 'status unavailable',
          })
        }
      })
    return () => { cancelled = true }
  }, [])

  if (!status) {
    return <p className="s-hint">{t('settings.asr.local_status_checking', 'Checking local ASR…')}</p>
  }

  if (!status.available) {
    return (
      <p className="s-hint" style={{ color: 'var(--danger, #ef4444)' }}>
        {t(
          'settings.asr.local_missing',
          'faster-whisper is not installed in the daemon Python. Run: pip install faster-whisper',
        )}
        {status.error ? ` (${status.error})` : ''}
      </p>
    )
  }

  return (
    <div className="s-local-asr-status" aria-live="polite">
      <p className="s-hint">
        {status.loaded
          ? t('settings.asr.local_ready', 'Local model loaded and ready.')
          : t('settings.asr.local_not_loaded', 'Package OK — model loads on first transcription.')}
        {status.models_dir ? ` · ${status.models_dir}` : ''}
        {status.load_error ? ` · ${status.load_error}` : ''}
      </p>
      <button type="button" className="s-btn" disabled={preparing}
        onClick={async () => {
          setPreparing(true)
          setPrepareError('')
          try { setStatus(await api.prepareLocalAsr()) }
          catch (exc: any) { setPrepareError(String(exc?.message || exc)) }
          finally { setPreparing(false) }
        }}>
        {preparing ? t('settings.asr.preparing', 'Downloading / loading model…')
          : t('settings.asr.prepare', 'Prepare / retry local model')}
      </button>
      {prepareError && <p className="s-hint" role="alert">{prepareError}</p>}
    </div>
  )
}
