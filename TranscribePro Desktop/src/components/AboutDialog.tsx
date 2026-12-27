/**
 * About TranscribePro — version, license, support links.
 */
import React, { useEffect, useState } from 'react'
import { useTranslation } from '../i18n'
import { LogoIcon, CloseIcon } from './Icons'
import { api, type UpdateCheckResult } from '../api/client'
import { APP_DISPLAY_NAME, APP_VERSION, githubReleasesUrl, githubRepoUrl } from '../shared/product'
import { useDialogFocus } from '../hooks/useDialogFocus'

interface Props {
  open: boolean
  onClose: () => void
  onOpenSettings?: (tab?: string) => void
  onOpenUsageNotice?: () => void
}

export function getUpdateCheckMessage(res: UpdateCheckResult, t: ReturnType<typeof useTranslation>['t']): string {
  if (res.configured === false || res.status === 'not_configured') {
    return t('about.update_not_configured', 'Update URL not configured yet (set TRANSCRIBEPRO_UPDATE_URL).')
  }
  // Older daemons report failures with a null version and a normal HTTP response.
  if (res.configured !== true || (res.status && res.status !== 'available' && res.status !== 'up_to_date')
      || typeof res.version !== 'string' || !res.version.trim()) {
    return t('about.update_failed', 'Update check failed')
  }
  if (res.update_available || res.status === 'available') {
    return t('about.update_available', 'Update available: v{version}', { version: res.version })
  }
  return t('about.update_latest', 'You are on the latest version (v{version}).', { version: res.current_version || APP_VERSION })
}

export const AboutDialog: React.FC<Props> = ({ open, onClose, onOpenSettings, onOpenUsageNotice }) => {
  const { t } = useTranslation()
  const [updateMsg, setUpdateMsg] = useState('')
  const [updateBusy, setUpdateBusy] = useState(false)
  const dialogRef = useDialogFocus(open, onClose, '.about-close')

  useEffect(() => {
    if (!open) return
    setUpdateMsg('')
  }, [open, onClose])

  if (!open) return null

  const checkUpdate = async () => {
    setUpdateBusy(true)
    setUpdateMsg('')
    try {
      const installer = await window.electronAPI?.checkForAppUpdate?.().catch(() => null)
      if (installer?.ok) {
        const status = await window.electronAPI?.getAppUpdateStatus?.()
        if (status) {
          setUpdateMsg(t(`settings.advanced.update_status_${status.event}`, status.message || '', {
            version: status.version || APP_VERSION,
            percent: Math.round(status.percent || 0),
          }))
        }
        window.dispatchEvent(new Event('app-update-show'))
        return
      }
      const res = await api.checkForUpdate()
      setUpdateMsg(getUpdateCheckMessage(res, t))
      if (res.configured === true && (res.status === 'available' || !res.status)
          && res.update_available && typeof res.version === 'string' && res.version.trim() && res.url) {
        if (window.electronAPI?.openExternal) {
          void window.electronAPI.openExternal(res.url)
        } else {
          window.open(res.url, '_blank', 'noopener,noreferrer')
        }
      }
    } catch {
      setUpdateMsg(t('about.update_failed', 'Update check failed'))
    } finally {
      setUpdateBusy(false)
    }
  }

  return (
    <div className="app-modal-overlay" role="presentation" onClick={onClose}>
      <div
        className="app-modal about-dialog"
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby="about-title"
        onClick={(e) => e.stopPropagation()}
      >
        <button type="button" className="about-close" aria-label={t('common.dismiss', 'Dismiss')} onClick={onClose}>
          <CloseIcon size={14} />
        </button>
        <div className="about-brand">
          <LogoIcon size={36} />
          <div>
            <h3 id="about-title" className="about-title">{APP_DISPLAY_NAME}</h3>
            <p className="about-ver">
              v{APP_VERSION}
              {' · '}
              {t('settings.edition.byo_title', 'Open-source BYO')}
            </p>
          </div>
        </div>
        <p className="about-body">
          {t(
            'about.blurb',
            'Real-time speech transcription and translation on your machine. Bring your own API keys or use local engines (faster-whisper, Ollama).',
          )}
        </p>
        <ul className="about-facts">
          <li>
            <strong>{t('about.license', 'License')}</strong>
            <span>Apache-2.0</span>
          </li>
          <li>
            <strong>{t('about.platform', 'Platform')}</strong>
            <span>{t('about.platform_win', 'Windows (primary)')}</span>
          </li>
          <li>
            <strong>{t('about.exports', 'Exports')}</strong>
            <span>TXT · SRT · JSON · DOCX · scene pack · Meeting Brief</span>
          </li>
        </ul>
        {updateMsg && <p className="about-update-msg" role="status" aria-live="polite">{updateMsg}</p>}
        <div className="app-modal-actions about-actions">
          <button type="button" className="app-modal-btn" onClick={() => void checkUpdate()} disabled={updateBusy}>
            {updateBusy
              ? t('settings.advanced.updates_checking', 'Checking…')
              : t('about.check_update', 'Check for updates')}
          </button>
            <button
              type="button"
              className="app-modal-btn"
              onClick={() => {
                const url = githubReleasesUrl()
                if (window.electronAPI?.openExternal) void window.electronAPI.openExternal(url)
                else window.open(url, '_blank', 'noopener,noreferrer')
              }}
            >
              {t('about.open_releases', 'Releases')}
            </button>
          <button
            type="button"
            className="app-modal-btn"
            onClick={() => {
              const url = githubRepoUrl()
              if (window.electronAPI?.openExternal) void window.electronAPI.openExternal(url)
              else window.open(url, '_blank', 'noopener,noreferrer')
            }}
          >
            {t('about.open_source', 'Source')}
          </button>
          {onOpenUsageNotice && (
            <button
              type="button"
              className="app-modal-btn"
              onClick={() => {
                onClose()
                onOpenUsageNotice()
              }}
            >
              {t('about.open_usage_notice', 'Usage notice')}
            </button>
          )}
          <button
            type="button"
            className="app-modal-btn"
            onClick={() => {
              onClose()
              onOpenSettings?.('advanced')
            }}
          >
            {t('about.open_diagnostics', 'Diagnostics')}
          </button>
          <button type="button" className="app-modal-btn app-modal-btn--primary" onClick={onClose}>
            {t('common.confirm', 'OK')}
          </button>
        </div>
      </div>
    </div>
  )
}
