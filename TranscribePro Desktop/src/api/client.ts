/**
 * TranscribePro Desktop - REST API client
 *
 * Wraps HTTP calls to Python Daemon (localhost:18321)
 * All APIs return type-safe data
 */

import type { AppSettings, HistoryEntry, UsageStats, RecordingInfo, MeetingBrief, InsightRecommendation, InsightType, LocalPrivateStatus, OllamaPullStatus } from '../types'
// MeetingBrief used by artifact APIs
import { DAEMON_BASE } from '../shared/constants'

export interface UpdateCheckResult {
  /** Optional while an older daemon still serves the previous API shape. */
  status?: 'not_configured' | 'error' | 'available' | 'up_to_date'
  configured: boolean
  update_available: boolean
  current_version: string
  version: string | null
  url: string
  changelog: string
  name: string
  message: string
}

const readDaemonToken = () =>
  window.electronAPI?.getDaemonToken?.()
  ?? (window.electronAPI as { daemonToken?: string } | undefined)?.daemonToken
  ?? ''
const daemonHeaders = (): Record<string, string> => {
  const token = readDaemonToken()
  return token ? { 'X-TranscribePro-Token': token } : {}
}

// Default request timeout. 30s covers the slowest paths (large transcribe
// uploads, history export ZIPs) while still failing fast enough for the
// user to see an actionable error rather than wondering if the app froze.
// Per-call overrides are supported via options.timeoutMs (and a value of
// 0 disables the timeout for the long-poll cases like /events).
const DEFAULT_REQUEST_TIMEOUT_MS = 30_000

async function fetchWithTimeout(url: string, init: RequestInit, timeoutMs: number): Promise<Response> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    return await fetch(url, { ...init, signal: controller.signal })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new Error(
        `Daemon request to ${url} timed out after ${Math.round(timeoutMs / 1000)}s. ` +
        'The local daemon may be busy or unresponsive. Check the Daemon process and try again.'
      )
    }
    throw error
  } finally {
    clearTimeout(timer)
  }
}

async function request<T>(
  path: string,
  options: RequestInit & { timeoutMs?: number } = {}
): Promise<T> {
  const url = `${DAEMON_BASE}${path}`
  const { headers, timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS, ...rest } = options
  const res = timeoutMs > 0
    ? await fetchWithTimeout(url, { ...rest, headers: { 'Content-Type': 'application/json', ...daemonHeaders(), ...headers as any } }, timeoutMs)
    : await fetch(url, {
        ...rest,
        headers: { 'Content-Type': 'application/json', ...daemonHeaders(), ...headers as any },
      })

  if (!res.ok) {
    // The daemon returns errors in a few shapes:
    //   - {"error": "..."}                 (most JSONResponse handlers)
    //   - {"status": "error", "message": "..."}   (history handlers)
    //   - {"detail": [...]}                 (FastAPI default validation)
    //   - plain text                        (rare, e.g. middleware 401)
    // Unwrap whichever the daemon gave us so callers (and end users)
    // see a clean explanation, not the raw HTTP envelope. Without the
    // status/message fallback the user would see "Daemon API 404" for
    // every "session not found" the daemon emits.
    const text = await res.text().catch(() => 'unknown error')
    let detail = text
    try {
      const parsed = JSON.parse(text)
      if (parsed && typeof parsed === 'object') {
        if (typeof parsed.error === 'string' && parsed.error.trim()) {
          detail = parsed.error
        } else if (
          typeof parsed.message === 'string' &&
          parsed.message.trim() &&
          parsed.status === 'error'
        ) {
          detail = parsed.message
        } else if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
          // FastAPI 422 validation: flatten the first error into a string.
          const first = parsed.detail[0]
          if (first && typeof first === 'object' && typeof first.msg === 'string') {
            detail = first.msg
          }
        }
      }
    } catch {
      // not JSON; fall back to the raw text
    }
    throw new Error(detail || `Daemon API ${res.status}`)
  }

  return res.json()
}

export const api = {
  // ======================== Settings ========================

 /** Settings */
  getSettings: () =>
    request<AppSettings>('/api/settings'),

 /** Settings () */
  updateSettings: (data: Partial<AppSettings>) =>
    request<{
      status: string
      asr_engine?: string
      mt_engine?: string
      tts_engine?: string
      offline_mode?: boolean
      groq_api_key_count?: number
      has_groq_api_key?: boolean
      provider_profiles?: AppSettings['provider_profiles']
    }>('/api/settings', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  /** Local faster-whisper status (no model download) */
  getLocalAsrStatus: () =>
    request<{
      available: boolean
      engine: string
      model: string
      device: string
      compute_type: string
      loaded: boolean
      models_dir: string
      error?: string | null
      load_error?: string | null
    }>('/api/asr/local-status'),

  getSpeakerStatus: () =>
    request<{
      available: boolean
      enabled?: boolean
      backend_pref?: string
      backend_active?: string
      engine?: string
      neural_installed?: boolean
      neural_ready?: boolean
      model_id?: string
      model_file_ready?: boolean
      load_error?: string | null
      threshold?: number
      speakers_seen?: number
    }>('/api/speaker/status'),

  prepareSpeakerModel: () =>
    request<Record<string, unknown>>('/api/speaker/prepare', { method: 'POST', timeoutMs: 0 }),

  prepareLocalAsr: () =>
    request<{ available: boolean; model: string; loaded: boolean; models_dir: string; error?: string | null; load_error?: string | null }>(
      '/api/asr/prepare', { method: 'POST', timeoutMs: 0 }),

  checkSetup: () =>
    request<{ ok: boolean; checks: { id: string; ok: boolean; message: string }[] }>(
      '/api/setup/check', { method: 'POST', timeoutMs: 120_000 }),

 // ======================== ========================

 /** Audio device list */
  getDevices: () =>
    request<{
      mac_audio?: boolean
      system_loopback: { id: string; name: string; is_input: boolean; is_loopback: boolean }[]
      microphones: { id: string; name: string; is_input: boolean; is_loopback: boolean }[]
      outputs: { id: string; name: string; is_input: boolean; is_loopback: boolean }[]
      receive_outputs?: { id: string; name: string }[]
    }>('/api/devices'),

 /** Per-app audio sessions (WASAPI helper, with fallback metadata) */
  getProcesses: () =>
    request<{
      processes: { name: string; pid: number }[]
      helper_ok: boolean
      source: string
      message?: string
    } | { name: string; pid: number }[]>('/api/processes').then((data) => {
      if (Array.isArray(data)) {
        return { processes: data, helper_ok: true, source: 'legacy', message: '' }
      }
      return data
    }),

  // ======================== History ========================

 /** History */
  getHistory: (count = 100, offset = 0) =>
    request<HistoryEntry[]>(`/api/history?count=${count}&offset=${offset}`),

 /** */
  renameSession: (sessionId: string, newName: string) =>
    request<{ status: string }>('/api/history/rename', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, new_name: newName }),
    }),

  /** ClearHistory */
  clearHistory: () =>
    request<{ status: string }>('/api/history/clear', {
      method: 'POST',
    }),

 /** AI */
  retryHistoryTranslation: (sessionId: string, entryId: number) =>
    request<{ id: number; text: string }>(`/api/history/session/${encodeURIComponent(sessionId)}/entry/${entryId}/translate`, {
      method: 'POST',
    }),

  summarizeSubtitleSelection: (text: string) =>
    request<{ summary: string }>('/api/subtitles/summarize-selection', {
      method: 'POST',
      timeoutMs: 250_000,
      body: JSON.stringify({ text }),
    }),

  summarizeSession: (sessionId: string, mode: string = 'meeting') =>
    request<{ status: string; summary: string; message?: string }>('/api/history/summarize', {
      method: 'POST',
      timeoutMs: 300_000,
      body: JSON.stringify({ session_id: sessionId, mode }),
    }),

  /** Cached briefs / summaries / reviewed actions across sessions */
  getHistoryArtifacts: () =>
    request<{ sessions: Record<string, {
      brief?: MeetingBrief
      summary?: string
      summary_mode?: string
      reviewed_actions?: number[]
    }> }>('/api/history/artifacts'),

  saveSessionBrief: (sessionId: string, brief: MeetingBrief) =>
    request<{ status: string }>(`/api/history/session/${encodeURIComponent(sessionId)}/brief`, {
      method: 'PUT',
      body: JSON.stringify({ brief }),
    }),

  /** Download an automation-produced file (docx / srt / terms / brief / report). */
  downloadSessionArtifact: async (sessionId: string, kind: 'docx' | 'srt' | 'terms' | 'brief' | 'report'): Promise<{ blob: Blob; filename: string }> => {
    const res = await fetch(`${DAEMON_BASE}/api/history/session/${encodeURIComponent(sessionId)}/artifact/${kind}`, {
      headers: daemonHeaders(),
    })
    if (!res.ok) throw new Error(res.status === 404 ? 'artifact_not_found' : `artifact download failed: ${res.status}`)
    const cd = res.headers.get('Content-Disposition') || ''
    const utf8 = cd.match(/filename\*=UTF-8''([^;]+)/i)
    const m = cd.match(/filename="?([^";]+)"?/)
    let filename = m?.[1] || `${sessionId}.${kind}`
    if (utf8) {
      try { filename = decodeURIComponent(utf8[1]) } catch { /* keep ASCII fallback */ }
    }
    return { blob: await res.blob(), filename }
  },

  /** Read & parse the post-session automation report. Returns null if the
   *  session has not been processed by automation yet (404). */
  loadAutomationReport: async (sessionId: string): Promise<null | {
    session_id?: string
    session_name?: string
    started_at?: string
    finished_at?: string
    steps: Array<{
      step: string
      ok: boolean
      error?: string
      file?: string
      files?: string[]
      count?: number
      status?: number
    }>
  }> => {
    const res = await fetch(`${DAEMON_BASE}/api/history/session/${encodeURIComponent(sessionId)}/artifact/report`, {
      headers: daemonHeaders(),
    })
    if (res.status === 404) return null
    if (!res.ok) throw new Error(`report load failed: ${res.status}`)
    return await res.json()
  },

  saveSessionSummary: (sessionId: string, summary: string, mode = '') =>
    request<{ status: string }>(`/api/history/session/${encodeURIComponent(sessionId)}/summary`, {
      method: 'PUT',
      body: JSON.stringify({ summary, mode }),
    }),

  saveReviewedActions: (sessionId: string, indices: number[]) =>
    request<{ status: string }>(`/api/history/session/${encodeURIComponent(sessionId)}/reviewed-actions`, {
      method: 'PUT',
      body: JSON.stringify({ indices }),
    }),

  testProvider: (profileId: string) =>
    request<{ status: string }>('/api/providers/test', {
      method: 'POST',
      body: JSON.stringify({ profile_id: profileId }),
    }),

  fetchProviderModels: (profileId: string) =>
    request<{ models: string[] }>('/api/providers/models', {
      method: 'POST',
      body: JSON.stringify({ profile_id: profileId }),
    }),

  testProviderModel: (profileId: string, modelId: string) =>
    request<{ status: string; model: string }>('/api/providers/test-model', {
      method: 'POST',
      body: JSON.stringify({ profile_id: profileId, model_id: modelId }),
    }),

  geminiLiveReadiness: () =>
    request<{
      mode: string
      active: boolean
      blockers: string[]
      model: string
      model_recognized: boolean
      requested_model: string
      known_models: string[]
    }>('/api/gemini-live/readiness'),

  testGeminiLive: (profileId = '', model = '') =>
    request<{ status: string; model: string }>('/api/gemini-live/test', {
      method: 'POST',
      body: JSON.stringify({ profile_id: profileId, model }),
    }),

  previewGeminiLiveVoice: async (voiceName = '', profileId = '', language = ''): Promise<Blob> => {
    const res = await fetch(`${DAEMON_BASE}/api/gemini-live/preview-voice`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...daemonHeaders() },
      body: JSON.stringify({ voice_name: voiceName, profile_id: profileId, language }),
    })
    if (!res.ok) {
      let detail = `HTTP ${res.status}`
      try {
        const body = await res.json()
        detail = String(body?.error || body?.detail || detail)
      } catch {
        // Ignore parse error and fall back to status text.
      }
      throw new Error(detail)
    }
    return res.blob()
  },

  checkConnectivity: () =>
    request<{
      status: string
      ok: boolean
      provider: string
      code?: string | null
      message: string
      checks: {
        id: string
        ok: boolean
        status_code: number
        code?: string | null
        message: string
        detail?: string
      }[]
    }>('/api/providers/connectivity'),

  getMeetingBrief: (sessionId: string) =>
    request<{ status: string; brief: MeetingBrief; message?: string }>('/api/history/meeting-brief', {
      method: 'POST',
      timeoutMs: 300_000,
      body: JSON.stringify({ session_id: sessionId }),
    }),

  /** One-click post-session pack driven by scene preset */
  generateScenePack: (sessionId: string, scene?: string) =>
    request<{
      status: string
      kind: 'brief' | 'summary'
      scene: string
      summary_mode: string
      summary?: string
      brief?: MeetingBrief
      message?: string
    }>('/api/history/scene-pack', {
      method: 'POST',
      timeoutMs: 300_000,
      body: JSON.stringify({ session_id: sessionId, scene }),
    }),

  getInsightRecommendation: (sessionId: string) =>
    request<{ status: string; recommendation: InsightRecommendation; message?: string }>('/api/history/insight-recommendation', {
      method: 'POST',
      timeoutMs: 300_000,
      body: JSON.stringify({ session_id: sessionId }),
    }),

  generateInsight: (sessionId: string, type: InsightType, customGoal = '') =>
    request<{ status: string; insight: string; message?: string }>('/api/history/insight', {
      method: 'POST',
      timeoutMs: 300_000,
      body: JSON.stringify({ session_id: sessionId, type, custom_goal: customGoal }),
    }),

 /** History blob download */
  exportHistory: async (fmt: 'txt' | 'srt' | 'json' | 'docx', sessionId?: string) => {
    const params = new URLSearchParams({ fmt })
    if (sessionId) params.set('session_id', sessionId)
    const res = await fetch(`${DAEMON_BASE}/api/history/export?${params}`, { headers: daemonHeaders() })
    if (!res.ok) throw new Error(`Export failed: ${res.status}`)
    return res.blob()
  },

  /** Scene pack zip: notes.md + subtitles.srt (+ AI section when available) */
  exportScenePack: async (sessionId: string, scene?: string, includeAi = true) => {
    const res = await fetch(`${DAEMON_BASE}/api/history/scene-export`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...daemonHeaders() },
      body: JSON.stringify({ session_id: sessionId, scene, include_ai: includeAi }),
    })
    if (!res.ok) {
      const text = await res.text().catch(() => '')
      throw new Error(text || `Scene export failed: ${res.status}`)
    }
    const blob = await res.blob()
    const aiError = res.headers.get('X-TranscribePro-AI-Error') || ''
    const disposition = res.headers.get('Content-Disposition') || ''
    const match = /filename="?([^"]+)"?/i.exec(disposition)
    return {
      blob,
      filename: match?.[1] || `transcribepro-scene-${new Date().toISOString().slice(0, 10)}.zip`,
      aiError,
    }
  },

 /** Stats */
  getStats: () =>
    request<UsageStats>('/api/stats'),

  // ======================== Glossary ========================

 /** */
  getGlossary: () =>
    request<{ source: string; target: string; sourceLang: string; targetLang: string; bidirectional?: boolean }[]>('/api/glossary'),

  /** Source/target phrases for live subtitle highlighting */
  getGlossaryPhrases: () =>
    request<{ source: string[]; target: string[] }>('/api/glossary/phrases'),

  /** Download glossary as CSV or JSON (blob) */
  exportGlossary: async (fmt: 'csv' | 'json' = 'csv') => {
    const res = await fetch(`${DAEMON_BASE}/api/glossary/export?fmt=${fmt}`, {
      headers: daemonHeaders(),
    })
    if (!res.ok) throw new Error(`Glossary export failed: ${res.status}`)
    return res.blob()
  },

  /** Add */
  addGlossaryTerm: (term: { source: string; target: string; sourceLang?: string; targetLang?: string; bidirectional?: boolean }) =>
    request<{ status: string }>('/api/glossary', {
      method: 'POST',
      body: JSON.stringify(term),
    }),

  addGlossaryTermsBatch: (terms: { source: string; target: string; sourceLang?: string; targetLang?: string; bidirectional?: boolean }[]) =>
    request<{ status: string; added: number; skipped: number }>('/api/glossary/batch', {
      method: 'POST',
      body: JSON.stringify({ terms }),
    }),

  getTermCandidates: (sessionId: string, scene?: string, minCount = 2, limit = 30) =>
    request<{
      status: string
      session_id: string
      scene: string
      count: number
      candidates: {
        source: string
        target: string
        count: number
        source_lang: string
        target_lang: string
        already_in_glossary: boolean
      }[]
    }>('/api/history/term-candidates', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, scene, min_count: minCount, limit }),
    }),

 /** */
  updateGlossaryTerm: (
    index: number,
    term: { source: string; target: string; sourceLang?: string; targetLang?: string; bidirectional?: boolean },
  ) =>
    request<{ status: string }>(`/api/glossary/${index}`, {
      method: 'PUT',
      body: JSON.stringify(term),
    }),

  setAllGlossaryBidirectional: (bidirectional: boolean) =>
    request<{ status: string; updated: number; bidirectional: boolean }>('/api/glossary/bidirectional', {
      method: 'PUT',
      body: JSON.stringify({ bidirectional }),
    }),

 /** Delete */
  deleteGlossaryTerm: (index: number) =>
    request<{ status: string }>(`/api/glossary/${index}`, {
      method: 'DELETE',
    }),

  deleteGlossaryTermsBatch: (indices: number[]) =>
    request<{ status: string; deleted: number }>('/api/glossary/batch-delete', {
      method: 'POST',
      body: JSON.stringify({ indices }),
    }),

  clearGlossary: () =>
    request<{ status: string; deleted: number }>('/api/glossary', {
      method: 'DELETE',
    }),

 /** */
  importGlossary: (filePath: string) =>
    request<{ status: string; imported: number }>('/api/glossary/import', {
      method: 'POST',
      body: JSON.stringify({ file_path: filePath }),
    }),

  getDiagnostics: () => request<Record<string, unknown>>('/api/diagnostics'),

  downloadDiagnostics: async () => {
    const res = await fetch(`${DAEMON_BASE}/api/diagnostics/text`, { headers: daemonHeaders() })
    if (!res.ok) throw new Error(`Diagnostics failed: ${res.status}`)
    return res.blob()
  },

  getDataPaths: () =>
    request<{
      root: string
      data: { path: string; exists: boolean; files?: number; bytes?: number }
      logs: { path: string; exists: boolean; files?: number; bytes?: number }
      recordings: { path: string; exists: boolean; files?: number; bytes?: number }
      models: { path: string; exists: boolean; files?: number; bytes?: number }
    }>('/api/data/paths'),

  /** Clear local history, recordings, stats and translation cache. */
  clearLocalData: (opts?: {
    history?: boolean
    recordings?: boolean
    stats?: boolean
    cache?: boolean
  }) =>
    request<{
      status: string
      history: boolean
      recordings_deleted: number
      stats: boolean
      cache: boolean
      errors: string[]
    }>('/api/data/clear', {
      method: 'POST',
      body: JSON.stringify({
        history: opts?.history ?? true,
        recordings: opts?.recordings ?? true,
        stats: opts?.stats ?? true,
        cache: opts?.cache ?? true,
      }),
    }),

  getSessionSpeakers: (sessionId: string) =>
    request<{
      session_id: string
      speakers: { speaker_id: number; count: number; name: string; custom: boolean }[]
      labels: Record<string, string>
    }>(`/api/history/session/${encodeURIComponent(sessionId)}/speakers`),

  setSessionSpeakerLabel: (sessionId: string, speakerId: number, name: string) =>
    request<{ status: string; labels: Record<string, string> }>(
      `/api/history/session/${encodeURIComponent(sessionId)}/speakers/label`,
      {
        method: 'POST',
        body: JSON.stringify({ speaker_id: speakerId, name }),
      },
    ),

  mergeSessionSpeakers: (sessionId: string, fromId: number, toId: number) =>
    request<{ status: string; updated: number; labels: Record<string, string> }>(
      `/api/history/session/${encodeURIComponent(sessionId)}/speakers/merge`,
      {
        method: 'POST',
        body: JSON.stringify({ from_id: fromId, to_id: toId }),
      },
    ),

  /** Import glossary from file content (CSV / JSON / source=target lines) */
  importGlossaryContent: (
    content: string,
    options?: { format?: 'auto' | 'csv' | 'json'; mode?: 'skip' | 'merge' | 'replace'; default_bidirectional?: boolean },
  ) =>
    request<{
      status: string
      imported: number
      added: number
      updated: number
      skipped: number
      total_parsed: number
      format: string
      mode: string
    }>('/api/glossary/import', {
      method: 'POST',
      body: JSON.stringify({
        content,
        format: options?.format || 'auto',
        mode: options?.mode || 'skip',
        default_bidirectional: Boolean(options?.default_bidirectional),
      }),
    }),

  // ======================== Recordings ========================

 /** Recordings */
  getRecordings: (limit = 50, sessionId?: string, favoritesOnly = false) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (sessionId) params.set('session_id', sessionId)
    if (favoritesOnly) params.set('favorites_only', 'true')
    return request<RecordingInfo[]>(`/api/recordings?${params}`)
  },

  setRecordingFavorite: (filename: string, favorite: boolean) =>
    request<{ favorite: boolean }>(`/api/recordings/${encodeURIComponent(filename)}/favorite`, {
      method: 'PUT',
      body: JSON.stringify({ favorite }),
    }),

  /** Absolute recordings directory path */
  getRecordingsDir: () =>
    request<{ path: string; exists: boolean }>('/api/recordings/dir'),

  /** Recordings linked to a history session */
  getRecordingsForSession: (sessionId: string) =>
    request<RecordingInfo[]>(`/api/recordings/by-session/${encodeURIComponent(sessionId)}`),

  renameRecording: (filename: string, displayName: string) =>
    request<{ display_name: string }>(`/api/recordings/${encodeURIComponent(filename)}`, {
      method: 'PATCH',
      body: JSON.stringify({ display_name: displayName }),
    }),

  /** DeleteRecordings */
  deleteRecording: (filename: string) =>
    request<{ status: string }>(`/api/recordings/${encodeURIComponent(filename)}`, {
      method: 'DELETE',
    }),

  /**
   * Fetch recording bytes with daemon auth header.
   * @param browser When true, server re-encodes to 48 kHz PCM16 for Chromium <audio>.
   */
  fetchRecordingBlob: async (filename: string, opts?: { browser?: boolean }) => {
    let res: Response
    const q = opts?.browser ? '?browser=1' : ''
    try {
      res = await fetch(
        `${DAEMON_BASE}/api/recordings/${encodeURIComponent(filename)}/download${q}`,
        { headers: daemonHeaders() },
      )
    } catch (err: any) {
      const e = new Error(err?.message || 'Network error fetching recording') as Error & { status?: number; code?: string }
      e.code = 'network'
      throw e
    }
    if (!res.ok) {
      const text = await res.text().catch(() => '')
      const e = new Error(
        `Recording fetch failed (${res.status}): ${text.slice(0, 120)}`,
      ) as Error & { status?: number; code?: string }
      e.status = res.status
      if (res.status === 401 || res.status === 403) e.code = 'auth'
      else if (res.status === 404) e.code = 'not_found'
      else e.code = 'http'
      throw e
    }
    const blob = await res.blob()
    // Chromium is picky: empty/wrong MIME can make <audio> fail to decode
    if (!blob.type || !blob.type.startsWith('audio/')) {
      return new Blob([blob], { type: 'audio/wav' })
    }
    return blob
  },

  /** Zip selected recordings and return a Blob for download */
  zipRecordings: async (filenames: string[]) => {
    const res = await fetch(`${DAEMON_BASE}/api/recordings/zip`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...daemonHeaders() },
      body: JSON.stringify({ filenames }),
    })
    if (!res.ok) {
      const text = await res.text().catch(() => '')
      throw new Error(text || `Zip failed: ${res.status}`)
    }
    const blob = await res.blob()
    const disposition = res.headers.get('Content-Disposition') || ''
    const match = /filename="?([^"]+)"?/i.exec(disposition)
    return { blob, filename: match?.[1] || 'recordings.zip' }
  },

 // ======================== ========================

 /** Checking Daemon */
  healthCheck: () =>
    request<AppSettings>('/api/settings').then(() => true).catch(() => false),

  /** Desktop update check (GitHub Releases or custom JSON URL) */
  checkForUpdate: () =>
    request<UpdateCheckResult>('/api/update/check'),

  /** Close Daemon */
  shutdownDaemon: () =>
    request<{ status: string }>('/api/shutdown', { method: 'POST' })
      .catch(() => ({ status: 'ignored' })),

  testSpeechOutput: (output_device: string, language: string) =>
    request<{ status: string }>('/api/tts/test-output', {
      method: 'POST', body: JSON.stringify({ output_device, language }), timeoutMs: 0,
    }),

  sendTypedSpeech: (text: string, source_lang: string, target_lang: string, output_device: string) =>
    request<{ status: 'queued' }>('/api/tts/send-text', {
      method: 'POST', body: JSON.stringify({ text, source_lang, target_lang, output_device }),
    }),

  cancelSpeechOutput: () =>
    request<{ status: string }>('/api/tts/cancel-output', { method: 'POST' }),

  setReceivePlayback: (enabled: boolean, output_device?: string) =>
    request<{ status: string; enabled: boolean; output_device: string }>('/api/receive/playback', {
      method: 'POST',
      body: JSON.stringify(output_device !== undefined ? { enabled, output_device } : { enabled }),
    }),

  getGoogleTtsUsage: () =>
    request<{ month: string; used: number; limit: number }>('/api/tts/google-usage'),

  getLocalPrivateStatus: () =>
    request<LocalPrivateStatus>('/api/local/status'),

  pullOllamaModel: (model: string) =>
    request<OllamaPullStatus>('/api/ollama/pull', {
      method: 'POST',
      body: JSON.stringify({ model }),
    }),

  getOllamaPullStatus: () =>
    request<OllamaPullStatus>('/api/ollama/pull-status'),

  warmupOllama: (model?: string) =>
    request<{ ok: boolean; model?: string }>('/api/ollama/warmup', {
      method: 'POST',
      timeoutMs: 90_000,
      body: JSON.stringify(model ? { model } : {}),
    }),

  prepareOfflineTts: (languages?: string[]) =>
    request<{ status: string; prepared: string[]; skipped: string[] }>('/api/tts/prepare-offline', {
      method: 'POST',
      timeoutMs: 180_000,
      body: JSON.stringify(languages?.length ? { languages } : {}),
    }),

 /** TTS preview audio */
  ttsPreview: async (text: string, voice?: string, language?: string, engine?: string) => {
    const res = await fetch(`${DAEMON_BASE}/api/tts/preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...daemonHeaders() },
      body: JSON.stringify({ text, voice, language, engine }),
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({ error: `TTS preview failed: ${res.status}` }))
      throw new Error(err.error || `TTS preview failed: ${res.status}`)
    }
    return {
      buffer: await res.arrayBuffer(),
      mime: res.headers.get('content-type') || 'audio/mpeg',
    }
  },
}

// ts(noUnusedLocals) , 
export type ApiClient = typeof api

