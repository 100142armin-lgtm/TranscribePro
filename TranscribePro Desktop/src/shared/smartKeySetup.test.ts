import { describe, expect, it } from 'vitest'
import {
  buildSmartCloudSettingsPatch,
  detectProviderFromApiKey,
  getManualCloudPreset,
  sanitizePastedApiKey,
} from './smartKeySetup'
import { normalizeUiLangCode } from './languages'
import type { AppSettings } from '../types'

describe('smartKeySetup', () => {
  it('sanitizes pasted keys with quotes, Bearer prefix, or env assignments', () => {
    expect(sanitizePastedApiKey('  "AIzaSyA1234567890123456789012345"  ')).toBe('AIzaSyA1234567890123456789012345')
    expect(sanitizePastedApiKey('Bearer gsk_1234567890abcdefghij1234')).toBe('gsk_1234567890abcdefghij1234')
    expect(sanitizePastedApiKey('export GEMINI_API_KEY="AIzaSyA1234567890123456789012345"')).toBe('AIzaSyA1234567890123456789012345')
  })

  it('detects Google Gemini, Groq, OpenRouter, Cerebras, and OpenAI keys', () => {
    expect(detectProviderFromApiKey('AIzaSyA1234567890123456789012345')?.provider).toBe('gemini')
    expect(detectProviderFromApiKey('Bearer gsk_1234567890abcdefghij1234')?.provider).toBe('groq')
    expect(detectProviderFromApiKey('sk-or-v1-1234567890abcdef')?.provider).toBe('openrouter')
    expect(detectProviderFromApiKey('csk-1234567890abcdef1234')?.provider).toBe('cerebras')
    expect(detectProviderFromApiKey('sk-proj-1234567890abcdefghij')?.provider).toBe('openai')
    expect(detectProviderFromApiKey('short')).toBeNull()
    expect(getManualCloudPreset('gemini').mode).toBe('gemini_live')
  })

  it('builds Gemini Live patch automatically for AIza keys and restores edge TTS', () => {
    const base = { provider_profiles: [], offline_mode: true, tts_engine: 'sherpa' } as unknown as AppSettings
    const match = detectProviderFromApiKey('AIzaSyA1234567890123456789012345')!
    const { patch, profileId } = buildSmartCloudSettingsPatch(base, 'AIzaSyA1234567890123456789012345', match, () => 'gem-1')
    expect(profileId).toBe('gem-1')
    expect(patch.offline_mode).toBe(false)
    expect(patch.live_speech_mode).toBe('gemini_live')
    expect(patch.gemini_live_provider_profile).toBe('gem-1')
    expect(patch.gemini_live_model).toBe('gemini-4-live-translate')
    expect(patch.tts_engine).toBe('edge')
    expect(patch.provider_profiles?.[0].text_model).toBe('gemini-2.5-flash')
  })

  it('builds full Groq ASR + MT + Edge TTS patch for gsk_ keys from sherpa offline mode', () => {
    const base = { provider_profiles: [], tts_engine: 'sherpa' } as unknown as AppSettings
    const match = detectProviderFromApiKey('gsk_1234567890abcdefghij1234')!
    const { patch, profileId } = buildSmartCloudSettingsPatch(base, 'gsk_1234567890abcdefghij1234', match, () => 'groq-1')
    expect(profileId).toBe('groq-1')
    expect(patch.live_speech_mode).toBe('pipeline')
    expect(patch.asr_engine).toBe('custom_openai')
    expect(patch.asr_provider_profile).toBe('groq-1')
    expect(patch.tts_engine).toBe('edge')
    expect(patch.provider_profiles?.[0].asr_model).toBe('whisper-large-v3-turbo')
    expect(patch.provider_profiles?.[0].text_model).toBe('openai/gpt-oss-120b')
  })

  it('normalizes legacy pt language code to European Portuguese pt-PT while preserving pt-BR', () => {
    expect(normalizeUiLangCode('pt')).toBe('pt-PT')
    expect(normalizeUiLangCode('pt-pt')).toBe('pt-PT')
    expect(normalizeUiLangCode('pt-BR')).toBe('pt-BR')
    expect(normalizeUiLangCode('zh')).toBe('zh')
  })
})
