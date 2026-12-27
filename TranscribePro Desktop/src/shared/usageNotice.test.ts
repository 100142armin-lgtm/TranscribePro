import { describe, expect, it } from 'vitest'
import {
  USAGE_NOTICE_REVISION,
  USAGE_NOTICE_SECTIONS,
  hasReachedNoticeBottom,
  shouldShowUsageNotice,
} from './usageNotice'

describe('usageNotice', () => {
  it('defines all six compliance sections', () => {
    expect(USAGE_NOTICE_SECTIONS).toHaveLength(6)
    expect(USAGE_NOTICE_SECTIONS[0].severity).toBe('critical')
  })

  it('requires acknowledgement on first launch, version update, or revision change', () => {
    expect(shouldShowUsageNotice(undefined, '1.0.58')).toBe(true)
    expect(shouldShowUsageNotice({ acknowledged_notice_app_version: '', acknowledged_notice_revision: '' }, '1.0.58')).toBe(true)
    expect(
      shouldShowUsageNotice(
        { acknowledged_notice_app_version: '1.0.58', acknowledged_notice_revision: USAGE_NOTICE_REVISION },
        '1.0.59',
      ),
    ).toBe(true)
    expect(
      shouldShowUsageNotice(
        { acknowledged_notice_app_version: '1.0.58', acknowledged_notice_revision: 'old-rev' },
        '1.0.58',
      ),
    ).toBe(true)
  })

  it('skips modal when both version and revision match', () => {
    expect(
      shouldShowUsageNotice(
        { acknowledged_notice_app_version: '1.0.58', acknowledged_notice_revision: USAGE_NOTICE_REVISION },
        '1.0.58',
      ),
    ).toBe(false)
  })

  it('requires scrolling to bottom unless content fits without overflow', () => {
    expect(hasReachedNoticeBottom(0, 300, 800)).toBe(false)
    expect(hasReachedNoticeBottom(480, 300, 800)).toBe(false)
    expect(hasReachedNoticeBottom(490, 300, 800)).toBe(true)
    expect(hasReachedNoticeBottom(0, 400, 400)).toBe(true)
    expect(hasReachedNoticeBottom(0, 0, 0)).toBe(false)
  })
})
