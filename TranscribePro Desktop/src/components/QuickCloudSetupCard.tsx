import React, { useState } from 'react'
import { api } from '../api/client'
import { useTranslation } from '../i18n'
import {
  buildSmartCloudSettingsPatch,
  detectProviderFromApiKey,
  getManualCloudPreset,
  sanitizePastedApiKey,
  type DetectedCloudProvider,
  type SmartKeyMatch,
} from '../shared/smartKeySetup'
import type { AppSettings } from '../types'

interface QuickCloudSetupCardProps {
  settings: AppSettings
  onApplied: (next: AppSettings, selectedProfileId: string) => void
  onBackToWorkspace?: () => void
}

export const QuickCloudSetupCard: React.FC<QuickCloudSetupCardProps> = ({
  settings,
  onApplied,
  onBackToWorkspace,
}) => {
  const { t } = useTranslation()
  const [apiKey, setApiKey] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<{
    kind: 'ok' | 'error'
    text: string
    details?: string[]
  } | null>(null)

  const cleanedKey = sanitizePastedApiKey(apiKey)
  const detected = detectProviderFromApiKey(cleanedKey)

  const applyWithMatch = async (match: SmartKeyMatch) => {
    if (!cleanedKey || busy) return
    setBusy(true)
    setStatus(null)
    try {
      const { patch, profileId } = buildSmartCloudSettingsPatch(
        settings,
        cleanedKey,
        match,
        () => crypto.randomUUID(),
      )
      await api.updateSettings(patch)
      const refreshed = await api.getSettings()
      onApplied(refreshed, profileId)

      // Immediately probe live connectivity so novices know right away it works.
      if (match.mode === 'gemini_live') {
        await api.testGeminiLive(profileId, 'gemini-4-live-translate')
      } else {
        await api.testProvider(profileId)
      }
      setApiKey('')
      const details = match.mode === 'gemini_live'
        ? [
            t('settings.quick_cloud.detail_live', 'Live speech engine: Google Gemini Live (gemini-4-live-translate)'),
            t('settings.quick_cloud.detail_text', 'Summary & re-translation model: {model}', { model: match.textModel }),
            t('settings.quick_cloud.detail_no_manual', 'No need to add any models below — return to the workspace and start speaking.'),
          ]
        : [
            t('settings.quick_cloud.detail_pipeline', 'Active models: {summary}', { summary: match.summary }),
            t('settings.quick_cloud.detail_no_manual', 'No need to add any models below — return to the workspace and start speaking.'),
          ]
      setStatus({
        kind: 'ok',
        text: t('settings.quick_cloud.ok', '{provider} configured & tested! Recommended models are auto-selected — you can return to the workspace and start speaking.', {
          provider: match.label,
        }),
        details,
      })
    } catch (err: any) {
      setStatus({
        kind: 'error',
        text: t('settings.quick_cloud.err', 'Key saved, but connection check reported: {error}', {
          error: err?.message || 'Unknown error',
        }),
      })
    } finally {
      setBusy(false)
    }
  }

  const handleManualApply = (provider: DetectedCloudProvider) => {
    void applyWithMatch(getManualCloudPreset(provider))
  }

  return (
    <div style={{
      padding: '14px 16px',
      borderRadius: 12,
      marginBottom: 16,
      border: '1px solid rgba(59, 130, 246, 0.35)',
      background: 'rgba(59, 130, 246, 0.08)',
    }}>
      <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 4 }}>
        ⚡ {t('settings.quick_cloud.title', 'Paste API Key — One-Click Cloud Setup')}
      </div>
      <div style={{ fontSize: 12, opacity: 0.85, marginBottom: 10 }}>
        {t('settings.quick_cloud.desc', 'Paste your Google Gemini (AIza…) or Groq (gsk_…) free key. TranscribePro will automatically bind the best Chinese/multilingual models and verify the connection — no manual model selection needed.')}
      </div>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <input
          type={showKey ? 'text' : 'password'}
          className="ctrl-select"
          style={{ flex: 1, minWidth: 240 }}
          value={apiKey}
          disabled={busy}
          placeholder={t('settings.quick_cloud.placeholder', 'Paste Google Gemini (AIza...) or Groq (gsk_...) API key')}
          onChange={(e) => {
            setApiKey(e.target.value)
            setStatus(null)
          }}
        />
        <button
          type="button"
          className="s-btn"
          disabled={busy}
          onClick={() => setShowKey((prev) => !prev)}
          title={showKey ? t('settings.quick_cloud.hide_key', 'Hide key') : t('settings.quick_cloud.show_key', 'Show key')}
        >
          {showKey ? t('settings.quick_cloud.hide_key', 'Hide') : t('settings.quick_cloud.show_key', 'Show')}
        </button>
        <button
          type="button"
          className="s-btn s-btn--primary"
          disabled={!detected || busy}
          onClick={() => { if (detected) void applyWithMatch(detected) }}
        >
          {busy
            ? t('settings.quick_cloud.applying', 'Configuring & testing…')
            : t('settings.quick_cloud.apply', 'One-click setup & test')}
        </button>
      </div>
      {detected && !status && (
        <div style={{ fontSize: 12, marginTop: 8, color: '#60a5fa' }}>
          ✨ {t('settings.quick_cloud.detected', 'Detected {provider}: {summary}', {
            provider: detected.label,
            summary: detected.summary,
          })}
        </div>
      )}
      {cleanedKey.length >= 12 && !detected && (
        <div style={{ fontSize: 12, marginTop: 8, opacity: 0.9 }}>
          <div style={{ marginBottom: 6 }}>
            {t('settings.quick_cloud.unknown_prefix', 'Key format not recognized automatically (supports AIza… Gemini, gsk_… Groq, sk-… OpenAI). Use manual provider settings below for custom gateways.')}
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="s-btn"
              disabled={busy}
              onClick={() => handleManualApply('gemini')}
            >
              {t('settings.quick_cloud.use_as_gemini', 'Use as Google Gemini')}
            </button>
            <button
              type="button"
              className="s-btn"
              disabled={busy}
              onClick={() => handleManualApply('groq')}
            >
              {t('settings.quick_cloud.use_as_groq', 'Use as Groq')}
            </button>
          </div>
        </div>
      )}
      {status && (
        <div style={{
          fontSize: 12,
          marginTop: 10,
          padding: status.kind === 'ok' ? '10px 12px' : undefined,
          borderRadius: status.kind === 'ok' ? 8 : undefined,
          background: status.kind === 'ok' ? 'rgba(16, 185, 129, 0.12)' : undefined,
          border: status.kind === 'ok' ? '1px solid rgba(16, 185, 129, 0.35)' : undefined,
          color: status.kind === 'ok' ? '#34d399' : '#f87171',
        }}>
          <div style={{ fontWeight: 600 }}>
            {status.kind === 'ok' ? '✅ ' : '⚠️ '}{status.text}
          </div>
          {status.details && status.details.length > 0 && (
            <ul style={{ margin: '6px 0 0 18px', padding: 0, lineHeight: 1.6 }}>
              {status.details.map((line, i) => (
                <li key={i}>{line}</li>
              ))}
            </ul>
          )}
          {status.kind === 'ok' && onBackToWorkspace && (
            <div style={{ marginTop: 8 }}>
              <button
                type="button"
                className="s-btn s-btn--primary"
                onClick={onBackToWorkspace}
              >
                ← {t('settings.quick_cloud.back_workspace', 'Return to Workspace')}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
