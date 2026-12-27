import React, { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from '../i18n'
import { useDialogFocus } from '../hooks/useDialogFocus'
import { CloseIcon } from './Icons'
import { USAGE_NOTICE_SECTIONS, hasReachedNoticeBottom } from '../shared/usageNotice'
import './UsageNoticeModal.css'

interface UsageNoticeModalProps {
  open: boolean
  mode: 'mandatory' | 'review'
  appVersion: string
  previousVersion?: string
  onAcknowledge: () => Promise<void> | void
  onCloseReview: () => void
}

/** Version-gated compliance & safety modal requiring full scroll before consent. */
export const UsageNoticeModal: React.FC<UsageNoticeModalProps> = ({
  open,
  mode,
  appVersion,
  previousVersion,
  onAcknowledge,
  onCloseReview,
}) => {
  const { t } = useTranslation()
  const scrollContainerRef = useRef<HTMLDivElement>(null)
  const [scrolledToBottom, setScrolledToBottom] = useState(false)
  const [agreed, setAgreed] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const isMandatory = mode === 'mandatory'

  const handleDismissAttempt = useCallback(() => {
    if (!isMandatory) onCloseReview()
  }, [isMandatory, onCloseReview])

  const dialogRef = useDialogFocus(open, handleDismissAttempt, '.usage-notice-focus-anchor')

  const updateScrollCompletion = useCallback(() => {
    const el = scrollContainerRef.current
    if (!el) return
    if (hasReachedNoticeBottom(el.scrollTop, el.clientHeight, el.scrollHeight)) {
      setScrolledToBottom(true)
    }
  }, [])

  useEffect(() => {
    if (!open) return
    setScrolledToBottom(false)
    setAgreed(false)
    setSubmitting(false)
    const el = scrollContainerRef.current
    if (el) el.scrollTop = 0
    const frameId = window.requestAnimationFrame(updateScrollCompletion)
    window.addEventListener('resize', updateScrollCompletion)
    return () => {
      window.cancelAnimationFrame(frameId)
      window.removeEventListener('resize', updateScrollCompletion)
    }
  }, [open, mode, updateScrollCompletion])

  if (!open) return null

  const showUpdatedBadge = Boolean(previousVersion && previousVersion !== appVersion)
  const handleExitApp = () => {
    if (window.electronAPI?.close) window.electronAPI.close()
    else window.close()
  }

  const handleConfirm = async () => {
    if (!scrolledToBottom || !agreed || submitting) return
    setSubmitting(true)
    try {
      await onAcknowledge()
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div
      className="app-modal-overlay usage-notice-overlay"
      role="presentation"
      onClick={handleDismissAttempt}
    >
      <div
        className="app-modal usage-notice-modal"
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby="usage-notice-title"
        onClick={(e) => e.stopPropagation()}
      >
        {!isMandatory && (
          <button
            type="button"
            className="about-close usage-notice-focus-anchor"
            aria-label={t('common.dismiss', 'Dismiss')}
            onClick={onCloseReview}
          >
            <CloseIcon size={14} />
          </button>
        )}

        <div className="usage-notice-header">
          <div className="usage-notice-title-row usage-notice-focus-anchor" tabIndex={-1}>
            <h2 id="usage-notice-title" className="usage-notice-title">
              {t('usage_notice.title', 'Pre-use Compliance & Safety Notice')}
            </h2>
            <span className="usage-notice-ver-badge">v{appVersion}</span>
            {showUpdatedBadge && (
              <span className="usage-notice-updated-badge">
                {t('usage_notice.updated_badge', 'Updated · Re-confirmation required')}
              </span>
            )}
          </div>
          <p className="usage-notice-subtitle">
            {t(
              'usage_notice.subtitle',
              'Live translation uses Google Gemini Live / cloud models. Read all clauses carefully before continuing.',
            )}
          </p>
        </div>

        <div
          ref={scrollContainerRef}
          className="usage-notice-scroll"
          onScroll={updateScrollCompletion}
        >
          {USAGE_NOTICE_SECTIONS.map((section) => (
            <section key={section.id} className={`usage-notice-card is-${section.severity}`}>
              <h3 className="usage-notice-card-title">
                <span className="usage-notice-index">{section.index}</span>
                <span>{t(section.titleKey, section.titleFallback)}</span>
              </h3>
              <ul className="usage-notice-points">
                {section.points.map((pt) => (
                  <li key={pt.key}>{t(pt.key, pt.fallback)}</li>
                ))}
              </ul>
            </section>
          ))}
          <div className="usage-notice-end-marker">
            {t('usage_notice.end_marker', '— End of Notice —')}
          </div>
        </div>

        {isMandatory ? (
          <div className="usage-notice-footer">
            {!scrolledToBottom && (
              <div className="usage-notice-scroll-hint" role="status">
                {t('usage_notice.scroll_hint', 'Please scroll down to read all sections before checking the confirmation box.')}
              </div>
            )}
            <label className={`usage-notice-consent ${scrolledToBottom ? 'is-unlocked' : 'is-locked'}`}>
              <input
                type="checkbox"
                checked={agreed}
                disabled={!scrolledToBottom || submitting}
                onChange={(e) => setAgreed(e.target.checked)}
              />
              <span>
                {t(
                  'usage_notice.checkbox_label',
                  'I have read and understood all clauses above, agree to comply, and assume personal responsibility for any violation.',
                )}
              </span>
            </label>
            <div className="app-modal-actions usage-notice-actions">
              <button type="button" className="app-modal-btn" onClick={handleExitApp} disabled={submitting}>
                {t('usage_notice.decline_exit', 'Decline & Exit')}
              </button>
              <button
                type="button"
                className="app-modal-btn app-modal-btn--primary"
                disabled={!scrolledToBottom || !agreed || submitting}
                onClick={() => void handleConfirm()}
              >
                {t('usage_notice.accept_continue', 'I Acknowledge & Continue')}
              </button>
            </div>
          </div>
        ) : (
          <div className="app-modal-actions usage-notice-actions">
            <button type="button" className="app-modal-btn app-modal-btn--primary" onClick={onCloseReview}>
              {t('common.confirm', 'OK')}
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
