import React from 'react'
import { useTranslation } from '../i18n'
import { useDialogFocus } from '../hooks/useDialogFocus'

interface StartupPrivacyNoticeModalProps {
  open: boolean
  offlineMode: boolean | null
  onClose: () => void
  onSwitchPrivate: () => void
}

export const StartupPrivacyNoticeModal: React.FC<StartupPrivacyNoticeModalProps> = ({
  open,
  offlineMode,
  onClose,
  onSwitchPrivate,
}) => {
  const { t } = useTranslation()
  const dialogRef = useDialogFocus(open, onClose, '.app-modal-btn--primary')

  if (!open) return null

  const isPrivate = offlineMode === true
  const isCloud = offlineMode === false

  return (
    <div className="app-modal-overlay" role="presentation">
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="app-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="startup-privacy-notice-title"
        style={{ maxWidth: 440 }}
        onClick={(e) => e.stopPropagation()}
      >
        <h3 id="startup-privacy-notice-title" className="app-modal-title">
          🔒 {t('startup_privacy.title', '温馨提示')}
        </h3>

        <div
          style={{
            padding: '14px 16px',
            borderRadius: 10,
            marginBottom: 14,
            border: isPrivate
              ? '1px solid rgba(16, 185, 129, 0.45)'
              : '1px solid rgba(245, 158, 11, 0.55)',
            background: isPrivate
              ? 'rgba(16, 185, 129, 0.10)'
              : 'rgba(245, 158, 11, 0.12)',
          }}
        >
          <div style={{ fontSize: 16, fontWeight: 700, lineHeight: 1.5 }}>
            {t('startup_privacy.message', '内部会议，请务必使用私密模式')}
          </div>
          <div style={{ fontSize: 12.5, opacity: 0.85, marginTop: 8, lineHeight: 1.5 }}>
            {isPrivate
              ? t(
                  'startup_privacy.status_private',
                  '当前已处于：🔒 私密模式（100% 本机离线，数据不出网）',
                )
              : t(
                  'startup_privacy.status_cloud',
                  '当前处于：☁️ 云端模式（语音与文本将通过云端接口处理）',
                )}
          </div>
        </div>

        <div className="app-modal-actions" style={{ justifyContent: 'flex-end', gap: 8 }}>
          {isCloud ? (
            <>
              <button
                type="button"
                className="app-modal-btn"
                onClick={onClose}
              >
                {t('startup_privacy.continue_current', '我知道了（暂不切换）')}
              </button>
              <button
                type="button"
                className="app-modal-btn app-modal-btn--primary"
                onClick={onSwitchPrivate}
              >
                🔒 {t('startup_privacy.switch_now', '立即切换私密模式')}
              </button>
            </>
          ) : (
            <button
              type="button"
              className="app-modal-btn app-modal-btn--primary"
              onClick={onClose}
            >
              {t('startup_privacy.got_it', '我知道了')}
            </button>
          )}
        </div>
      </div>
    </div>
  )
}
