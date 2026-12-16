import type { AppSettings, ProviderModel, ProviderProfile } from '../types'

export type DetectedCloudProvider = 'gemini' | 'groq' | 'openrouter' | 'cerebras' | 'openai'

export interface SmartKeyMatch {
  provider: DetectedCloudProvider
  label: string
  baseUrl: string
  mode: 'gemini_live' | 'pipeline'
  textModel: string
  asrModel?: string
  summary: string
}

/** Clean pasted API keys: strip accidental spaces, quotes, Bearer, or ENV_VAR= prefixes. */
export function sanitizePastedApiKey(rawKey: string): string {
  let key = String(rawKey || '').trim()
  // Strip accidental shell/env assignments such as GEMINI_API_KEY=... or export KEY=...
  key = key.replace(/^export\s+/i, '').trim()
  const envMatch = key.match(/^[A-Z0-9_]*KEY[A-Z0-9_]*\s*=\s*(.+)$/i)
  if (envMatch && envMatch[1]) {
    key = envMatch[1].trim()
  }
  // Strip accidental "Bearer " header prefix.
  key = key.replace(/^Bearer\s+/i, '').trim()
  // Strip matching surrounding quotes or backticks.
  if (
    (key.startsWith('"') && key.endsWith('"'))
    || (key.startsWith("'") && key.endsWith("'"))
    || (key.startsWith('`') && key.endsWith('`'))
  ) {
    key = key.slice(1, -1).trim()
  }
  return key
}

const PRESET_MATCHES: Record<DetectedCloudProvider, SmartKeyMatch> = {
  gemini: {
    provider: 'gemini',
    label: 'Google Gemini',
    baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai',
    mode: 'gemini_live',
    textModel: 'gemini-2.5-flash',
    summary: 'Gemini Live (gemini-4-live-translate) + gemini-2.5-flash',
  },
  groq: {
    provider: 'groq',
    label: 'Groq',
    baseUrl: 'https://api.groq.com/openai/v1',
    mode: 'pipeline',
    textModel: 'openai/gpt-oss-120b',
    asrModel: 'whisper-large-v3-turbo',
    summary: 'whisper-large-v3-turbo + openai/gpt-oss-120b + Edge TTS',
  },
  openrouter: {
    provider: 'openrouter',
    label: 'OpenRouter',
    baseUrl: 'https://openrouter.ai/api/v1',
    mode: 'pipeline',
    textModel: 'meta-llama/llama-3.3-70b-instruct:free',
    summary: 'llama-3.3-70b (free)',
  },
  cerebras: {
    provider: 'cerebras',
    label: 'Cerebras',
    baseUrl: 'https://api.cerebras.ai/v1',
    mode: 'pipeline',
    textModel: 'llama-3.3-70b',
    summary: 'llama-3.3-70b',
  },
  openai: {
    provider: 'openai',
    label: 'OpenAI',
    baseUrl: 'https://api.openai.com/v1',
    mode: 'pipeline',
    textModel: 'gpt-4o-mini',
    asrModel: 'whisper-1',
    summary: 'whisper-1 + gpt-4o-mini + Edge TTS',
  },
}

/** Return a curated cloud preset when the user explicitly selects a provider for a non-standard key. */
export function getManualCloudPreset(provider: DetectedCloudProvider): SmartKeyMatch {
  return { ...PRESET_MATCHES[provider] }
}

/** Identify the cloud provider from a pasted API key prefix. */
export function detectProviderFromApiKey(rawKey: string): SmartKeyMatch | null {
  const key = sanitizePastedApiKey(rawKey)
  if (key.length < 16) return null
  if (key.startsWith('AIza') && key.length >= 25) return getManualCloudPreset('gemini')
  if (key.startsWith('gsk_') && key.length >= 20) return getManualCloudPreset('groq')
  if (key.startsWith('sk-or-')) return getManualCloudPreset('openrouter')
  if (key.startsWith('csk-')) return getManualCloudPreset('cerebras')
  if (key.startsWith('sk-') && key.length >= 20) return getManualCloudPreset('openai')
  return null
}

function ensureModel(models: ProviderModel[], type: 'text' | 'asr', name: string, fallbackId: string): { models: ProviderModel[]; id: string } {
  const existing = models.find((m) => m.type === type && m.name === name)
  if (existing) return { models, id: existing.id }
  const id = fallbackId
  return { models: [...models, { id, type, name }], id }
}

/** Build an atomic AppSettings patch that binds the pasted API key with verified models. */
export function buildSmartCloudSettingsPatch(
  current: AppSettings,
  rawKey: string,
  match: SmartKeyMatch,
  newId: () => string,
): { patch: Partial<AppSettings>; profileId: string } {
  const apiKey = sanitizePastedApiKey(rawKey)
  const existingProfiles = Array.isArray(current.provider_profiles) ? [...current.provider_profiles] : []
  const targetHost = match.baseUrl.toLowerCase()
  const idx = existingProfiles.findIndex(
    (p) => String(p.base_url || '').trim().toLowerCase().replace(/\/+$/, '') === targetHost.replace(/\/+$/, ''),
  )

  const baseProfile: ProviderProfile = idx >= 0
    ? { ...existingProfiles[idx], models: [...(existingProfiles[idx].models || [])] }
    : {
        id: newId(),
        name: match.label,
        base_url: match.baseUrl,
        api_key: '',
        api_format: 'chat_completions',
        models: [],
      }

  baseProfile.api_key = apiKey
  baseProfile.base_url = match.baseUrl
  baseProfile.api_format = 'chat_completions'
  baseProfile.text_model = match.textModel

  let models = [...(baseProfile.models || [])]
  const textAdded = ensureModel(models, 'text', match.textModel, `${match.provider}-text`)
  models = textAdded.models

  let asrModelId = current.asr_model_id || ''
  if (match.asrModel) {
    baseProfile.asr_model = match.asrModel
    const asrAdded = ensureModel(models, 'asr', match.asrModel, `${match.provider}-asr`)
    models = asrAdded.models
    asrModelId = asrAdded.id
  }
  baseProfile.models = models

  if (idx >= 0) {
    existingProfiles[idx] = baseProfile
  } else {
    existingProfiles.unshift(baseProfile)
  }

  const patch: Partial<AppSettings> = {
    offline_mode: false,
    api_provider: 'custom_openai',
    provider_profiles: existingProfiles,
    text_provider_profile: baseProfile.id,
    text_model_id: textAdded.id,
    mt_engine: 'auto',
  }

  if (match.mode === 'gemini_live') {
    patch.live_speech_mode = 'gemini_live'
    patch.gemini_live_provider_profile = baseProfile.id
    patch.gemini_live_model = 'gemini-4-live-translate'
  } else {
    patch.live_speech_mode = 'pipeline'
    if (match.asrModel) {
      patch.asr_engine = 'custom_openai'
      patch.asr_provider_profile = baseProfile.id
      patch.asr_model_id = asrModelId
    }
  }
  if (!current.tts_engine || current.tts_engine === 'local' || current.tts_engine === 'sherpa') {
    patch.tts_engine = 'edge'
  }

  return { patch, profileId: baseProfile.id }
}
