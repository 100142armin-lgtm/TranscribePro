import React from 'react'
import { useTranslation } from '../i18n'
import { useDialogFocus } from '../hooks/useDialogFocus'
import type { SafetyAlertReason } from '../shared/recordingSafetyGuard'

export interface RecordingSafetyAlertState {
  mode: 'countdown' | 'stopped'
  reason: SafetyAlertReason
  offlineMode: boolean
  secondsLeft?: number
  thresholdMinutes: number
}

interface RecordingSafetyModalProps {
  alert: RecordingSafetyAlertState | null
  onStopNow: () => void
  onContinue: () => void
  onStopAndSwitchPrivate: () => void
  onDismissStopped: () => void
}

export const RecordingSafetyModal: React.FC<RecordingSafetyModalProps> = ({
  alert,
  onStopNow,
  onContinue,
  onStopAndSwitchPrivate,
  onDismissStopped,
}) => {
  const { t } = useTranslation()
  const dialogRef = useDialogFocus(
    Boolean(alert),
    () => {
      if (!alert) return
      if (alert.mode === 'stopped') onDismissStopped()
      else onContinue()
    },
    '.app-modal-btn--primary',
  )

  if (!alert) return null

  const isStopped = alert.mode === 'stopped'
  const isCloud = !alert.offlineMode
  const isDuration = alert.reason === 'cloud_duration'
  const isChinese = alert.reason === 'chinese_detected'
  const isSystemLock = alert.reason === 'system_lock'
  const secs = Math.max(0, alert.secondsLeft ?? 0)
  const mins = alert.thresholdMinutes

  return (
    <div className="app-modal-overlay" role="presentation">
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="app-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="recording-safety-modal-title"
        style={{ maxWidth: 460 }}
        onClick={(e) => e.stopPropagation()}
      >
        <h3 id="recording-safety-modal-title" className="app-modal-title">
          {isStopped
            ? `🛡️ ${t('safety.stopped_title', '已自动安全停止')}`
            : isDuration
              ? `⚠️ ${t('safety.cloud_duration_title', '云端录制安全复核')}`
              : `⚠️ ${t('safety.silence_title', '录制安全提醒')}`}
        </h3>

        <div
          style={{
            padding: '14px 16px',
            borderRadius: 10,
            marginBottom: 14,
            border: isStopped
              ? '1px solid rgba(16, 185, 129, 0.45)'
              : isCloud
                ? '1px solid rgba(239, 68, 68, 0.55)'
                : '1px solid rgba(245, 158, 11, 0.50)',
            background: isStopped
              ? 'rgba(16, 185, 129, 0.10)'
              : isCloud
                ? 'rgba(239, 68, 68, 0.10)'
                : 'rgba(245, 158, 11, 0.10)',
          }}
        >
          {isStopped ? (
            <>
              <div style={{ fontSize: 15, fontWeight: 700, lineHeight: 1.5 }}>
                {isChinese
                  ? t(
                      'safety.stopped_chinese_body',
                      '☁️ 云端模式检测到对方频道出现持续中文对话，为防止内部会议内容外传，已自动停止「听对方」。',
                    )
                  : isSystemLock
                    ? t(
                        'safety.stopped_lock_body',
                        '检测到电脑锁屏或进入休眠，系统已自动安全停止全部录制与翻译。',
                      )
                    : isDuration
                      ? t(
                          'safety.stopped_duration_body',
                          '云端模式已连续运行 {minutes} 分钟且未确认继续，系统已自动停止收音与翻译，防止误录内部会议。',
                          { minutes: mins },
                        )
                      : t(
                          'safety.stopped_silence_body',
                          '已连续 {minutes} 分钟未检测到有效人声，系统已自动停止录制与翻译，保护隐私安全。',
                          { minutes: mins },
                        )}
              </div>
              <div style={{ fontSize: 12.5, opacity: 0.82, marginTop: 8, lineHeight: 1.5 }}>
                {t('safety.stopped_hint', '如需继续通话，随时点击启动按钮即可；如进行内部会议，请确认已切换到 🔒 私密模式。')}
              </div>
            </>
          ) : isDuration ? (
            <>
              <div style={{ fontSize: 15.5, fontWeight: 700, lineHeight: 1.5 }}>
                {t(
                  'safety.cloud_duration_body',
                  '☁️ 云端模式已连续运行 {minutes} 分钟，请确认当前是否仍为外部通话。',
                  { minutes: mins },
                )}
              </div>
              <div style={{ fontSize: 13, opacity: 0.9, marginTop: 8, lineHeight: 1.5 }}>
                {t(
                  'safety.cloud_duration_countdown',
                  '如已结束或转为内部会议，请立即停止或切换私密模式；{seconds} 秒内未确认将自动停止。',
                  { seconds: secs },
                )}
              </div>
            </>
          ) : (
            <>
              <div style={{ fontSize: 15.5, fontWeight: 700, lineHeight: 1.5 }}>
                {isCloud
                  ? t('safety.silence_cloud_body', '当前仍处于 ☁️ 云端录制状态，已持续无语音。')
                  : t('safety.silence_private_body', '当前处于 🔒 私密模式，已持续无语音。')}
              </div>
              <div style={{ fontSize: 13, opacity: 0.9, marginTop: 8, lineHeight: 1.5 }}>
                {t(
                  'safety.silence_countdown',
                  '将于 {seconds} 秒后自动停止录制与翻译，避免忘关误录后续内部通话。',
                  { seconds: secs },
                )}
              </div>
            </>
          )}
        </div>

        <div className="app-modal-actions" style={{ justifyContent: 'flex-end', flexWrap: 'wrap', gap: 8 }}>
          {isStopped ? (
            <>
              {isCloud && isChinese && (
                <button
                  type="button"
                  className="app-modal-btn"
                  onClick={onStopAndSwitchPrivate}
                >
                  🔒 {t('safety.switch_private_now', '立即切换私密模式')}
                </button>
              )}
              <button
                type="button"
                className="app-modal-btn app-modal-btn--primary"
                onClick={onDismissStopped}
              >
                {t('safety.got_it', '我知道了')}
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                className="app-modal-btn"
                onClick={onContinue}
              >
                {isDuration
                  ? t('safety.continue_external', '仍在外部通话，继续')
                  : t('safety.continue_call', '仍在通话，继续')}
              </button>
              {isCloud && (
                <button
                  type="button"
                  className="app-modal-btn"
                  onClick={onStopAndSwitchPrivate}
                >
                  🔒 {t('safety.stop_and_private', '停止并切换私密')}
                </button>
              )}
              <button
                type="button"
                className="app-modal-btn app-modal-btn--primary"
                onClick={onStopNow}
              >
                🛑 {t('safety.stop_now', '立即停止')}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
