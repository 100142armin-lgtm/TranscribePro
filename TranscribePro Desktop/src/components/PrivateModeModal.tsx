import React, { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client'
import { useTranslation } from '../i18n'
import type { LocalPrivateStatus } from '../types'

interface PrivateModeModalProps {
  open: boolean
  busy: boolean
  onClose: () => void
  onModeChanged: (offlineMode: boolean) => void
}

function modelInstalled(target: string, installed: string[]): boolean {
  const want = target.trim().toLowerCase()
  if (!want) return false
  const set = new Set(installed.map((m) => m.trim().toLowerCase()))
  return set.has(want) || (!want.includes(':') && set.has(`${want}:latest`))
}

export const PrivateModeModal: React.FC<PrivateModeModalProps> = ({
  open,
  busy,
  onClose,
  onModeChanged,
}) => {
  const { t } = useTranslation()
  const [status, setStatus] = useState<LocalPrivateStatus | null>(null)
  const [loading, setLoading] = useState(false)
  const [selectedModel, setSelectedModel] = useState('')
  const [selectedVoice, setSelectedVoice] = useState('female')
  const [preparing, setPreparing] = useState(false)
  const [stageText, setStageText] = useState('')
  const [errorText, setErrorText] = useState('')
  const [readyNotice, setReadyNotice] = useState('')

  const refresh = useCallback(async () => {
    setLoading(true)
    setErrorText('')
    try {
      const next = await api.getLocalPrivateStatus()
      setStatus(next)
      api.getSettings().then((s) => {
        if (s?.tts_sherpa_voice) setSelectedVoice(s.tts_sherpa_voice)
      }).catch(() => {})
      setSelectedModel((prev) => {
        if (prev) return prev
        const installed = next.ollama.models || []
        if (next.ollama.configured_model && modelInstalled(next.ollama.configured_model, installed)) {
          return next.ollama.configured_model
        }
        if (next.hardware.recommended_ollama_model) return next.hardware.recommended_ollama_model
        return installed[0] || ''
      })
    } catch (err: any) {
      setErrorText(err?.message || t('private_mode.check_failed', 'Could not check local environment'))
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => {
    if (!open) {
      setReadyNotice('')
      setErrorText('')
      return
    }
    void refresh()
  }, [open, refresh])

  // Poll Ollama pull status while an active download is running.
  useEffect(() => {
    if (!open || !status?.pull?.active) return
    const timer = window.setInterval(() => {
      void api.getOllamaPullStatus().then((pull) => {
        setStatus((curr) => (curr ? { ...curr, pull } : curr))
        if (!pull.active) {
          void refresh()
        }
      }).catch(() => {})
    }, 1000)
    return () => window.clearInterval(timer)
  }, [open, status?.pull?.active, refresh])

  if (!open) return null

  const hw = status?.hardware
  const ollama = status?.ollama
  const pull = status?.pull
  const isBlocked = hw ? !hw.can_run_local : false
  const installedList = ollama?.models || []
  const allowedCurated = hw?.allowed_models || []
  const allOptions: { id: string; label: string; installed: boolean }[] = []
  const seen = new Set<string>()
  for (const m of allowedCurated) {
    const inst = modelInstalled(m.id, installedList)
    allOptions.push({ id: m.id, label: inst ? `${m.label} ✓` : m.label, installed: inst })
    seen.add(m.id.toLowerCase())
  }
  for (const m of installedList) {
    if (!seen.has(m.toLowerCase())) {
      allOptions.push({ id: m, label: `${m} (${t('private_mode.installed_tag', 'Installed')}) ✓`, installed: true })
    }
  }

  const chosenModel = selectedModel || allOptions[0]?.id || ''
  const chosenInstalled = modelInstalled(chosenModel, installedList)

  const openOllamaWebsite = () => {
    const url = 'https://ollama.com/download'
    if (window.electronAPI?.openExternal) void window.electronAPI.openExternal(url)
    else window.open(url, '_blank', 'noopener,noreferrer')
  }

  const handlePrepareAndEnable = async () => {
    if (!status || isBlocked || !chosenModel || preparing || busy) return
    setPreparing(true)
    setErrorText('')
    setReadyNotice('')
    try {
      const cachedAsr = status.asr?.cached_models || []
      const configuredAsr = (status.asr?.model || '').trim().toLowerCase()
      const preferredAsr = hw?.recommended_asr_model || 'small'
      // Reuse an already-downloaded local Whisper model instead of forcing a new ~480 MB download.
      const recAsr = cachedAsr.includes(preferredAsr)
        ? preferredAsr
        : (configuredAsr && cachedAsr.includes(configuredAsr))
          ? configuredAsr
          : (cachedAsr[0] || preferredAsr)
      // Smart GPU/CPU ASR pairing:
      // - Dedicated NVIDIA GPU (>=3.5 GB) + compact LLM (<=4B like gemma3:4b): run Whisper on CUDA (~0.25s!)
      // - <=9 GB VRAM + heavy 7B-9B LLM (e.g. gemma2:9b): keep Whisper on CPU so Ollama gets full VRAM.
      const isHeavyLocalLlm = /(?:7b|8b|9b|12b|14b|latest)$/i.test(chosenModel)
      const isNvidiaGpu = Boolean(hw?.has_dedicated_gpu && /nvidia|geforce|rtx|gtx|quadro/i.test(hw?.gpu_name || ''))
      const asrDevicePatch = (hw && hw.vram_gb > 0 && hw.vram_gb <= 9.0 && isHeavyLocalLlm)
        ? { asr_local_device: 'cpu' as const }
        : (isNvidiaGpu && (hw?.vram_gb || 0) >= 3.5)
          ? { asr_local_device: 'cuda' as const }
          : {}

      // 1) Save selected local models first (without flipping offline_mode yet if download still needed).
      await api.updateSettings({
        ollama_model: chosenModel,
        asr_local_model: recAsr,
        ...asrDevicePatch,
      })

      // 2) Download Ollama model inside the app (no terminal needed) if not installed yet.
      if (!chosenInstalled) {
        setStageText(t('private_mode.downloading_ollama', 'Downloading local translation model ({model})…', { model: chosenModel }))
        await api.pullOllamaModel(chosenModel)
        while (true) {
          await new Promise((resolve) => window.setTimeout(resolve, 1000))
          const p = await api.getOllamaPullStatus()
          setStatus((curr) => (curr ? { ...curr, pull: p } : curr))
          if (!p.active) {
            if (p.error) throw new Error(p.error)
            break
          }
        }
      }

      // 3) Prepare local faster-whisper speech recognition model.
      setStageText(t('private_mode.preparing_asr', 'Preparing local speech recognition ({model})…', { model: recAsr }))
      await api.prepareLocalAsr()

      // 4) Pre-warm Ollama model into GPU VRAM so the first spoken sentence is instant.
      setStageText(t('private_mode.warming_ollama', 'Loading translation model ({model}) into GPU memory…', { model: chosenModel }))
      await api.warmupOllama(chosenModel).catch(() => {})

      // 5) Enable Private Mode (losslessly snapshots cloud config).
      setStageText(t('private_mode.activating', 'Enabling Private Mode…'))
      await api.updateSettings({
        ollama_model: chosenModel,
        asr_local_model: recAsr,
        ...asrDevicePatch,
        tts_engine: 'sherpa',
        tts_sherpa_voice: selectedVoice,
        offline_mode: true,
      })
      // 6) Prepare offline neural voice pack(s) silently in background (never block the modal).
      void api.prepareOfflineTts().catch(() => {})
      onModeChanged(true)
      window.dispatchEvent(new CustomEvent('offline-mode-change', { detail: true }))
      setReadyNotice(t('private_mode.ready_success', 'Private Mode is ready! All speech and translation now run 100% locally on this computer. You can start speaking now.'))
      await refresh()
    } catch (err: any) {
      setErrorText(err?.message || t('private_mode.prepare_failed', 'Failed to prepare local models'))
    } finally {
      setPreparing(false)
      setStageText('')
    }
  }

  const handleSwitchToCloud = async () => {
    if (preparing || busy) return
    setPreparing(true)
    setErrorText('')
    try {
      await api.updateSettings({ offline_mode: false })
      onModeChanged(false)
      window.dispatchEvent(new CustomEvent('offline-mode-change', { detail: false }))
      onClose()
    } catch (err: any) {
      setErrorText(err?.message || t('private_mode.switch_failed', 'Could not switch mode'))
    } finally {
      setPreparing(false)
    }
  }

  const tierLabel = !hw
    ? ''
    : hw.tier === 'blocked'
      ? t('private_mode.tier_blocked', 'Hardware insufficient (Locked)')
      : hw.tier === 'high'
        ? t('private_mode.tier_high', 'High spec · Full speed (8 GB+ VRAM)')
        : hw.tier === 'standard'
          ? t('private_mode.tier_standard', 'Recommended · Smooth (6 GB VRAM)')
          : t('private_mode.tier_light', 'Light spec · Compact models (4 GB VRAM / CPU)')

  return (
    <div className="app-modal-overlay" role="presentation" onClick={() => { if (!preparing) onClose() }}>
      <div
        className="app-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="private-mode-title"
        style={{ maxWidth: 540 }}
        onClick={(e) => e.stopPropagation()}
      >
        <h3 id="private-mode-title" className="app-modal-title">
          🔒 {t('private_mode.modal_title', 'Private Mode (100% Local & Offline)')}
        </h3>
        <p className="app-modal-body" style={{ marginBottom: 12 }}>
          {t('private_mode.modal_desc', 'For confidential team discussions. Speech recognition and translation run locally on this computer; switching back to Cloud Mode restores your previous cloud settings automatically.')}
        </p>

        {loading && !status && (
          <p className="app-modal-body">{t('private_mode.checking', 'Checking computer hardware and local models…')}</p>
        )}

        {hw && (
          <div style={{
            padding: '10px 12px',
            borderRadius: 10,
            marginBottom: 12,
            border: '1px solid var(--border)',
            background: isBlocked ? 'rgba(239, 68, 68, 0.12)' : 'var(--bg-subtle, rgba(255,255,255,0.04))',
          }}>
            <div style={{ fontWeight: 600, marginBottom: 4 }}>
              {isBlocked ? '🔴 ' : hw.tier === 'light' ? '🟡 ' : '🟢 '}
              {tierLabel}
            </div>
            <div style={{ fontSize: 12, opacity: 0.85 }}>
              RAM: {hw.ram_gb} GB · {hw.has_dedicated_gpu ? `GPU: ${hw.gpu_name} (${hw.vram_gb} GB)` : t('private_mode.no_dedicated_gpu', 'No dedicated GPU (CPU mode)')} · {t('private_mode.disk_free', 'Free disk')}: {hw.disk_free_gb} GB
            </div>
            {isBlocked && (
              <div style={{ fontSize: 12, color: '#f87171', marginTop: 6 }}>
                {t('private_mode.blocked_hint', 'Local model download is locked to prevent freezing this computer. Please continue using Cloud Mode.')} ({hw.block_reasons.join(', ')})
              </div>
            )}
            {!isBlocked && !hw.has_dedicated_gpu && (
              <div style={{ fontSize: 12, opacity: 0.8, marginTop: 4 }}>
                {t('private_mode.cpu_latency_hint', 'Tip: Without a dedicated GPU, offline translation takes ~2–4s per sentence (normal for local CPU mode).')}
              </div>
            )}
          </div>
        )}

        {hw && !isBlocked && ollama && !ollama.running && (
          <div style={{
            padding: '10px 12px',
            borderRadius: 10,
            marginBottom: 12,
            border: '1px solid rgba(245, 158, 11, 0.4)',
            background: 'rgba(245, 158, 11, 0.08)',
          }}>
            <div style={{ fontWeight: 600, marginBottom: 4 }}>
              {t('private_mode.ollama_missing_title', 'Step 1: Install & start Ollama')}
            </div>
            <div style={{ fontSize: 12, marginBottom: 8 }}>
              {t('private_mode.ollama_missing_desc', 'Install Ollama once from the official site and open it (you do not need to run any terminal commands).')}
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="app-modal-btn app-modal-btn--primary" onClick={openOllamaWebsite}>
                {t('private_mode.download_ollama_app', 'Download Ollama')}
              </button>
              <button type="button" className="app-modal-btn" onClick={() => void refresh()} disabled={loading}>
                {t('private_mode.recheck', 'Recheck')}
              </button>
            </div>
          </div>
        )}

        {hw && !isBlocked && ollama?.running && (
          <div style={{ marginBottom: 12 }}>
            <label style={{ display: 'block', fontSize: 12, fontWeight: 600, marginBottom: 6 }}>
              {t('private_mode.select_model', 'Local translation model (auto-matched to your hardware)')}
            </label>
            <select
              className="ctrl-select"
              style={{ width: '100%' }}
              value={chosenModel}
              disabled={preparing}
              onChange={(e) => setSelectedModel(e.target.value)}
            >
              {allOptions.map((opt) => (
                <option key={opt.id} value={opt.id}>{opt.label}</option>
              ))}
            </select>
            <label style={{ display: 'block', fontSize: 12, fontWeight: 600, marginTop: 10, marginBottom: 6 }}>
              {t('settings.tts.sherpa_voice', 'Offline neural voice')}
            </label>
            <select
              className="ctrl-select"
              style={{ width: '100%' }}
              value={selectedVoice}
              disabled={preparing}
              onChange={(e) => {
                const v = e.target.value
                setSelectedVoice(v)
                void api.updateSettings({ tts_sherpa_voice: v }).catch(() => {})
              }}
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
            <div style={{ fontSize: 12, opacity: 0.78, marginTop: 6 }}>
              {t('private_mode.offline_tts_hint', 'Built-in 100% offline neural voices cover Chinese, English, Portuguese (European & Brazilian), French, Spanish, German, and Italian — no Windows voice pack required.')}
            </div>
          </div>
        )}

        {(preparing || pull?.active) && (
          <div style={{ marginBottom: 12 }}>
            <div style={{ fontSize: 12, marginBottom: 4 }}>
              {stageText || `${pull?.status || ''} ${pull?.percent ? `${pull.percent}%` : ''}`}
            </div>
            <progress
              max={100}
              value={pull?.active ? pull.percent : undefined}
              style={{ width: '100%' }}
            />
          </div>
        )}

        {readyNotice && (
          <div style={{
            padding: '10px 12px',
            borderRadius: 10,
            marginBottom: 12,
            background: 'rgba(16, 185, 129, 0.14)',
            border: '1px solid rgba(16, 185, 129, 0.45)',
            fontSize: 13,
          }}>
            ✅ {readyNotice}
          </div>
        )}

        {errorText && (
          <div style={{
            padding: '8px 10px',
            borderRadius: 8,
            marginBottom: 12,
            background: 'rgba(239, 68, 68, 0.12)',
            color: '#f87171',
            fontSize: 12,
          }}>
            {errorText}
          </div>
        )}

        <div className="app-modal-actions" style={{ justifyContent: 'space-between' }}>
          <div>
            {status?.offline_mode && (
              <button
                type="button"
                className="app-modal-btn"
                disabled={preparing || busy}
                onClick={() => void handleSwitchToCloud()}
              >
                ☁️ {t('private_mode.switch_to_cloud', 'Switch back to Cloud Mode')}
              </button>
            )}
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="app-modal-btn" onClick={onClose}>
              {readyNotice
                ? t('private_mode.done_close', 'Done · Start speaking')
                : t('common.close', 'Close')}
            </button>
            {!isBlocked && ollama?.running && !readyNotice && (
              <button
                type="button"
                className="app-modal-btn app-modal-btn--primary"
                disabled={preparing || busy || !chosenModel}
                onClick={() => void handlePrepareAndEnable()}
              >
                {preparing
                  ? t('private_mode.working', 'Preparing…')
                  : chosenInstalled
                    ? t('private_mode.enable_now', 'Enable Private Mode')
                    : t('private_mode.download_and_enable', 'One-click Download & Enable')}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
