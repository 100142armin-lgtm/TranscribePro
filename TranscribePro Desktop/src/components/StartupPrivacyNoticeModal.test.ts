import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { StartupPrivacyNoticeModal } from './StartupPrivacyNoticeModal'

describe('StartupPrivacyNoticeModal', () => {
  it('renders nothing when closed', () => {
    const html = renderToStaticMarkup(
      createElement(StartupPrivacyNoticeModal, {
        open: false,
        offlineMode: false,
        onClose: () => {},
        onSwitchPrivate: () => {},
      }),
    )
    expect(html).toBe('')
  })

  it('shows one-click switch to Private Mode when currently in Cloud Mode', () => {
    const html = renderToStaticMarkup(
      createElement(StartupPrivacyNoticeModal, {
        open: true,
        offlineMode: false,
        onClose: () => {},
        onSwitchPrivate: () => {},
      }),
    )
    expect(html).toContain('role="dialog"')
    expect(html).toContain('内部会议，请务必使用私密模式')
    expect(html).toContain('立即切换私密模式')
    expect(html).toContain('我知道了（暂不切换）')
  })

  it('shows private-mode confirmation without redundant switch button when already in Private Mode', () => {
    const html = renderToStaticMarkup(
      createElement(StartupPrivacyNoticeModal, {
        open: true,
        offlineMode: true,
        onClose: () => {},
        onSwitchPrivate: () => {},
      }),
    )
    expect(html).toContain('内部会议，请务必使用私密模式')
    expect(html).toContain('当前已处于')
    expect(html).toContain('我知道了')
    expect(html).not.toContain('立即切换私密模式')
  })
})
