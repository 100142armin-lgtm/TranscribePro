// Usage & compliance notice sections and version-gated acknowledgement helpers.

export const USAGE_NOTICE_REVISION = '2026-12-v1'

export type UsageNoticeSeverity = 'critical' | 'warning' | 'info'

export interface UsageNoticePoint {
  key: string
  fallback: string
}

export interface UsageNoticeSection {
  id: string
  index: number
  severity: UsageNoticeSeverity
  titleKey: string
  titleFallback: string
  points: UsageNoticePoint[]
}

export const USAGE_NOTICE_SECTIONS: UsageNoticeSection[] = [
  {
    id: 'confidential',
    index: 1,
    severity: 'critical',
    titleKey: 'usage_notice.sec1_title',
    titleFallback: 'Strictly no internal secrets or sensitive personal data (Personal liability)',
    points: [
      {
        key: 'usage_notice.sec1_p1',
        fallback: 'Do not use for internal meetings, internal training/study, or personal sensitive data (ID numbers, bank cards, passwords, medical or legal records).',
      },
      {
        key: 'usage_notice.sec1_p2',
        fallback: 'Notice: Under Google Gemini API Free Tier terms, uploaded audio and text may be retained and used for model evaluation and training. Other cloud models also transmit data through third-party servers. You assume full personal responsibility for any data leak caused by prohibited input.',
      },
    ],
  },
  {
    id: 'consent',
    index: 2,
    severity: 'warning',
    titleKey: 'usage_notice.sec2_title',
    titleFallback: 'Third-party call & meeting informed consent (Legal compliance)',
    points: [
      {
        key: 'usage_notice.sec2_p1',
        fallback: 'Under EU GDPR (such as France and Spain) and other local laws, recording, transcribing, and uploading third-party calls or meetings to cloud services without participant notice or consent may be unlawful.',
      },
      {
        key: 'usage_notice.sec2_p2',
        fallback: 'For calls involving external clients, partners, or multiple attendees, ensure compliance with applicable laws and relevant policies and notify participants when required.',
      },
    ],
  },
  {
    id: 'manual_stop',
    index: 3,
    severity: 'warning',
    titleKey: 'usage_notice.sec3_title',
    titleFallback: 'Stop listening between meetings (Guards are auxiliary only)',
    points: [
      {
        key: 'usage_notice.sec3_p1',
        fallback: 'Before switching from a foreign-language meeting to an internal meeting, manually verify that "Stop listening" has been clicked.',
      },
      {
        key: 'usage_notice.sec3_p2',
        fallback: 'Built-in safeguards ("Block Chinese (privacy)" and floating recording reminder) are auxiliary helpers only, cannot guarantee 100% interception, and do not waive your personal responsibility.',
      },
    ],
  },
  {
    id: 'accuracy',
    index: 4,
    severity: 'info',
    titleKey: 'usage_notice.sec4_title',
    titleFallback: 'AI live translation accuracy disclaimer',
    points: [
      {
        key: 'usage_notice.sec4_p1',
        fallback: 'Live speech recognition and AI translation are affected by accents, speed, background noise, and network conditions, and may omit words or mistranslate proper nouns.',
      },
      {
        key: 'usage_notice.sec4_p2',
        fallback: 'Never rely on output as the sole basis for legal, medical, financial, or safety-critical decisions; always verify important information manually.',
      },
    ],
  },
  {
    id: 'local_storage',
    index: 5,
    severity: 'info',
    titleKey: 'usage_notice.sec5_title',
    titleFallback: 'Local recording & transcript file security',
    points: [
      {
        key: 'usage_notice.sec5_p1',
        fallback: 'When "Auto-record" or history logging is enabled, audio and transcripts are saved in plaintext on your local drive. Clear sensitive records or disable auto-record before sharing screens or handing over devices.',
      },
    ],
  },
  {
    id: 'api_and_safer_options',
    index: 6,
    severity: 'info',
    titleKey: 'usage_notice.sec6_title',
    titleFallback: 'API keys, costs & safer alternatives for sensitive work',
    points: [
      {
        key: 'usage_notice.sec6_p1',
        fallback: 'You provision and safeguard your own API keys and bear any provider charges or quota limits; never share your keys.',
      },
      {
        key: 'usage_notice.sec6_p2',
        fallback: 'Privacy guidance: Any cloud API transmits data to third-party servers, subject to that provider\'s latest terms. Do not use cloud models for sensitive content—use local offline models or handle manually instead.',
      },
    ],
  },
]

export interface UsageNoticeSettingsSnapshot {
  acknowledged_notice_app_version?: string
  acknowledged_notice_revision?: string
}

export function shouldShowUsageNotice(
  settings: UsageNoticeSettingsSnapshot | null | undefined,
  currentAppVersion: string,
): boolean {
  const ackVersion = (settings?.acknowledged_notice_app_version || '').trim()
  const ackRevision = (settings?.acknowledged_notice_revision || '').trim()
  return ackVersion !== currentAppVersion.trim() || ackRevision !== USAGE_NOTICE_REVISION
}

export function hasReachedNoticeBottom(
  scrollTop: number,
  clientHeight: number,
  scrollHeight: number,
  thresholdPx = 12,
): boolean {
  if (clientHeight <= 0 || scrollHeight <= 0) return false
  if (scrollHeight <= clientHeight + 4) return true
  return scrollTop + clientHeight >= scrollHeight - thresholdPx
}
