import React, { useEffect, useState } from 'react'
import { useTranslation } from '../i18n'
import type { RecordingCapsuleState } from '../types'

const INITIAL_STATE: RecordingCapsuleState = {
  active: true,
  offlineMode: false,
  receiving: false,
  sending: false,
  enabled: true,
}

export const RecordingCapsulePage: React.FC = () => {
  const { t } = useTranslation()
  const [state, setState] = useState<RecordingCapsuleState>(INITIAL_STATE)

  useEffect(() => {
    document.documentElement.classList.add('recording-capsule-doc')
    document.body.classList.add('recording-capsule-doc')
    const unsub = window.electronAPI?.onRecordingCapsuleState?.((next) => {
      setState(next)
    })
    window.electronAPI?.requestRecordingCapsuleState?.()
    return () => {
      unsub?.()
      document.documentElement.classList.remove('recording-capsule-doc')
      document.body.classList.remove('recording-capsule-doc')
    }
  }, [])

  const isPrivate = state.offlineMode
  const label = isPrivate
    ? t('safety.capsule_private', '私密离线中')
    : t('safety.capsule_cloud', '云端录制中')

  const detail = state.receiving && state.sending
    ? t('safety.capsule_both_hint', '双向收发中 · 拖动可移动')
    : state.receiving
      ? t('safety.capsule_receive_hint', '正在听对方 · 拖动可移动')
      : t('safety.capsule_send_hint', '正在说给对方 · 拖动可移动')

  return (
    <div
      className={`rec-capsule ${isPrivate ? 'rec-capsule--private' : 'rec-capsule--cloud'}`}
      title={detail}
      onDoubleClick={() => window.electronAPI?.focusMainWindowFromCapsule?.()}
    >
      <span className="rec-capsule-dot" aria-hidden="true" />
      <span className="rec-capsule-label">{label}</span>
      <button
        type="button"
        className="rec-capsule-open"
        title={t('safety.capsule_open_main', '显示主窗口')}
        aria-label={t('safety.capsule_open_main', '显示主窗口')}
        onClick={() => window.electronAPI?.focusMainWindowFromCapsule?.()}
      >
        ↗
      </button>
      <button
        type="button"
        className="rec-capsule-stop"
        onClick={() => window.electronAPI?.stopRecordingFromCapsule?.()}
      >
        {t('safety.capsule_stop', '停止')}
      </button>
    </div>
  )
}
