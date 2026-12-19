/**
 * TranscribePro Desktop - Console page
 *
 * Main components:
 *   1. ControlCard — Device/language selection + Start/Stop buttons
 * 2. SubtitlePanel — (to accommodate)
 */

import React, { useState, useCallback, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { SubtitlePanel } from '../components/SubtitlePanel'
import { api } from '../api/client'
import { useTranslation } from '../i18n'
import type { Direction, SubtitleEntry, SubtitleCopyProgress, WSEvent, TranslationResult, StatusData, ErrorData, SessionEndedData, AsrPartialData, MeetingBrief, SpeechOutputData, AppSettings, SendMonitorMode } from '../types'
import {
  EarIcon, MessageIcon, SwapIcon,
  PlayIcon, StopIcon, CloseIcon, SlidersIcon, SettingsIcon, SplitViewIcon, KeyboardIcon, ChatIcon,
} from '../components/Icons'
import { languageOptions } from '../shared/constants'
import { normalizeUiLangCode } from '../shared/languages'
import { SCENE_ORDER, getScene, sceneSettingsPatch, type SceneId } from '../shared/scenes'
import { ActionErrorBanner } from '../components/ActionErrorBanner'
import { ToastStack, type ToastItem } from '../components/Toast'
import { OutputVolumeControl } from '../components/OutputVolumeControl'
import { ReceivePlaybackBar } from '../components/ReceivePlaybackBar'
import { VolumeMeter } from '../components/VolumeMeter'
import { PhraseDrawer } from '../features/phrases/PhraseDrawer'
import { PrivateModeModal } from '../components/PrivateModeModal'
import { classifyError, isRecoveredByTranslation } from '../shared/errorMap'
import { countRealSubtitles, resolveResumeActionMode, type ResumableSession } from '../shared/sessionResume'
import { shouldWarnReceiveLoopback } from '../shared/receivePlayback'
import { canUseSendLocalMonitor, shouldWarnSonarMicInput } from '../shared/virtualAudio'
import { shouldSubmitTypedSpeechKey } from '../shared/typedSpeechKey'

interface ConsolePageProps {
  streamType: Direction
  streamStatus: Record<Direction, StatusData>
  sendCommand: (data: Record<string, any>) => void
  subtitleEntries: Record<Direction, SubtitleEntry[]>
  lastSessions: Record<Direction, ResumableSession | null>
  copyProgress: Record<Direction, SubtitleCopyProgress>
  onCopyProgress: (direction: Direction, scope: number, through: number) => void
  onRetryTranslation: (direction: Direction, part: SubtitleEntry) => Promise<void>
  subtitleSplitView: boolean
  onToggleSubtitleSplitView: () => void
  speechOutput?: SpeechOutputData | null
  privateSwitchNonce?: number
}

const DEFAULT_ROUTES = {
  receive: { source: 'fr', target: 'zh', device: 'system:default' },
  send: { source: 'zh', target: 'en', device: 'mic:default' },
}
const MAX_TYPED_SPEECH_CHARS = 500
const TYPED_ERRORS: Record<string, string> = {
  typed_invalid_text: 'console.typed_invalid_text',
  typed_queue_full: 'console.typed_queue_full',
  typed_wait_for_output: 'console.typed_wait_for_output',
  typed_transcription_only: 'console.typed_transcription_only',
  typed_route_changed: 'console.typed_route_changed',
}

export const ConsolePage: React.FC<ConsolePageProps> = ({
  streamType, streamStatus, sendCommand, subtitleEntries, lastSessions, speechOutput, copyProgress,
  onCopyProgress, onRetryTranslation, subtitleSplitView, onToggleSubtitleSplitView, privateSwitchNonce = 0,
}) => {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const status = streamStatus[streamType]
  const sourceLangOptions = languageOptions(t, { includeAuto: true })
  const targetLangOptions = languageOptions(t, { includeAuto: false })
 // 
  const [recvDevices, setRecvDevices] = useState<{ label: string; val: string }[]>([])
  const [macAudio, setMacAudio] = useState(false)
  const [sendDevices, setSendDevices] = useState<{ label: string; val: string }[]>([])
  const [outputDevices, setOutputDevices] = useState<{ label: string; val: string }[]>([])
  const [receiveOutputDevices, setReceiveOutputDevices] = useState<{ id: string; name: string }[]>([])
  const [receiveTtsEnabled, setReceiveTtsEnabled] = useState(false)
  const [receiveTtsOutputDevice, setReceiveTtsOutputDevice] = useState('system')
  const [receiveTtsVolume, setReceiveTtsVolume] = useState(70)
  const [routes, setRoutes] = useState(DEFAULT_ROUTES)
  const [routesReady, setRoutesReady] = useState(false)
  const { source: languageSource, target: languageTarget, device: selectedDevice } = routes[streamType]
  const updateRoute = (patch: Partial<(typeof routes)[Direction]>) =>
    setRoutes(current => ({ ...current, [streamType]: { ...current[streamType], ...patch } }))
  const setSelectedDevice = (device: string) => updateRoute({ device })
  const setLanguageSource = (source: string) => updateRoute({ source })
  const setLanguageTarget = (target: string) => updateRoute({ target })
  const [selectedOutputDevice, setSelectedOutputDevice] = useState('default')
  const [sendMonitorMode, setSendMonitorMode] = useState<SendMonitorMode>('off')
  const [virtualCableDetected, setVirtualCableDetected] = useState<boolean | null>(null)
  const [testingOutput, setTestingOutput] = useState(false)
  const [typedOpen, setTypedOpen] = useState(false)
  const [phraseDrawerOpen, setPhraseDrawerOpen] = useState(false)
  const [typedDraft, setTypedDraft] = useState('')
  const [typedSubmitting, setTypedSubmitting] = useState(false)
  const [typedAccepted, setTypedAccepted] = useState(false)
  const [typedError, setTypedError] = useState('')
  const typedSubmitLock = useRef(false)
  const [processes, setProcesses] = useState<{ name: string; pid: number }[]>([])
  const [processHelperOk, setProcessHelperOk] = useState(true)
  const [processListSource, setProcessListSource] = useState('none')
  const [selectedProcess, setSelectedProcess] = useState('')
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [moreOpen, setMoreOpen] = useState(false)
  const [transcribeOnly, setTranscribeOnly] = useState(false)
  const [ttsVolume, setTtsVolume] = useState(100)
  const [ttsMuted, setTtsMuted] = useState(false)
  const [offlineMode, setOfflineMode] = useState(false)
  const [modeSwitching, setModeSwitching] = useState(false)
  const [privateModalOpen, setPrivateModalOpen] = useState(false)
  const [activeScene, setActiveScene] = useState<SceneId>('meeting')
  const [packOffer, setPackOffer] = useState<SessionEndedData | null>(null)
  const [firstSubCue, setFirstSubCue] = useState(false)
  const firstSubSeenRef = useRef(false)
  const [packLoading, setPackLoading] = useState(false)
  const [packError, setPackError] = useState('')
  const [packSummary, setPackSummary] = useState<string | null>(null)
  const [packBrief, setPackBrief] = useState<MeetingBrief | null>(null)
  const [connectivity, setConnectivity] = useState<{
    checking: boolean
    ok: boolean | null
    code?: string | null
    message?: string
  }>({ checking: true, ok: null })

 // 
  const [pendingStreams, setPendingStreams] = useState<Record<Direction, boolean>>({ receive: false, send: false })
  const pending = pendingStreams[streamType]
  const setPendingFor = (direction: Direction, value: boolean) => {
    setPendingStreams(current => current[direction] === value ? current : { ...current, [direction]: value })
  }
  const setPending = (value: boolean) => setPendingFor(streamType, value)
  const [streamErrors, setStreamErrors] = useState<Partial<Record<Direction, ErrorData>>>({})
  const errorText = streamErrors[streamType]?.message || ''
  const errorCode = streamErrors[streamType]?.code || null
  const clearStreamError = (direction: Direction) => {
    setStreamErrors(current => current[direction] ? { ...current, [direction]: undefined } : current)
  }
  // Non-blocking notifications (e.g. recorder write failures) — keep
  // them out of the actionable banner so the user is informed but not
  // forced to dismiss a half-screen overlay for transient issues.
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const pushToast = useCallback((item: Omit<ToastItem, 'id'>) => {
    const id = `t-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
    setToasts((prev) => [...prev, { ...item, id }])
  }, [])
  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

 // 
  // Live draft text from the streaming zipformer tap; replaced on each final.
  const [partialText, setPartialText] = useState('')

  const saveSendRoute = (patch: Partial<AppSettings>) => {
    api.updateSettings(patch).catch((error: Error) => pushToast({
      title: t('console.speech_route_save_failed', 'Could not save audio settings'),
      message: error.message,
      variant: 'warn',
    }))
  }

  const runConnectivityCheck = useCallback(async () => {
    setConnectivity((prev) => ({ ...prev, checking: true }))
    try {
      const res = await api.checkConnectivity()
      setConnectivity({
        checking: false,
        ok: res.ok,
        code: res.code,
        message: res.message,
      })
    } catch {
      setConnectivity({
        checking: false,
        ok: false,
        code: 'network',
        message: 'Connectivity check failed',
      })
    }
  }, [])

  useEffect(() => {
    runConnectivityCheck()
    const timer = window.setInterval(runConnectivityCheck, 120000)
    return () => window.clearInterval(timer)
  }, [runConnectivityCheck])

  // Devices Loading
  useEffect(() => {
    let active = true
    const load = async () => {
      try {
        const d = await api.getDevices()
        if (!active) return
        const mac = d.mac_audio === true
        setMacAudio(mac)
        const recv = [{ label: mac ? 'BlackHole 16ch' : t('receive.device_default_system', 'System Audio (Default)'), val: 'system:default' }]
        for (const dev of d.system_loopback)
          if (dev.id !== 'system:default') recv.push({ label: `🖥 ${dev.name}`, val: dev.id })
        for (const mic of d.microphones)
          recv.push({ label: `🎤 ${mic.name}`, val: `mic:${mic.id}` })
        setRecvDevices(recv)

        const send: { label: string; val: string }[] = [{ label: t('receive.device_default_mic', 'Default Microphone'), val: 'mic:default' }]
        for (const mic of d.microphones)
          if (!mic.is_loopback) send.push({ label: mic.name, val: `mic:${mic.id}` })
        setSendDevices(send)

        const outputs = [
          { label: t('console.output_auto', 'Auto · Prefer virtual cable'), val: 'default' },
          { label: t('console.output_virtual_only'), val: 'vb-cable' },
          { label: t('receive.device_default_speaker', 'Default speaker'), val: 'system' },
        ]
        const devices = d.outputs || []
        setVirtualCableDetected(devices.some(device => device.id === 'vb-cable'))
        for (const output of devices) {
          if (output.id !== 'vb-cable') outputs.push({ label: output.name, val: output.id })
        }
        setOutputDevices(mac ? [{ label: 'BlackHole 2ch', val: 'vb-cable' }] : outputs)
        setReceiveOutputDevices(d.receive_outputs || [])
      } catch {}
    }
    load()
    window.addEventListener('focus', load)
    const timer = macAudio || selectedOutputDevice === 'vb-cable' ? window.setInterval(load, 5000) : undefined
    return () => {
      active = false
      window.removeEventListener('focus', load)
      window.clearInterval(timer)
    }
  }, [macAudio, selectedOutputDevice, t])

  // Apply choices from first-run wizard
  useEffect(() => {
    const onDone = (event: Event) => {
      const detail = (event as CustomEvent<{
        device_id?: string
        source_lang?: string
        target_lang?: string
        scene?: SceneId
        start_receive?: boolean
        start_send?: boolean
      }>).detail
      if (!detail) return
      if (detail.scene) setActiveScene(getScene(detail.scene).id)
      if (detail.source_lang) setLanguageSource(detail.source_lang)
      if (detail.target_lang) setLanguageTarget(detail.target_lang)
      if (detail.device_id && streamType === 'receive') setSelectedDevice(detail.device_id)
      const shouldStartReceive = detail.start_receive && streamType === 'receive' && !status.running
      const shouldStartSend = detail.start_send && streamType === 'send' && !status.running
      if (shouldStartReceive || shouldStartSend) {
        // Defer so state updates / route switch apply before start
        window.setTimeout(() => {
          setPending(true)
          window.dispatchEvent(new CustomEvent('subtitle-clear', { detail: { direction: streamType } }))
          if (shouldStartReceive) {
            api.updateSettings({
              last_receive_source_lang: detail.source_lang,
              last_receive_target_lang: detail.target_lang,
            }).catch(() => {})
            sendCommand({
              command: 'start_receive',
              source_lang: detail.source_lang,
              target_lang: detail.target_lang,
              device_id: detail.device_id,
            })
          } else {
            api.updateSettings({
              last_send_source_lang: detail.source_lang,
              last_send_target_lang: detail.target_lang,
              last_send_input_device: detail.device_id?.startsWith('mic:') ? detail.device_id : undefined,
            }).catch(() => {})
            sendCommand({
              command: 'start_send',
              source_lang: detail.source_lang,
              target_lang: detail.target_lang,
              device_id: detail.device_id?.startsWith('mic:') ? detail.device_id : undefined,
            })
          }
        }, shouldStartSend ? 120 : 50)
      }
    }
    window.addEventListener('onboarding-finished', onDone)
    return () => window.removeEventListener('onboarding-finished', onDone)
  }, [streamType, status.running, sendCommand])

  const refreshProcesses = useCallback(() => {
    api.getProcesses()
      .then((info) => {
        const list = info.processes || []
        setProcesses(list)
        setProcessHelperOk(info.helper_ok !== false)
        setProcessListSource(info.source || 'none')
      })
      .catch(() => {
        setProcesses([])
        setProcessHelperOk(false)
        setProcessListSource('none')
      })
  }, [])

  useEffect(() => {
    const showReceiveApps = advancedOpen && !streamStatus.receive.running
    const showSendApps = streamType === 'send' && !streamStatus.send.running
    if (macAudio || (!showReceiveApps && !showSendApps)) return
    refreshProcesses()
    // WASAPI sessions only appear while audio is active; poll only while the scope picker is open.
    const timer = window.setInterval(refreshProcesses, 8000)
    return () => window.clearInterval(timer)
  }, [macAudio, advancedOpen, streamType, streamStatus.receive.running, streamStatus.send.running, refreshProcesses])

 // WS 
  const handleEvent = useCallback((ev: WSEvent) => {
    const { direction } = ev.data
    if (ev.type === 'volume') return
    if (ev.type === 'status') {
      setPendingFor(direction, false)
      if (ev.data.status === 'Running') clearStreamError(direction)
    }
    if (ev.type === 'session_ended') {
      const ended = ev.data as SessionEndedData
      if (ended.direction !== streamType) return
      if ((ended.sentence_count || 0) > 0) {
        setPackOffer(ended)
        setPackSummary(null)
        setPackBrief(null)
        setPackError('')
      }
      return
    }
    if (ev.type === 'error') {
      setPendingFor(direction, false)
      const err = ev.data as ErrorData
      // Recorder failures are informational — route to a non-blocking
      // toast instead of a half-screen banner. Use the classified
      // title/message so users see the same wording as the rest of the
      // app, regardless of the raw error string from the daemon.
      const classified = classifyError(err.message || '', err.code || null)
      if (classified.code === 'unknown') {
        // An unclassified transient error must not block a session that is
        // still producing subtitles. Keep useful non-generic details as a
        // small warning; the generic fallback is only logged for diagnostics.
        const raw = String(err.message || '').trim()
        if (raw && !/unknown error|something went wrong|发生未知错误|出了错/i.test(raw)) {
          pushToast({
            title: t('errors.unknown_title', 'Something went wrong'),
            message: raw,
            variant: 'warn',
          })
        }
        console.warn('[TranscribePro] ignored unclassified pipeline error:', raw || '(no detail)')
        return
      }
      if (classified.code === 'recorder') {
        pushToast({
          title: t(classified.titleKey, classified.titleFallback),
          // Prefer the raw error (e.g. "Could not open recording file:
          // Permission denied") over the generic message fallback — the
          // user clicked a session, they want to know WHAT failed.
          message: err.message || t(classified.messageKey, classified.messageFallback),
          variant: 'warn',
        })
        return
      }
      setStreamErrors(current => ({ ...current, [direction]: err }))
    }
    else if (ev.type === 'asr_partial' && direction === streamType) {
      // Streaming zipformer draft; super low-cost, just shows up live.
      setPartialText((ev.data as AsrPartialData).text || '')
    }
    else if (ev.type === 'translation') {
      const result = ev.data as TranslationResult
      if (result.is_final !== false && !result.translation_failed && result.text) {
        setStreamErrors(current => {
          const error = current[direction]
          return error && isRecoveredByTranslation(error.message, error.code || null)
            ? { ...current, [direction]: undefined }
            : current
        })
      }
      if (direction !== streamType || result.input_kind === 'typed') return
      // A final sentence just committed - drop the streaming draft so it
      // doesn't sit stale on screen until the next partial arrives.
      setPartialText('')
      if (!firstSubSeenRef.current && (result.source_text || result.text)) {
        firstSubSeenRef.current = true
        setFirstSubCue(true)
        window.setTimeout(() => setFirstSubCue(false), 6000)
      }
    }
  }, [streamType, pushToast, t])

  const generatePack = useCallback(async () => {
    if (!packOffer || packLoading) return
    setPackLoading(true)
    setPackError('')
    try {
      const res = await api.generateScenePack(packOffer.session_id, packOffer.scene)
      if (res.kind === 'brief' && res.brief) {
        setPackBrief(res.brief)
        setPackSummary(null)
      } else {
        setPackSummary(res.summary || '')
        setPackBrief(null)
      }
    } catch (err: any) {
      setPackError(err?.message || t('scene.pack_failed', 'Could not generate scene notes.'))
    } finally {
      setPackLoading(false)
    }
  }, [packOffer, packLoading, t])

  const exportPackZip = useCallback(async () => {
    if (!packOffer || packLoading) return
    setPackLoading(true)
    setPackError('')
    try {
      const { blob, filename } = await api.exportScenePack(packOffer.session_id, packOffer.scene, true)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename || `session-${packOffer.session_id}.zip`
      a.click()
      URL.revokeObjectURL(url)
    } catch (err: any) {
      setPackError(err?.message || t('session_hub.export_failed', 'Could not export pack.'))
    } finally {
      setPackLoading(false)
    }
  }, [packOffer, packLoading, t])

  const dismissSessionHub = useCallback(() => {
    setPackOffer(null)
    setPackSummary(null)
    setPackBrief(null)
    setPackError('')
  }, [])

  useEffect(() => {
    const listener = (event: Event) => handleEvent((event as CustomEvent<WSEvent>).detail)
    window.addEventListener('transcribepro-ws', listener)
    return () => window.removeEventListener('transcribepro-ws', listener)
  }, [handleEvent])

  const startStream = async (direction: Direction, opts?: { resumeSessionId?: string }) => {
    const { source, target, device } = routes[direction]
    if (direction === 'send' && !transcribeOnly) {
      setTtsMuted(false)
      await api.updateSettings({
        last_send_source_lang: source,
        last_send_target_lang: target,
        last_send_input_device: device.startsWith('mic:') ? device : undefined,
        last_send_output_device: macAudio ? 'vb-cable' : selectedOutputDevice,
        last_send_transcribe_only: transcribeOnly,
        tts_mute: false,
      }).catch((error: Error) => pushToast({
        variant: 'warn',
        title: t('console.remember_lang_failed', 'Could not remember language: {msg}', { msg: error.message }),
      }))
    } else {
      api.updateSettings(direction === 'receive'
        ? {
            last_receive_source_lang: source,
            last_receive_target_lang: target,
            receive_tts_enabled: receiveTtsEnabled,
            receive_tts_output_device: receiveTtsOutputDevice,
          }
        : {
            last_send_source_lang: source, last_send_target_lang: target,
            last_send_input_device: device.startsWith('mic:') ? device : undefined,
            last_send_output_device: macAudio ? 'vb-cable' : selectedOutputDevice,
            last_send_transcribe_only: transcribeOnly,
          }
      ).catch((error: Error) => pushToast({
        variant: 'warn',
        title: t('console.remember_lang_failed', 'Could not remember language: {msg}', { msg: error.message }),
      }))
    }
    sendCommand({
      command: `start_${direction}`,
      source_lang: source,
      target_lang: target,
      device_id: device,
      ...(opts?.resumeSessionId ? { resume_session_id: opts.resumeSessionId } : {}),
      ...(direction === 'receive'
        ? {
            process_id: !macAudio && selectedProcess ? Number(selectedProcess) : undefined,
            receive_tts_enabled: receiveTtsEnabled,
            output_device: receiveTtsOutputDevice,
          }
        : { output_device: macAudio ? 'vb-cable' : selectedOutputDevice, transcribe_only: transcribeOnly }),
    })
  }

  const streamBusy = (direction: Direction) => pendingStreams[direction] || streamStatus[direction].status === 'Stopping'
    || (!routesReady && !streamStatus[direction].running) || (direction === 'send' && testingOutput)

  const resumeModeFor = (direction: Direction) =>
    resolveResumeActionMode(lastSessions[direction], countRealSubtitles(subtitleEntries[direction]) > 0)

  const startWithMode = (direction: Direction, resume: boolean) => {
    if (streamBusy(direction)) return
    clearStreamError(direction)
    setPendingFor(direction, true)
    dismissSessionHub()
    const resumeSessionId = resume ? lastSessions[direction]?.sessionId : undefined
    if (!resumeSessionId && direction === 'receive') {
      window.dispatchEvent(new CustomEvent('subtitle-clear', { detail: { direction } }))
    }
    void startStream(direction, { resumeSessionId })
  }

  const toggle = (direction: Direction) => {
    if (streamBusy(direction)) return
    if (streamStatus[direction].running) {
      clearStreamError(direction)
      setPendingFor(direction, true)
      sendCommand({ command: `stop_${direction}` })
      return
    }
    startWithMode(direction, resumeModeFor(direction) === 'resume_primary')
  }

  useEffect(() => {
    let active = true
    let retry: number | undefined
    const load = () => {
      api.getSettings().then((saved) => {
        if (!active) return
        setActiveScene(getScene(saved.active_scene).id)
        setRoutes(current => ({
          receive: {
            ...current.receive,
            ...(saved.remember_language && {
              source: normalizeUiLangCode(saved.last_receive_source_lang, current.receive.source),
              target: normalizeUiLangCode(saved.last_receive_target_lang, current.receive.target),
            }),
          },
          send: {
            ...current.send,
            device: saved.last_send_input_device?.startsWith('mic:') ? saved.last_send_input_device : current.send.device,
            ...(saved.remember_language && {
              source: normalizeUiLangCode(saved.last_send_source_lang, current.send.source),
              target: normalizeUiLangCode(saved.last_send_target_lang, current.send.target),
            }),
          },
        }))
        setSelectedOutputDevice(saved.last_send_output_device || 'default')
        setTranscribeOnly(saved.last_send_transcribe_only ?? false)
        setTtsVolume(saved.tts_volume ?? 100)
        setTtsMuted(saved.tts_mute ?? false)
        setReceiveTtsEnabled(saved.receive_tts_enabled ?? false)
        setReceiveTtsOutputDevice(saved.receive_tts_output_device || 'system')
        setReceiveTtsVolume(saved.receive_tts_volume ?? 70)
        setSendMonitorMode(saved.send_monitor_mode || 'off')
        setOfflineMode(Boolean(saved.offline_mode))
        setRoutesReady(true)
      }).catch(() => {
        if (active) retry = window.setTimeout(load, 2000)
      })
    }
    load()
    return () => {
      active = false
      window.clearTimeout(retry)
    }
  }, [])

  const applyScene = useCallback(async (sceneId: SceneId) => {
    if (status.running) return
    const scene = getScene(sceneId)
    setActiveScene(scene.id)
    try {
      await api.updateSettings(sceneSettingsPatch(scene.id))
    } catch (exc: any) {
      // Still switch the UI direction (the user clicked the chip
      // expecting that to happen) but warn them so the choice survives
      // a reload.
      const detail = String(exc?.message || exc || 'unknown error')
      pushToast({
        variant: 'error',
        title: t('console.scene_save_failed', 'Scene applied but settings failed to save: {msg}', { msg: detail }),
      })
    }
    if (scene.stream === 'send' && streamType !== 'send') navigate('/send')
    else if (scene.stream === 'receive' && streamType !== 'receive') navigate('/')
  }, [status.running, streamType, navigate, pushToast, t])

 // 
  const swapLang = () => {
    if (languageSource === 'auto') return
    setLanguageSource(languageTarget)
    setLanguageTarget(languageSource)
    if (streamType === 'send') saveSendRoute({
      last_send_source_lang: languageTarget,
      last_send_target_lang: languageSource,
    })
  }

  const handleQuickModeToggle = useCallback(async (targetOffline: boolean) => {
    if (modeSwitching || targetOffline === offlineMode) return
    if (streamStatus.receive.running || streamStatus.send.running) {
      pushToast({
        variant: 'warn',
        title: t('private_mode.stop_first_title', 'Stop active translation first'),
        message: t('private_mode.stop_first_msg', 'Please stop listening or speaking before switching between Cloud and Private Mode.'),
      })
      return
    }
    setModeSwitching(true)
    try {
      if (!targetOffline) {
        await api.updateSettings({ offline_mode: false })
        setOfflineMode(false)
        window.dispatchEvent(new CustomEvent('offline-mode-change', { detail: false }))
        void runConnectivityCheck()
        pushToast({
          variant: 'info',
          title: t('private_mode.switched_cloud_title', 'Switched to Cloud Mode'),
          message: t('private_mode.switched_cloud_msg', 'Your cloud API settings have been restored automatically.'),
        })
        return
      }
      const localStatus = await api.getLocalPrivateStatus()
      if (!localStatus.ready) {
        setPrivateModalOpen(true)
        return
      }
      const cachedAsr = localStatus.asr?.cached_models || []
      const configuredAsr = (localStatus.asr?.model || '').trim().toLowerCase()
      const targetAsr = (configuredAsr && cachedAsr.includes(configuredAsr))
        ? configuredAsr
        : (cachedAsr[0] || localStatus.hardware.recommended_asr_model || 'small')
      const targetModel = localStatus.ollama.configured_model || localStatus.hardware.recommended_ollama_model
      const isHeavyLocalLlm = /(?:7b|8b|9b|12b|14b|latest)$/i.test(targetModel)
      const isNvidiaGpu = Boolean(
        localStatus.hardware.has_dedicated_gpu
        && /nvidia|geforce|rtx|gtx|quadro/i.test(localStatus.hardware.gpu_name || ''),
      )
      const asrDevicePatch = (localStatus.hardware.vram_gb > 0 && localStatus.hardware.vram_gb <= 9.0 && isHeavyLocalLlm)
        ? { asr_local_device: 'cpu' as const }
        : (isNvidiaGpu && localStatus.hardware.vram_gb >= 3.5)
          ? { asr_local_device: 'cuda' as const }
          : {}
      await api.updateSettings({
        offline_mode: true,
        ollama_model: targetModel,
        asr_local_model: targetAsr,
        ...asrDevicePatch,
        tts_engine: 'sherpa',
      })
      setOfflineMode(true)
      window.dispatchEvent(new CustomEvent('offline-mode-change', { detail: true }))
      void runConnectivityCheck()
      pushToast({
        variant: 'info',
        title: t('private_mode.switched_private_title', 'Switched to Private Mode'),
        message: t('private_mode.switched_private_msg', '100% local & offline ({model}). Warming up GPU in background…', {
          model: targetModel,
        }),
      })
      // Non-blocking background warm-up so the user can stay on the console immediately.
      void api.warmupOllama(targetModel).catch(() => {})
      void api.prepareLocalAsr().catch(() => {})
      const ttsLangs = receiveTtsEnabled ? [routes.send.target, routes.receive.target] : [routes.send.target]
      void api.prepareOfflineTts(ttsLangs).catch(() => {})
    } catch (err: any) {
      pushToast({
        variant: 'error',
        title: t('private_mode.switch_failed', 'Could not switch mode'),
        message: err?.message || String(err || ''),
      })
    } finally {
      setModeSwitching(false)
    }
  }, [
    modeSwitching,
    offlineMode,
    streamStatus.receive.running,
    streamStatus.send.running,
    pushToast,
    t,
    runConnectivityCheck,
    routes.send.target,
    routes.receive.target,
    receiveTtsEnabled,
  ])

  const handledPrivateSwitchRef = useRef(0)
  useEffect(() => {
    if (!routesReady || privateSwitchNonce <= handledPrivateSwitchRef.current) return
    handledPrivateSwitchRef.current = privateSwitchNonce
    void handleQuickModeToggle(true)
  }, [routesReady, privateSwitchNonce, handleQuickModeToggle])

 // entries
  const running = status.running
  const stopping = status.status === 'Stopping'
  const sendStatus = streamStatus.send
  const sendTranscribeOnly = sendStatus.running && sendStatus.output_device !== undefined
    ? sendStatus.output_device === null
    : transcribeOnly
  const inputDevice = (running && status.input_device) || selectedDevice || 'mic:default'
  const outputDevice = macAudio ? 'vb-cable' : (running && status.output_device) || selectedOutputDevice
  const outputAvailable = ['default', 'system', 'vb-cable'].includes(outputDevice)
    || outputDevices.some((device) => device.val === outputDevice)
  const sendOutputDevice = macAudio ? 'vb-cable' : (sendStatus.running && sendStatus.output_device) || selectedOutputDevice
  const typedVisible = streamType === 'send' && typedOpen
  const showSpeechRoute = !sendTranscribeOnly || (typedVisible && !sendStatus.running)
  const cableWarning = showSpeechRoute && sendOutputDevice === 'vb-cable'
    && (virtualCableDetected === false || ((sendStatus.running || sendStatus.text_only) && speechOutput?.virtual_cable_unavailable))
    ? macAudio ? t('console.output_blackhole_missing') : t('console.output_virtual_missing')
    : ''
  const sonarMicWarning = streamType === 'send' && shouldWarnSonarMicInput(macAudio, inputDevice, sendDevices)
    ? t('console.sonar_mic_warning', 'SteelSeries Sonar Microphone detected. Select your physical microphone directly to avoid noise-gate cutoffs on long sentences.')
    : ''
  const localMonitorAllowed = canUseSendLocalMonitor(macAudio, outputDevice, outputDevices)
  const receiveLoopbackWarn = shouldWarnReceiveLoopback({
    macAudio,
    receiveTtsEnabled,
    selectedDevice: routes.receive.device,
    selectedProcess,
  })
  const handleToggleReceiveTts = async (nextEnabled: boolean) => {
    const previous = receiveTtsEnabled
    setReceiveTtsEnabled(nextEnabled)
    if (nextEnabled && !macAudio && !selectedProcess) {
      setAdvancedOpen(true)
    }
    try {
      await api.setReceivePlayback(nextEnabled, receiveTtsOutputDevice)
    } catch (error) {
      setReceiveTtsEnabled(previous)
      pushToast({
        title: t('console.receive_tts_toggle_failed', 'Could not toggle translated speech playback'),
        message: (error as Error).message,
        variant: 'warn',
      })
    }
  }
  const canCancelSpeech = ((sendStatus.status === 'Stopping' && (!sendTranscribeOnly || sendStatus.text_only))
    || (sendStatus.text_only && (speechOutput?.pending ?? 0) > 0)) && speechOutput?.status !== 'cancelled'
  const cancelSpeech = () => {
    api.cancelSpeechOutput().catch((error: Error) => pushToast({
      title: t('console.speech_failed', 'Voice output failed'), message: error.message, variant: 'warn',
    }))
  }
  const typedBlocked = sendStatus.running && sendTranscribeOnly
  const canSubmitTyped = routesReady && !testingOutput && !pendingStreams.send && sendStatus.status !== 'Stopping'
    && !typedBlocked && !typedSubmitting && Boolean(typedDraft.trim())
  const submitTyped = async () => {
    if (!canSubmitTyped || typedSubmitLock.current) return
    typedSubmitLock.current = true
    setTypedSubmitting(true)
    setTypedError('')
    setTypedAccepted(false)
    const activeSend = sendStatus.running ? sendStatus : null
    try {
      await api.sendTypedSpeech(
        typedDraft.trim(),
        activeSend?.source_lang || routes.send.source,
        activeSend?.target_lang || routes.send.target,
        sendOutputDevice,
      )
      setTypedDraft('')
      setTypedAccepted(true)
    } catch (error) {
      const message = (error as Error).message
      setTypedError(TYPED_ERRORS[message] ? t(TYPED_ERRORS[message]) : message)
    } finally {
      setTypedSubmitting(false)
      typedSubmitLock.current = false
    }
  }
  const statusText = errorText || (pending ? 'Starting...' : status.status)
  const devices = streamType === 'receive' ? recvDevices : sendDevices
  const streamLabels = streamType === 'receive'
    ? {
        start: t('console.receive_start', 'Start listen & translate'),
        stop: t('console.receive_stop', 'Stop listen'),
        running: t('console.receive_running', 'Listening & translating'),
        idle: t('console.receive_idle', 'Ready to listen'),
        stopped: t('console.receive_stopped', 'Listen stopped'),
      }
    : {
        start: t('console.send_start', 'Start voice output'),
        stop: t('console.send_stop', 'Stop output'),
        running: t('console.send_running', 'Speaking output'),
        idle: t('console.send_idle', 'Ready to speak'),
        stopped: t('console.send_stopped', 'Output stopped'),
      }
  const localizedStatusText = () => {
    if (stopping) return streamType === 'send' && canCancelSpeech
      ? t('console.speech_draining', 'Finishing voice output…')
      : t('console.stopping', 'Saving final subtitles…')
    if (running) return streamLabels.running
    if (statusText === 'Idle') return streamLabels.idle
    if (statusText === 'Stopped') return streamLabels.stopped
    if (statusText === 'Starting...') return t('receive.status_starting', 'Starting...')
    return statusText
  }

  const renderStreamControl = (direction: Direction) => {
    const stream = streamStatus[direction]
    const busy = pendingStreams[direction] || stream.status === 'Stopping'
    const dirResumeMode = resumeModeFor(direction)
    const resumeActionLabel = direction === 'receive'
      ? t('console.receive_resume', 'Resume listening')
      : t('console.send_resume', 'Resume speaking')
    const action = stream.running
      ? (direction === 'receive' ? t('console.receive_stop') : t('console.send_stop'))
      : dirResumeMode === 'resume_primary'
        ? resumeActionLabel
        : dirResumeMode === 'new_primary'
          ? t('console.start_new_session', 'New session')
          : (direction === 'receive' ? t('console.receive_start') : t('console.send_start'))
    const detail = (direction !== streamType && streamErrors[direction]?.message)
      || (direction === 'send' && streamType !== 'send' && cableWarning)
    const statusLabel = busy
      ? stream.running ? t('console.stopping_short') : t('receive.status_starting')
      : streamErrors[direction] ? t('console.stream_error')
        : stream.running ? t('console.stream_active')
          : direction === 'send' && stream.text_only && (speechOutput?.pending ?? 0) > 0
            ? t('console.send_running', 'Speaking output')
            : t('console.stream_stopped')
    return (
      <>
        <div className="sp-stream-control">
          <button type="button" className={`stb-btn sp-stream-button ${stream.running ? 'is-stop' : 'is-start'}`}
            onClick={() => toggle(direction)} disabled={streamBusy(direction)} aria-label={action} title={action}>
            {stream.running ? <StopIcon size={12} /> : <PlayIcon size={12} />}
          </button>
          {!stream.running && !busy && dirResumeMode !== 'fresh' && (
            <button
              type="button"
              className="stb-btn"
              disabled={streamBusy(direction)}
              onClick={() => startWithMode(direction, dirResumeMode === 'new_primary')}
            >
              {dirResumeMode === 'resume_primary'
                ? t('console.start_new_session', 'New session')
                : t('console.resume_previous', 'Resume previous')}
            </button>
          )}
          <span className="sp-stream-state" role="status">
            <span className="status-dot" data-state={streamErrors[direction] ? 'error' : busy ? 'busy' : stream.running ? 'active' : 'idle'} />
            {statusLabel}
          </span>
          {stream.running && <VolumeMeter direction={direction} active={stream.running} />}
        </div>
        {direction === 'send' && canCancelSpeech && (
          <button type="button" className="ctrl-scene-chip" onClick={cancelSpeech}>
            {t('console.speech_cancel', 'Stop playback now')}
          </button>
        )}
        {detail && <div className="sp-stream-detail">{detail}</div>}
      </>
    )
  }

  return (
    <div className="console-page">
      <ToastStack toasts={toasts} onDismiss={dismissToast} />
      {errorText && (
        <ActionErrorBanner
          rawMessage={errorText}
          code={errorCode}
          onDismiss={() => clearStreamError(streamType)}
          onRetryStart={() => {
            if (!routesReady) return
            clearStreamError(streamType)
            if (status.running) {
              sendCommand({ command: `stop_${streamType}` })
            }
            setPending(true)
            startStream(streamType)
          }}
          onRetryDaemon={() => {
            window.electronAPI?.restartDaemon?.()
            clearStreamError(streamType)
          }}
          onOpenApi={(tab) => navigate(tab ? `/settings?tab=${tab}` : '/settings?tab=api')}
          onOpenSettings={(tab) => navigate(tab ? `/settings?tab=${tab}` : '/settings')}
        />
      )}
      {packOffer && (
        <div className="scene-pack-banner session-hub" role="region" aria-label={t('session_hub.title', 'Session saved')}>
          <div className="session-hub__head">
            <div className="session-hub__titles">
              <strong>{t('session_hub.title', 'Session saved')}</strong>
              <span className="session-hub__name">
                {packOffer.session_name?.trim()
                  || t('session_hub.unnamed', 'Untitled session')}
              </span>
              <span className="session-hub__meta">
                {t('session_hub.meta', '{n} sentences · {scene}', {
                  n: packOffer.sentence_count || 0,
                  scene: t(getScene(packOffer.scene).nameKey, getScene(packOffer.scene).nameFallback),
                })}
              </span>
            </div>
            <p className="session-hub__prompt">
              {t('session_hub.prompt', 'What do you want next? Transcript, recording, notes, or export — all in one place.')}
            </p>
          </div>
          {packError && <span className="scene-pack-banner__error">{packError}</span>}
          <div className="session-hub__grid scene-pack-banner__actions">
            <button
              type="button"
              className="ctrl-scene-chip active"
              onClick={() => navigate(`/history?session=${encodeURIComponent(packOffer.session_id)}&tab=transcript`)}
            >
              {t('session_hub.transcript', 'View transcript')}
            </button>
            <button
              type="button"
              className="ctrl-scene-chip"
              onClick={() => navigate(`/history?session=${encodeURIComponent(packOffer.session_id)}&tab=brief`)}
            >
              {t('session_hub.open_brief_tab', 'Open brief tab')}
            </button>
            <button
              type="button"
              className="ctrl-scene-chip"
              onClick={() => navigate(`/history?session=${encodeURIComponent(packOffer.session_id)}&tab=actions`)}
            >
              {t('session_hub.open_actions_tab', 'Open actions')}
            </button>
            <button
              type="button"
              className="ctrl-scene-chip"
              onClick={() => navigate(`/recordings?session=${encodeURIComponent(packOffer.session_id)}`)}
            >
              {t('session_hub.recordings', 'Play recording')}
            </button>
            <button type="button" className="ctrl-scene-chip" disabled={packLoading} onClick={() => void generatePack()}>
              {packLoading ? t('scene.pack_working', 'Generating…') : t('session_hub.notes', 'Generate notes')}
            </button>
            <button type="button" className="ctrl-scene-chip" disabled={packLoading} onClick={() => void exportPackZip()}>
              {t('session_hub.export', 'Export pack')}
            </button>
            <button type="button" className="ctrl-scene-chip" onClick={dismissSessionHub}>
              {t('scene.pack_dismiss', 'Dismiss')}
            </button>
          </div>
          {packSummary && (
            <div className="scene-pack-result">
              {packSummary.split('\n').map((line, i) => (
                <p key={i}>{line || '\u00A0'}</p>
              ))}
            </div>
          )}
          {packBrief && (
            <div className="scene-pack-result">
              <p><strong>{t('history.brief_summary', 'Summary')}</strong> {packBrief.summary}</p>
              {(packBrief.decisions || []).slice(0, 3).map((item, i) => (
                <p key={`d${i}`}>• {item.text}</p>
              ))}
              {(packBrief.action_items || []).slice(0, 3).map((item, i) => (
                <p key={`a${i}`}>→ {item.text}</p>
              ))}
              <button
                type="button"
                className="ctrl-scene-chip"
                style={{ marginTop: 8 }}
                onClick={() => navigate(`/history?session=${encodeURIComponent(packOffer.session_id)}&tab=brief`)}
              >
                {t('session_hub.open_brief', 'Open full brief in History')}
              </button>
            </div>
          )}
        </div>
      )}
      {/* Control Card */}
      <div className="ctrl-card">
        {/* Title + Status */}
        <div className="ctrl-top">
          <div className="ctrl-mode-tabs" role="tablist" aria-label={t('console.mode_aria', 'Translation mode')}>
            <button role="tab" aria-selected={streamType === 'receive'} className={streamType === 'receive' ? 'active' : ''} onClick={() => navigate('/')}>
              <EarIcon size={15} /> {t('console.tab_receive', 'Listen to them')}
            </button>
            <button role="tab" aria-selected={streamType === 'send'} className={streamType === 'send' ? 'active' : ''} onClick={() => navigate('/send')}>
              <MessageIcon size={15} /> {t('console.tab_send', 'Speak to them')}
            </button>
          </div>
          <button type="button" className="ctrl-option-summary ctrl-typing-toggle"
            aria-label={t('console.typed_toggle')} title={t('console.typed_toggle')}
            aria-expanded={typedVisible} aria-controls="console-typed-speech"
            onClick={() => {
              if (!typedVisible && streamType !== 'send') navigate('/send')
              setTypedOpen(!typedVisible)
            }}>
            <KeyboardIcon size={16} />
          </button>
          <button type="button" className="ctrl-option-summary ctrl-typing-toggle"
            aria-label={t('sidebar.phrases', 'Phrases')} title={t('sidebar.phrases', 'Phrases')}
            aria-expanded={phraseDrawerOpen}
            onClick={() => setPhraseDrawerOpen((open) => !open)}>
            <ChatIcon size={16} />
          </button>
          {(() => {
            const currentResumeMode = resumeModeFor(streamType)
            if (running || stopping || currentResumeMode === 'fresh') {
              return (
                <button className={`ctrl-action-btn ${running ? 'is-stop' : 'is-start'}`} onClick={() => toggle(streamType)} disabled={streamBusy(streamType)}>
                  {running ? <StopIcon size={14} /> : <PlayIcon size={14} />}
                  {stopping ? localizedStatusText() : running ? streamLabels.stop : streamLabels.start}
                </button>
              )
            }
            const resumePrimary = currentResumeMode === 'resume_primary'
            const resumePrimaryLabel = streamType === 'receive'
              ? t('console.receive_resume', 'Resume listening')
              : t('console.send_resume', 'Resume speaking')
            const newSessionLabel = t('console.start_new_session', 'New session')
            const resumeAltLabel = t('console.resume_previous', 'Resume previous')
            return (
              <div className="ctrl-action-group">
                <button
                  type="button"
                  className="ctrl-action-btn is-start"
                  onClick={() => startWithMode(streamType, resumePrimary)}
                  disabled={streamBusy(streamType)}
                >
                  <PlayIcon size={14} />
                  {resumePrimary ? resumePrimaryLabel : newSessionLabel}
                </button>
                <button
                  type="button"
                  className="ctrl-action-btn is-secondary"
                  onClick={() => startWithMode(streamType, !resumePrimary)}
                  disabled={streamBusy(streamType)}
                >
                  {resumePrimary ? newSessionLabel : resumeAltLabel}
                </button>
              </div>
            )
          })()}
          {streamType === 'send' && !subtitleSplitView && canCancelSpeech && (
            <button type="button" className="ctrl-scene-chip" onClick={cancelSpeech}>
              {t('console.speech_cancel', 'Stop playback now')}
            </button>
          )}
          <div className="ctrl-badge-row">
            <div
              role="group"
              aria-label={t('private_mode.switch_aria', 'Cloud or Private Mode')}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 2,
                padding: 2,
                borderRadius: 999,
                border: '1px solid var(--border)',
                background: 'var(--bg-subtle, rgba(128,128,128,0.1))',
              }}
            >
              <button
                type="button"
                disabled={modeSwitching}
                aria-pressed={!offlineMode}
                title={t('private_mode.pill_cloud_hint', 'Cloud Mode (Gemini / Groq). Click to switch immediately.')}
                onClick={() => void handleQuickModeToggle(false)}
                style={{
                  border: 'none',
                  borderRadius: 999,
                  padding: '3px 10px',
                  fontSize: 12,
                  lineHeight: 1.4,
                  cursor: modeSwitching ? 'wait' : 'pointer',
                  fontWeight: !offlineMode ? 600 : 500,
                  background: !offlineMode ? 'rgba(59, 130, 246, 0.2)' : 'transparent',
                  color: !offlineMode ? '#3b82f6' : 'inherit',
                  opacity: !offlineMode ? 1 : 0.72,
                  transition: 'all 0.15s ease',
                }}
              >
                ☁️ {t('private_mode.short_cloud', 'Cloud')}
              </button>
              <button
                type="button"
                disabled={modeSwitching}
                aria-pressed={offlineMode}
                title={t('private_mode.pill_private_hint', 'Private Mode (100% local offline). Click to switch immediately.')}
                onClick={() => void handleQuickModeToggle(true)}
                style={{
                  border: 'none',
                  borderRadius: 999,
                  padding: '3px 10px',
                  fontSize: 12,
                  lineHeight: 1.4,
                  cursor: modeSwitching ? 'wait' : 'pointer',
                  fontWeight: offlineMode ? 600 : 500,
                  background: offlineMode ? 'rgba(16, 185, 129, 0.2)' : 'transparent',
                  color: offlineMode ? '#10b981' : 'inherit',
                  opacity: offlineMode ? 1 : 0.72,
                  transition: 'all 0.15s ease',
                }}
              >
                🔒 {t('private_mode.short_private', 'Private')}
              </button>
              <button
                type="button"
                disabled={modeSwitching}
                title={t('private_mode.manage_models_hint', 'Manage local Private Mode models & hardware check')}
                aria-label={t('private_mode.manage_models_hint', 'Manage local Private Mode models & hardware check')}
                onClick={() => setPrivateModalOpen(true)}
                style={{
                  border: 'none',
                  borderRadius: 999,
                  padding: '3px 6px',
                  fontSize: 12,
                  lineHeight: 1.4,
                  display: 'inline-flex',
                  alignItems: 'center',
                  cursor: 'pointer',
                  background: 'transparent',
                  color: 'inherit',
                  opacity: 0.7,
                }}
              >
                <SlidersIcon size={13} />
              </button>
            </div>
            <button
              type="button"
              className={`connectivity-pill ${
                connectivity.checking ? 'is-checking' : connectivity.ok ? 'is-ok' : connectivity.ok === false ? 'is-bad' : ''
              }`}
              title={connectivity.message || t('connectivity.retry', 'Recheck')}
              onClick={() => runConnectivityCheck()}
            >
              {connectivity.checking
                ? t('connectivity.checking_human', 'Checking setup…')
                : connectivity.ok
                  ? t('connectivity.ok_human', 'Ready to start')
                  : connectivity.ok === false
                    ? t('connectivity.blocked_human', 'Setup needed')
                    : t('connectivity.retry', 'Recheck')}
            </button>
            <span className={`ctrl-status ${errorText ? 'is-error' : ''}`}>{localizedStatusText()}</span>
            <VolumeMeter direction={streamType} active={running} />
          </div>
        </div>

        <div className="ctrl-divider" />

        {/* Input Fields */}
        {streamType === 'receive' ? (
          <div className="ctrl-row ctrl-row--devices" style={{ flexWrap: 'wrap', gap: 12 }}>
            <div className="ctrl-field">
              <span className="ctrl-label">{t('receive.device_label', 'Device')}</span>
              <select className="ctrl-select ctrl-select--compact" value={selectedDevice} onChange={(e) => setSelectedDevice(e.target.value)} disabled={running}>
                {devices.map((d, i) => <option key={i} value={d.val}>{d.label}</option>)}
              </select>
            </div>
            <div className="ctrl-field ctrl-field--language">
              <span className="ctrl-label">{t('receive.lang_label', 'Language')}</span>
              <select className="ctrl-select ctrl-select--lang" value={languageSource} onChange={(e) => setLanguageSource(e.target.value)} disabled={running}>
                {sourceLangOptions.map((l) => <option key={l.code} value={l.code}>{l.label}</option>)}
              </select>
              <button className="ctrl-swap" onClick={swapLang} disabled={running || languageSource === 'auto'} title={t('common.swap', 'Swap')}>
                <SwapIcon size={14} />
              </button>
              <select className="ctrl-select ctrl-select--lang" value={languageTarget} onChange={(e) => setLanguageTarget(e.target.value)} disabled={running}>
                {targetLangOptions.map((l) => <option key={l.code} value={l.code}>{l.label}</option>)}
              </select>
            </div>
            <ReceivePlaybackBar
              enabled={receiveTtsEnabled}
              outputDevice={receiveTtsOutputDevice}
              volume={receiveTtsVolume}
              running={running}
              routesReady={routesReady}
              devices={receiveOutputDevices}
              onToggleEnabled={(nextEnabled) => { void handleToggleReceiveTts(nextEnabled) }}
              onSelectDevice={(nextDevice) => {
                setReceiveTtsOutputDevice(nextDevice)
                saveSendRoute({ receive_tts_output_device: nextDevice })
              }}
              onVolumeChange={(nextVolume) => setReceiveTtsVolume(nextVolume)}
              onVolumeCommit={(nextVolume) => {
                void api.updateSettings({ receive_tts_volume: nextVolume }).catch(() => {})
              }}
            />
          </div>
        ) : null}

        {streamType === 'receive' && receiveLoopbackWarn && (
          <p className="ctrl-output-warning" role="status">
            {t('console.receive_loopback_warning', 'To prevent an audio loop, select your meeting app (e.g. Zoom / Chrome) in Audio scope below and wear headphones.')}
          </p>
        )}
        {streamType === 'receive' && macAudio && receiveTtsEnabled && (
          <p className="ctrl-output-warning" role="status">
            {t('console.receive_tts_hint_mac', 'Wear headphones so translated audio does not bleed into your microphone.')}
          </p>
        )}

        {streamType === 'receive' ? (!macAudio && (
          <details
            className="ctrl-advanced"
            open={advancedOpen}
            onToggle={(event) => setAdvancedOpen((event.currentTarget as HTMLDetailsElement).open)}
          >
            <summary
              className="ctrl-option-summary"
              title={t('console.advanced_audio', 'Advanced audio (per-app capture)')}
              aria-label={t('console.advanced_audio', 'Advanced audio (per-app capture)')}
            >
              <SlidersIcon size={16} />
            </summary>
            <div className="ctrl-row" style={{ flexWrap: 'wrap', gap: 12 }}>
            <div className="ctrl-field ctrl-field--scope">
              <span className="ctrl-label">{t('console.audio_scope', 'Audio scope')}</span>
              <select
                className="ctrl-select ctrl-select--compact ctrl-select--scope"
                value={selectedProcess}
                onChange={(e) => setSelectedProcess(e.target.value)}
                disabled={running}
                title={
                  !processHelperOk
                    ? t('console.audio_scope_degraded', 'Per-app WASAPI helper unavailable — showing running apps fallback, or use all-apps capture.')
                    : processes.length === 0
                      ? t('console.audio_scope_empty', 'No per-app sessions yet — play audio in Zoom/Chrome, or use all-apps capture.')
                      : t('console.audio_scope_hint', 'Lists apps that recently had audio. Silent apps may take a few seconds to appear or drop off.')
                }
              >
                <option value="">
                  {processes.length > 0
                    ? `${t('console.audio_scope_all', 'System output (all apps)')} · ${processes.length}`
                    : t('console.audio_scope_all', 'System output (all apps)')}
                </option>
                {processes.map((process) => (
                  <option key={process.pid} value={process.pid}>
                    {process.name} · {process.pid}
                  </option>
                ))}
                {selectedProcess && !processes.some((p) => String(p.pid) === String(selectedProcess)) && (
                  <option value={selectedProcess}>
                    {t('console.audio_scope_sticky', 'Selected app (idle)')} · {selectedProcess}
                  </option>
                )}
              </select>
              <button
                type="button"
                className="ctrl-process-refresh"
                onClick={refreshProcesses}
                disabled={running}
                title={t('console.refresh', 'Refresh')}
              >
                {t('console.refresh', 'Refresh')}
              </button>
              {!processHelperOk && (
                <span className="ctrl-scope-warn" title={processListSource}>
                  {t('console.audio_scope_fallback_badge', 'Fallback list')}
                </span>
              )}
            </div>
            </div>
          </details>
        )) : (
          <div className="ctrl-row ctrl-row--devices" style={{ flexWrap: 'wrap', gap: 12 }}>
            <div className="ctrl-field">
              <span className="ctrl-label">{t('console.send_input_source', 'Audio input')}</span>
              <select className="ctrl-select ctrl-select--compact" aria-label={t('console.send_input_source', 'Audio input')} value={inputDevice} onChange={(e) => {
                setSelectedDevice(e.target.value)
                if (e.target.value.startsWith('mic:')) saveSendRoute({ last_send_input_device: e.target.value })
              }} disabled={running}>
                {!sendDevices.some((device) => device.val === inputDevice)
                  && !(macAudio && inputDevice === 'system:default')
                  && !processes.some((process) => `app:${process.pid}` === inputDevice) && (
                  <option value={inputDevice}>{inputDevice.startsWith('app:')
                    ? t('console.audio_scope_sticky', 'Selected app (idle)') : inputDevice}</option>
                )}
                <optgroup label={t('console.send_input_microphones', 'Microphones')}>
                  {sendDevices.map((device) => <option key={device.val} value={device.val}>{device.label}</option>)}
                </optgroup>
                <optgroup label={t('console.send_input_playback', 'Computer playback')}>
                  {macAudio ? <option value="system:default">BlackHole 16ch</option> : (
                    processes.length ? processes.map((process) => (
                      <option key={process.pid} value={`app:${process.pid}`}>{process.name} · {process.pid}</option>
                    )) : <option disabled>{t('console.send_input_playback_empty', 'Play audio in an app to list it')}</option>
                  )}
                </optgroup>
              </select>
            </div>
            {showSpeechRoute && <div className="ctrl-field">
              <span className="ctrl-label">{t('console.playback', 'Playback output')}</span>
              <select className="ctrl-select ctrl-select--compact" aria-label={t('console.playback', 'Playback output')} value={outputDevice} onChange={(e) => {
                setSelectedOutputDevice(e.target.value)
                saveSendRoute({ last_send_output_device: e.target.value })
              }} disabled={!routesReady || running || testingOutput}>
                {!outputDevices.some((device) => device.val === outputDevice) && (
                  <option value={outputDevice}>{outputDevice === 'default'
                    ? t('console.output_auto', 'Auto · Prefer virtual cable')
                    : outputDevice === 'system' ? t('receive.device_default_speaker', 'Default speaker')
                      : t('console.speech_device_missing', 'Saved device unavailable')}</option>
                )}
                {outputDevices.map((device) => <option key={device.val} value={device.val}>{device.label}</option>)}
              </select>
              <button type="button" className="ctrl-scene-chip" disabled={!routesReady || running || pending || testingOutput || typedSubmitting || !outputAvailable} onClick={async () => {
                setTestingOutput(true)
                try {
                  setTtsMuted(false)
                  await api.updateSettings({ tts_mute: false }).catch(() => {})
                  await api.testSpeechOutput(outputDevice, languageTarget)
                  pushToast({ title: t('console.speech_test_done', 'Test played. Check the microphone meter in your call app.'), variant: 'info' })
                } catch (error) {
                  pushToast({ title: t('console.speech_failed', 'Voice output failed'), message: (error as Error).message, variant: 'warn' })
                } finally {
                  setTestingOutput(false)
                }
              }}>{testingOutput ? t('console.speech_test_running', 'Testing…') : t('console.speech_test', 'Test output')}</button>
              <OutputVolumeControl
                volume={ttsVolume}
                muted={ttsMuted}
                disabled={!routesReady}
                onToggleMute={() => {
                  const nextMuted = !ttsMuted
                  setTtsMuted(nextMuted)
                  void api.updateSettings({ tts_mute: nextMuted }).catch(() => {})
                }}
                onVolumeChange={(nextVolume) => {
                  setTtsVolume(nextVolume)
                  if (nextVolume > 0 && ttsMuted) setTtsMuted(false)
                }}
                onVolumeCommit={(nextVolume) => {
                  const patch: Partial<AppSettings> = { tts_volume: nextVolume }
                  if (nextVolume > 0 && ttsMuted) patch.tts_mute = false
                  void api.updateSettings(patch).catch(() => {})
                }}
              />
            </div>}
            {showSpeechRoute && <div className="ctrl-field" title={t('console.send_monitor_hint', 'Only active when speaking through VB-CABLE / BlackHole; switches live without restarting.')}>
              <span className="ctrl-label">{t('console.send_monitor_label', 'Local monitor')}</span>
              <select
                className="ctrl-select ctrl-select--compact"
                aria-label={t('console.send_monitor_label', 'Local monitor')}
                value={sendMonitorMode}
                disabled={!routesReady || !localMonitorAllowed}
                onChange={(e) => {
                  const nextMode = e.target.value as SendMonitorMode
                  setSendMonitorMode(nextMode)
                  void api.updateSettings({ send_monitor_mode: nextMode }).catch(() => {})
                }}
              >
                <option value="off">{t('console.send_monitor_off', 'Off')}</option>
                <option value="chime">{t('console.send_monitor_chime', 'End chime')}</option>
                <option value="monitor">{t('console.send_monitor_headset', 'Headset monitor')}</option>
              </select>
            </div>}
            <div className="ctrl-field">
              <span className="ctrl-label">{t('receive.lang_label', 'Language')}</span>
              <select className="ctrl-select ctrl-select--lang" value={languageSource} onChange={(e) => {
                setLanguageSource(e.target.value)
                saveSendRoute({ last_send_source_lang: e.target.value })
              }} disabled={running}>
                {sourceLangOptions.map((l) => <option key={l.code} value={l.code}>{l.label}</option>)}
              </select>
              {showSpeechRoute && <>
                <button className="ctrl-swap" onClick={swapLang} disabled={running || languageSource === 'auto' || testingOutput} title={t('common.swap', 'Swap')}>
                  <SwapIcon size={14} />
                </button>
                <select className="ctrl-select ctrl-select--lang" value={languageTarget} onChange={(e) => {
                  setLanguageTarget(e.target.value)
                  saveSendRoute({ last_send_target_lang: e.target.value })
                }} disabled={running || testingOutput}>
                  {targetLangOptions.map((l) => <option key={l.code} value={l.code}>{l.label}</option>)}
                </select>
              </>}
            </div>
          </div>
        )}
        {streamType === 'send' && cableWarning && (
          <p className="ctrl-output-warning" role="status">{cableWarning}</p>
        )}
        {streamType === 'send' && sonarMicWarning && (
          <p className="ctrl-output-warning" role="status">{sonarMicWarning}</p>
        )}
        <button
          type="button"
          className="ctrl-option-summary ctrl-subtitle-layout"
          aria-label={t('subtitle.split_view')}
          aria-pressed={subtitleSplitView}
          aria-controls="console-subtitles"
          title={t(subtitleSplitView ? 'subtitle.split_view_close' : 'subtitle.split_view_open')}
          onClick={onToggleSubtitleSplitView}
        >
          <SplitViewIcon size={16} />
        </button>
        <details className="ctrl-more-settings">
          <summary
            className="ctrl-option-summary"
            title={t('console.more_settings', 'More settings')}
            aria-label={t('console.more_settings', 'More settings')}
          >
            <SettingsIcon size={16} />
          </summary>
          {streamType === 'send' && (
            <label className="ctrl-transcribe-only">
              <input type="checkbox" checked={sendTranscribeOnly} onChange={(event) => {
                setTranscribeOnly(event.target.checked)
                saveSendRoute({ last_send_transcribe_only: event.target.checked })
              }} disabled={running} />
              <span>{t('console.transcribe_only', 'Transcribe only (no translation / playback)')}</span>
            </label>
          )}
          <div className="ctrl-scene-row">
            <span className="ctrl-label">{t('scene.label', 'Scene')}</span>
            <div className="ctrl-scene-chips" role="group" aria-label={t('scene.label', 'Scene')}>
              {SCENE_ORDER.map((id) => {
                const scene = getScene(id)
                return <button key={id} type="button" className={`ctrl-scene-chip ${activeScene === id ? 'active' : ''}`} disabled={running} title={t(scene.hintKey, scene.hintFallback)} onClick={() => applyScene(id)}>{t(scene.nameKey, scene.nameFallback)}</button>
              })}
            </div>
            <span className="ctrl-scene-hint">{t(getScene(activeScene).hintKey, getScene(activeScene).hintFallback)}</span>
          </div>
        </details>
        {typedVisible && (
          <form id="console-typed-speech" className="ctrl-typed-speech"
            onSubmit={event => { event.preventDefault(); void submitTyped() }}>
            <textarea autoFocus rows={2} maxLength={MAX_TYPED_SPEECH_CHARS} value={typedDraft} readOnly={typedSubmitting}
              placeholder={t('console.typed_placeholder')} aria-label={t('console.typed_toggle')}
              onChange={event => {
                setTypedDraft(event.target.value)
                setTypedError('')
                setTypedAccepted(false)
              }}
              onKeyDown={event => {
                if (shouldSubmitTypedSpeechKey({
                  key: event.key,
                  shiftKey: event.shiftKey,
                  altKey: event.altKey,
                  repeat: event.repeat,
                  isComposing: event.nativeEvent.isComposing,
                  keyCode: event.nativeEvent.keyCode,
                })) {
                  event.preventDefault()
                  void submitTyped()
                }
              }} />
            <div className="ctrl-typed-actions">
              <button type="submit" className="ctrl-action-btn is-start" disabled={!canSubmitTyped}>
                {typedSubmitting ? t('console.typed_submitting') : t('console.typed_send')}
              </button>
              <span className="ctrl-typed-count">{typedDraft.length}/{MAX_TYPED_SPEECH_CHARS}</span>
            </div>
            {(typedError || typedBlocked) && (
              <span className="ctrl-typed-error" role="alert">{typedError || t('console.typed_transcription_only')}</span>
            )}
            {typedAccepted && !typedBlocked && <span className="ctrl-typed-status" role="status">{t('console.typed_queued')}</span>}
          </form>
        )}
      </div>

      {firstSubCue && (
        <div className="first-sub-cue" role="status">
          <span>{t('console.first_sub_success', 'First subtitles are live — you’re set. Keep the audio playing.')}</span>
          <button type="button" aria-label={t('common.dismiss', 'Dismiss')} onClick={() => setFirstSubCue(false)}>
            <CloseIcon size={12} />
          </button>
        </div>
      )}

      {running && (
        <div className="session-context-bar">
          <span>
            <strong>{t('console.live_session', 'Live session')}</strong>
            {' · '}
            {streamType === 'receive'
              ? t('console.tab_receive', 'Listen to them')
              : t('console.tab_send', 'Speak to them')}
            {' · '}
            {t(getScene(activeScene).nameKey, getScene(activeScene).nameFallback)}
          </span>
          <div className="scb-actions">
            <button type="button" onClick={() => navigate('/history')}>
              {t('console.jump_history', 'History')}
            </button>
            <button type="button" onClick={() => navigate('/recordings')}>
              {t('console.jump_recordings', 'Recordings')}
            </button>
            <button type="button" onClick={() => navigate('/glossary')}>
              {t('console.jump_glossary', 'Glossary')}
            </button>
          </div>
        </div>
      )}

      {partialText && (
        <div className="console-live-draft" aria-live="polite">
          {t('console.live_draft', '\u2026')} {partialText}
        </div>
      )}

      <div id="console-subtitles" className={subtitleSplitView ? 'console-subtitles console-subtitles--split' : 'console-subtitles'}>
        {(subtitleSplitView ? (['receive', 'send'] as const) : [streamType]).map(direction => (
          <SubtitlePanel
            key={direction}
            entries={subtitleEntries[direction]}
            copyProgress={copyProgress[direction]}
            onCopyProgress={onCopyProgress}
            onRetryTranslation={onRetryTranslation}
            isRunning={streamStatus[direction].running}
            streamType={direction}
              transcribeOnly={direction === 'send' && sendTranscribeOnly && !typedVisible}
            splitView={subtitleSplitView}
            streamControl={subtitleSplitView ? renderStreamControl(direction) : undefined}
          />
        ))}
      </div>
      <PhraseDrawer open={phraseDrawerOpen} onClose={() => setPhraseDrawerOpen(false)} />
      <PrivateModeModal
        open={privateModalOpen}
        busy={streamStatus.receive.running || streamStatus.send.running}
        onClose={() => setPrivateModalOpen(false)}
        onModeChanged={(nextOffline) => {
          setOfflineMode(nextOffline)
          void runConnectivityCheck()
        }}
      />
    </div>
  )
}
