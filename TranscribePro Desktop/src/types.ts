/* ============================================================
 * TranscribePro Desktop - Type definitions
 * ============================================================ */

/** Translation direction */
export type Direction = 'receive' | 'send'

/** Translation result (from WebSocket) */
export interface TranslationResult {
  direction: Direction
  sentence_id: number
  speaker_id: number
  text: string
  source_text: string
  is_final: boolean
  translation_failed?: boolean
  history_entry_id?: number
  session_id?: string
  input_kind?: 'typed'
  start_ms?: number
  end_ms?: number
}

/** ( WebSocket) */
export interface VolumeData {
  direction: Direction
  value: number
}

/** ( WebSocket) */
export interface StatusData {
  direction: Direction
  status: string
  running: boolean
  input_device?: string
  output_device?: string | null
  text_only?: boolean
  source_lang?: string
  target_lang?: string
  session_id?: string
  resumed?: boolean
}

export interface SpeechOutputData {
  direction: Direction
  status: 'queued' | 'synthesizing' | 'playing' | 'played' | 'muted' | 'failed' | 'skipped' | 'cancelled'
  pending: number
  failed: number
  virtual_cable_unavailable?: boolean
  message?: string | null
  sentence_id?: number | null
}

export interface ErrorData {
  direction: Direction
  message: string
  /** Stable code from daemon for UI actions: api_key | network | ollama | ... */
  code?: string
  suggestion?: string
}

/** WebSocket */
export interface SessionEndedData {
  direction: Direction
  session_id: string
  session_name: string
  scene: string
  sentence_count: number
  /** Number of audio segments dropped because the processing queue was full. */
  dropped_segments?: number
}

/** Streaming draft text from the sherpa-onnx zipformer tap. Not a final
 *  sentence; replaced when a 'translation' event for this direction lands. */
export interface AsrPartialData {
  direction: Direction
  text: string
}

export type WSEvent =
  | { type: 'translation'; data: TranslationResult }
  | { type: 'volume'; data: VolumeData }
  | { type: 'status'; data: StatusData }
  | { type: 'error'; data: ErrorData }
  | { type: 'session_ended'; data: SessionEndedData }
  | { type: 'asr_partial'; data: AsrPartialData }
  | { type: 'speech_output'; data: SpeechOutputData }
  | { type: 'privacy_auto_stop'; data: { direction: Direction; reason: string; silence_minutes?: number } }

/** Settings ( Python config.Settings) */
export type ProviderModelType = 'text' | 'asr' | 'tts'

export interface ProviderModel {
  id: string
  type: ProviderModelType
  name: string
}

export interface ProviderProfile {
  id: string
  name: string
  base_url: string
  api_key: string
  api_format: 'chat_completions' | 'responses' | 'anthropic_messages'
  has_api_key?: boolean
  text_model?: string
  asr_model?: string
  tts_model?: string
  models?: ProviderModel[]
}

export type SendMonitorMode = 'off' | 'chime' | 'monitor'

export interface AppSettings {
  groq_api_key: string
  groq_api_keys: string[]
  groq_api_key_index: number
  groq_api_key_auto_rotate: boolean
  /** Present on GET /api/settings after secrets are masked */
  has_groq_api_key?: boolean
  groq_api_key_count?: number
  has_openai_api_key?: boolean
  api_provider: 'groq' | 'custom_openai'
  openai_api_key: string
  openai_base_url: string
  openai_model: string
  provider_profiles: ProviderProfile[]
  provider_failover_enabled: boolean
  provider_failover_profiles: string[]
  text_provider_profile: string
  asr_provider_profile: string
  tts_provider_profile: string
  text_model_id: string
  asr_model_id: string
  tts_model_id: string
  offline_mode: boolean
  asr_engine: 'groq_turbo' | 'groq_standard' | 'custom_openai' | 'local'
  asr_cloud_glossary_hints?: boolean
  asr_openai_model: string
  asr_language: string
  /** faster-whisper model size when asr_engine === 'local' */
  asr_local_model: 'tiny' | 'base' | 'small' | 'medium' | 'large-v3' | string
  asr_local_device: 'cpu' | 'cuda' | string
  asr_local_compute_type: string
  vad_engine?: string
  asr_live_captions?: boolean
  mt_engine: 'auto' | 'local_ollama'
  live_speech_mode?: 'pipeline' | 'gemini_live'
  gemini_live_model?: 'gemini-4-live-translate' | 'gemini-4-live' | string
  gemini_live_provider_profile?: string
  gemini_live_voice?: string
  gemini_live_strict_language?: boolean
  gemini_live_strict_glossary?: boolean
  gemini_live_noise_gate?: boolean
  gemini_live_low_vad?: boolean

  tts_engine: 'local' | 'edge' | 'openai' | 'sherpa' | 'google'
  tts_sherpa_voice?: string
  tts_voice_edge: string
  tts_google_voice: string
  readonly tts_google_voices: { male: string[]; female: string[] }
  tts_google_monthly_limit: number
  tts_openai_model: string
  tts_openai_voice: string
  tts_openai_instructions?: string
  tts_volume: number
  tts_mute: boolean
  receive_tts_enabled?: boolean
  receive_tts_output_device?: string
  receive_tts_volume?: number
  send_monitor_mode?: SendMonitorMode
  auto_record: boolean
  /** 0 = keep forever */
  recordings_retention_days?: number


  speaker_diarization_enabled: boolean
  /** Post-session automation (core/automation.py) — master switch default OFF. */
  automation_enabled: boolean
  automation_summary_enabled: boolean
  automation_glossary_candidates: boolean
  automation_export_docx: boolean
  automation_export_srt: boolean
  automation_export_dir: string
  automation_webhook_url: string
  speaker_similarity_threshold: number
  /** auto | neural (sherpa-onnx) | acoustic */
  speaker_diarization_backend: 'auto' | 'neural' | 'acoustic' | string
  /** eres2net_base | titanet_small */
  speaker_embedding_model: 'eres2net_base' | 'titanet_small' | string
  app_theme: 'light' | 'dark' | 'system'
  sidebar_show_labels: boolean
  safety_capsule_enabled?: boolean
  safety_cloud_silence_minutes?: number
  safety_private_silence_minutes?: number
  safety_cloud_confirm_minutes?: number
  receive_chinese_privacy_guard?: boolean
  acknowledged_notice_app_version?: string
  acknowledged_notice_revision?: string
  acknowledged_notice_at?: string

  [key: string]: any
}

export interface CuratedLocalModel {
  id: string
  label: string
  size_gb: number
  min_tier: 'light' | 'standard' | 'high'
  note: string
}

export interface LocalHardwareInfo {
  tier: 'blocked' | 'light' | 'standard' | 'high'
  can_run_local: boolean
  block_reasons: string[]
  ram_gb: number
  disk_free_gb: number
  vram_gb: number
  gpu_name: string
  has_dedicated_gpu: boolean
  recommended_ollama_model: string
  recommended_asr_model: string
  allowed_models: CuratedLocalModel[]
}

export interface OllamaPullStatus {
  active: boolean
  model: string
  status: string
  completed: number
  total: number
  percent: number
  done: boolean
  error: string
}

export interface LocalPrivateStatus {
  hardware: LocalHardwareInfo
  ollama: {
    running: boolean
    models: string[]
    error: string
    configured_model: string
    configured_model_installed: boolean
  }
  asr: {
    available: boolean
    loaded: boolean
    model: string
    cached_models?: string[]
    device?: string
    error?: string
  }
  pull: OllamaPullStatus
  offline_mode: boolean
  ready: boolean
}

/** Historyentries */
export interface HistoryEntry {
  id?: number
  timestamp: string
  source_text: string
  translated_text: string
  source_lang: string
  target_lang: string
  direction: string
  session_id: string
  session_name: string
  speaker_id?: number
  start_ms?: number
  end_ms?: number
  scene?: string
  asr_engine?: string
  mt_engine?: string
}

export interface MeetingBriefItem {
  text: string
  timestamp_ms?: number
  evidence?: string
  owner?: string
  due_date?: string
}

export interface MeetingBrief {
  summary: string
  decisions: MeetingBriefItem[]
  action_items: MeetingBriefItem[]
  risks: MeetingBriefItem[]
  open_questions: MeetingBriefItem[]
}

export type InsightType = 'meeting' | 'tutorial' | 'news' | 'customer' | 'interview' | 'lecture' | 'media' | 'general'

export interface InsightRecommendation {
  type: InsightType
  confidence: number
  reason: string
}

/** audio */
export interface AudioDevice {
  id: string
  name: string
  is_input: boolean
  is_loopback: boolean
}

/** entries (UI ) */
export interface SubtitleEntry {
  sentenceId: number
  sourceText: string
  translatedText: string
  isFinal: boolean
  speakerId: number
  timestamp: string
  startMs?: number
  endMs?: number
  speechStatus?: SpeechOutputData['status']
  translationFailed?: boolean
  historyEntryId?: number
  sessionId?: string
  inputKind?: 'typed'
  entryKind?: 'resume_divider'
}

export interface SubtitleCopyProgress {
  scope: number
  through: number
}

export type FloatingSubtitle = Pick<SubtitleEntry, 'sourceText' | 'translatedText' | 'isFinal'>
export type FloatingSubtitles = Record<Direction, {
  latest: FloatingSubtitle | null
  translated: FloatingSubtitle | null
}>

export interface AppUpdateStatus {
  event: string
  message?: string
  version?: string
  percent?: number
}

/** Electron API ( preload ) */
export interface ElectronAPI {
  getDaemonToken?: () => string
  daemonToken?: string
 /** */
  minimize: () => void
  maximize: () => void
  close: () => void

 /** */
  openExternal: (url: string) => Promise<{ ok: boolean } | void>
  openPath?: (targetPath: string) => Promise<{ ok: boolean }>

  setTranslationStatus: (receiving: boolean, sending: boolean) => void
  sendSubtitleUpdate: (direction: Direction, data: FloatingSubtitle | null) => void
  requestFloatingSubtitles: () => void
  toggleSubtitleWindow: () => void
  closeSubtitleWindow: () => void
  togglePhraseWindow?: () => void
  closePhraseWindow?: () => void
  setPhraseWindowAlwaysOnTop?: (flag: boolean) => void
  setSubtitleFontSize: (size: number) => void
  setSubtitleIgnoreMouse: (ignore: boolean) => void
  sendSubtitleSettings: (data: Record<string, unknown>) => void
  requestSubtitleSettingsChange: (data: Record<string, unknown>) => void
  getDaemonStatus: () => Promise<{ running: boolean; port: number }>
  restartDaemon: () => Promise<{ ok: boolean }>

 /** */
  getHotkeyBindings: () => Promise<{ accelerator: string; action: string; description: string }[]>
  updateHotkeyBindings: (bindings: { accelerator: string; action: string; description: string }[]) => Promise<{ ok: boolean }>
  reloadHotkeysFromSettings?: () => Promise<{ ok: boolean }>

  onTrayAction: (cb: (action: string) => void) => () => void
  onHotkeyAction: (cb: (action: string) => void) => () => void
  onDaemonFailed?: (cb: (info: { attempts: number; maxAttempts: number; message: string }) => void) => () => void
  onSubtitleUpdate: (cb: (data: FloatingSubtitles) => void) => () => void
  onSubtitleFontSize: (cb: (size: number) => void) => () => void
  onSubtitleSettings: (cb: (data: Record<string, unknown>) => void) => () => void
  onSubtitleSettingsRequest: (cb: (data: Record<string, unknown>) => void) => () => void

  updateRecordingCapsule?: (state: RecordingCapsuleState) => void
  requestRecordingCapsuleState?: () => void
  onRecordingCapsuleState?: (cb: (state: RecordingCapsuleState) => void) => () => void
  stopRecordingFromCapsule?: () => void
  focusMainWindowFromCapsule?: () => void
  onRecordingCapsuleAction?: (cb: (action: 'stop_all') => void) => () => void
  bringToFrontForSafetyAlert?: () => void
  onSystemPowerStop?: (cb: (reason: 'lock' | 'suspend') => void) => () => void

  checkForAppUpdate?: () => Promise<{ ok: boolean; message?: string; version?: string }>
  installAppUpdate?: () => Promise<{ ok: boolean }>
  getCompletedAppUpdate?: () => Promise<string | null>
  markCompletedAppUpdateShown?: (version: string) => Promise<void>
  getAppUpdateStatus?: () => Promise<AppUpdateStatus>
  onAppUpdateStatus?: (cb: (payload: AppUpdateStatus) => void) => () => void
}

/** Stats（ stats_manager.get_summary()） */
export interface UsageStats {
  usage_time: string
  total_chars: number
  source_chars: number
  translated_chars: number
  asr_calls: number
  mt_calls: number
  tts_calls: number
  first_use: string
  days_used: number
  daily_stats: Record<string, number>
}

/** Recordings */
export interface RecordingInfo {
  filename: string
  display_name?: string
  favorite?: boolean
  duration: number
  sample_rate: number
  created_at: string
  recording_type: 'receive' | 'send' | 'source' | 'translated' | string
  size_bytes: number
  /** History pipeline session id when auto-record linked the wav */
  session_id?: string
  /** True when duration≈0 or file is tiny/unreadable */
  suspect?: boolean
}

export interface RecordingCapsuleState {
  active: boolean
  offlineMode: boolean
  receiving: boolean
  sending: boolean
  enabled: boolean
}

declare global {
  interface Window {
    electronAPI?: ElectronAPI
  }
}
