import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { useTranslation } from '../i18n'
import type { AppSettings } from '../types'
import { useFeedback } from './AppFeedback'
import { SettingsSection } from './SettingsSection'
import { GEMINI_LIVE_VOICE_GROUPS } from './geminiLiveVoices'

interface GeminiLiveSettingsProps {
  settings: AppSettings
  onChange: <K extends keyof AppSettings>(key: K, value: AppSettings[K]) => Promise<void> | void
  onAddGemini: () => void
}

export function GeminiLiveSettings({ settings, onChange, onAddGemini }: GeminiLiveSettingsProps) {
  const { t } = useTranslation()
  const { toast } = useFeedback()
  const [testing, setTesting] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const previewAudioRef = useRef<{ audio: HTMLAudioElement; url: string } | null>(null)
  const [testNotice, setTestNotice] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const [readiness, setReadiness] = useState<{
    active: boolean
    blockers: string[]
    model_recognized: boolean
    requested_model: string
  } | null>(null)

  const liveEnabled = settings.live_speech_mode === 'gemini_live'
  const readinessKey = [
    settings.live_speech_mode,
    settings.offline_mode,
    settings.gemini_live_model,
    settings.gemini_live_provider_profile,
    (settings.provider_profiles || []).length,
  ].join('|')

  useEffect(() => {
    if (!liveEnabled) {
      setReadiness(null)
      return
    }
    let active = true
    void api
      .geminiLiveReadiness()
      .then((result) => {
        if (active) setReadiness(result)
      })
      .catch(() => {
        if (active) setReadiness(null)
      })
    return () => {
      active = false
    }
  }, [readinessKey, liveEnabled])
  const profiles = settings.provider_profiles || []
  const hasGeminiProfile = profiles.some((profile) =>
    String(profile.base_url || '').toLowerCase().includes('generativelanguage.googleapis.com'),
  )
  const selectedProfileId = settings.gemini_live_provider_profile || ''
  const selectedModel = settings.gemini_live_model || 'gemini-4-live-translate'
  const selectedVoice = settings.gemini_live_voice || ''

  const stopPreviewAudio = () => {
    const current = previewAudioRef.current
    if (!current) return
    current.audio.pause()
    URL.revokeObjectURL(current.url)
    previewAudioRef.current = null
  }

  useEffect(() => stopPreviewAudio, [])

  const runConnectionTest = async () => {
    setTesting(true)
    setTestNotice(null)
    try {
      await api.testGeminiLive(selectedProfileId, selectedModel)
      const okText = t('settings.gemini_live.test_ok', 'Gemini Live WebSocket connected')
      setTestNotice({ kind: 'ok', text: okText })
      toast(okText, 'success')
    } catch (failure: any) {
      const reason = String(failure?.message || '').trim() || 'Connection failed'
      const failText = t('settings.gemini_live.test_failed', 'Gemini Live test failed: {reason}', { reason })
      setTestNotice({ kind: 'error', text: failText })
      toast(failText, 'error')
    } finally {
      setTesting(false)
    }
  }

  const runVoicePreview = async () => {
    stopPreviewAudio()
    setPreviewing(true)
    try {
      const blob = await api.previewGeminiLiveVoice(selectedVoice, selectedProfileId, settings.app_language || 'zh')
      const url = URL.createObjectURL(blob)
      const audio = new Audio(url)
      previewAudioRef.current = { audio, url }
      audio.onended = () => stopPreviewAudio()
      audio.onerror = () => stopPreviewAudio()
      await audio.play()
    } catch (failure: any) {
      const reason = String(failure?.message || '').trim() || 'Preview failed'
      toast(t('settings.gemini_live.preview_failed', 'Voice preview failed: {reason}', { reason }), 'error')
    } finally {
      setPreviewing(false)
    }
  }

  return (
    <SettingsSection
      title={t('settings.gemini_live.section_title', 'Live Speech Translation Mode')}
      description={t(
        'settings.gemini_live.section_desc',
        'Choose between the modular ASR + Translation + TTS pipeline or end-to-end Google Gemini Live speech-to-speech.',
      )}
    >
      <label className="srow">
        <span className="slabel">{t('settings.gemini_live.mode_label', 'Live speech engine')}</span>
        <select
          value={liveEnabled ? 'gemini_live' : 'pipeline'}
          onChange={(e) => {
            setTestNotice(null)
            void onChange('live_speech_mode', e.target.value as 'pipeline' | 'gemini_live')
          }}
        >
          <option value="pipeline">{t('settings.gemini_live.mode_pipeline', 'Standard pipeline — ASR + Translation + TTS')}</option>
          <option value="gemini_live">{t('settings.gemini_live.mode_gemini', 'Gemini Live — End-to-end speech-to-speech translation')}</option>
        </select>
      </label>

      {liveEnabled && <>
        <label className="srow">
          <span className="slabel">{t('settings.gemini_live.profile_label', 'Gemini API profile')}</span>
          <div className="srow-control-group">
            <select
              value={selectedProfileId}
              onChange={(e) => void onChange('gemini_live_provider_profile', e.target.value)}
            >
              <option value="">{t('settings.gemini_live.profile_auto', 'Auto-detect Google Gemini profile')}</option>
              {profiles.map((profile) => (
                <option key={profile.id} value={profile.id}>{profile.name}</option>
              ))}
            </select>
            {!hasGeminiProfile && (
              <button type="button" className="s-btn" onClick={onAddGemini}>
                {t('settings.gemini_live.add_profile', 'Add Google Gemini')}
              </button>
            )}
          </div>
        </label>

        <label className="srow">
          <span className="slabel">{t('settings.gemini_live.model_label', 'Gemini Live model')}</span>
          <div className="srow-control-group">
            <select
              value={selectedModel}
              onChange={(e) => void onChange('gemini_live_model', e.target.value)}
            >
              <option value="gemini-4-live-translate">{t('settings.gemini_live.model_translate', 'gemini-4-live-translate (Simultaneous interpreter)')}</option>
              <option value="gemini-4-live">{t('settings.gemini_live.model_general', 'gemini-4-live (General live audio)')}</option>
            </select>
            <button type="button" className="s-btn s-btn--primary" disabled={testing} onClick={() => void runConnectionTest()}>
              {testing
                ? t('settings.gemini_live.testing', 'Testing…')
                : t('settings.gemini_live.test', 'Test Gemini Live')}
            </button>
          </div>
        </label>

        <label className="srow">
          <span className="slabel">{t('settings.gemini_live.voice_label', 'Live voice')}</span>
          <div className="srow-control-group">
            <select
              value={selectedVoice}
              onChange={(e) => void onChange('gemini_live_voice', e.target.value)}
            >
              <option value="">{t('settings.gemini_live.voice_default', 'Model default')}</option>
              {GEMINI_LIVE_VOICE_GROUPS.map((voiceGroup) => (
                <optgroup key={voiceGroup.id} label={t(voiceGroup.labelKey, voiceGroup.fallback)}>
                  {voiceGroup.voices.map((voiceOption) => (
                    <option key={voiceOption.value} value={voiceOption.value}>
                      {t(voiceOption.labelKey, voiceOption.fallback)}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
            <button type="button" className="s-btn" disabled={previewing} onClick={() => void runVoicePreview()}>
              {previewing
                ? t('settings.gemini_live.previewing_voice', 'Previewing…')
                : t('settings.gemini_live.preview_voice', 'Preview')}
            </button>
          </div>
        </label>

        <label
          className="srow"
          title={t('settings.gemini_live.strict_lang_desc', 'Locks prompt instructions to the selected source and target languages. Recommended; does not mute quiet speech.')}
        >
          <span className="slabel">{t('settings.gemini_live.strict_lang_label', 'Strict language lock')}</span>
          <input
            type="checkbox"
            checked={settings.gemini_live_strict_language !== false}
            onChange={(e) => void onChange('gemini_live_strict_language', e.target.checked)}
          />
        </label>

        <label
          className="srow"
          title={t('settings.gemini_live.strict_glossary_desc', 'Searches your entire glossary database before translating. SEND speaks with your selected Live voice after matching (~0.5s extra delay); RECEIVE keeps 0-latency captions and auto-corrects missed glossary terms.')}
        >
          <span className="slabel">{t('settings.gemini_live.strict_glossary_label', 'Strict glossary review (full database)')}</span>
          <input
            type="checkbox"
            checked={Boolean(settings.gemini_live_strict_glossary)}
            onChange={(e) => void onChange('gemini_live_strict_glossary', e.target.checked)}
          />
        </label>

        <label
          className="srow"
          title={t('settings.gemini_live.noise_gate_desc', 'Mutes very faint background noise before sending audio. Turn off if soft or distant speech gets clipped.')}
        >
          <span className="slabel">{t('settings.gemini_live.noise_gate_label', 'Suppress ambient noise (Noise Gate)')}</span>
          <input
            type="checkbox"
            checked={Boolean(settings.gemini_live_noise_gate)}
            onChange={(e) => void onChange('gemini_live_noise_gate', e.target.checked)}
          />
        </label>

        <label
          className="srow"
          title={t('settings.gemini_live.low_vad_desc', 'Requires clearer speech onset on Gemini servers. Helps in noisy rooms; turn off if short opening words are missed.')}
        >
          <span className="slabel">{t('settings.gemini_live.low_vad_label', 'Reduce false speech triggers (Low VAD)')}</span>
          <input
            type="checkbox"
            checked={Boolean(settings.gemini_live_low_vad)}
            onChange={(e) => void onChange('gemini_live_low_vad', e.target.checked)}
          />
        </label>

        {testNotice && (
          <p className="s-hint" role={testNotice.kind === 'error' ? 'alert' : undefined}>
            {testNotice.text}
          </p>
        )}
        {readiness && !readiness.active && readiness.blockers.length > 0 && (
          <p className="s-hint" role="status" data-testid="gemini-live-blockers">
            {readiness.blockers.includes('offline_mode')
              ? t(
                  'settings.gemini_live.blocker_offline',
                  'Offline mode is on, so the standard local pipeline will run instead of Gemini Live.',
                )
              : readiness.blockers.includes('missing_api_key')
                ? t(
                    'settings.gemini_live.blocker_no_key',
                    'No Google Gemini API key found. Add a Gemini provider profile with a key, or the session falls back to the standard pipeline.',
                  )
                : t(
                    'settings.gemini_live.blocker_generic',
                    'Gemini Live is not active yet; the standard pipeline will run.',
                  )}
          </p>
        )}
        {readiness && readiness.active && !readiness.model_recognized && readiness.requested_model && (
          <p className="s-hint" role="alert" data-testid="gemini-live-model-fallback">
            {t(
              'settings.gemini_live.model_fallback',
              '"{model}" is not a recognised Gemini Live model; the session will use the default instead.',
              { model: readiness.requested_model },
            )}
          </p>
        )}
        <p className="s-hint">
          {t('settings.gemini_live.hint', 'Uses Google Gemini Live speech-to-speech translation; use a billed project for confidential meetings.')}
        </p>
      </>}
    </SettingsSection>
  )
}
